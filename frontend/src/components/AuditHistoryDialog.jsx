import React, { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import { History, Loader2, RefreshCw, AlertCircle, Search } from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import AuditEventRow from "@/components/AuditEventRow";
import { API, AUDIT_ACTION_FILTER_OPTIONS, errorDetail } from "@/lib/api";

const PAGE_SIZE = 50;

/** Global / job-scoped audit log with action filtering and incremental paging. */
export default function AuditHistoryDialog({
  open,
  onOpenChange,
  currentJobId,
  currentJob,
  returnFocusRef,
}) {
  const [scope, setScope] = useState(currentJobId ? "current" : "all");
  const [action, setAction] = useState("all");
  const [customAction, setCustomAction] = useState("");
  const [appliedCustom, setAppliedCustom] = useState("");
  const [events, setEvents] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);
  const requestIdRef = useRef(0);

  const refresh = useCallback(() => setRefreshTick((t) => t + 1), []);

  useEffect(() => {
    if (open) {
      setScope(currentJobId ? "current" : "all");
      setAction("all");
      setCustomAction("");
      setAppliedCustom("");
    }
  }, [open, currentJobId]);

  // Debounce the free-text exact-action filter.
  useEffect(() => {
    const trimmed = customAction.trim();
    if (trimmed === appliedCustom) return undefined;
    const timer = setTimeout(() => setAppliedCustom(trimmed), 350);
    return () => clearTimeout(timer);
  }, [customAction, appliedCustom]);

  const effectiveAction = appliedCustom || (action !== "all" ? action : "");
  const scopedJobId = scope === "current" && currentJobId ? currentJobId : null;

  useEffect(() => {
    if (!open) return undefined;
    const controller = new AbortController();
    const requestId = ++requestIdRef.current;
    setLoading(true);
    setError("");
    const params = { limit: PAGE_SIZE, skip: 0 };
    if (scopedJobId) params.job_id = scopedJobId;
    if (effectiveAction) params.action = effectiveAction;
    axios
      .get(`${API}/audit`, { params, signal: controller.signal })
      .then((res) => {
        if (requestId !== requestIdRef.current) return;
        const data = res.data || {};
        setEvents(Array.isArray(data.events) ? data.events : []);
        setTotal(Number(data.total) || 0);
        setLoading(false);
      })
      .catch((e) => {
        if (axios.isCancel?.(e) || e?.code === "ERR_CANCELED" || e?.name === "CanceledError") return;
        if (requestId !== requestIdRef.current) return;
        setError(errorDetail(e, "Failed to load audit events"));
        setEvents([]);
        setTotal(0);
        setLoading(false);
      });
    return () => controller.abort();
  }, [open, scopedJobId, effectiveAction, refreshTick]);

  const loadMore = async () => {
    if (loadingMore || loading || events.length >= total) return;
    const requestId = requestIdRef.current;
    setLoadingMore(true);
    setError("");
    const params = { limit: PAGE_SIZE, skip: events.length };
    if (scopedJobId) params.job_id = scopedJobId;
    if (effectiveAction) params.action = effectiveAction;
    try {
      const res = await axios.get(`${API}/audit`, { params });
      if (requestId !== requestIdRef.current) return;
      const data = res.data || {};
      const next = Array.isArray(data.events) ? data.events : [];
      setEvents((prev) => {
        const seen = new Set(prev.map((event) => event.id));
        return [...prev, ...next.filter((event) => !seen.has(event.id))];
      });
      setTotal(Number(data.total) || 0);
    } catch (e) {
      if (requestId === requestIdRef.current) {
        setError(errorDetail(e, "Failed to load more audit events"));
      }
    }
    setLoadingMore(false);
  };

  const filtersActive = scope === "all" || action !== "all" || Boolean(customAction.trim());
  const hasMore = events.length < total;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-testid="audit-dialog"
        className="max-w-4xl max-h-[88vh] flex flex-col"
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
            <History size={18} /> Audit History
            <span className="text-sm font-mono font-normal text-muted-foreground">({total})</span>
          </DialogTitle>
          <DialogDescription className="text-xs">
            Newest-first record of owner review decisions, job cancellations and retries, exports, merges, opt-outs, review syncs, and background tasks. Sensitive values are masked in event details.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center gap-2">
          <Select value={scope} onValueChange={setScope}>
            <SelectTrigger data-testid="audit-job-filter" className="h-7 w-auto min-w-[150px] max-w-[320px] text-xs font-body">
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

          <Select
            value={action}
            onValueChange={(value) => {
              setAction(value);
              setCustomAction("");
              setAppliedCustom("");
            }}
          >
            <SelectTrigger data-testid="audit-action-filter" className="h-7 w-auto min-w-[170px] max-w-[240px] text-xs font-body">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {AUDIT_ACTION_FILTER_OPTIONS.map((option) => (
                <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>
              ))}
            </SelectContent>
          </Select>

          <div className="relative">
            <Search size={11} className="absolute left-2 top-1/2 -translate-y-1/2 text-muted-foreground" />
            <Input
              data-testid="audit-action-input"
              value={customAction}
              onChange={(e) => setCustomAction(e.target.value)}
              placeholder="or exact action…"
              aria-label="Exact audit action filter"
              className="h-7 w-[180px] pl-6 text-[11px] font-mono"
            />
          </div>

          <span className="flex-1" />

          <Button
            type="button"
            variant="outline"
            size="sm"
            data-testid="audit-refresh-btn"
            onClick={refresh}
            disabled={loading}
            className="h-7 text-xs font-body rounded-sm"
          >
            <RefreshCw size={12} className={`mr-1 ${loading ? "animate-spin" : ""}`} /> Refresh
          </Button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono text-muted-foreground">
          <span data-testid="audit-total">
            Showing {events.length} of {total} event(s)
            {effectiveAction ? ` · action: ${effectiveAction}` : ""}
          </span>
          {filtersActive && (
            <button
              type="button"
              data-testid="audit-clear-filters"
              onClick={() => {
                setScope(currentJobId ? "current" : "all");
                setAction("all");
                setCustomAction("");
                setAppliedCustom("");
              }}
              className="text-primary hover:underline font-body text-[11px]"
            >
              Reset filters
            </button>
          )}
        </div>

        <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 space-y-1.5" data-testid="audit-list">
          {loading && events.length === 0 && (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground font-body" data-testid="audit-loading">
              <Loader2 size={16} className="animate-spin" /> Loading audit events...
            </div>
          )}
          {!loading && error && events.length === 0 && (
            <div
              data-testid="audit-error"
              className="rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-3 text-sm text-destructive font-body flex items-center justify-between gap-2"
            >
              <span className="flex items-center gap-1.5"><AlertCircle size={14} /> {error}</span>
              <Button type="button" variant="outline" size="sm" className="h-7 text-xs" onClick={refresh}>Retry</Button>
            </div>
          )}
          {!loading && !error && events.length === 0 && (
            <div
              data-testid="audit-empty"
              className="rounded-sm border border-dashed px-4 py-12 text-center font-body"
            >
              <History size={22} className="mx-auto text-muted-foreground mb-2" />
              <p className="text-sm font-medium">No audit events found</p>
              <p className="text-xs text-muted-foreground mt-1">
                {filtersActive
                  ? "No events match these filters. Try widening the job scope or resetting the action filter."
                  : "Audit events will appear here as review decisions, job actions, exports, merges, and opt-outs happen."}
              </p>
            </div>
          )}

          {events.map((event, idx) => (
            <AuditEventRow key={event.id || idx} event={event} />
          ))}

          {error && events.length > 0 && (
            <p className="text-[11px] font-body text-destructive flex items-center gap-1" data-testid="audit-load-more-error">
              <AlertCircle size={12} /> {error}
            </p>
          )}

          {hasMore && (
            <div className="flex justify-center pt-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="audit-load-more-btn"
                onClick={loadMore}
                disabled={loadingMore || loading}
                className="h-7 text-xs font-body rounded-sm"
              >
                {loadingMore ? <Loader2 size={12} className="mr-1.5 animate-spin" /> : null}
                {loadingMore ? "Loading..." : `Load more (${total - events.length} remaining)`}
              </Button>
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
