import React, { useEffect, useState } from "react";
import axios from "axios";
import { toast } from "sonner";
import {
  CheckCircle2, XCircle, Flag, RotateCcw, UserCheck, History, RefreshCw,
  Loader2, AlertCircle, ShieldOff, ShieldAlert, ExternalLink, Quote, MailX,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter,
} from "@/components/ui/dialog";
import OwnerOverrideDialog from "@/components/OwnerOverrideDialog";
import LeadHistoryDialog from "@/components/LeadHistoryDialog";
import {
  API, REVIEWER_NAME, OPT_OUT_REASON_OPTIONS, reviewStatusMeta, errorDetail,
  formatDateTime,
} from "@/lib/api";

const normalizeSnippets = (raw) => {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => {
      if (typeof item === "string") return { text: item, source: "", url: "" };
      if (!item || typeof item !== "object") return null;
      return {
        text: item.text || item.snippet || item.quote || "",
        source: item.source || "",
        url: item.url || item.evidence_url || "",
      };
    })
    .filter((item) => item && item.text);
};

/**
 * Human owner-review controls, evidence, review-provider sync, opt-out, and
 * per-lead history. Rendered inside each lead's expanded row.
 */
export default function OwnerReviewSection({ lead, config, onLeadRefresh }) {
  const [note, setNote] = useState("");
  const [busyAction, setBusyAction] = useState("");
  const [actionError, setActionError] = useState("");
  const [showOverride, setShowOverride] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const [showOptOut, setShowOptOut] = useState(false);
  const [optOutReason, setOptOutReason] = useState("manual");
  const [optOutNote, setOptOutNote] = useState("");
  const [optOutSaving, setOptOutSaving] = useState(false);
  const [optOutError, setOptOutError] = useState("");
  const [syncing, setSyncing] = useState(false);
  const historyBtnRef = React.useRef(null);
  const overrideBtnRef = React.useRef(null);

  const leadId = lead?.id;
  useEffect(() => {
    setNote("");
    setActionError("");
    setBusyAction("");
    setShowOverride(false);
    setShowHistory(false);
    setShowOptOut(false);
    setOptOutReason("manual");
    setOptOutNote("");
    setOptOutError("");
  }, [leadId]);

  if (!lead) return null;

  const review = lead.owner_review || {};
  const reviewStatus = review.status || "unreviewed";
  const statusMeta = reviewStatusMeta(reviewStatus);
  const owner = lead.owner_info || {};
  const override = review.override || {};
  const hasOwnerName = Boolean(owner.owner_name);
  const isOverride =
    reviewStatus === "overridden" ||
    Boolean(review.override) ||
    owner.origin === "manual_override";
  const confidenceScore =
    typeof lead.confidence_score === "number" ? lead.confidence_score : Number(lead.confidence_score) || 0;
  const confidenceLabel = owner.confidence || override.confidence || "";
  const snippets = normalizeSnippets(lead.evidence_snippets);
  const isOptedOut = Boolean(lead.email_opt_out);
  const isSuppressed = Boolean(lead.email_suppressed);
  const optOutReasonText = lead.email_opt_out_reason || "";
  const suppressedReasonText = lead.email_suppressed_reason || "";
  const canOptOut = Boolean(lead.email) && !isOptedOut && !isSuppressed;
  const providerConfigured = Boolean(config?.review_provider_configured);
  const providerName = config?.review_provider_name || config?.review_provider_mode || "provider";
  const reviewsSyncedAt = lead.reviews_synced_at;
  const reviewsSource = lead.reviews_source;

  const runReviewAction = async (action) => {
    if (busyAction) return;
    if (action === "approve" && !hasOwnerName) {
      toast.error("An owner must be identified before this lead can be approved");
      return;
    }
    setBusyAction(action);
    setActionError("");
    try {
      await axios.patch(`${API}/leads/${leadId}/owner-review`, {
        action,
        note: note.trim(),
        reviewer: REVIEWER_NAME,
      });
      const labels = {
        approve: "Owner approved",
        reject: "Owner rejected — reverted to auto-detected owner",
        needs_review: "Marked as needing review",
        reset: "Owner review reset",
      };
      toast.success(labels[action] || "Owner review updated");
      setNote("");
      onLeadRefresh?.();
    } catch (e) {
      const message = errorDetail(e, "Failed to update owner review");
      setActionError(message);
      toast.error(message);
    }
    setBusyAction("");
  };

  const syncReviews = async () => {
    if (syncing) return;
    setSyncing(true);
    setActionError("");
    try {
      const res = await axios.post(`${API}/leads/${leadId}/reviews/sync`);
      const count = res.data?.reviews_synced ?? res.data?.review_count ?? 0;
      toast.success(`Reviews synced: ${count} from ${res.data?.provider || providerName}`);
      onLeadRefresh?.();
    } catch (e) {
      const message = errorDetail(e, "Failed to sync reviews");
      setActionError(message);
      toast.error(message);
    }
    setSyncing(false);
  };

  const openOptOut = () => {
    setOptOutReason("manual");
    setOptOutNote("");
    setOptOutError("");
    setShowOptOut(true);
  };

  const confirmOptOut = async () => {
    if (optOutSaving) return;
    setOptOutSaving(true);
    setOptOutError("");
    try {
      const res = await axios.post(`${API}/leads/${leadId}/opt-out`, {
        reason: optOutReason,
        note: optOutNote.trim(),
      });
      const masked = res.data?.suppression?.email_masked || res.data?.email_masked || "";
      if (res.data?.already_suppressed) {
        toast.success(`Email already suppressed${masked ? ` (${masked})` : ""} — opt-out recorded`);
      } else {
        toast.success(`Email opted out${masked ? ` (${masked})` : ""}`);
      }
      setShowOptOut(false);
      onLeadRefresh?.();
    } catch (e) {
      const message = errorDetail(e, "Failed to opt out email");
      setOptOutError(message);
      toast.error(message);
    }
    setOptOutSaving(false);
  };

  return (
    <div className="space-y-3 border-t pt-3" data-testid="owner-review-section">
      {/* Review state */}
      <div>
        <div className="flex flex-wrap items-center justify-between gap-1.5 mb-1.5">
          <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1">
            <CheckCircle2 size={12} /> Owner Review
          </h3>
          <button
            type="button"
            ref={historyBtnRef}
            data-testid="lead-history-btn"
            onClick={() => setShowHistory(true)}
            className="inline-flex items-center gap-1 text-[10px] font-mono uppercase tracking-wide text-muted-foreground hover:text-foreground transition-colors"
          >
            <History size={11} /> History
          </button>
        </div>

        <div className="rounded-sm border bg-background p-2.5 space-y-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span
              data-testid="review-status-badge"
              className={`inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm ${statusMeta.className}`}
            >
              {statusMeta.label}
            </span>
            {(hasOwnerName || confidenceScore > 0) && (
              <span
                data-testid="review-confidence"
                className="inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-border bg-muted/40 text-foreground"
                title="Owner confidence score (0–100)"
              >
                Confidence {confidenceScore}/100{confidenceLabel ? ` · ${confidenceLabel}` : ""}
              </span>
            )}
            {isOverride && (
              <span
                data-testid="review-override-badge"
                className="inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-400"
              >
                <UserCheck size={10} /> Manual override
              </span>
            )}
          </div>

          {review.note && (
            <p className="text-[11px] font-body text-foreground/90 border-l-2 border-muted pl-2 whitespace-pre-wrap break-words">
              {review.note}
            </p>
          )}
          {(review.reviewer || review.reviewed_at) && (
            <p className="text-[10px] font-mono text-muted-foreground">
              {review.reviewer ? `Reviewed by ${review.reviewer}` : "Reviewed"}
              {review.reviewed_at ? ` · ${formatDateTime(review.reviewed_at)}` : ""}
            </p>
          )}

          {snippets.length > 0 && (
            <div className="space-y-1" data-testid="review-evidence">
              <p className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground flex items-center gap-1">
                <Quote size={10} /> Evidence snippets
              </p>
              {snippets.map((snippet, idx) => (
                <div key={idx} className="rounded-sm bg-muted/40 px-2 py-1 text-[10px] font-body leading-snug">
                  <span className="break-words">&ldquo;{snippet.text}&rdquo;</span>
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5 mt-0.5 text-[9px] font-mono text-muted-foreground">
                    {snippet.source && <span>{snippet.source}</span>}
                    {snippet.url && /^https?:\/\//i.test(snippet.url) && (
                      <a
                        href={snippet.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-0.5 text-primary hover:underline"
                      >
                        source <ExternalLink size={9} />
                      </a>
                    )}
                  </span>
                </div>
              ))}
            </div>
          )}

          {/* Note + decision buttons */}
          <div className="space-y-1.5">
            <Input
              data-testid={`review-note-input-${lead.id}`}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Optional review note (saved with your decision)"
              maxLength={2000}
              className="h-7 text-[11px] font-body"
              aria-label="Owner review note"
            />
            <div className="flex flex-wrap items-center gap-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="review-approve-btn"
                disabled={!hasOwnerName || Boolean(busyAction)}
                title={hasOwnerName ? "Approve the identified owner" : "An owner must be identified before approval"}
                onClick={() => runReviewAction("approve")}
                className="h-6 px-1.5 text-[10px] font-body rounded-sm border-emerald-500/40 text-emerald-700 dark:text-emerald-400 hover:bg-emerald-500/10"
              >
                {busyAction === "approve" ? <Loader2 size={11} className="mr-1 animate-spin" /> : <CheckCircle2 size={11} className="mr-1" />}
                Approve
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="review-reject-btn"
                disabled={Boolean(busyAction)}
                title="Reject this owner and revert to the auto-detected owner"
                onClick={() => runReviewAction("reject")}
                className="h-6 px-1.5 text-[10px] font-body rounded-sm border-rose-500/40 text-rose-700 dark:text-rose-400 hover:bg-rose-500/10"
              >
                {busyAction === "reject" ? <Loader2 size={11} className="mr-1 animate-spin" /> : <XCircle size={11} className="mr-1" />}
                Reject
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="review-needs-review-btn"
                disabled={Boolean(busyAction)}
                title="Flag this lead for human review"
                onClick={() => runReviewAction("needs_review")}
                className="h-6 px-1.5 text-[10px] font-body rounded-sm border-amber-500/40 text-amber-700 dark:text-amber-400 hover:bg-amber-500/10"
              >
                {busyAction === "needs_review" ? <Loader2 size={11} className="mr-1 animate-spin" /> : <Flag size={11} className="mr-1" />}
                Needs review
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="review-reset-btn"
                disabled={Boolean(busyAction)}
                title="Reset the review decision"
                onClick={() => runReviewAction("reset")}
                className="h-6 px-1.5 text-[10px] font-body rounded-sm"
              >
                {busyAction === "reset" ? <Loader2 size={11} className="mr-1 animate-spin" /> : <RotateCcw size={11} className="mr-1" />}
                Reset
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                ref={overrideBtnRef}
                data-testid="review-override-btn"
                disabled={Boolean(busyAction)}
                title="Manually set a verified owner"
                onClick={() => setShowOverride(true)}
                className="h-6 px-1.5 text-[10px] font-body rounded-sm border-violet-500/40 text-violet-700 dark:text-violet-400 hover:bg-violet-500/10"
              >
                <UserCheck size={11} className="mr-1" />
                Manual override
              </Button>
            </div>
            {actionError && (
              <p className="text-[10px] font-body text-destructive flex items-start gap-1" data-testid="review-action-error">
                <AlertCircle size={11} className="mt-0.5 shrink-0" /> {actionError}
              </p>
            )}
          </div>
        </div>
      </div>

      {/* Review provider sync */}
      <div>
        <div className="flex flex-wrap items-center justify-between gap-1.5 mb-1">
          <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1">
            <RefreshCw size={12} /> Reviews Sync
          </h3>
          {providerConfigured ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="sync-reviews-btn"
              onClick={syncReviews}
              disabled={syncing}
              className="h-6 px-1.5 text-[10px] font-body rounded-sm"
            >
              {syncing ? <Loader2 size={11} className="mr-1 animate-spin" /> : <RefreshCw size={11} className="mr-1" />}
              {syncing ? "Syncing..." : "Sync reviews"}
            </Button>
          ) : (
            <span
              data-testid="review-sync-unconfigured"
              className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground"
            >
              Not configured
            </span>
          )}
        </div>
        <div className="rounded-sm border bg-background px-2.5 py-2 text-[10px] font-body text-muted-foreground space-y-0.5">
          {reviewsSyncedAt || reviewsSource ? (
            <>
              <p>
                {reviewsSource ? <>Source: <span className="text-foreground font-medium">{reviewsSource}</span></> : "Synced reviews"}
                {lead.reviews_synced_count != null ? ` · ${lead.reviews_synced_count} synced` : ""}
                {lead.review_count != null ? ` · ${lead.review_count} total` : ""}
              </p>
              {reviewsSyncedAt && <p className="font-mono text-[9px]">Last synced {formatDateTime(reviewsSyncedAt)}</p>}
            </>
          ) : (
            <p>
              {config
                ? providerConfigured
                  ? `Sync live reviews from ${providerName} and rescore this lead.`
                  : "No review provider is configured on the backend. Set one up to sync reviews and refresh scores."
                : "Loading review provider settings..."}
            </p>
          )}
          {config && !providerConfigured && (
            <p className="text-[9px] font-mono text-amber-700 dark:text-amber-400">
              Review provider mode: {config.review_provider_mode || "none"}
            </p>
          )}
        </div>
      </div>

      {/* Email opt-out / suppression */}
      <div>
        <div className="flex flex-wrap items-center justify-between gap-1.5 mb-1">
          <h3 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1">
            <MailX size={12} /> Email Compliance
          </h3>
          {canOptOut && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="mark-optout-btn"
              onClick={openOptOut}
              className="h-6 px-1.5 text-[10px] font-body rounded-sm border-rose-500/40 text-rose-700 dark:text-rose-400 hover:bg-rose-500/10"
            >
              <ShieldOff size={11} className="mr-1" /> Opt out email
            </Button>
          )}
        </div>
        <div className="rounded-sm border bg-background px-2.5 py-2 text-[10px] font-body space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            {isOptedOut ? (
              <span
                data-testid="optout-badge"
                className="inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400"
              >
                <ShieldOff size={10} /> Opted out
              </span>
            ) : null}
            {isSuppressed ? (
              <span
                data-testid="suppressed-badge"
                className="inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
              >
                <ShieldAlert size={10} /> Suppressed
              </span>
            ) : null}
            {!isOptedOut && !isSuppressed && (
              <span className="text-muted-foreground">
                {lead.email
                  ? "Not opted out. Emails can be sent to this lead."
                  : "No email on file — nothing to opt out."}
              </span>
            )}
          </div>
          {isOptedOut && (
            <p className="text-[10px] text-muted-foreground">
              Email outreach disabled{optOutReasonText ? ` · reason: ${optOutReasonText}` : ""}.
            </p>
          )}
          {isSuppressed && (
            <p className="text-[10px] text-muted-foreground">
              Suppressed on the global do-not-contact list{suppressedReasonText ? ` · ${suppressedReasonText}` : ""}.
            </p>
          )}
        </div>
      </div>

      <OwnerOverrideDialog
        open={showOverride}
        onOpenChange={(next) => {
          setShowOverride(next);
          if (!next) overrideBtnRef.current?.focus?.();
        }}
        lead={lead}
        onSaved={() => onLeadRefresh?.()}
      />

      <LeadHistoryDialog
        open={showHistory}
        onOpenChange={setShowHistory}
        lead={lead}
        returnFocusRef={historyBtnRef}
      />

      <Dialog
        open={showOptOut}
        onOpenChange={(next) => { if (!optOutSaving) setShowOptOut(next); }}
      >
        <DialogContent data-testid="optout-dialog" className="max-w-md max-h-[85vh] flex flex-col">
          <DialogHeader>
            <DialogTitle className="font-heading flex items-center gap-2">
              <ShieldOff size={18} /> Opt Out Email
            </DialogTitle>
            <DialogDescription className="text-xs">
              Add {lead.email || "this lead"} to the global suppression list. All future outreach to this address will be blocked; existing tracking history is preserved.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 overflow-auto custom-scrollbar -mx-6 px-6">
            <div className="space-y-1">
              <label htmlFor="optout-reason-select" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Reason
              </label>
              <Select value={optOutReason} onValueChange={setOptOutReason}>
                <SelectTrigger id="optout-reason-select" data-testid="optout-reason-select" className="h-8 text-sm">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {OPT_OUT_REASON_OPTIONS.map((option) => (
                    <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <label htmlFor="optout-note" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Note
              </label>
              <Textarea
                id="optout-note"
                data-testid="optout-note"
                value={optOutNote}
                onChange={(e) => setOptOutNote(e.target.value)}
                placeholder="Optional context (e.g., 'Asked to stop emailing on 3/14 call')"
                className="min-h-[64px] text-sm"
                maxLength={2000}
              />
            </div>
            {optOutError && (
              <p className="text-[11px] font-body text-destructive flex items-start gap-1" data-testid="optout-error">
                <AlertCircle size={12} className="mt-0.5 shrink-0" /> {optOutError}
              </p>
            )}
          </div>
          <DialogFooter className="gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 text-sm"
              onClick={() => setShowOptOut(false)}
              disabled={optOutSaving}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              className="h-8 text-sm"
              data-testid="optout-confirm-btn"
              onClick={confirmOptOut}
              disabled={optOutSaving}
            >
              {optOutSaving ? <Loader2 size={14} className="mr-1.5 animate-spin" /> : <ShieldOff size={14} className="mr-1.5" />}
              {optOutSaving ? "Opting out..." : "Confirm Opt-Out"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
