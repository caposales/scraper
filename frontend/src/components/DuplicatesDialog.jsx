import React, { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import { toast } from "sonner";
import {
  GitMerge, Loader2, RefreshCw, AlertCircle, CheckCircle2, Users, MapPin,
  Mail, Phone, Star, ShieldOff, Eye, Copy, Layers,
} from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import { API, errorDetail } from "@/lib/api";

const MATCH_REASON_LABELS = {
  phone: "Shared phone",
  name_address: "Same name + address",
  website: "Shared website",
  email: "Shared email",
  name: "Same name",
  address: "Same address",
};

const formatReason = (reason) =>
  MATCH_REASON_LABELS[reason] || String(reason || "").replace(/[_-]+/g, " ");

const buildJobLookup = (data) => {
  const map = {};
  const raw = data?.jobs;
  if (Array.isArray(raw)) {
    raw.forEach((job) => { if (job?.id) map[job.id] = job; });
  } else if (raw && typeof raw === "object") {
    Object.entries(raw).forEach(([id, job]) => { map[id] = { id, ...(job || {}) }; });
  }
  (data?.groups || []).forEach((group) => {
    (group.jobs || []).forEach((job) => { if (job?.id) map[job.id] = job; });
  });
  return map;
};

const jobLabel = (job) => {
  if (!job) return "Unknown job";
  return `${job.category || "Job"}${job.location ? ` · ${job.location}` : ""}`;
};

const previewForGroup = (preview, group, primaryId) => {
  if (!preview) return null;
  return (preview.groups || []).find(
    (entry) => entry.primary_lead_id === primaryId
  ) || null;
};

/**
 * Cross-job duplicate groups with primary selection, dry-run preview, and merge.
 * Merging deletes duplicate leads and reassigns tracking/events/unsubscribe tokens.
 */
export default function DuplicatesDialog({
  open,
  onOpenChange,
  currentJobId,
  currentJob,
  onRefresh,
  returnFocusRef,
}) {
  const [jobScope, setJobScope] = useState("all");
  const [groups, setGroups] = useState([]);
  const [summary, setSummary] = useState({ total_groups: 0, total_duplicate_leads: 0, scanned_leads: 0 });
  const [jobLookup, setJobLookup] = useState({});
  const [selectedIds, setSelectedIds] = useState(() => new Set());
  const [primaryByGroup, setPrimaryByGroup] = useState({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);
  const [preview, setPreview] = useState(null);
  const [previewing, setPreviewing] = useState(false);
  const [merging, setMerging] = useState(false);
  const [mergeError, setMergeError] = useState("");
  const [mergeSummary, setMergeSummary] = useState(null);
  const requestIdRef = useRef(0);

  const refresh = useCallback(() => setRefreshTick((t) => t + 1), []);

  useEffect(() => {
    if (open) {
      setJobScope("all");
      setPreview(null);
      setMergeError("");
      setMergeSummary(null);
    }
  }, [open, currentJobId]);

  const scopedJobId = jobScope === "current" && currentJobId ? currentJobId : null;

  useEffect(() => {
    if (!open) return undefined;
    const controller = new AbortController();
    const requestId = ++requestIdRef.current;
    setLoading(true);
    setError("");
    setPreview(null);
    setMergeError("");
    const params = { limit: 100 };
    if (scopedJobId) params.job_id = scopedJobId;
    axios
      .get(`${API}/duplicates`, { params, signal: controller.signal })
      .then((res) => {
        if (requestId !== requestIdRef.current) return;
        const data = res.data || {};
        const list = Array.isArray(data.groups) ? data.groups : [];
        setGroups(list);
        setSummary({
          total_groups: Number(data.total_groups) || list.length,
          total_duplicate_leads: Number(data.total_duplicate_leads) || 0,
          scanned_leads: Number(data.scanned_leads) || 0,
        });
        setJobLookup(buildJobLookup(data));
        setSelectedIds(new Set(list.map((group) => group.id)));
        const primaries = {};
        list.forEach((group) => {
          primaries[group.id] = group.recommended_primary_id || group.lead_ids?.[0] || null;
        });
        setPrimaryByGroup(primaries);
        setLoading(false);
      })
      .catch((e) => {
        if (axios.isCancel?.(e) || e?.code === "ERR_CANCELED" || e?.name === "CanceledError") return;
        if (requestId !== requestIdRef.current) return;
        setError(errorDetail(e, "Failed to load duplicate groups"));
        setGroups([]);
        setSelectedIds(new Set());
        setPrimaryByGroup({});
        setLoading(false);
      });
    return () => controller.abort();
  }, [open, scopedJobId, refreshTick]);

  const selectedGroups = groups.filter((group) => selectedIds.has(group.id));
  const selectedDuplicateCount = selectedGroups.reduce((sum, group) => {
    const primary = primaryByGroup[group.id] || group.recommended_primary_id;
    return sum + (group.lead_ids || []).filter((id) => id !== primary).length;
  }, 0);

  const toggleGroup = (groupId, checked) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(groupId);
      else next.delete(groupId);
      return next;
    });
    setPreview(null);
    setMergeError("");
    setMergeSummary(null);
  };

  const choosePrimary = (group, leadId) => {
    setPrimaryByGroup((prev) => ({ ...prev, [group.id]: leadId }));
    setPreview(null);
    setMergeError("");
    setMergeSummary(null);
  };

  const buildPayloadGroups = () =>
    selectedGroups
      .map((group) => {
        const primary = primaryByGroup[group.id] || group.recommended_primary_id || group.lead_ids?.[0];
        const duplicateLeadIds = (group.lead_ids || []).filter((id) => id !== primary);
        return { primary_lead_id: primary, duplicate_lead_ids: duplicateLeadIds };
      })
      .filter((group) => group.primary_lead_id && group.duplicate_lead_ids.length > 0);

  const runPreview = async () => {
    if (previewing || merging) return;
    const payloadGroups = buildPayloadGroups();
    if (payloadGroups.length === 0) {
      toast.error("Select at least one duplicate group to preview");
      return;
    }
    setPreviewing(true);
    setPreview(null);
    setMergeError("");
    setMergeSummary(null);
    try {
      const res = await axios.post(`${API}/duplicates/resolve`, {
        groups: payloadGroups,
        dry_run: true,
      });
      setPreview(res.data || null);
      toast.success(`Preview ready — ${res.data?.would_merge_count ?? 0} duplicate lead(s) would be merged`);
    } catch (e) {
      const message = errorDetail(e, "Failed to preview duplicate merge");
      setMergeError(message);
      toast.error(message);
    }
    setPreviewing(false);
  };

  const runMerge = async () => {
    if (merging || previewing) return;
    const payloadGroups = buildPayloadGroups();
    if (payloadGroups.length === 0) {
      toast.error("Select at least one duplicate group to merge");
      return;
    }
    const dupeCount = payloadGroups.reduce((sum, group) => sum + group.duplicate_lead_ids.length, 0);
    const confirmed = window.confirm(
      `Merge ${dupeCount} duplicate lead(s) across ${payloadGroups.length} group(s)?\n\n` +
      "Duplicate leads will be deleted after their tracking history, email events, and unsubscribe tokens are reassigned to the chosen primary lead. This cannot be undone."
    );
    if (!confirmed) return;
    setMerging(true);
    setMergeError("");
    setMergeSummary(null);
    try {
      const res = await axios.post(`${API}/duplicates/resolve`, {
        groups: payloadGroups,
        dry_run: false,
      });
      const merged = res.data?.merged_count ?? dupeCount;
      toast.success(`Merged ${merged} duplicate lead(s)`);
      setMergeSummary({ merged_count: merged, groups: payloadGroups.length });
      setPreview(null);
      onRefresh?.();
      refresh();
    } catch (e) {
      const message = errorDetail(e, "Failed to merge duplicate leads");
      setMergeError(message);
      toast.error(message);
    }
    setMerging(false);
  };

  const allSelected = groups.length > 0 && selectedGroups.length === groups.length;

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!merging) onOpenChange?.(next); }}>
      <DialogContent
        data-testid="duplicates-dialog"
        className="max-w-5xl max-h-[88vh] flex flex-col"
        onCloseAutoFocus={(e) => {
          const trigger = returnFocusRef?.current;
          if (trigger) {
            e.preventDefault();
            trigger.focus();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle className="font-heading flex items-center gap-2">
            <GitMerge size={18} /> Duplicate Leads
            <span className="text-sm font-mono font-normal text-muted-foreground">
              ({summary.total_groups} group{summary.total_groups === 1 ? "" : "s"})
            </span>
          </DialogTitle>
          <DialogDescription className="text-xs">
            Leads detected as the same business across different scrape jobs (shared phone, or same name + address). Pick a primary per group, preview what would merge, then merge. Merging keeps the primary and deletes the duplicates after reassigning their outreach history.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center gap-2">
          <Select value={jobScope} onValueChange={setJobScope}>
            <SelectTrigger data-testid="duplicates-job-filter" className="h-7 w-auto min-w-[150px] max-w-[320px] text-xs font-body">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All jobs</SelectItem>
              {currentJobId && (
                <SelectItem value="current">
                  {currentJob ? `${currentJob.category || "Job"}${currentJob.location ? ` — ${currentJob.location}` : ""}` : "Current job"}
                </SelectItem>
              )}
            </SelectContent>
          </Select>

          <span className="text-[11px] font-mono text-muted-foreground" data-testid="duplicates-summary">
            {summary.total_duplicate_leads} duplicate lead(s) in {summary.total_groups} group(s) · scanned {summary.scanned_leads} leads
          </span>

          <span className="flex-1" />

          {groups.length > 0 && (
            <label className="inline-flex items-center gap-1.5 text-[11px] font-body text-muted-foreground cursor-pointer select-none">
              <input
                type="checkbox"
                data-testid="duplicates-select-all"
                checked={allSelected}
                onChange={(e) => {
                  setSelectedIds(e.target.checked ? new Set(groups.map((g) => g.id)) : new Set());
                  setPreview(null);
                  setMergeError("");
                }}
                className="h-3.5 w-3.5 accent-primary"
              />
              Select all
            </label>
          )}
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-testid="duplicates-refresh-btn"
            onClick={() => { setMergeSummary(null); refresh(); }}
            disabled={loading || merging}
            className="h-7 text-xs font-body rounded-sm"
          >
            <RefreshCw size={12} className={`mr-1 ${loading ? "animate-spin" : ""}`} /> Refresh
          </Button>
        </div>

        {summary.total_groups > groups.length && groups.length > 0 && (
          <p className="text-[10px] font-mono text-amber-700 dark:text-amber-400">
            Showing the first {groups.length} of {summary.total_groups} groups. Merge or narrow to the current job to see more.
          </p>
        )}

        <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 space-y-2">
          {mergeSummary && (
            <div
              data-testid="duplicates-merge-summary"
              className="rounded-sm border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs font-body text-emerald-700 dark:text-emerald-400 flex items-center gap-1.5"
            >
              <CheckCircle2 size={14} /> Merged {mergeSummary.merged_count} duplicate lead(s) across {mergeSummary.groups} group(s). Duplicate groups were refreshed.
            </div>
          )}
          {loading && groups.length === 0 && (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground font-body" data-testid="duplicates-loading">
              <Loader2 size={16} className="animate-spin" /> Scanning for duplicates...
            </div>
          )}
          {!loading && error && (
            <div
              data-testid="duplicates-error"
              className="rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-3 text-sm text-destructive font-body flex items-center justify-between gap-2"
            >
              <span className="flex items-center gap-1.5"><AlertCircle size={14} /> {error}</span>
              <Button type="button" variant="outline" size="sm" className="h-7 text-xs" onClick={refresh}>Retry</Button>
            </div>
          )}
          {!loading && !error && groups.length === 0 && (
            <div
              data-testid="duplicates-empty"
              className="rounded-sm border border-dashed px-4 py-12 text-center font-body"
            >
              <Layers size={22} className="mx-auto text-muted-foreground mb-2" />
              <p className="text-sm font-medium">No duplicate leads found</p>
              <p className="text-xs text-muted-foreground mt-1">
                {scopedJobId
                  ? "No cross-job duplicates include the selected job. Switch to All jobs to scan everything."
                  : "No cross-job duplicates were detected among the scanned leads."}
              </p>
            </div>
          )}

          {groups.map((group) => {
            const included = selectedIds.has(group.id);
            const primaryId = primaryByGroup[group.id] || group.recommended_primary_id || group.lead_ids?.[0];
            const groupPreview = previewForGroup(preview, group, primaryId);
            const groupJobs = group.jobs && group.jobs.length
              ? group.jobs
              : (group.lead_ids || []).map((id) => jobLookup[group.leads?.find((l) => l.id === id)?.job_id]).filter(Boolean);

            return (
              <div
                key={group.id}
                data-testid={`duplicate-group-${group.id}`}
                className={`rounded-sm border bg-background p-2.5 space-y-2 ${included ? "" : "opacity-60"}`}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                    <input
                      type="checkbox"
                      data-testid={`duplicate-group-include-${group.id}`}
                      checked={included}
                      onChange={(e) => toggleGroup(group.id, e.target.checked)}
                      className="h-3.5 w-3.5 accent-primary"
                    />
                    <span className="text-xs font-heading font-semibold flex items-center gap-1">
                      <Users size={13} /> {group.leads?.length || group.lead_ids?.length || 0} matching leads
                    </span>
                  </label>
                  <div className="flex flex-wrap items-center gap-1">
                    {(group.match_reasons || []).map((reason) => (
                      <span
                        key={reason}
                        className="inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-orange-500/40 bg-orange-500/10 text-orange-700 dark:text-orange-400"
                      >
                        {formatReason(reason)}
                      </span>
                    ))}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] font-mono text-muted-foreground">
                  {(group.shared_phones || []).length > 0 && (
                    <span>Phones: {(group.shared_phones || []).join(", ")}</span>
                  )}
                  {(group.shared_name_addresses || []).length > 0 && (
                    <span>Name + address match: {(group.shared_name_addresses || []).join("; ")}</span>
                  )}
                  {groupJobs.length > 0 && (
                    <span className="inline-flex flex-wrap items-center gap-1">
                      <MapPin size={10} />
                      {groupJobs.map((job) => (
                        <span key={job.id} className="inline-flex items-center px-1 py-0.5 border rounded-sm bg-muted/30 text-[9px]">
                          {jobLabel(job)}
                        </span>
                      ))}
                    </span>
                  )}
                </div>

                <div className="space-y-1">
                  {(group.leads || []).map((lead) => {
                    const isPrimary = primaryId === lead.id;
                    const isRecommended = lead.id === group.recommended_primary_id;
                    const job = jobLookup[lead.job_id];
                    const owner = lead.owner_info || {};
                    return (
                      <label
                        key={lead.id}
                        data-testid={`duplicate-lead-${lead.id}`}
                        className={`flex items-start gap-2 rounded-sm border px-2 py-1.5 cursor-pointer transition-colors ${
                          isPrimary ? "border-primary/60 bg-primary/5" : "border-border hover:bg-muted/30"
                        }`}
                      >
                        <input
                          type="radio"
                          name={`duplicate-primary-${group.id}`}
                          data-testid={`duplicate-primary-${lead.id}`}
                          checked={isPrimary}
                          onChange={() => choosePrimary(group, lead.id)}
                          disabled={!included}
                          className="mt-1 h-3.5 w-3.5 accent-primary shrink-0"
                          aria-label={`Use ${lead.name || "lead"} as primary`}
                        />
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-xs font-heading font-semibold">{lead.name || "Unnamed lead"}</span>
                            {isPrimary && (
                              <span className="inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-primary/50 bg-primary/10 text-primary">
                                <CheckCircle2 size={9} /> Primary
                              </span>
                            )}
                            {isRecommended && (
                              <span className="inline-flex items-center text-[9px] font-mono uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400">
                                Recommended
                              </span>
                            )}
                            {lead.email_opt_out && (
                              <span className="inline-flex items-center gap-1 text-[9px] font-mono uppercase tracking-wide px-1 py-0.5 border rounded-sm border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400">
                                <ShieldOff size={9} /> Opted out
                              </span>
                            )}
                            {lead.email_suppressed && !lead.email_opt_out && (
                              <span className="inline-flex items-center text-[9px] font-mono uppercase tracking-wide px-1 py-0.5 border rounded-sm border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400">
                                Suppressed
                              </span>
                            )}
                          </div>
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] font-body text-muted-foreground">
                            <span className="inline-flex items-center gap-1">
                              <MapPin size={10} /> {job ? jobLabel(job) : lead.category ? `${lead.category}${lead.location ? ` · ${lead.location}` : ""}` : "Job"}
                            </span>
                            {lead.lead_score != null && (
                              <span>Score {Math.round(Number(lead.lead_score) || 0)}</span>
                            )}
                            {lead.rating != null && (
                              <span className="inline-flex items-center gap-0.5"><Star size={9} /> {lead.rating}{lead.review_count != null ? ` (${lead.review_count})` : ""}</span>
                            )}
                            {lead.phone && <span className="inline-flex items-center gap-1"><Phone size={9} /> {lead.phone}</span>}
                            {lead.email && <span className="inline-flex items-center gap-1 break-all"><Mail size={9} /> {lead.email}</span>}
                          </div>
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] font-body text-muted-foreground">
                            {lead.address && <span className="break-words">{lead.address}</span>}
                            {lead.website && <span className="break-all">{lead.website}</span>}
                            {owner.owner_name && (
                              <span>Owner: <span className="text-foreground/80">{owner.owner_name}</span>{owner.owner_title ? ` (${owner.owner_title})` : ""}</span>
                            )}
                            {lead.email_opt_out && lead.email_opt_out_reason && (
                              <span>Opt-out: {lead.email_opt_out_reason}</span>
                            )}
                          </div>
                        </div>
                      </label>
                    );
                  })}
                </div>

                {included && groupPreview && (
                  <div
                    data-testid={`duplicate-preview-${group.id}`}
                    className="rounded-sm border border-sky-500/40 bg-sky-500/5 px-2.5 py-1.5 text-[10px] font-body space-y-0.5"
                  >
                    <p className="flex items-center gap-1 font-mono uppercase tracking-wide text-[9px] text-sky-700 dark:text-sky-400">
                      <Eye size={11} /> Preview (not saved yet)
                    </p>
                    <p className="flex flex-wrap items-center gap-1">
                      <span className="text-muted-foreground">Merged fields:</span>
                      {(groupPreview.fields_changed || []).length > 0 ? (
                        (groupPreview.fields_changed || []).map((field) => (
                          <span key={field} className="inline-flex items-center gap-0.5 px-1 py-0.5 border rounded-sm bg-background text-[9px] font-mono">
                            {field}
                          </span>
                        ))
                      ) : (
                        <span className="italic text-muted-foreground">No field changes — primary already has the best data</span>
                      )}
                    </p>
                    {groupPreview.preview && (
                      <p className="text-muted-foreground">
                        Primary result: <span className="text-foreground">{groupPreview.preview.name}</span>
                        {" · "}score {Math.round(Number(groupPreview.preview.lead_score) || 0)}
                        {groupPreview.preview.email ? ` · ${groupPreview.preview.email}` : ""}
                        {groupPreview.preview.phone ? ` · ${groupPreview.preview.phone}` : ""}
                        {groupPreview.preview.owner_info?.owner_name ? ` · owner ${groupPreview.preview.owner_info.owner_name}` : ""}
                      </p>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>

        {mergeError && (
          <p className="text-[11px] font-body text-destructive flex items-start gap-1" data-testid="duplicates-error-message">
            <AlertCircle size={12} className="mt-0.5 shrink-0" /> {mergeError}
          </p>
        )}

        <DialogFooter className="gap-2 border-t pt-2">
          <div className="flex flex-1 flex-wrap items-center gap-2 text-[11px] font-mono text-muted-foreground">
            {selectedGroups.length > 0 ? (
              <>
                <Copy size={12} />
                <span>{selectedGroups.length} group(s) selected · {selectedDuplicateCount} duplicate(s) to merge</span>
              </>
            ) : (
              <span>Select one or more groups to preview or merge.</span>
            )}
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-testid="duplicates-preview-btn"
            onClick={runPreview}
            disabled={selectedGroups.length === 0 || previewing || merging}
            className="h-8 text-sm font-body rounded-sm"
          >
            {previewing ? <Loader2 size={14} className="mr-1.5 animate-spin" /> : <Eye size={14} className="mr-1.5" />}
            {previewing ? "Previewing..." : "Preview Merge"}
          </Button>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            data-testid="duplicates-merge-btn"
            onClick={runMerge}
            disabled={selectedGroups.length === 0 || merging || previewing}
            className="h-8 text-sm font-body rounded-sm"
          >
            {merging ? <Loader2 size={14} className="mr-1.5 animate-spin" /> : <GitMerge size={14} className="mr-1.5" />}
            {merging ? "Merging..." : `Merge ${selectedDuplicateCount || ""} Duplicate${selectedDuplicateCount === 1 ? "" : "s"}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
