import React, { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import { toast } from "sonner";
import {
  ClipboardList, Loader2, RefreshCw, AlertCircle, CheckCircle2, XCircle, Flag,
  UserCheck, RotateCcw, ExternalLink, ChevronLeft, ChevronRight, Quote, MapPin,
  Mail, Phone, Linkedin, User, SearchX,
} from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import OwnerOverrideDialog from "@/components/OwnerOverrideDialog";
import {
  API, REVIEWER_NAME, REVIEW_QUEUE_REASONS, REVIEW_QUEUE_REASON_META,
  OWNER_REVIEW_STATUSES, OWNER_REVIEW_DONE_STATUSES, reviewStatusMeta,
  errorDetail, formatDateTime,
} from "@/lib/api";

const DEFAULT_COUNTS = { by_status: {}, by_reason: {}, all: 0, actionable: 0, total: 0 };
const PER_PAGE_OPTIONS = [25, 50, 100];

const normalizeSnippets = (raw) => {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => {
      if (typeof item === "string") return { text: item, source: "", url: "" };
      if (!item || typeof item !== "object") return null;
      return { text: item.text || item.snippet || "", source: item.source || "", url: item.url || "" };
    })
    .filter((item) => item && item.text);
};

const reasonBadge = (reason) => {
  const meta = REVIEW_QUEUE_REASON_META[reason] || {
    label: String(reason || "").replace(/_/g, " "),
    className: "border-slate-400/40 bg-slate-500/10 text-slate-600 dark:text-slate-300",
  };
  return (
    <span
      key={reason}
      className={`inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm ${meta.className}`}
    >
      {meta.label}
    </span>
  );
};

/**
 * Human owner-review queue. Filters by job/status/reason, shows counts, and
 * supports inline decisions, manual overrides, and jumping to the lead row.
 */
