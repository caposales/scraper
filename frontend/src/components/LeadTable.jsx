import React, { useState, useMemo, useEffect, useRef } from "react";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Tooltip, TooltipContent, TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter,
} from "@/components/ui/dialog";
import {
  ArrowUpDown, Star, ExternalLink, Phone, ChevronDown, ChevronRight,
  AlertTriangle, Lightbulb, Quote, Search, X, ChevronsLeft, ChevronsRight,
  ChevronLeft as PageLeft, ChevronRight as PageRight, Copy, Send, StickyNote, Loader2,
  Eye, MousePointerClick, CheckCircle2, XCircle, MailCheck, UserSearch, Linkedin, Building2, FileText, AtSign,
} from "lucide-react";
import axios from "axios";
import { toast } from "sonner";

const API = `${process.env.REACT_APP_BACKEND_URL}/api`;

function ScoreBadge({ score }) {
  let cls = "text-red-700 bg-red-50 border-red-200";
  if (score >= 70) cls = "text-emerald-700 bg-emerald-50 border-emerald-200";
  else if (score >= 40) cls = "text-amber-700 bg-amber-50 border-amber-200";
  return (
    <span className={`inline-flex items-center font-mono text-xs font-semibold px-2 py-0.5 border ${cls}`} data-testid="lead-score-badge">
      {score}
    </span>
  );
}

function EmailStatus({ email, status }) {
  if (email) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <a href={`mailto:${email}`} className="text-xs font-mono text-primary hover:underline truncate max-w-[160px] block" data-testid="lead-email-link">{email}</a>
        </TooltipTrigger>
        <TooltipContent>{email}</TooltipContent>
      </Tooltip>
    );
  }
  const map = {
    pending: { label: "Pending", cls: "text-muted-foreground bg-muted" },
    found: { label: "Found", cls: "text-emerald-700 bg-emerald-50" },
    not_found: { label: "Not Found", cls: "text-amber-700 bg-amber-50" },
    no_website: { label: "No Site", cls: "text-red-700 bg-red-50" },
    error: { label: "Error", cls: "text-red-700 bg-red-50" },
  };
  const s = map[status] || map.pending;
  return <span className={`text-[10px] font-mono px-1.5 py-0.5 ${s.cls}`}>{s.label}</span>;
}

function IntelBadge({ review_analysis }) {
  if (!review_analysis || review_analysis.status !== "completed") return null;
  const count = review_analysis.pain_points?.length || 0;
  if (count === 0) return <span className="text-[10px] text-muted-foreground font-mono">Clean</span>;
  return (
    <span className="inline-flex items-center gap-1 text-[10px] font-mono font-semibold px-1.5 py-0.5 text-amber-700 bg-amber-50 border border-amber-200" data-testid="intel-badge">
      <AlertTriangle size={10} />{count} issue{count > 1 ? "s" : ""}
    </span>
  );
}

const PIPELINE_OPTIONS = [
  { value: "new", label: "New", cls: "text-muted-foreground bg-muted border-border" },
  { value: "contacted", label: "Contacted", cls: "text-blue-700 bg-blue-50 border-blue-200" },
  { value: "interested", label: "Interested", cls: "text-amber-700 bg-amber-50 border-amber-200" },
  { value: "closed_won", label: "Won", cls: "text-emerald-700 bg-emerald-50 border-emerald-200" },
  { value: "closed_lost", label: "Lost", cls: "text-red-700 bg-red-50 border-red-200" },
];

