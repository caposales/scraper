import React, { useCallback, useEffect, useState } from "react";
import axios from "axios";
import { History, Loader2, RefreshCw, AlertCircle } from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import AuditEventRow from "@/components/AuditEventRow";
import { API, errorDetail } from "@/lib/api";

/** Audit trail for a single lead (owner reviews, opt-outs, merges, exports…). */
export default function LeadHistoryDialog({ open, onOpenChange, lead, returnFocusRef }) {
  const [events, setEvents] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const leadId = lead?.id;

  const load = useCallback(async () => {
    if (!leadId) return;
    setLoading(true);
    setError("");
    try {
      const res = await axios.get(`${API}/leads/${leadId}/history`, {
        params: { limit: 100 },
      });
      setEvents(res.data?.events || []);
      setTotal(res.data?.total ?? (res.data?.events || []).length);
    } catch (e) {
      setError(errorDetail(e, "Failed to load lead history"));
      setEvents([]);
      setTotal(0);
    }
    setLoading(false);
  }, [leadId]);

  useEffect(() => {
    if (open && leadId) load();
    if (!open) {
      setEvents([]);
      setTotal(0);
      setError("");
    }
  }, [open, leadId, load]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-testid="lead-history-dialog"
        className="max-w-3xl max-h-[85vh] flex flex-col"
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
            <History size={18} /> Lead History
            <span className="text-sm font-mono font-normal text-muted-foreground">({total})</span>
          </DialogTitle>
          <DialogDescription className="text-xs">
            Audit trail for {lead?.name || "this lead"}
            {lead?.address ? ` — ${lead.address}` : ""}. Newest events first; sensitive values are masked.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] font-mono text-muted-foreground">
            {lead?.job_id ? `Job ${String(lead.job_id).slice(0, 12)}` : ""}
          </span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 text-xs font-body"
            data-testid="lead-history-refresh-btn"
            onClick={load}
            disabled={loading || !leadId}
          >
            <RefreshCw size={12} className={`mr-1 ${loading ? "animate-spin" : ""}`} /> Refresh
          </Button>
        </div>

        <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 space-y-1.5" data-testid="lead-history-list">
          {loading && events.length === 0 && (
            <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground font-body" data-testid="lead-history-loading">
              <Loader2 size={16} className="animate-spin" /> Loading history...
            </div>
          )}
          {!loading && error && (
            <div className="rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-3 text-sm text-destructive font-body flex items-center justify-between gap-2" data-testid="lead-history-error">
              <span className="flex items-center gap-1.5"><AlertCircle size={14} /> {error}</span>
              <Button type="button" variant="outline" size="sm" className="h-7 text-xs" onClick={load}>Retry</Button>
            </div>
          )}
          {!loading && !error && events.length === 0 && (
            <div className="rounded-sm border border-dashed px-4 py-10 text-center text-sm text-muted-foreground font-body" data-testid="lead-history-empty">
              No audit events recorded for this lead yet.
            </div>
          )}
          {events.map((event, idx) => (
            <AuditEventRow key={event.id || idx} event={event} />
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
