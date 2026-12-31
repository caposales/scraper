import React, { useState } from "react";
import { ChevronDown, ChevronRight, User, Clock } from "lucide-react";
import {
  auditActionTone,
  AUDIT_TONE_CLASSES,
  formatDateTime,
} from "@/lib/api";

/**
 * Presentational row shared by the audit log and per-lead history dialogs.
 * Details are already masked by the backend; render them verbatim as JSON.
 */
export default function AuditEventRow({ event, testId }) {
  const [open, setOpen] = useState(false);
  const tone = auditActionTone(event.action || "");
  const details = event.details;
  const hasDetails =
    details != null &&
    !(typeof details === "object" && Object.keys(details).length === 0);

  return (
    <div
      className="border rounded-sm bg-background px-3 py-2"
      data-testid={testId || (event.id ? `audit-event-${event.id}` : undefined)}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span
              className={`inline-flex items-center text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm ${AUDIT_TONE_CLASSES[tone] || AUDIT_TONE_CLASSES.slate}`}
            >
              {event.action || "event"}
            </span>
            {event.entity_type && (
              <span className="text-[10px] font-mono text-muted-foreground">
                {event.entity_type}
                {event.entity_id ? `:${String(event.entity_id).slice(0, 12)}` : ""}
              </span>
            )}
          </div>
          <p className="text-xs font-body break-words">
            {event.summary || "(no summary)"}
          </p>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] font-mono text-muted-foreground">
            <span className="inline-flex items-center gap-1">
              <Clock size={10} /> {formatDateTime(event.created_at)}
            </span>
            {event.actor && (
              <span className="inline-flex items-center gap-1">
                <User size={10} /> {event.actor}
              </span>
            )}
            {event.job_id && <span>job {String(event.job_id).slice(0, 12)}</span>}
            {event.lead_id && <span>lead {String(event.lead_id).slice(0, 12)}</span>}
          </div>
        </div>
        {hasDetails && (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="inline-flex items-center gap-1 text-[10px] font-mono uppercase tracking-wide text-muted-foreground hover:text-foreground transition-colors shrink-0"
            aria-expanded={open}
          >
            {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            Details
          </button>
        )}
      </div>
      {open && hasDetails && (
        <pre className="mt-2 max-h-56 overflow-auto custom-scrollbar rounded-sm border bg-muted/40 p-2 text-[10px] font-mono whitespace-pre-wrap break-words">
          {typeof details === "string" ? details : JSON.stringify(details, null, 2)}
        </pre>
      )}
    </div>
  );
}
