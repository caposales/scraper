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
  AlertCircle, Download, ShieldOff, ShieldAlert, MailX, ScanSearch,
} from "lucide-react";
import axios from "axios";
import { toast } from "sonner";
import OwnerReviewSection from "@/components/OwnerReviewSection";
import CrossCheckDialog from "@/components/CrossCheckDialog";
import { API, errorDetail, downloadLeadExport } from "@/lib/api";

const OWNER_CONFIDENCE_STYLES = {
  high: "text-emerald-700 bg-emerald-50 border-emerald-200",
  medium: "text-amber-700 bg-amber-50 border-amber-200",
  low: "text-orange-700 bg-orange-50 border-orange-200",
  possible: "text-orange-700 bg-orange-50 border-orange-200",
};

function OwnerPanel({ owner }) {
  if (!owner) return null;
  const name = owner.owner_name || "";
  const legacyCompleted = owner.status === "completed";
  const status = legacyCompleted ? (name ? "found" : "not_found") : (owner.status || "not_found");
  const confidence = String(owner.confidence || "").toLowerCase();
  const confidenceCls = OWNER_CONFIDENCE_STYLES[confidence] || "text-muted-foreground bg-muted border-border";
  const sources = Array.isArray(owner.sources_checked) ? owner.sources_checked : [];
  const otherOwners = Array.isArray(owner.other_owners) ? owner.other_owners : [];
  const emailPatterns = Array.isArray(owner.email_patterns) ? owner.email_patterns : [];
  const statusBadge = {
    found: { label: "Owner found", cls: "text-emerald-700 bg-emerald-50 border-emerald-200" },
    partial: { label: "Partial match", cls: "text-amber-700 bg-amber-50 border-amber-200" },
    not_found: { label: "Not found", cls: "text-muted-foreground bg-muted border-border" },
    error: { label: "Lookup error", cls: "text-red-700 bg-red-50 border-red-200" },
  }[status] || { label: status, cls: "text-muted-foreground bg-muted border-border" };
  const checkedAt = owner.checked_at ? new Date(owner.checked_at) : null;
  const checkedLabel = checkedAt && !Number.isNaN(checkedAt.getTime()) ? checkedAt.toLocaleString() : "";
  const needsVerification = confidence === "low" || confidence === "possible";

  return (
    <div className="mt-3" data-testid="owner-panel" data-owner-status={status}>
      <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-1.5 flex items-center gap-1">
        <UserSearch size={11} />Owner / Decision Maker
      </h3>
      <div className="border bg-background p-3 space-y-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span
            data-testid="owner-status-badge"
            className={`text-[9px] font-mono font-semibold uppercase px-1.5 py-0.5 border ${statusBadge.cls}`}
          >
            {statusBadge.label}
          </span>
          {confidence && (
            <span className={`text-[9px] font-mono px-1.5 py-0.5 border uppercase ${confidenceCls}`}>
              {confidence} confidence
            </span>
          )}
          {owner.source && (
            <span className="text-[9px] font-mono text-muted-foreground px-1.5 py-0.5 border bg-muted">
              via {owner.source}
            </span>
          )}
        </div>

        {status === "error" && (
          <div className="text-xs text-red-700 flex items-start gap-1.5" data-testid="owner-error">
            <AlertCircle size={13} className="shrink-0 mt-0.5" />
            <span className="break-words">
              {owner.error || "The owner lookup could not reach the business website."}
              <span className="text-muted-foreground"> Try re-checking owners, or verify the business website manually.</span>
            </span>
          </div>
        )}

        {status === "not_found" && (
          <div className="text-xs text-muted-foreground" data-testid="owner-not-found">
            {legacyCompleted
              ? "No owner info found - try a manual search or a different business name."
              : "No verified owner was found on the sources checked. Try re-checking later or verify the business manually."}
          </div>
        )}

        {status === "partial" && (
          <div className="text-xs text-amber-700" data-testid="owner-partial">
            Partial business data found, but no verified owner name yet. Review the details below or verify manually.
          </div>
        )}

        {name && (
          <div>
            <div className="text-sm font-medium flex flex-wrap items-center gap-1.5">
              <span>{name}</span>
              {owner.owner_title && (
                <span className="text-[10px] text-muted-foreground font-mono">{owner.owner_title}</span>
              )}
              {needsVerification && (
                <span className="text-[10px] text-orange-700">Possible match — verify before outreach</span>
              )}
            </div>
            {owner.evidence && (
              <div className="text-[11px] text-muted-foreground mt-1 break-words" data-testid="owner-evidence">
                {owner.evidence}
                {owner.evidence_url && (
                  <a
                    href={owner.evidence_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => e.stopPropagation()}
                    className="ml-1 inline-flex items-center gap-0.5 text-primary hover:underline"
                  >
                    source <ExternalLink size={9} />
                  </a>
                )}
              </div>
            )}
          </div>
        )}

        {owner.website_email && (
          <div className="flex items-center gap-2 text-xs">
            <Building2 size={11} className="text-muted-foreground shrink-0" />
            <span className="text-[10px] text-muted-foreground">Business email:</span>
            <a
              href={`mailto:${owner.website_email}`}
              onClick={(e) => e.stopPropagation()}
              className="font-mono text-primary hover:underline break-all"
            >
              {owner.website_email}
            </a>
          </div>
        )}

        {owner.personal_email && (
          <div className="flex items-center gap-2 text-xs">
            <AtSign size={11} className="text-muted-foreground shrink-0" />
            <span className="text-[10px] text-muted-foreground">Owner email:</span>
            <a
              href={`mailto:${owner.personal_email}`}
              onClick={(e) => e.stopPropagation()}
              className="font-mono text-primary hover:underline break-all"
            >
              {owner.personal_email}
            </a>
          </div>
        )}

        {owner.personal_phone && (
          <div className="flex items-center gap-2 text-xs">
            <Phone size={11} className="text-muted-foreground shrink-0" />
            <span className="text-[10px] text-muted-foreground">Owner phone:</span>
            <span className="font-mono">{owner.personal_phone}</span>
          </div>
        )}

        {owner.linkedin_url && (
          <div className="flex items-center gap-2 text-xs">
            <Linkedin size={11} className="text-muted-foreground shrink-0" />
            <a
              href={owner.linkedin_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-primary hover:underline truncate max-w-[250px]"
              onClick={(e) => e.stopPropagation()}
            >
              {owner.linkedin_url.replace("https://www.linkedin.com/", "")}
            </a>
          </div>
        )}

        {emailPatterns.length > 0 && (
          <div>
            <div className="text-[10px] text-muted-foreground font-mono mb-1">
              Possible email patterns (unverified):
            </div>
            <div className="flex flex-wrap gap-1">
              {emailPatterns.map((ep, i) => (
                <span key={i} className="text-[10px] font-mono px-1.5 py-0.5 border bg-muted text-muted-foreground">
                  {ep}
                </span>
              ))}
            </div>
          </div>
        )}

        {otherOwners.length > 0 && (
          <div data-testid="owner-other-owners">
            <div className="text-[10px] text-muted-foreground font-mono mb-1">Other possible owners:</div>
            <ul className="space-y-0.5">
              {otherOwners.map((other, i) => (
                <li key={i} className="text-[11px] text-muted-foreground">
                  <span className="text-foreground">{other.name}</span>
                  {other.title ? ` — ${other.title}` : ""}
                  {other.confidence ? ` (${other.confidence})` : ""}
                </li>
              ))}
            </ul>
          </div>
        )}

        {owner.sos_data && (
          <div className="text-[10px] text-muted-foreground flex items-center gap-1">
            <Building2 size={10} />
            {owner.sos_data.business_legal_name || owner.sos_data.name || "Registry record"}
            {owner.sos_data.status && ` (${owner.sos_data.status})`}
          </div>
        )}

        {sources.length > 0 && (
          <details className="text-[10px] text-muted-foreground" onClick={(e) => e.stopPropagation()}>
            <summary className="cursor-pointer hover:text-foreground">Sources checked ({sources.length})</summary>
            <ul className="mt-1 space-y-0.5">
              {sources.map((src, i) => (
                <li key={i} className="break-words">
                  <span className="font-mono">{src.source}</span>{" "}
                  <span
                    className={
                      src.status === "error"
                        ? "text-red-600"
                        : src.status === "checked"
                        ? "text-emerald-700"
                        : "text-amber-600"
                    }
                  >
                    {src.status}
                  </span>
                  {src.detail ? ` — ${src.detail}` : ""}
                </li>
              ))}
            </ul>
          </details>
        )}

        {(owner.lookup_ms || checkedLabel) && (
          <div className="text-[10px] font-mono text-muted-foreground">
            {owner.lookup_ms ? `Lookup ${owner.lookup_ms} ms` : ""}
            {owner.lookup_ms && checkedLabel ? " · " : ""}
            {checkedLabel ? `Checked ${checkedLabel}` : ""}
          </div>
        )}
      </div>
    </div>
  );
}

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

const TERMINAL_TRACKING_META = {
  bounced: {
    label: "Bounced",
    icon: XCircle,
    cls: "text-red-700 bg-red-50 border-red-200 dark:text-red-300 dark:bg-red-500/10 dark:border-red-500/40",
    timestampField: "bounced_at",
  },
  complained: {
    label: "Complaint",
    icon: ShieldAlert,
    cls: "text-red-700 bg-red-50 border-red-200 dark:text-red-300 dark:bg-red-500/10 dark:border-red-500/40",
    timestampField: "complained_at",
  },
  unsubscribed: {
    label: "Unsubscribed",
    icon: MailX,
    cls: "text-amber-700 bg-amber-50 border-amber-200 dark:text-amber-300 dark:bg-amber-500/10 dark:border-amber-500/40",
    timestampField: "unsubscribed_at",
  },
  failed: {
    label: "Send failed",
    icon: AlertCircle,
    cls: "text-orange-700 bg-orange-50 border-orange-200 dark:text-orange-300 dark:bg-orange-500/10 dark:border-orange-500/40",
    timestampField: "failed_at",
  },
};

const bounceTypeLabel = (type) => {
  const value = String(type || "").trim().toLowerCase();
  if (!value) return "";
  if (value === "hard" || value === "permanent") return "Hard bounce";
  if (value === "soft" || value === "transient") return "Soft bounce";
  return value.replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
};

/** Effective tracking status, normalising legacy `bounced: true` payloads. */
const trackingStatusOf = (tracking) => {
  if (!tracking || typeof tracking !== "object") return "";
  const raw = String(tracking.status || "").trim().toLowerCase();
  if (raw) return raw;
  if (tracking.bounced) return "bounced";
  return "";
};

/**
 * Whether sending outreach to this lead should be blocked, with a reason.
 * Mirrors the backend's send-time suppression checks plus terminal tracking
 * states (bounce / complaint / unsubscribe / failed send).
 */
const getSendBlockReason = (lead) => {
  if (!lead) return "";
  if (lead.email_opt_out) {
    const raw = String(lead.email_opt_out_reason || "").trim().toLowerCase();
    const reason = raw ? raw.replace(/[_-]+/g, " ") : "";
    return reason
      ? `Lead opted out of email (${reason}).`
      : "Lead opted out of email outreach.";
  }
  const tracking = lead.email_tracking || {};
  const status = trackingStatusOf(tracking);
  const trackingRecipient = String(tracking.recipient || "").trim().toLowerCase();
  const leadEmail = String(lead.email || "").trim().toLowerCase();
  // A tracking record only blocks when it belongs to the address on the lead
  // (or the record has no recipient recorded).
  const trackingMatchesLead =
    !trackingRecipient || !leadEmail || trackingRecipient === leadEmail;
  if (lead.email_suppressed && trackingMatchesLead) {
    const raw = String(lead.email_suppressed_reason || "").trim().toLowerCase();
    const reason = raw ? raw.replace(/[_-]+/g, " ") : "";
    return reason
      ? `Email address suppressed (${reason}).`
      : "Email address is on the suppression list.";
  }
  if (trackingMatchesLead && status === "bounced") {
    const kind = bounceTypeLabel(tracking.bounce_type);
    return `${kind || "Bounced"} on a previous email — this address is blocked.`;
  }
  if (trackingMatchesLead && status === "complained") {
    return "Recipient complained about a previous email — sending is blocked.";
  }
  if (trackingMatchesLead && status === "unsubscribed") {
    return "Recipient unsubscribed from outreach email.";
  }
  if (trackingMatchesLead && status === "failed") {
    return "The previous email failed to send — verify the address before retrying.";
  }
  return "";
};

function EmailTracker({ tracking }) {
  if (!tracking) return null;

  const status = trackingStatusOf(tracking);
  const terminal = TERMINAL_TRACKING_META[status];

  if (terminal) {
    const Icon = terminal.icon;
    const when = tracking[terminal.timestampField] || tracking.last_event_at || "";
    const bounceKind = status === "bounced" ? bounceTypeLabel(tracking.bounce_type) : "";
    const bounceReason = status === "bounced" ? String(tracking.bounce_reason || "").trim() : "";
    const extraReason =
      status === "failed"
        ? String(tracking.failure_reason || tracking.failed_reason || tracking.error || "").trim()
        : "";
    return (
      <div
        className="space-y-1"
        data-testid="email-tracker"
        data-tracking-status={status}
      >
        <div
          className={`inline-flex flex-wrap items-center gap-1.5 text-[10px] font-mono font-semibold px-1.5 py-0.5 border rounded-sm ${terminal.cls}`}
          data-testid="email-tracking-terminal"
          data-status={status}
        >
          <Icon size={11} />
          <span>{terminal.label}</span>
          {bounceKind && (
            <span className="font-normal opacity-80" data-testid="email-bounce-type">
              · {bounceKind}
            </span>
          )}
        </div>
        {bounceReason && (
          <div
            className="text-[10px] font-mono text-muted-foreground break-words"
            data-testid="email-bounce-reason"
          >
            {bounceReason}
          </div>
        )}
        {extraReason && (
          <div className="text-[10px] font-mono text-muted-foreground break-words">
            {extraReason}
          </div>
        )}
        {when && (
          <div className="text-[10px] font-mono text-muted-foreground">
            {new Date(when).toLocaleString()}
          </div>
        )}
      </div>
    );
  }

  const statusOrder = ["sent", "delivered", "opened", "clicked"];
  let currentIdx = statusOrder.indexOf(status || "sent");
  if (currentIdx < 0) {
    // Unknown or missing status: fall back to whichever timestamp fields exist.
    currentIdx = -1;
    TRACKING_STEPS.forEach((step, i) => {
      if (tracking[step.field]) currentIdx = Math.max(currentIdx, i);
    });
  }

  return (
    <div
      className="space-y-1.5"
      data-testid="email-tracker"
      data-tracking-status={status || "pending"}
    >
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

// Defined at module scope so React keeps the same component identity (and the
// focused header button) across sort re-renders. Declaring it inside LeadTable
// remounted every sort header on each click and dropped keyboard focus.
function SortHeader({ field, children, className, sortField, sortDir, onSort }) {
  return (
    <TableHead
      scope="col"
      aria-sort={sortField === field ? (sortDir === "asc" ? "ascending" : "descending") : "none"}
      className={`select-none whitespace-nowrap p-0 ${className || ""}`}
    >
      <button
        type="button"
        onClick={() => onSort(field)}
        className={`inline-flex w-full items-center gap-1 px-2 py-2 text-xs font-medium uppercase tracking-wide hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary ${className?.includes("text-right") ? "justify-end" : ""}`}
        data-testid={`sort-${field}-btn`}
      >
        {children}
        <ArrowUpDown size={11} className={sortField === field ? "text-primary" : "text-muted-foreground/40"} />
      </button>
    </TableHead>
  );
}

export default function LeadTable({
  leads,
  onStatusChange,
  highlightLeadId,
  onLeadRefresh,
  onInvestigateSelected,
  ownerRunning = false,
  jobId = null,
  config = null,
  currentJob = null,
}) {
  const currentJobId = jobId || leads[0]?.job_id || null;
  const currentJobForCrossCheck = useMemo(() => {
    if (currentJob) return currentJob;
    const match = leads.find((lead) => lead?.job && (!lead.job.id || lead.job.id === currentJobId));
    return match?.job || null;
  }, [currentJob, leads, currentJobId]);
  const [sortField, setSortField] = useState("lead_score");
  const [sortDir, setSortDir] = useState("desc");
  const [expandedRow, setExpandedRow] = useState(null);
  const [selectedIds, setSelectedIds] = useState([]);
  const [investigatingSelected, setInvestigatingSelected] = useState(false);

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

  // CSV export
  const [exportingSelected, setExportingSelected] = useState(false);
  const [exportingFiltered, setExportingFiltered] = useState(false);
  const [exportDialogOpen, setExportDialogOpen] = useState(false);
  const [exportAllJobs, setExportAllJobs] = useState(false);
  const [exportError, setExportError] = useState("");

  // Cross-check / lookup dialog
  const [crossCheckOpen, setCrossCheckOpen] = useState(false);
  const crossCheckTriggerRef = useRef(null);

  const highlightRef = useRef(null);
  const highlightAppliedRef = useRef(null);
  const scrollTimerRef = useRef(null);

  useEffect(() => () => clearTimeout(scrollTimerRef.current), []);

  // Drop selections for leads that are no longer in this job.
  useEffect(() => {
    setSelectedIds((prev) => {
      if (prev.length === 0) return prev;
      const next = prev.filter((id) => leads.some((lead) => lead.id === id));
      return next.length === prev.length ? prev : next;
    });
  }, [leads]);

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
      toast.error(errorDetail(err, "Failed to generate outreach email"));
    }
  };

  const sendOutreach = async () => {
    if (!emailDialog) return;
    if (!emailDialog.recipientEmail) { toast.error("No recipient email"); return; }
    setEmailSending(true);
    try {
      const res = await axios.post(`${API}/leads/${emailDialog.leadId}/send-email`, {
        lead_id: emailDialog.leadId,
        recipient_email: emailDialog.recipientEmail,
        subject: emailDialog.subject,
        body_html: emailDialog.bodyHtml,
      });
      const pipelineStatus = res.data?.pipeline_status || "new";
      const statusText = pipelineStatus.replace(/_/g, " ");
      toast.success(
        pipelineStatus === "contacted"
          ? "Email sent — lead is in Contacted."
          : `Email sent — pipeline status remains ${statusText}.`
      );
      setEmailDialog(null);
      // Refetch so the row reflects the authoritative backend state instead of
      // forcing "contacted" for leads that already had a later pipeline stage.
      if (onLeadRefresh) await onLeadRefresh();
    } catch (err) {
      toast.error(errorDetail(err, "Failed to send email"));
    }
    setEmailSending(false);
  };

  const saveNotes = async (leadId, notes) => {
    try {
      await axios.patch(`${API}/leads/${leadId}/notes`, { notes });
      toast.success("Notes saved");
      setEditingNotes(null);
      if (onLeadRefresh) await onLeadRefresh();
    } catch (err) {
      toast.error(errorDetail(err, "Failed to save notes"));
    }
  };

  const toggleSelect = (leadId, checked) => {
    setSelectedIds((prev) =>
      checked ? (prev.includes(leadId) ? prev : [...prev, leadId]) : prev.filter((id) => id !== leadId)
    );
  };

  const handleInvestigateSelected = async () => {
    if (selectedIds.length === 0 || !onInvestigateSelected) return;
    setInvestigatingSelected(true);
    try {
      const started = await onInvestigateSelected(selectedIds);
      if (started) setSelectedIds([]);
    } finally {
      setInvestigatingSelected(false);
    }
  };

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

  // Auto-scroll to highlighted lead. Clear any filters/sort that would hide it,
  // then jump to its page in the default order.
  useEffect(() => {
    if (!highlightLeadId) {
      highlightAppliedRef.current = null;
      clearTimeout(scrollTimerRef.current);
      return;
    }
    const idx = leads.findIndex((lead) => lead.id === highlightLeadId);
    if (idx < 0) return;
    if (highlightAppliedRef.current === highlightLeadId) return;
    highlightAppliedRef.current = highlightLeadId;
    setSearchText("");
    setScoreFilter("all");
    setEmailFilter("all");
    setSiteFilter("all");
    setStatusFilter("all");
    setSortField("lead_score");
    setSortDir("desc");
    setExpandedRow(null);
    setPage(Math.floor(idx / perPage) + 1);
    clearTimeout(scrollTimerRef.current);
    scrollTimerRef.current = setTimeout(() => {
      highlightRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 400);
  }, [highlightLeadId, leads, perPage]);

  // Reset page when filters change
  const resetPage = () => setPage(1);

  const hasFilters = searchText || scoreFilter !== "all" || emailFilter !== "all" || siteFilter !== "all" || statusFilter !== "all";
  const clearFilters = () => { setSearchText(""); setScoreFilter("all"); setEmailFilter("all"); setSiteFilter("all"); setStatusFilter("all"); resetPage(); };

  // ----- CSV export -------------------------------------------------------
  const exportSelected = async () => {
    if (selectedIds.length === 0 || exportingSelected) return;
    // Never send an empty lead_ids list: the backend treats `lead_ids: []`
    // as an explicit selection and would return "No leads found".
    setExportingSelected(true);
    try {
      const payload = {
        lead_ids: [...selectedIds],
        ...(currentJobId ? { job_id: currentJobId, all_jobs: false } : { all_jobs: true }),
        filename_prefix: "leadhunter-selected",
      };
      const result = await downloadLeadExport(payload);
      const count = result.count ?? selectedIds.length;
      toast.success(`Exported ${count} selected lead${count === 1 ? "" : "s"}`);
    } catch (err) {
      toast.error(err?.message || "Failed to export selected leads");
    } finally {
      setExportingSelected(false);
    }
  };

  const openExportFiltered = () => {
    setExportError("");
    setExportAllJobs(!currentJobId);
    setExportDialogOpen(true);
  };

  const confirmExportFiltered = async () => {
    if (exportingFiltered || filtered.length === 0) return;
    setExportingFiltered(true);
    setExportError("");
    try {
      const scopeAllJobs = !currentJobId || exportAllJobs;
      const payload = {
        ...(currentJobId ? { job_id: currentJobId } : {}),
        all_jobs: scopeAllJobs,
        search: searchText.trim(),
        score_filter: scoreFilter,
        email_filter: emailFilter,
        site_filter: siteFilter,
        status_filter: statusFilter,
        sort_field: sortField,
        sort_dir: sortDir,
        filename_prefix: "leadhunter-filtered",
      };
      const result = await downloadLeadExport(payload);
      const count = result.count ?? filtered.length;
      toast.success(`Exported ${count} filtered lead${count === 1 ? "" : "s"}`);
      setExportDialogOpen(false);
    } catch (err) {
      const message = err?.message || "Failed to export filtered leads";
      setExportError(message);
      toast.error(message);
    } finally {
      setExportingFiltered(false);
    }
  };

  if (leads.length === 0) return <div className="p-8 text-center text-sm text-muted-foreground">No leads yet.</div>;

  const pageIds = paginated.map((lead) => lead.id);
  const allPageSelected = pageIds.length > 0 && pageIds.every((id) => selectedIds.includes(id));
  const togglePageSelection = (checked) => {
    setSelectedIds((prev) => {
      if (checked) return Array.from(new Set([...prev, ...pageIds]));
      return prev.filter((id) => !pageIds.includes(id));
    });
  };

  return (
    <div className="flex flex-col h-full">
      {/* Filter Bar */}
        <div
          className="flex items-center gap-2 px-4 py-2 border-b bg-background flex-wrap"
          data-testid="filter-bar"
          role="toolbar"
          aria-label="Lead table toolbar"
        >
        <div className="relative flex-1 min-w-[200px] max-w-[300px]">
          <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
          <Input
            data-testid="filter-search-input"
            value={searchText}
            onChange={(e) => { setSearchText(e.target.value); resetPage(); }}
            placeholder="Search leads..."
            aria-label="Search leads"
            className="pl-8 h-9 lg:h-7 text-xs font-body"
          />
        </div>

        <Select value={scoreFilter} onValueChange={(v) => { setScoreFilter(v); resetPage(); }}>
          <SelectTrigger className="h-9 lg:h-7 w-[130px] text-xs" data-testid="filter-score-select" aria-label="Filter by score">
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
          <SelectTrigger className="h-9 lg:h-7 w-[120px] text-xs" data-testid="filter-email-select" aria-label="Filter by email">
            <SelectValue placeholder="Email" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All Email</SelectItem>
            <SelectItem value="found">Has Email</SelectItem>
            <SelectItem value="missing">No Email</SelectItem>
          </SelectContent>
        </Select>

        <Select value={siteFilter} onValueChange={(v) => { setSiteFilter(v); resetPage(); }}>
          <SelectTrigger className="h-9 lg:h-7 w-[120px] text-xs" data-testid="filter-site-select" aria-label="Filter by website">
            <SelectValue placeholder="Website" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All Sites</SelectItem>
            <SelectItem value="has">Has Site</SelectItem>
            <SelectItem value="none">No Site</SelectItem>
          </SelectContent>
        </Select>

        <Select value={statusFilter} onValueChange={(v) => { setStatusFilter(v); resetPage(); }}>
          <SelectTrigger className="h-9 lg:h-7 w-[130px] text-xs" data-testid="filter-status-select" aria-label="Filter by pipeline status">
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
          <Button type="button" variant="ghost" size="sm" onClick={clearFilters} className="h-9 lg:h-7 text-xs px-2" data-testid="clear-filters-btn">
            <X size={12} className="mr-1" />Clear
          </Button>
        )}

        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={openExportFiltered}
          disabled={filtered.length === 0}
          className="h-9 lg:h-7 text-xs px-2"
          title="Export leads matching the current search, filters and sort as CSV"
          data-testid="export-filtered-btn"
        >
          {exportingFiltered ? (
            <Loader2 size={12} className="mr-1 animate-spin" />
          ) : (
            <Download size={12} className="mr-1" />
          )}
          Export filtered{hasFilters ? ` (${filtered.length})` : ""}
        </Button>

        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => setCrossCheckOpen(true)}
          className="h-9 lg:h-7 text-xs px-2"
          title="Cross-check pasted businesses, CSV rows, or owner contacts against stored leads across jobs"
          data-testid="cross-check-btn"
          aria-label="Open cross-check / lookup"
          ref={crossCheckTriggerRef}
        >
          <ScanSearch size={12} className="mr-1" />
          Cross-check
        </Button>

        {selectedIds.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5" data-testid="bulk-actions">
            <span className="text-[11px] font-mono text-muted-foreground" data-testid="selected-count">
              {selectedIds.length} selected
            </span>
            {onInvestigateSelected && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-9 lg:h-7 text-xs px-2"
                disabled={ownerRunning || investigatingSelected}
                onClick={handleInvestigateSelected}
                title="Look up owners for the selected leads (always re-checks them)"
                data-testid="investigate-selected-btn"
              >
                {investigatingSelected ? (
                  <Loader2 size={12} className="mr-1 animate-spin" />
                ) : (
                  <UserSearch size={12} className="mr-1" />
                )}
                Find owners ({selectedIds.length})
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-9 lg:h-7 text-xs px-2"
              disabled={exportingSelected}
              onClick={exportSelected}
              title={`Export ${selectedIds.length} selected lead${selectedIds.length === 1 ? "" : "s"} as CSV`}
              data-testid="export-selected-btn"
            >
              {exportingSelected ? (
                <Loader2 size={12} className="mr-1 animate-spin" />
              ) : (
                <Download size={12} className="mr-1" />
              )}
              Export selected ({selectedIds.length})
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-9 lg:h-7 text-xs px-2"
              onClick={() => setSelectedIds([])}
              data-testid="clear-selection-btn"
            >
              Clear selection
            </Button>
          </div>
        )}

        <span className="text-[11px] text-muted-foreground font-mono ml-auto whitespace-nowrap">
          {filtered.length} of {leads.length} leads
        </span>
      </div>

      {/* Table */}
      <div className="flex-1 overflow-auto custom-scrollbar">
        <Table data-testid="leads-table">
          <TableHeader className="sticky top-0 bg-background z-10">
            <TableRow className="hover:bg-transparent">
              <TableHead scope="col" className="w-9 px-1">
                <label className="inline-flex h-7 w-7 items-center justify-center align-middle cursor-pointer">
                  <input
                    type="checkbox"
                    className="h-3.5 w-3.5 accent-primary cursor-pointer"
                    checked={allPageSelected}
                    onChange={(e) => togglePageSelection(e.target.checked)}
                    aria-label="Select all leads on this page"
                    data-testid="select-all-page-checkbox"
                  />
                </label>
              </TableHead>
              <TableHead scope="col" className="w-8 px-2">#</TableHead>
              <SortHeader field="name" sortField={sortField} sortDir={sortDir} onSort={toggleSort}>Name</SortHeader>
              <TableHead scope="col" className="whitespace-nowrap">Address</TableHead>
              <TableHead scope="col" className="whitespace-nowrap">Phone</TableHead>
              <TableHead scope="col" className="whitespace-nowrap">Website</TableHead>
              <TableHead scope="col" className="whitespace-nowrap">Email</TableHead>
              <SortHeader field="rating" sortField={sortField} sortDir={sortDir} onSort={toggleSort}>Rating</SortHeader>
              <SortHeader field="review_count" sortField={sortField} sortDir={sortDir} onSort={toggleSort}>Reviews</SortHeader>
              <SortHeader field="lead_score" className="text-right" sortField={sortField} sortDir={sortDir} onSort={toggleSort}>Score</SortHeader>
              <TableHead scope="col" className="whitespace-nowrap">Pipeline</TableHead>
              <TableHead scope="col" className="whitespace-nowrap">Intel</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {paginated.length === 0 ? (
              <TableRow>
                <TableCell colSpan={12} className="text-center py-8 text-sm text-muted-foreground">
                  No leads match your filters.
                </TableCell>
              </TableRow>
            ) : paginated.map((lead, idx) => {
              const isExpanded = expandedRow === lead.id;
              const review = lead.review_analysis;
              const hasIntel = review?.status === "completed" && review?.service_opportunities?.length > 0;
              const globalIdx = startIdx + idx;
              const trackingStatus = trackingStatusOf(lead.email_tracking);
              const terminalMeta = TERMINAL_TRACKING_META[trackingStatus];
              const sendBlockReason = getSendBlockReason(lead);

              return (
                <React.Fragment key={lead.id}>
                  <TableRow
                    ref={lead.id === highlightLeadId ? highlightRef : null}
                    data-testid={`lead-row-${globalIdx}`}
                    tabIndex={0}
                    aria-expanded={isExpanded}
                    aria-controls={`lead-detail-${lead.id}`}
                    className={`cursor-pointer transition-all duration-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset ${
                      isExpanded ? "bg-secondary" :
                      lead.id === highlightLeadId ? "bg-primary/10 ring-2 ring-primary/30 ring-inset" : ""
                    }`}
                    onClick={() => setExpandedRow(isExpanded ? null : lead.id)}
                    onKeyDown={(e) => {
                      if (e.target !== e.currentTarget) return;
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setExpandedRow(isExpanded ? null : lead.id);
                      }
                    }}
                  >
                    <TableCell className="px-1" onClick={(e) => e.stopPropagation()}>
                      <label className="inline-flex h-7 w-7 items-center justify-center align-middle cursor-pointer">
                        <input
                          type="checkbox"
                          className="h-3.5 w-3.5 accent-primary cursor-pointer"
                          checked={selectedIds.includes(lead.id)}
                          onChange={(e) => toggleSelect(lead.id, e.target.checked)}
                          aria-label={`Select ${lead.name}`}
                          data-testid={`select-lead-${lead.id}`}
                        />
                      </label>
                    </TableCell>
                    <TableCell className="px-2 font-mono text-[11px] text-muted-foreground">{globalIdx + 1}</TableCell>
                    <TableCell className="font-medium text-sm max-w-[180px] truncate">
                      <div className="flex items-center gap-1.5">
                        {hasIntel ? <ChevronDown size={12} className="text-amber-600 shrink-0" /> : <ChevronRight size={12} className="text-muted-foreground/40 shrink-0" />}
                        <span className="truncate">{lead.name}</span>
                        {lead.owner_info?.owner_name && (
                          <span
                            className="text-[9px] font-mono font-semibold px-1 py-0 border border-emerald-200 bg-emerald-50 text-emerald-700 shrink-0"
                            title={`Owner on file: ${lead.owner_info.owner_name}${lead.owner_info.confidence ? ` (${lead.owner_info.confidence} confidence)` : ""}`}
                            data-testid="owner-row-badge"
                          >
                            OWNER
                          </span>
                        )}
                        {lead.is_duplicate && (
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className="text-[9px] font-mono font-semibold px-1 py-0 border border-purple-200 bg-purple-50 text-purple-700 shrink-0" data-testid="duplicate-badge">DUP</span>
                            </TooltipTrigger>
                            <TooltipContent>Duplicate - exists in another job</TooltipContent>
                          </Tooltip>
                        )}
                        {lead.email_opt_out && (
                          <span
                            className="text-[9px] font-mono font-semibold px-1 py-0 border border-rose-500/50 bg-rose-500/10 text-rose-700 dark:text-rose-300 shrink-0"
                            title="Lead opted out of outreach email"
                            data-testid={`lead-optout-badge-${lead.id}`}
                          >
                            OPT-OUT
                          </span>
                        )}
                        {lead.email_suppressed && !lead.email_opt_out && (
                          <span
                            className="text-[9px] font-mono font-semibold px-1 py-0 border border-orange-500/50 bg-orange-500/10 text-orange-700 dark:text-orange-300 shrink-0"
                            title={`Email address suppressed${lead.email_suppressed_reason ? `: ${String(lead.email_suppressed_reason).replace(/_/g, " ")}` : ""}`}
                            data-testid={`lead-suppressed-badge-${lead.id}`}
                          >
                            SUPPRESSED
                          </span>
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
                    <TableCell>
                      <EmailStatus email={lead.email} status={lead.email_status} />
                      {(terminalMeta || lead.email_opt_out || lead.email_suppressed) && (
                        <div className="mt-0.5 flex flex-wrap items-center gap-1">
                          {!lead.email_opt_out && !lead.email_suppressed && terminalMeta && (
                            <span
                              className={`inline-flex items-center gap-0.5 text-[9px] font-mono font-semibold uppercase px-1 py-0 border rounded-sm ${terminalMeta.cls}`}
                              title="Latest email tracking status"
                              data-testid={`lead-email-status-${lead.id}`}
                            >
                              {terminalMeta.label}
                            </span>
                          )}
                          {lead.email_opt_out && (
                            <span
                              className="text-[9px] font-mono text-rose-700 dark:text-rose-300"
                              data-testid={`lead-email-status-${lead.id}`}
                            >
                              Opted out
                            </span>
                          )}
                          {!lead.email_opt_out && lead.email_suppressed && (
                            <span
                              className="text-[9px] font-mono text-orange-700 dark:text-orange-300"
                              data-testid={`lead-email-status-${lead.id}`}
                            >
                              Suppressed
                            </span>
                          )}
                        </div>
                      )}
                    </TableCell>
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
                      <TableCell colSpan={12} className="p-0">
                        <div
                          id={`lead-detail-${lead.id}`}
                          role="region"
                          aria-label={`Details for ${lead.name}`}
                          className="expand-content sticky left-0 bg-secondary/50 border-t px-3 sm:px-6 py-4 w-[calc(100vw-2.5rem)] max-w-[calc(100vw-2.5rem)] lg:w-[calc(100vw-340px)] lg:max-w-[calc(100vw-340px)]"
                        >
                          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
                            {/* Score breakdown */}
                            <div>
                              <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-2">Lead Score Breakdown</h3>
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
                                <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-1.5 flex items-center gap-1"><StickyNote size={11} />Notes</h3>
                                {editingNotes?.leadId === lead.id ? (
                                  <div className="space-y-1.5">
                                    <Textarea
                                      value={editingNotes.notes}
                                      onChange={(e) => setEditingNotes({ ...editingNotes, notes: e.target.value })}
                                      className="text-xs h-16 resize-none"
                                      placeholder="Add call notes, follow-up dates, deal details..."
                                      aria-label="Lead notes"
                                      data-testid="lead-notes-textarea"
                                      onClick={(e) => e.stopPropagation()}
                                    />
                                    <div className="flex gap-1">
                                      <Button type="button" size="sm" className="h-6 text-[10px]" onClick={(e) => { e.stopPropagation(); saveNotes(lead.id, editingNotes.notes); }} data-testid="save-notes-btn">Save</Button>
                                      <Button type="button" size="sm" variant="ghost" className="h-6 text-[10px]" onClick={(e) => { e.stopPropagation(); setEditingNotes(null); }}>Cancel</Button>
                                    </div>
                                  </div>
                                ) : (
                                  <button
                                    type="button"
                                    className="w-full text-left text-xs text-muted-foreground cursor-pointer hover:bg-muted/50 p-1.5 border border-dashed border-border min-h-[32px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                                    onClick={(e) => { e.stopPropagation(); setEditingNotes({ leadId: lead.id, notes: lead.pipeline_notes || "" }); }}
                                    data-testid="edit-notes-trigger"
                                  >
                                    {lead.pipeline_notes || "Click to add notes..."}
                                  </button>
                                )}
                              </div>
                              {/* Outreach button */}
                              <div className="mt-3">
                                {(lead.email_opt_out || lead.email_suppressed) && (
                                  <div className="mb-1.5 flex flex-wrap items-center gap-1">
                                    {lead.email_opt_out && (
                                      <span
                                        className="inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300"
                                        data-testid="email-optout-badge"
                                      >
                                        <MailX size={10} />
                                        Opted out
                                        {lead.email_opt_out_reason
                                          ? ` · ${String(lead.email_opt_out_reason).replace(/_/g, " ")}`
                                          : ""}
                                      </span>
                                    )}
                                    {lead.email_suppressed && (
                                      <span
                                        className="inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-orange-500/40 bg-orange-500/10 text-orange-700 dark:text-orange-300"
                                        data-testid="email-suppressed-badge"
                                      >
                                        <ShieldAlert size={10} />
                                        Suppressed
                                        {lead.email_suppressed_reason
                                          ? ` · ${String(lead.email_suppressed_reason).replace(/_/g, " ")}`
                                          : ""}
                                      </span>
                                    )}
                                  </div>
                                )}
                                <Button
                                  type="button"
                                  size="sm"
                                  className="h-7 text-xs"
                                  onClick={(e) => openOutreachDialog(lead, e)}
                                  disabled={
                                    (!lead.email && lead.email_status !== "found") ||
                                    Boolean(sendBlockReason)
                                  }
                                  title={sendBlockReason || undefined}
                                  data-testid="send-outreach-btn"
                                >
                                  <Send size={12} className="mr-1.5" />
                                  {lead.email ? "Send Outreach Email" : "No email - extract first"}
                                </Button>
                                {sendBlockReason && (
                                  <p
                                    className="mt-1 text-[10px] font-mono text-rose-700 dark:text-rose-300 flex items-start gap-1"
                                    data-testid="send-blocked-reason"
                                  >
                                    <ShieldOff size={11} className="mt-0.5 shrink-0" />
                                    <span>{sendBlockReason}</span>
                                  </p>
                                )}
                              </div>
                              {/* Email Tracking */}
                              {lead.email_tracking && (
                                <div className="mt-3">
                                  <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-1.5 flex items-center gap-1"><MailCheck size={11} />Email Tracking</h3>
                                  <EmailTracker tracking={lead.email_tracking} />
                                </div>
                              )}

                              {/* Owner Info Panel */}
                              <OwnerPanel owner={lead.owner_info} />

                              {/* Human owner review, evidence, opt-out & history */}
                              <OwnerReviewSection
                                lead={lead}
                                config={config}
                                onLeadRefresh={onLeadRefresh}
                              />
                            </div>
                            {/* Sales Intel */}
                            <div className="lg:col-span-2">
                              <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-2 flex items-center gap-1.5"><Lightbulb size={12} />Sales Intelligence</h3>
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
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 border-t bg-background" data-testid="pagination-bar">
          <span className="text-[11px] text-muted-foreground font-mono whitespace-nowrap">
            {startIdx + 1}-{Math.min(startIdx + perPage, sorted.length)} of {sorted.length}
          </span>

          <div className="flex flex-wrap items-center gap-1">
            <Button type="button" variant="ghost" size="sm" className="h-9 w-9 lg:h-7 lg:w-7 p-0" disabled={safePage <= 1} onClick={() => setPage(1)} data-testid="page-first" aria-label="First page" title="First page">
              <ChevronsLeft size={14} />
            </Button>
            <Button type="button" variant="ghost" size="sm" className="h-9 w-9 lg:h-7 lg:w-7 p-0" disabled={safePage <= 1} onClick={() => setPage(safePage - 1)} data-testid="page-prev" aria-label="Previous page" title="Previous page">
              <PageLeft size={14} />
            </Button>

            {Array.from({ length: Math.min(totalPages, 5) }, (_, i) => {
              let p;
              if (totalPages <= 5) p = i + 1;
              else if (safePage <= 3) p = i + 1;
              else if (safePage >= totalPages - 2) p = totalPages - 4 + i;
              else p = safePage - 2 + i;
              return (
                <Button
                  type="button"
                  key={p}
                  variant={p === safePage ? "default" : "ghost"}
                  size="sm"
                  className="h-9 w-9 lg:h-7 lg:w-7 p-0 text-xs font-mono"
                  onClick={() => setPage(p)}
                  data-testid={`page-${p}`}
                  aria-label={`Page ${p}`}
                  aria-current={p === safePage ? "page" : undefined}
                >
                  {p}
                </Button>
              );
            })}

            <Button type="button" variant="ghost" size="sm" className="h-9 w-9 lg:h-7 lg:w-7 p-0" disabled={safePage >= totalPages} onClick={() => setPage(safePage + 1)} data-testid="page-next" aria-label="Next page" title="Next page">
              <PageRight size={14} />
            </Button>
            <Button type="button" variant="ghost" size="sm" className="h-9 w-9 lg:h-7 lg:w-7 p-0" disabled={safePage >= totalPages} onClick={() => setPage(totalPages)} data-testid="page-last" aria-label="Last page" title="Last page">
              <ChevronsRight size={14} />
            </Button>
          </div>

          <Select value={String(perPage)} onValueChange={(v) => { setPerPage(Number(v)); setPage(1); }}>
            <SelectTrigger className="h-9 lg:h-7 w-[90px] text-xs" data-testid="per-page-select" aria-label="Leads per page">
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
                <label htmlFor="outreach-email-to" className="text-xs font-medium text-muted-foreground mb-1 block">To</label>
                <Input
                  id="outreach-email-to"
                  value={emailDialog.recipientEmail}
                  onChange={(e) => setEmailDialog({ ...emailDialog, recipientEmail: e.target.value })}
                  placeholder="recipient@email.com"
                  className="h-8 text-sm font-mono"
                  data-testid="outreach-email-to"
                />
              </div>
              <div>
                <label htmlFor="outreach-email-subject" className="text-xs font-medium text-muted-foreground mb-1 block">Subject</label>
                <Input
                  id="outreach-email-subject"
                  value={emailDialog.subject}
                  onChange={(e) => setEmailDialog({ ...emailDialog, subject: e.target.value })}
                  className="h-8 text-sm"
                  data-testid="outreach-email-subject"
                />
              </div>
              <div>
                <label htmlFor="outreach-email-body" className="text-xs font-medium text-muted-foreground mb-1 block">Body (HTML)</label>
                <Textarea
                  id="outreach-email-body"
                  value={emailDialog.bodyHtml}
                  onChange={(e) => setEmailDialog({ ...emailDialog, bodyHtml: e.target.value })}
                  className="text-xs h-40 resize-y font-mono"
                  data-testid="outreach-email-body"
                />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setEmailDialog(null)} className="text-sm h-8">Cancel</Button>
            <Button type="button" onClick={sendOutreach} disabled={emailSending} className="text-sm h-8" data-testid="send-email-btn">
              {emailSending ? <Loader2 size={14} className="animate-spin mr-1.5" /> : <Send size={14} className="mr-1.5" />}
              {emailSending ? "Sending..." : "Send Email"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Export Filtered Leads Dialog */}
      <Dialog
        open={exportDialogOpen}
        onOpenChange={(next) => {
          if (exportingFiltered) return;
          setExportDialogOpen(next);
          if (!next) setExportError("");
        }}
      >
        <DialogContent className="max-w-md" data-testid="export-filtered-dialog">
          <DialogHeader>
            <DialogTitle className="font-heading flex items-center gap-2">
              <Download size={16} /> Export Filtered Leads
            </DialogTitle>
            <DialogDescription>
              Download a CSV of the {filtered.length} lead{filtered.length === 1 ? "" : "s"}{" "}
              matching the current search, filters and sort. Cell values are
              formula-safe and UTF-8 encoded.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-1 text-xs">
            <div className="rounded-sm border bg-muted/30 px-2.5 py-2 space-y-1 text-[11px] font-mono">
              <div className="flex justify-between gap-3">
                <span className="text-muted-foreground">Search</span>
                <span className="truncate">{searchText.trim() || "—"}</span>
              </div>
              <div className="flex justify-between gap-3">
                <span className="text-muted-foreground">Filters</span>
                <span className="truncate">
                  score {scoreFilter} · email {emailFilter} · site {siteFilter} ·
                  pipeline {statusFilter}
                </span>
              </div>
              <div className="flex justify-between gap-3">
                <span className="text-muted-foreground">Sort</span>
                <span>
                  {sortField} {sortDir}
                </span>
              </div>
              <div className="flex justify-between gap-3">
                <span className="text-muted-foreground">Rows</span>
                <span>{filtered.length}</span>
              </div>
            </div>

            <label
              className={`flex items-start gap-2 ${
                currentJobId ? "cursor-pointer" : "opacity-80"
              }`}
            >
              <input
                type="checkbox"
                className="mt-0.5 h-3.5 w-3.5 accent-primary cursor-pointer"
                checked={!currentJobId || exportAllJobs}
                disabled={!currentJobId || exportingFiltered}
                onChange={(e) => setExportAllJobs(e.target.checked)}
                data-testid="export-all-jobs-checkbox"
              />
              <span className="text-xs">
                Export matching leads from all jobs
                <span className="block text-[11px] text-muted-foreground mt-0.5">
                  {currentJobId
                    ? "Ignores the current job scope; the search and filters above still apply."
                    : "No job is selected, so leads from all jobs are included."}
                </span>
              </span>
            </label>

            <p className="text-[10px] text-muted-foreground leading-relaxed">
              Opt-out and suppression flags remain in the exported CSV so the
              list stays consistent with compliance state.
            </p>

            {exportError && (
              <div
                className="rounded-sm border border-destructive/40 bg-destructive/10 px-2.5 py-2 text-xs text-destructive-foreground flex items-start gap-1.5"
                data-testid="export-error"
              >
                <AlertCircle size={13} className="mt-0.5 shrink-0" />
                <span>{exportError}</span>
              </div>
            )}
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              className="h-8 text-xs"
              disabled={exportingFiltered}
              onClick={() => {
                setExportDialogOpen(false);
                setExportError("");
              }}
            >
              Cancel
            </Button>
            <Button
              type="button"
              className="h-8 text-xs"
              disabled={exportingFiltered || filtered.length === 0}
              onClick={confirmExportFiltered}
              data-testid="export-filtered-confirm-btn"
            >
              {exportingFiltered ? (
                <Loader2 size={13} className="mr-1.5 animate-spin" />
              ) : (
                <Download size={13} className="mr-1.5" />
              )}
              {exportingFiltered
                ? "Exporting..."
                : `Export ${filtered.length} Lead${filtered.length === 1 ? "" : "s"}`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Cross-Check / Lookup Dialog */}
      <CrossCheckDialog
        open={crossCheckOpen}
        onOpenChange={setCrossCheckOpen}
        currentJobId={currentJobId}
        currentJob={currentJobForCrossCheck}
        returnFocusRef={crossCheckTriggerRef}
      />
    </div>
  );
}