export default function ReviewQueueDialog({
  open,
  onOpenChange,
  currentJobId,
  currentJob,
  onOpenLead,
  onDataChanged,
  returnFocusRef,
}) {
  const [jobScope, setJobScope] = useState(currentJobId ? "current" : "all");
  const [reason, setReason] = useState("all");
  const [status, setStatus] = useState("all");
  const [includeReviewed, setIncludeReviewed] = useState(false);
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(25);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(0);
  const [counts, setCounts] = useState(DEFAULT_COUNTS);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);
  const [busyKey, setBusyKey] = useState("");
  const [overrideLead, setOverrideLead] = useState(null);
  const requestIdRef = useRef(0);

  const refresh = useCallback(() => setRefreshTick((t) => t + 1), []);

  // Reset scope/filters when the dialog opens (or the active job changes).
  useEffect(() => {
    if (open) {
      setJobScope(currentJobId ? "current" : "all");
      setReason("all");
      setStatus("all");
      setIncludeReviewed(false);
      setPage(1);
    }
  }, [open, currentJobId]);

  const scopedJobId = jobScope === "current" && currentJobId ? currentJobId : null;

  useEffect(() => {
    if (!open) return undefined;
    const controller = new AbortController();
    const requestId = ++requestIdRef.current;
    setLoading(true);
    setError("");
    const params = {
      reason,
      page,
      per_page: perPage,
      include_reviewed: includeReviewed,
    };
    if (status && status !== "all") params.status = status;
    if (scopedJobId) params.job_id = scopedJobId;
    axios
      .get(`${API}/review/queue`, { params, signal: controller.signal })
      .then((res) => {
        if (requestId !== requestIdRef.current) return;
        const data = res.data || {};
        setItems(Array.isArray(data.items) ? data.items : []);
        setTotal(Number(data.total) || 0);
        setTotalPages(Number(data.total_pages) || 0);
        setCounts(data.counts || data.by_status || DEFAULT_COUNTS);
        setLoading(false);
      })
      .catch((e) => {
        if (axios.isCancel?.(e) || e?.code === "ERR_CANCELED" || e?.name === "CanceledError") return;
        if (requestId !== requestIdRef.current) return;
        setError(errorDetail(e, "Failed to load the review queue"));
        setItems([]);
        setTotal(0);
        setTotalPages(0);
        setLoading(false);
      });
    return () => controller.abort();
  }, [open, reason, status, includeReviewed, page, perPage, scopedJobId, refreshTick]);

  // If the current page disappears after a decision, step back to the last page.
  useEffect(() => {
    if (loading || error) return;
    if (page > 1 && totalPages > 0 && page > totalPages) setPage(totalPages);
    else if (page > 1 && totalPages === 0 && total === 0) setPage(1);
  }, [loading, error, page, totalPages, total]);

  const resetPageAnd = (setter) => (value) => {
    setter(value);
    setPage(1);
  };

  const applyStatusChip = (value) => {
    setStatus(value);
    setReason("all");
    setPage(1);
  };

  const applyReasonChip = (value) => {
    setReason(value);
    setStatus("all");
    setPage(1);
  };

  const clearFilters = () => {
    setReason("all");
    setStatus("all");
    setIncludeReviewed(false);
    setPage(1);
  };

  const quickAction = async (lead, action) => {
    if (busyKey) return;
    if (action === "approve" && !lead?.owner_info?.owner_name) {
      toast.error("An owner must be identified before this lead can be approved");
      return;
    }
    const key = `${lead.id}:${action}`;
    setBusyKey(key);
    try {
      await axios.patch(`${API}/leads/${lead.id}/owner-review`, {
        action,
        note: "",
        reviewer: REVIEWER_NAME,
      });
      const labels = {
        approve: "Owner approved",
        reject: "Owner rejected — reverted to auto-detected owner",
        needs_review: "Marked as needing review",
        reset: "Owner review reset",
      };
      toast.success(labels[action] || "Owner review updated");
      refresh();
      onDataChanged?.();
    } catch (e) {
      toast.error(errorDetail(e, "Failed to update owner review"));
    }
    setBusyKey("");
  };

  const filtersActive = reason !== "all" || status !== "all" || includeReviewed;
  const byStatus = counts?.by_status || {};
  const byReason = counts?.by_reason || {};
  const allCount = counts?.total ?? counts?.all ?? byStatus.all ?? 0;
  const jobLabel = currentJob
    ? `${currentJob.category || "Job"}${currentJob.location ? ` — ${currentJob.location}` : ""}`
    : "Current job";

  const renderCountChip = (key, label, count, active, onClick) => (
    <button
      key={key}
      type="button"
      onClick={onClick}
      data-testid={`review-count-${key}`}
      aria-pressed={active}
      className={`inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-[10px] font-mono transition-colors ${
        active
          ? "border-primary bg-primary text-primary-foreground"
          : "border-border bg-background text-muted-foreground hover:text-foreground hover:bg-muted/50"
      }`}
    >
      <span>{label}</span>
      <span className={`tabular-nums ${active ? "opacity-90" : "opacity-70"}`}>{count}</span>
    </button>
  );

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent
          data-testid="review-queue-dialog"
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
              <ClipboardList size={18} /> Owner Review Queue
              <span className="text-sm font-mono font-normal text-muted-foreground">
                ({total})
              </span>
            </DialogTitle>
            <DialogDescription className="text-xs">
              Leads whose owner needs a human decision, worst first: lookup errors, missing owners, low confidence, partial contact info, and unreviewed owners. Approve, reject, flag, or override without leaving the queue.
            </DialogDescription>
          </DialogHeader>

          {/* Scope + counts */}
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <Select value={jobScope} onValueChange={resetPageAnd(setJobScope)}>
                <SelectTrigger
                  data-testid="review-queue-job-filter"
                  className="h-7 w-auto min-w-[150px] max-w-[320px] text-xs font-body"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {currentJobId && <SelectItem value="current">{jobLabel}</SelectItem>}
                  <SelectItem value="all">All jobs</SelectItem>
                </SelectContent>
              </Select>

              <Select value={status} onValueChange={resetPageAnd(setStatus)}>
                <SelectTrigger
                  data-testid="review-queue-status-filter"
                  className="h-7 w-auto min-w-[130px] text-xs font-body"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All review states</SelectItem>
                  {OWNER_REVIEW_STATUSES.map((value) => (
                    <SelectItem key={value} value={value}>
                      {reviewStatusMeta(value).label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>

              <Select value={reason} onValueChange={resetPageAnd(setReason)}>
                <SelectTrigger
                  data-testid="review-queue-reason-filter"
                  className="h-7 w-auto min-w-[150px] text-xs font-body"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All reasons</SelectItem>
                  {REVIEW_QUEUE_REASONS.map((value) => (
                    <SelectItem key={value} value={value}>
                      {REVIEW_QUEUE_REASON_META[value]?.label || value}
                    </SelectItem>
                  ))}
                  {OWNER_REVIEW_DONE_STATUSES.map((value) => (
                    <SelectItem key={value} value={value}>
                      {reviewStatusMeta(value).label} (reviewed)
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>

              <label className="inline-flex items-center gap-1.5 text-[11px] font-body text-muted-foreground cursor-pointer select-none">
                <input
                  type="checkbox"
                  data-testid="review-queue-include-reviewed"
                  checked={includeReviewed}
                  onChange={(e) => {
                    setIncludeReviewed(e.target.checked);
                    setPage(1);
                  }}
                  className="h-3.5 w-3.5 accent-primary"
                />
                Include reviewed
              </label>

              {filtersActive && (
                <button
                  type="button"
                  data-testid="review-queue-clear-filters"
                  onClick={clearFilters}
                  className="text-[11px] font-body text-primary hover:underline"
                >
                  Clear filters
                </button>
              )}

              <span className="flex-1" />
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="review-queue-refresh-btn"
                onClick={refresh}
                disabled={loading}
                className="h-7 text-xs font-body rounded-sm"
              >
                <RefreshCw size={12} className={`mr-1 ${loading ? "animate-spin" : ""}`} /> Refresh
              </Button>
            </div>

            <div
              data-testid="review-queue-counts"
              className="rounded-sm border bg-muted/20 px-2.5 py-2 space-y-1.5"
            >
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground mr-1">
                  Review state
                </span>
                {renderCountChip(
                  "all",
                  "All",
                  allCount,
                  status === "all" && reason === "all" && !includeReviewed,
                  () => { applyStatusChip("all"); setIncludeReviewed(false); }
                )}
                {OWNER_REVIEW_STATUSES.map((value) =>
                  renderCountChip(
                    `status-${value}`,
                    reviewStatusMeta(value).label,
                    byStatus[value] ?? 0,
                    status === value,
                    () => applyStatusChip(value)
                  )
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground mr-1">
                  Queue reason
                </span>
                {renderCountChip(
                  "reason-all",
                  "All",
                  byReason.all ?? 0,
                  reason === "all",
                  () => applyReasonChip("all")
                )}
                {REVIEW_QUEUE_REASONS.map((value) =>
                  renderCountChip(
                    `reason-${value}`,
                    REVIEW_QUEUE_REASON_META[value]?.label || value,
                    byReason[value] ?? 0,
                    reason === value,
                    () => applyReasonChip(value)
                  )
                )}
              </div>
              <p className="text-[9px] font-mono text-muted-foreground">
                {counts?.actionable ?? byReason.all ?? 0} actionable of {allCount} in scope. Counts reflect the job scope before reason/status filters.
              </p>
            </div>
          </div>

          <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 space-y-1.5">
            {loading && items.length === 0 && (
              <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground font-body" data-testid="review-queue-loading">
                <Loader2 size={16} className="animate-spin" /> Loading review queue...
              </div>
            )}
            {!loading && error && (
              <div
                data-testid="review-queue-error"
                className="rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-3 text-sm text-destructive font-body flex items-center justify-between gap-2"
              >
                <span className="flex items-center gap-1.5"><AlertCircle size={14} /> {error}</span>
                <Button type="button" variant="outline" size="sm" className="h-7 text-xs" onClick={refresh}>Retry</Button>
              </div>
            )}
            {!loading && !error && items.length === 0 && (
              <div
                data-testid="review-queue-empty"
                className="rounded-sm border border-dashed px-4 py-12 text-center font-body"
              >
                <SearchX size={22} className="mx-auto text-muted-foreground mb-2" />
                <p className="text-sm font-medium">Nothing in the review queue</p>
                <p className="text-xs text-muted-foreground mt-1">
                  {filtersActive
                    ? "No leads match these filters. Try clearing filters or including reviewed leads."
                    : "Every lead in this scope has been reviewed and has no outstanding queue reasons."}
                </p>
                {filtersActive && (
                  <Button type="button" variant="outline" size="sm" className="mt-3 h-7 text-xs" onClick={clearFilters}>
                    Clear filters
                  </Button>
                )}
              </div>
            )}

            {items.map((lead) => {
              const review = lead.owner_review || {};
              const reviewStatus = lead.owner_review_status || review.status || "unreviewed";
              const statusMeta = reviewStatusMeta(reviewStatus);
              const owner = lead.owner_info || {};
              const hasOwnerName = Boolean(owner.owner_name);
              const confidenceScore =
                typeof lead.confidence_score === "number" ? lead.confidence_score : Number(lead.confidence_score) || 0;
              const confidenceLabel = owner.confidence || "";
              const job = lead.job || {};
              const reasons = Array.isArray(lead.queue_reasons) ? lead.queue_reasons : [];
              const snippets = normalizeSnippets(lead.evidence_snippets);
              const busy = (action) => busyKey === `${lead.id}:${action}`;
              const rowBusy = busyKey.startsWith(`${lead.id}:`);

              return (
                <div
                  key={lead.id}
                  data-testid={`review-queue-row-${lead.id}`}
                  className={`rounded-sm border bg-background p-2.5 space-y-1.5 ${rowBusy ? "opacity-70" : ""}`}
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-sm font-heading font-semibold">{lead.name || "Unnamed lead"}</span>
                        <span
                          data-testid={`review-row-status-${lead.id}`}
                          className={`inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm ${statusMeta.className}`}
                        >
                          {statusMeta.label}
                        </span>
                        {reasons.map(reasonBadge)}
                      </div>
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 mt-0.5 text-[10px] font-mono text-muted-foreground">
                        {job.category && (
                          <span className="inline-flex items-center gap-1">
                            <MapPin size={10} /> {job.category}{job.location ? ` · ${job.location}` : ""}
                          </span>
                        )}
                        {lead.lead_score != null && (
                          <span>Score {Math.round(Number(lead.lead_score) || 0)}</span>
                        )}
                        {lead.rating != null && <span>★ {lead.rating}</span>}
                        {lead.review_count != null && <span>{lead.review_count} reviews</span>}
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      {confidenceScore > 0 && (
                        <span
                          data-testid={`review-row-confidence-${lead.id}`}
                          className="inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-border bg-muted/40 text-foreground"
                        >
                          Confidence {confidenceScore}/100{confidenceLabel ? ` · ${confidenceLabel}` : ""}
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Owner + contact */}
                  <div className="rounded-sm border bg-muted/20 px-2 py-1.5 space-y-1">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-body">
                      <span className="inline-flex items-center gap-1 font-medium">
                        <User size={12} className="text-muted-foreground" />
                        {hasOwnerName ? owner.owner_name : <span className="text-muted-foreground italic">No owner identified</span>}
                      </span>
                      {owner.owner_title && <span className="text-muted-foreground">— {owner.owner_title}</span>}
                      {owner.origin === "manual_override" && (
                        <span className="inline-flex items-center gap-1 text-[9px] font-mono uppercase tracking-wide px-1 py-0.5 border rounded-sm border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-400">
                          <UserCheck size={9} /> Manual override
                        </span>
                      )}
                      {owner.status && (
                        <span className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">
                          lookup: {owner.status}
                        </span>
                      )}
                      {owner.error && (
                        <span className="text-[10px] text-destructive break-words">{owner.error}</span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] font-body text-muted-foreground">
                      {lead.email ? (
                        <a href={`mailto:${lead.email}`} className="inline-flex items-center gap-1 text-primary hover:underline break-all">
                          <Mail size={10} /> {lead.email}
                        </a>
                      ) : <span className="italic">No email</span>}
                      {lead.phone && (
                        <a href={`tel:${lead.phone}`} className="inline-flex items-center gap-1 hover:text-foreground">
                          <Phone size={10} /> {lead.phone}
                        </a>
                      )}
                      {owner.linkedin_url && /^https?:\/\//i.test(owner.linkedin_url) && (
                        <a href={owner.linkedin_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-primary hover:underline">
                          <Linkedin size={10} /> LinkedIn <ExternalLink size={9} />
                        </a>
                      )}
                      {lead.address && <span className="break-words">{lead.address}</span>}
                    </div>
                    {snippets.length > 0 && (
                      <div className="text-[10px] font-body text-muted-foreground space-y-0.5">
                        {snippets.slice(0, 2).map((snippet, idx) => (
                          <p key={idx} className="flex items-start gap-1 leading-snug">
                            <Quote size={10} className="mt-0.5 shrink-0" />
                            <span className="break-words">
                              &ldquo;{snippet.text}&rdquo;
                              {snippet.source ? <span className="font-mono text-[9px]"> — {snippet.source}</span> : null}
                            </span>
                          </p>
                        ))}
                        {snippets.length > 2 && (
                          <p className="text-[9px] font-mono">+{snippets.length - 2} more evidence snippet(s)</p>
                        )}
                      </div>
                    )}
                  </div>

                  {(review.note || review.reviewer || review.reviewed_at) && (
                    <div className="text-[10px] font-body text-muted-foreground border-l-2 border-muted pl-2">
                      {review.note && <p className="text-foreground/90 whitespace-pre-wrap break-words">{review.note}</p>}
                      <p className="font-mono text-[9px]">
                        {review.reviewer ? `Reviewed by ${review.reviewer}` : "Reviewed"}
                        {review.reviewed_at ? ` · ${formatDateTime(review.reviewed_at)}` : ""}
                      </p>
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-1 pt-0.5">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      data-testid={`review-approve-${lead.id}`}
                      disabled={!hasOwnerName || Boolean(busyKey)}
                      title={hasOwnerName ? "Approve owner" : "An owner must be identified before approval"}
                      onClick={() => quickAction(lead, "approve")}
                      className="h-6 px-1.5 text-[10px] font-body rounded-sm border-emerald-500/40 text-emerald-700 dark:text-emerald-400 hover:bg-emerald-500/10"
                    >
                      {busy("approve") ? <Loader2 size={11} className="mr-1 animate-spin" /> : <CheckCircle2 size={11} className="mr-1" />}
                      Approve
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      data-testid={`review-reject-${lead.id}`}
                      disabled={Boolean(busyKey)}
                      title="Reject owner and revert to auto-detected owner"
                      onClick={() => quickAction(lead, "reject")}
                      className="h-6 px-1.5 text-[10px] font-body rounded-sm border-rose-500/40 text-rose-700 dark:text-rose-400 hover:bg-rose-500/10"
                    >
                      {busy("reject") ? <Loader2 size={11} className="mr-1 animate-spin" /> : <XCircle size={11} className="mr-1" />}
                      Reject
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      data-testid={`review-needs-review-${lead.id}`}
                      disabled={Boolean(busyKey)}
                      title="Flag for review"
                      onClick={() => quickAction(lead, "needs_review")}
                      className="h-6 px-1.5 text-[10px] font-body rounded-sm border-amber-500/40 text-amber-700 dark:text-amber-400 hover:bg-amber-500/10"
                    >
                      {busy("needs_review") ? <Loader2 size={11} className="mr-1 animate-spin" /> : <Flag size={11} className="mr-1" />}
                      Needs review
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      data-testid={`review-override-${lead.id}`}
                      disabled={Boolean(busyKey)}
                      title="Manually set a verified owner"
                      onClick={() => setOverrideLead(lead)}
                      className="h-6 px-1.5 text-[10px] font-body rounded-sm border-violet-500/40 text-violet-700 dark:text-violet-400 hover:bg-violet-500/10"
                    >
                      <UserCheck size={11} className="mr-1" /> Override
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      data-testid={`review-reset-${lead.id}`}
                      disabled={Boolean(busyKey)}
                      title="Reset review decision"
                      onClick={() => quickAction(lead, "reset")}
                      className="h-6 px-1.5 text-[10px] font-body rounded-sm"
                    >
                      {busy("reset") ? <Loader2 size={11} className="mr-1 animate-spin" /> : <RotateCcw size={11} className="mr-1" />}
                      Reset
                    </Button>
                    {onOpenLead && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        data-testid={`review-open-lead-${lead.id}`}
                        disabled={Boolean(busyKey)}
                        onClick={() => onOpenLead(lead)}
                        className="h-6 px-1.5 text-[10px] font-body rounded-sm ml-auto"
                      >
                        <ExternalLink size={11} className="mr-1" /> Open lead
                      </Button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          {/* Pagination */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-2">
            <div className="flex items-center gap-2 text-[11px] font-mono text-muted-foreground">
              <span data-testid="review-queue-total">
                {total === 0 ? "0 leads" : `Showing ${(page - 1) * perPage + 1}–${Math.min(page * perPage, total)} of ${total}`}
              </span>
              <Select value={String(perPage)} onValueChange={(v) => { setPerPage(Number(v)); setPage(1); }}>
                <SelectTrigger data-testid="review-queue-perpage" className="h-6 w-[74px] text-[10px] font-mono">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {PER_PAGE_OPTIONS.map((n) => (
                    <SelectItem key={n} value={String(n)} className="text-xs">{n} / page</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex items-center gap-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="review-queue-prev"
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                disabled={page <= 1 || loading}
                className="h-7 text-xs font-body rounded-sm"
              >
                <ChevronLeft size={13} className="mr-0.5" /> Prev
              </Button>
              <span className="text-[11px] font-mono text-muted-foreground px-1.5">
                Page {page}{totalPages ? ` of ${totalPages}` : ""}
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="review-queue-next"
                onClick={() => setPage((p) => p + 1)}
                disabled={page >= totalPages || loading || totalPages === 0}
                className="h-7 text-xs font-body rounded-sm"
              >
                Next <ChevronRight size={13} className="ml-0.5" />
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <OwnerOverrideDialog
        open={Boolean(overrideLead)}
        onOpenChange={(next) => { if (!next) setOverrideLead(null); }}
        lead={overrideLead}
        onSaved={() => {
          refresh();
          onDataChanged?.();
        }}
      />
    </>
  );
}
