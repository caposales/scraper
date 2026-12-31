import React, { useCallback, useEffect, useState } from "react";
import axios from "axios";
import {
  ShieldOff, Loader2, RefreshCw, AlertCircle, MailX, Info,
} from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { API, errorDetail, formatDateTime } from "@/lib/api";

const REASON_STYLES = {
  manual: "border-rose-500/40 bg-rose-500/10 text-rose-200",
  unsubscribe: "border-amber-500/40 bg-amber-500/10 text-amber-200",
  unsubscribed: "border-amber-500/40 bg-amber-500/10 text-amber-200",
  bounced: "border-orange-500/40 bg-orange-500/10 text-orange-200",
  hard_bounce: "border-orange-500/40 bg-orange-500/10 text-orange-200",
  complained: "border-red-500/40 bg-red-500/10 text-red-200",
  complaint: "border-red-500/40 bg-red-500/10 text-red-200",
};

const reasonLabel = (value) =>
  String(value || "manual").replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

const shortId = (value) => {
  const text = String(value || "");
  if (!text) return "—";
  return text.length > 14 ? `${text.slice(0, 8)}…${text.slice(-4)}` : text;
};

/**
 * Address-level email suppression list. The backend only ever returns masked
 * addresses here, so raw emails are never displayed.
 */
export default function SuppressionsDialog({
  open,
  onOpenChange,
  returnFocusRef,
  onRefreshConfig,
}) {
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [limit, setLimit] = useState(100);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError("");
    try {
      const res = await axios.get(`${API}/outreach/suppressions`, {
        params: { limit: 100 },
        signal,
      });
      if (signal?.aborted) return;
      setItems(Array.isArray(res.data?.items) ? res.data.items : []);
      setTotal(Number(res.data?.total ?? 0));
      setLimit(Number(res.data?.limit ?? 100));
    } catch (e) {
      if (signal?.aborted || axios.isCancel?.(e)) return;
      setError(errorDetail(e, "Failed to load suppression list"));
      setItems([]);
      setTotal(0);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return undefined;
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [open, refreshTick, load]);

  useEffect(() => {
    if (!open) {
      setItems([]);
      setTotal(0);
      setError("");
    }
  }, [open]);

  const onGivenOpenChange = (next) => {
    if (!next) {
      // Return focus to whatever opened the dialog.
      setTimeout(() => returnFocusRef?.current?.focus?.(), 0);
    }
    onOpenChange?.(next);
  };

  const handleRefresh = () => {
    setRefreshTick((n) => n + 1);
    onRefreshConfig?.();
  };

  const shown = items.slice(0, 200);

  return (
    <Dialog open={open} onOpenChange={onGivenOpenChange}>
      <DialogContent
        className="max-w-5xl w-[96vw] max-h-[88vh] flex flex-col"
        data-testid="suppressions-dialog"
      >
        <DialogHeader className="pr-8">
          <DialogTitle className="flex items-center gap-2 font-heading text-lg tracking-tight">
            <ShieldOff size={18} className="text-rose-400" />
            Email Suppressions
          </DialogTitle>
          <DialogDescription className="text-xs">
            Addresses that will never receive outreach emails. Only masked
            addresses are shown.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="suppressions-summary">
            <span className="font-mono text-[11px] px-2 py-1 rounded-sm border bg-muted/40">
              {total} suppressed
            </span>
            {total > shown.length && (
              <span className="text-muted-foreground inline-flex items-center gap-1">
                <Info size={12} /> showing newest {shown.length}
              </span>
            )}
            {limit > shown.length && total > shown.length && (
              <span className="text-muted-foreground">(limit {limit})</span>
            )}
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={handleRefresh}
            disabled={loading}
            data-testid="suppressions-refresh-btn"
            className="h-8 text-xs font-body"
          >
            {loading ? (
              <Loader2 size={13} className="mr-1.5 animate-spin" />
            ) : (
              <RefreshCw size={13} className="mr-1.5" />
            )}
            Refresh
          </Button>
        </div>

        <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 border-t">
          {loading && !shown.length && (
            <div
              className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground"
              data-testid="suppressions-loading"
            >
              <Loader2 size={16} className="animate-spin" /> Loading suppressions...
            </div>
          )}

          {!loading && error && (
            <div
              className="my-4 rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-3 text-sm text-destructive-foreground flex flex-wrap items-center justify-between gap-2"
              data-testid="suppressions-error"
            >
              <span className="inline-flex items-start gap-2">
                <AlertCircle size={15} className="mt-0.5 shrink-0" />
                {error}
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 text-xs font-body"
                onClick={handleRefresh}
              >
                Retry
              </Button>
            </div>
          )}

          {!loading && !error && shown.length === 0 && (
            <div
              className="flex flex-col items-center justify-center gap-2 py-12 text-center"
              data-testid="suppressions-empty"
            >
              <MailX size={26} className="text-muted-foreground/60" />
              <p className="text-sm font-medium">No suppressed addresses yet</p>
              <p className="text-xs text-muted-foreground max-w-sm">
                Opt-outs, unsubscribes, bounces and complaints will appear here.
              </p>
            </div>
          )}

          {shown.length > 0 && (
            <div className="overflow-x-auto py-3">
              <table className="w-full text-xs border-collapse" data-testid="suppressions-table">
                <thead>
                  <tr className="text-left text-[10px] uppercase tracking-wider text-muted-foreground border-b">
                    <th className="py-2 pr-3 font-semibold">Address</th>
                    <th className="py-2 pr-3 font-semibold">Reason</th>
                    <th className="py-2 pr-3 font-semibold">Source</th>
                    <th className="py-2 pr-3 font-semibold">Lead / Job</th>
                    <th className="py-2 pr-3 font-semibold">First seen</th>
                    <th className="py-2 pr-3 font-semibold">Last seen</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((item, idx) => {
                    const reason = item.reason || "manual";
                    const lastReason = item.last_reason || reason;
                    const reasonTone = REASON_STYLES[String(reason).toLowerCase()] ||
                      "border-slate-500/40 bg-slate-500/10 text-slate-200";
                    return (
                      <tr
                        key={`${item.email_masked || "row"}-${item.created_at || idx}-${idx}`}
                        className="border-b border-border/50 align-top"
                        data-testid={`suppression-row-${idx}`}
                      >
                        <td className="py-2 pr-3 font-mono text-[11px] whitespace-nowrap">
                          {item.email_masked || "•••"}
                        </td>
                        <td className="py-2 pr-3">
                          <div className="flex flex-wrap items-center gap-1">
                            <span
                              className={`inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm ${reasonTone}`}
                            >
                              {reasonLabel(reason)}
                            </span>
                            {lastReason && lastReason !== reason && (
                              <span
                                className="text-[10px] text-muted-foreground"
                                title="Most recent reason"
                              >
                                last: {reasonLabel(lastReason)}
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="py-2 pr-3 text-[11px] text-muted-foreground whitespace-nowrap">
                          {item.source ? reasonLabel(item.source) : "—"}
                        </td>
                        <td className="py-2 pr-3 text-[10px] font-mono text-muted-foreground">
                          <div title={item.lead_id || ""}>lead: {shortId(item.lead_id)}</div>
                          <div title={item.job_id || ""}>job: {shortId(item.job_id)}</div>
                        </td>
                        <td className="py-2 pr-3 text-[11px] whitespace-nowrap text-muted-foreground">
                          {formatDateTime(item.created_at)}
                        </td>
                        <td className="py-2 pr-3 text-[11px] whitespace-nowrap text-muted-foreground">
                          {formatDateTime(item.last_seen_at || item.updated_at || item.created_at)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