function PipelineSelect({ leadId, currentStatus, onStatusChange }) {
  const current = PIPELINE_OPTIONS.find(o => o.value === (currentStatus || "new")) || PIPELINE_OPTIONS[0];
  return (
    <Select
      value={currentStatus || "new"}
      onValueChange={(v) => onStatusChange(leadId, v)}
    >
      <SelectTrigger
        className={`h-6 w-[100px] text-[10px] font-mono font-semibold border px-1.5 ${current.cls}`}
        data-testid={`pipeline-select-${leadId}`}
        onClick={(e) => e.stopPropagation()}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {PIPELINE_OPTIONS.map(o => (
          <SelectItem key={o.value} value={o.value} className="text-xs">{o.label}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

const TRACKING_STEPS = [
  { key: "sent", label: "Sent", icon: MailCheck, field: "sent_at" },
  { key: "delivered", label: "Delivered", icon: CheckCircle2, field: "delivered_at" },
  { key: "opened", label: "Opened", icon: Eye, field: "opened_at" },
  { key: "clicked", label: "Clicked", icon: MousePointerClick, field: "clicked_at" },
];

function EmailTracker({ tracking }) {
  if (!tracking) return null;

  const isBounced = tracking.bounced;

  if (isBounced) {
    return (
      <div className="flex items-center gap-1.5 text-[10px] font-mono text-red-600">
        <XCircle size={12} />
        <span>Bounced</span>
      </div>
    );
  }

  const statusOrder = ["sent", "delivered", "opened", "clicked"];
  const currentIdx = statusOrder.indexOf(tracking.status || "sent");

  return (
    <div className="space-y-1.5" data-testid="email-tracker">
      <div className="flex items-center gap-1">
        {TRACKING_STEPS.map((step, i) => {
          const done = i <= currentIdx;
          const Icon = step.icon;
          const time = tracking[step.field];
          return (
            <Tooltip key={step.key}>
              <TooltipTrigger asChild>
                <div className={`flex items-center gap-0.5 ${i > 0 ? "ml-1" : ""}`}>
                  {i > 0 && <div className={`w-3 h-[1px] ${done ? "bg-emerald-500" : "bg-border"}`} />}
                  <div className={`flex items-center gap-0.5 text-[10px] font-mono px-1.5 py-0.5 border ${
                    done ? "text-emerald-700 bg-emerald-50 border-emerald-200" : "text-muted-foreground bg-muted border-border"
                  }`}>
                    <Icon size={10} />
                    {step.label}
                  </div>
                </div>
              </TooltipTrigger>
              <TooltipContent>
                {done && time ? `${step.label}: ${new Date(time).toLocaleString()}` : `${step.label}: pending`}
                {step.key === "opened" && tracking.open_count > 1 && ` (${tracking.open_count}x)`}
                {step.key === "clicked" && tracking.click_count > 0 && ` (${tracking.click_count}x)`}
              </TooltipContent>
            </Tooltip>
          );
        })}
      </div>
      {tracking.open_count > 0 && (
        <div className="text-[10px] text-emerald-600 font-mono">
          Opened {tracking.open_count}x{tracking.click_count > 0 && `, clicked ${tracking.click_count}x`}
        </div>
      )}
    </div>
  );
}

export default function LeadTable({ leads, onStatusChange, highlightLeadId }) {
  const [sortField, setSortField] = useState("lead_score");
  const [sortDir, setSortDir] = useState("desc");
  const [expandedRow, setExpandedRow] = useState(null);

  // Filters
  const [searchText, setSearchText] = useState("");
  const [scoreFilter, setScoreFilter] = useState("all");
  const [emailFilter, setEmailFilter] = useState("all");
  const [siteFilter, setSiteFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");

  // Pagination
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(25);

  // Outreach email dialog
  const [emailDialog, setEmailDialog] = useState(null); // { leadId, email, subject, body }
  const [emailSending, setEmailSending] = useState(false);

  // Notes editing
  const [editingNotes, setEditingNotes] = useState(null); // { leadId, notes }

  const openOutreachDialog = async (lead, e) => {
    e.stopPropagation();
    try {
      const res = await axios.get(`${API}/leads/${lead.id}/generate-email`);
      setEmailDialog({
        leadId: lead.id,
        recipientEmail: lead.email || "",
        subject: res.data.subject,
        bodyHtml: res.data.body_html,
        leadName: lead.name,
      });
    } catch (err) {
      toast.error("Failed to generate outreach email");
    }
  };

  const sendOutreach = async () => {
    if (!emailDialog) return;
    if (!emailDialog.recipientEmail) { toast.error("No recipient email"); return; }
    setEmailSending(true);
    try {
      await axios.post(`${API}/leads/${emailDialog.leadId}/send-email`, {
        lead_id: emailDialog.leadId,
        recipient_email: emailDialog.recipientEmail,
        subject: emailDialog.subject,
        body_html: emailDialog.bodyHtml,
      });
      toast.success("Email sent! Lead marked as Contacted.");
      setEmailDialog(null);
      if (onStatusChange) onStatusChange(emailDialog.leadId, "contacted");
    } catch (err) {
      toast.error(err.response?.data?.detail || "Failed to send email");
    }
    setEmailSending(false);
  };

  const saveNotes = async (leadId, notes) => {
    try {
      await axios.patch(`${API}/leads/${leadId}/notes`, { notes });
      toast.success("Notes saved");
      setEditingNotes(null);
    } catch (err) {
      toast.error("Failed to save notes");
    }
  };

  const highlightRef = useRef(null);

  const toggleSort = (field) => {
    if (sortField === field) setSortDir(sortDir === "asc" ? "desc" : "asc");
    else { setSortField(field); setSortDir("desc"); }
  };

  // Filter logic
  const filtered = useMemo(() => {
    let result = [...leads];
    const q = searchText.toLowerCase().trim();
    if (q) {
      result = result.filter(l =>
        (l.name || "").toLowerCase().includes(q) ||
        (l.address || "").toLowerCase().includes(q) ||
        (l.phone || "").toLowerCase().includes(q) ||
        (l.email || "").toLowerCase().includes(q) ||
        (l.website || "").toLowerCase().includes(q)
      );
    }
    if (scoreFilter === "hot") result = result.filter(l => l.lead_score >= 70);
    else if (scoreFilter === "warm") result = result.filter(l => l.lead_score >= 40 && l.lead_score < 70);
    else if (scoreFilter === "cold") result = result.filter(l => l.lead_score < 40);

    if (emailFilter === "found") result = result.filter(l => l.email);
    else if (emailFilter === "missing") result = result.filter(l => !l.email);

    if (siteFilter === "has") result = result.filter(l => l.website);
    else if (siteFilter === "none") result = result.filter(l => !l.website);

    if (statusFilter !== "all") result = result.filter(l => (l.pipeline_status || "new") === statusFilter);

    return result;
  }, [leads, searchText, scoreFilter, emailFilter, siteFilter, statusFilter]);

  // Sort
  const sorted = useMemo(() => {
    return [...filtered].sort((a, b) => {
      let aVal = a[sortField], bVal = b[sortField];
      if (aVal == null) aVal = sortDir === "asc" ? Infinity : -Infinity;
      if (bVal == null) bVal = sortDir === "asc" ? Infinity : -Infinity;
      if (typeof aVal === "string") return sortDir === "asc" ? aVal.localeCompare(bVal) : bVal.localeCompare(aVal);
      return sortDir === "asc" ? aVal - bVal : bVal - aVal;
    });
  }, [filtered, sortField, sortDir]);

  // Paginate
  const totalPages = Math.max(1, Math.ceil(sorted.length / perPage));
  const safePage = Math.min(page, totalPages);
  const paginated = sorted.slice((safePage - 1) * perPage, safePage * perPage);
  const startIdx = (safePage - 1) * perPage;

  // Auto-scroll to highlighted lead
  useEffect(() => {
    if (highlightLeadId && sorted.length > 0) {
      const idx = sorted.findIndex(l => l.id === highlightLeadId);
      if (idx >= 0) {
        const targetPage = Math.floor(idx / perPage) + 1;
        if (targetPage !== page) setPage(targetPage);
        setTimeout(() => {
          highlightRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }, 300);
      }
    }
  }, [highlightLeadId, sorted, perPage, page]);

  // Reset page when filters change
  const resetPage = () => setPage(1);

  const hasFilters = searchText || scoreFilter !== "all" || emailFilter !== "all" || siteFilter !== "all" || statusFilter !== "all";
  const clearFilters = () => { setSearchText(""); setScoreFilter("all"); setEmailFilter("all"); setSiteFilter("all"); setStatusFilter("all"); resetPage(); };

  if (leads.length === 0) return <div className="p-8 text-center text-sm text-muted-foreground">No leads yet.</div>;

  const SortHeader = ({ field, children, className }) => (
    <TableHead className={`cursor-pointer select-none hover:text-foreground transition-colors whitespace-nowrap ${className || ""}`} onClick={() => toggleSort(field)}>
      <span className="inline-flex items-center gap-1">{children}<ArrowUpDown size={11} className={sortField === field ? "text-primary" : "text-muted-foreground/40"} /></span>
    </TableHead>
  );

  return (
    <div className="flex flex-col h-full">
      {/* Filter Bar */}
      <div className="flex items-center gap-2 px-4 py-2 border-b bg-background flex-wrap" data-testid="filter-bar">
        <div className="relative flex-1 min-w-[200px] max-w-[300px]">
          <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
          <Input
            data-testid="filter-search-input"
            value={searchText}
            onChange={(e) => { setSearchText(e.target.value); resetPage(); }}
            placeholder="Search leads..."
            className="pl-8 h-7 text-xs font-body"
          />
        </div>

        <Select value={scoreFilter} onValueChange={(v) => { setScoreFilter(v); resetPage(); }}>
          <SelectTrigger className="h-7 w-[130px] text-xs" data-testid="filter-score-select">
            <SelectValue placeholder="Score" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All Scores</SelectItem>
            <SelectItem value="hot">Hot (70+)</SelectItem>
            <SelectItem value="warm">Warm (40-69)</SelectItem>
            <SelectItem value="cold">Cold (&lt;40)</SelectItem>
          </SelectContent>
        </Select>

        <Select value={emailFilter} onValueChange={(v) => { setEmailFilter(v); resetPage(); }}>
          <SelectTrigger className="h-7 w-[120px] text-xs" data-testid="filter-email-select">
            <SelectValue placeholder="Email" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All Email</SelectItem>
            <SelectItem value="found">Has Email</SelectItem>
            <SelectItem value="missing">No Email</SelectItem>
          </SelectContent>
        </Select>

        <Select value={siteFilter} onValueChange={(v) => { setSiteFilter(v); resetPage(); }}>
          <SelectTrigger className="h-7 w-[120px] text-xs" data-testid="filter-site-select">
            <SelectValue placeholder="Website" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All Sites</SelectItem>
            <SelectItem value="has">Has Site</SelectItem>
            <SelectItem value="none">No Site</SelectItem>
          </SelectContent>
        </Select>

        <Select value={statusFilter} onValueChange={(v) => { setStatusFilter(v); resetPage(); }}>
          <SelectTrigger className="h-7 w-[130px] text-xs" data-testid="filter-status-select">
            <SelectValue placeholder="Pipeline" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All Pipeline</SelectItem>
            <SelectItem value="new">New</SelectItem>
            <SelectItem value="contacted">Contacted</SelectItem>
            <SelectItem value="interested">Interested</SelectItem>
            <SelectItem value="closed_won">Closed Won</SelectItem>
            <SelectItem value="closed_lost">Closed Lost</SelectItem>
          </SelectContent>
        </Select>

        {hasFilters && (
          <Button variant="ghost" size="sm" onClick={clearFilters} className="h-7 text-xs px-2" data-testid="clear-filters-btn">
            <X size={12} className="mr-1" />Clear
          </Button>
        )}

        <span className="text-[11px] text-muted-foreground font-mono ml-auto">
          {filtered.length} of {leads.length} leads
        </span>
      </div>

      {/* Table */}
      <div className="flex-1 overflow-auto custom-scrollbar">
        <Table data-testid="leads-table">
          <TableHeader className="sticky top-0 bg-background z-10">
            <TableRow className="hover:bg-transparent">
              <TableHead className="w-8 px-2">#</TableHead>
              <SortHeader field="name">Name</SortHeader>
              <TableHead className="whitespace-nowrap">Address</TableHead>
              <TableHead className="whitespace-nowrap">Phone</TableHead>
              <TableHead className="whitespace-nowrap">Website</TableHead>
              <TableHead className="whitespace-nowrap">Email</TableHead>
              <SortHeader field="rating">Rating</SortHeader>
              <SortHeader field="review_count">Reviews</SortHeader>
              <SortHeader field="lead_score" className="text-right">Score</SortHeader>
              <TableHead className="whitespace-nowrap">Pipeline</TableHead>
              <TableHead className="whitespace-nowrap">Intel</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {paginated.length === 0 ? (
              <TableRow>
                <TableCell colSpan={11} className="text-center py-8 text-sm text-muted-foreground">
                  No leads match your filters.
                </TableCell>
              </TableRow>
            ) : paginated.map((lead, idx) => {
              const isExpanded = expandedRow === lead.id;
              const review = lead.review_analysis;
              const hasIntel = review?.status === "completed" && review?.service_opportunities?.length > 0;
              const globalIdx = startIdx + idx;

              return (
                <React.Fragment key={lead.id}>
                  <TableRow
                    ref={lead.id === highlightLeadId ? highlightRef : null}
                    data-testid={`lead-row-${globalIdx}`}
                    className={`cursor-pointer transition-all duration-500 ${
                      isExpanded ? "bg-secondary" :
                      lead.id === highlightLeadId ? "bg-primary/10 ring-2 ring-primary/30 ring-inset" : ""
                    }`}
                    onClick={() => setExpandedRow(isExpanded ? null : lead.id)}
                  >
                    <TableCell className="px-2 font-mono text-[11px] text-muted-foreground">{globalIdx + 1}</TableCell>
                    <TableCell className="font-medium text-sm max-w-[180px] truncate">
                      <div className="flex items-center gap-1.5">
                        {hasIntel ? <ChevronDown size={12} className="text-amber-600 shrink-0" /> : <ChevronRight size={12} className="text-muted-foreground/40 shrink-0" />}
                        <span className="truncate">{lead.name}</span>
                        {lead.is_duplicate && (
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className="text-[9px] font-mono font-semibold px-1 py-0 border border-purple-200 bg-purple-50 text-purple-700 shrink-0" data-testid="duplicate-badge">DUP</span>
                            </TooltipTrigger>
                            <TooltipContent>Duplicate - exists in another job</TooltipContent>
                          </Tooltip>
                        )}
                      </div>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground max-w-[200px] truncate">{lead.address || "-"}</TableCell>
                    <TableCell className="text-xs font-mono whitespace-nowrap">
                      {lead.phone ? <span className="flex items-center gap-1"><Phone size={10} className="text-muted-foreground" />{lead.phone}</span> : <span className="text-muted-foreground/50">-</span>}
                    </TableCell>
                    <TableCell className="max-w-[140px]">
                      {lead.website ? (
                        <a href={lead.website} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()} className="text-xs text-primary hover:underline flex items-center gap-1 truncate" data-testid="lead-website-link">
                          <ExternalLink size={10} className="shrink-0" />
                          <span className="truncate">{lead.website.replace(/^https?:\/\/(www\.)?/, "").split("/")[0]}</span>
                        </a>
                      ) : <span className="text-[10px] text-red-600 font-mono">No Site</span>}
                    </TableCell>
                    <TableCell><EmailStatus email={lead.email} status={lead.email_status} /></TableCell>
                    <TableCell className="text-xs font-mono">
                      {lead.rating ? <span className="flex items-center gap-1"><Star size={11} className="text-amber-500 fill-amber-500" />{lead.rating}</span> : <span className="text-muted-foreground/50">-</span>}
                    </TableCell>
                    <TableCell className="text-xs font-mono text-center">{lead.review_count || "-"}</TableCell>
                    <TableCell className="text-right"><ScoreBadge score={lead.lead_score} /></TableCell>
                    <TableCell onClick={(e) => e.stopPropagation()}>
                      <PipelineSelect leadId={lead.id} currentStatus={lead.pipeline_status} onStatusChange={onStatusChange} />
                    </TableCell>
                    <TableCell><IntelBadge review_analysis={lead.review_analysis} /></TableCell>
                  </TableRow>

                  {isExpanded && (
                    <TableRow key={`${lead.id}-detail`} className="hover:bg-transparent">
                      <TableCell colSpan={11} className="p-0">
                        <div className="expand-content bg-secondary/50 border-t px-6 py-4">
                          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
                            {/* Score breakdown */}
                            <div>
                              <h4 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-2">Lead Score Breakdown</h4>
                              <div className="flex flex-wrap gap-1.5">
                                {(lead.score_reasons || []).map((r, i) => <Badge key={i} variant="outline" className="text-[10px] font-mono rounded-sm">{r}</Badge>)}
                                {lead.score_reasons?.length === 0 && <span className="text-xs text-muted-foreground">Low priority - business appears well-optimized</span>}
                              </div>
                              {lead.is_duplicate && (
                                <div className="mt-2 p-2 border border-purple-200 bg-purple-50 text-[11px] text-purple-700 font-mono">
                                  DUPLICATE - exists in job {lead.duplicate_of_job?.slice(0, 8)}...
                                </div>
                              )}
                              {/* Notes */}
                              <div className="mt-3">
                                <h4 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-1.5 flex items-center gap-1"><StickyNote size={11} />Notes</h4>
                                {editingNotes?.leadId === lead.id ? (
                                  <div className="space-y-1.5">
                                    <Textarea
                                      value={editingNotes.notes}
                                      onChange={(e) => setEditingNotes({ ...editingNotes, notes: e.target.value })}
                                      className="text-xs h-16 resize-none"
                                      placeholder="Add call notes, follow-up dates, deal details..."
                                      data-testid="lead-notes-textarea"
                                      onClick={(e) => e.stopPropagation()}
                                    />
                                    <div className="flex gap-1">
                                      <Button size="sm" className="h-6 text-[10px]" onClick={(e) => { e.stopPropagation(); saveNotes(lead.id, editingNotes.notes); }} data-testid="save-notes-btn">Save</Button>
                                      <Button size="sm" variant="ghost" className="h-6 text-[10px]" onClick={(e) => { e.stopPropagation(); setEditingNotes(null); }}>Cancel</Button>
                                    </div>
                                  </div>
                                ) : (
                                  <div
                                    className="text-xs text-muted-foreground cursor-pointer hover:bg-muted/50 p-1.5 border border-dashed border-border min-h-[32px]"
                                    onClick={(e) => { e.stopPropagation(); setEditingNotes({ leadId: lead.id, notes: lead.pipeline_notes || "" }); }}
                                    data-testid="edit-notes-trigger"
                                  >
                                    {lead.pipeline_notes || "Click to add notes..."}
                                  </div>
                                )}
                              </div>
                              {/* Outreach button */}
                              <div className="mt-3">
                                <Button
                                  size="sm"
                                  className="h-7 text-xs"
                                  onClick={(e) => openOutreachDialog(lead, e)}
                                  disabled={!lead.email && lead.email_status !== "found"}
                                  data-testid="send-outreach-btn"
                                >
                                  <Send size={12} className="mr-1.5" />
                                  {lead.email ? "Send Outreach Email" : "No email - extract first"}
                                </Button>
                              </div>
                              {/* Email Tracking */}
                              {lead.email_tracking && (
                                <div className="mt-3">
                                  <h4 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-1.5 flex items-center gap-1"><MailCheck size={11} />Email Tracking</h4>
                                  <EmailTracker tracking={lead.email_tracking} />
                                </div>
                              )}

                              {/* Owner Info Panel */}
                              {lead.owner_info && lead.owner_info.status === "completed" && lead.owner_info.owner_name && (
                                <div className="mt-3">
                                  <h4 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-1.5 flex items-center gap-1">
                                    <UserSearch size={11} />Owner / Decision Maker
                                  </h4>
                                  <div className="border bg-background p-3 space-y-2">
                                    <div className="flex items-center justify-between">
                                      <div>
                                        <div className="text-sm font-medium">{lead.owner_info.owner_name}</div>
                                        <div className="text-[10px] text-muted-foreground font-mono">{lead.owner_info.owner_title}</div>
                                      </div>
                                      <span className="text-[9px] font-mono text-muted-foreground px-1.5 py-0.5 border bg-muted">
                                        via {lead.owner_info.source}
                                      </span>
                                    </div>

                                    {lead.owner_info.personal_email && (
                                      <div className="flex items-center gap-2 text-xs">
                                        <AtSign size={11} className="text-muted-foreground" />
                                        <a href={`mailto:${lead.owner_info.personal_email}`} className="font-mono text-primary hover:underline">{lead.owner_info.personal_email}</a>
                                      </div>
                                    )}

                                    {lead.owner_info.linkedin_url && (
                                      <div className="flex items-center gap-2 text-xs">
                                        <Linkedin size={11} className="text-muted-foreground" />
                                        <a href={lead.owner_info.linkedin_url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline truncate max-w-[250px]" onClick={e => e.stopPropagation()}>
                                          {lead.owner_info.linkedin_url.replace('https://www.linkedin.com/', '')}
                                        </a>
                                      </div>
                                    )}

                                    {lead.owner_info.email_patterns?.length > 0 && (
                                      <div>
                                        <div className="text-[10px] text-muted-foreground font-mono mb-1">Likely emails:</div>
                                        <div className="flex flex-wrap gap-1">
                                          {lead.owner_info.email_patterns.map((ep, i) => (
                                            <span key={i} className="text-[10px] font-mono px-1.5 py-0.5 border bg-muted text-muted-foreground">{ep}</span>
                                          ))}
                                        </div>
                                      </div>
                                    )}

                                    {lead.owner_info.sos_data && (
                                      <div className="text-[10px] text-muted-foreground flex items-center gap-1">
                                        <Building2 size={10} />
                                        {lead.owner_info.sos_data.business_legal_name || lead.name}
                                        {lead.owner_info.sos_data.status && ` (${lead.owner_info.sos_data.status})`}
                                      </div>
                                    )}
                                  </div>
                                </div>
                              )}
                              {lead.owner_info && lead.owner_info.status === "completed" && !lead.owner_info.owner_name && (
                                <div className="mt-3 text-[11px] text-muted-foreground p-2 border border-dashed">
                                  <UserSearch size={11} className="inline mr-1" />
                                  No owner info found - try a manual search or different business name
                                </div>
                              )}
                            </div>
                            {/* Sales Intel */}
                            <div className="lg:col-span-2">
                              <h4 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-2 flex items-center gap-1.5"><Lightbulb size={12} />Sales Intelligence</h4>
                              {!review || review.status !== "completed" ? (
                                <p className="text-xs text-muted-foreground">Run &quot;Analyze Reviews&quot; to scan for pain points and sales opportunities.</p>
                              ) : review.service_opportunities?.length === 0 ? (
                                <p className="text-xs text-muted-foreground">No specific pain points detected in reviews.</p>
                              ) : (
                                <div className="space-y-2.5">
                                  {review.service_opportunities.map((opp, i) => (
                                    <div key={i} className="border bg-background p-2.5" data-testid={`intel-opportunity-${i}`}>
                                      <div className="flex items-center justify-between mb-1">
                                        <span className="text-xs font-medium">{opp.label}</span>
                                        <span className="text-[10px] font-mono text-amber-700 bg-amber-50 px-1.5 py-0.5 border border-amber-200">{opp.mention_count}x mentioned</span>
                                      </div>
                                      <div className="text-[11px] text-primary font-medium mb-1">Sell: {opp.service}</div>
                                      <div className="text-[11px] text-muted-foreground italic">{opp.pitch_angle}</div>
                                      {opp.quotes?.length > 0 && (
                                        <div className="mt-1.5 space-y-1">
                                          {[...new Set(opp.quotes)].map((q, qi) => (
                                            <div key={qi} className="flex items-start gap-1.5 text-[10px] text-muted-foreground bg-muted/50 p-1.5">
                                              <Quote size={10} className="shrink-0 mt-0.5 text-muted-foreground/50" />
                                              <span className="italic line-clamp-2">&quot;{q}&quot;</span>
                                            </div>
                                          ))}
                                        </div>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          </div>
                        </div>
                      </TableCell>
                    </TableRow>
                  )}
                </React.Fragment>
              );
            })}
          </TableBody>
        </Table>
      </div>

      {/* Pagination */}
      {sorted.length > 0 && (
        <div className="flex items-center justify-between px-4 py-2 border-t bg-background" data-testid="pagination-bar">
          <span className="text-[11px] text-muted-foreground font-mono">
            {startIdx + 1}-{Math.min(startIdx + perPage, sorted.length)} of {sorted.length}
          </span>

          <div className="flex items-center gap-1">
            <Button variant="ghost" size="sm" className="h-7 w-7 p-0" disabled={safePage <= 1} onClick={() => setPage(1)} data-testid="page-first">
              <ChevronsLeft size={14} />
            </Button>
            <Button variant="ghost" size="sm" className="h-7 w-7 p-0" disabled={safePage <= 1} onClick={() => setPage(safePage - 1)} data-testid="page-prev">
              <PageLeft size={14} />
            </Button>

            {Array.from({ length: Math.min(totalPages, 5) }, (_, i) => {
              let p;
              if (totalPages <= 5) p = i + 1;
              else if (safePage <= 3) p = i + 1;
              else if (safePage >= totalPages - 2) p = totalPages - 4 + i;
              else p = safePage - 2 + i;
              return (
                <Button key={p} variant={p === safePage ? "default" : "ghost"} size="sm" className="h-7 w-7 p-0 text-xs font-mono" onClick={() => setPage(p)} data-testid={`page-${p}`}>
                  {p}
                </Button>
              );
            })}

            <Button variant="ghost" size="sm" className="h-7 w-7 p-0" disabled={safePage >= totalPages} onClick={() => setPage(safePage + 1)} data-testid="page-next">
              <PageRight size={14} />
            </Button>
            <Button variant="ghost" size="sm" className="h-7 w-7 p-0" disabled={safePage >= totalPages} onClick={() => setPage(totalPages)} data-testid="page-last">
              <ChevronsRight size={14} />
            </Button>
          </div>

          <Select value={String(perPage)} onValueChange={(v) => { setPerPage(Number(v)); setPage(1); }}>
            <SelectTrigger className="h-7 w-[90px] text-xs" data-testid="per-page-select">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="25">25 / page</SelectItem>
              <SelectItem value="50">50 / page</SelectItem>
              <SelectItem value="100">100 / page</SelectItem>
            </SelectContent>
          </Select>
        </div>
      )}

      {/* Outreach Email Dialog */}
      <Dialog open={!!emailDialog} onOpenChange={() => setEmailDialog(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle className="font-heading">Send Outreach Email</DialogTitle>
            <DialogDescription>
              Auto-generated based on {emailDialog?.leadName || "lead"}&apos;s pain points. Edit before sending.
            </DialogDescription>
          </DialogHeader>
          {emailDialog && (
            <div className="space-y-3 py-2">
              <div>
                <label className="text-xs font-medium text-muted-foreground mb-1 block">To</label>
                <Input
                  value={emailDialog.recipientEmail}
                  onChange={(e) => setEmailDialog({ ...emailDialog, recipientEmail: e.target.value })}
                  placeholder="recipient@email.com"
                  className="h-8 text-sm font-mono"
                  data-testid="outreach-email-to"
                />
              </div>
              <div>
                <label className="text-xs font-medium text-muted-foreground mb-1 block">Subject</label>
                <Input
                  value={emailDialog.subject}
                  onChange={(e) => setEmailDialog({ ...emailDialog, subject: e.target.value })}
                  className="h-8 text-sm"
                  data-testid="outreach-email-subject"
                />
              </div>
              <div>
                <label className="text-xs font-medium text-muted-foreground mb-1 block">Body (HTML)</label>
                <Textarea
                  value={emailDialog.bodyHtml}
                  onChange={(e) => setEmailDialog({ ...emailDialog, bodyHtml: e.target.value })}
                  className="text-xs h-40 resize-y font-mono"
                  data-testid="outreach-email-body"
                />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEmailDialog(null)} className="text-sm h-8">Cancel</Button>
            <Button onClick={sendOutreach} disabled={emailSending} className="text-sm h-8" data-testid="send-email-btn">
              {emailSending ? <Loader2 size={14} className="animate-spin mr-1.5" /> : <Send size={14} className="mr-1.5" />}
              {emailSending ? "Sending..." : "Send Email"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
