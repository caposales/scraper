import React from "react";
import {
  Settings2, Loader2, RefreshCw, AlertCircle, CheckCircle2, XCircle,
  Mail, ShieldCheck, Sparkles, Globe, MessageSquareReply, Database,
} from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { configWarnings } from "@/lib/api";

const REVIEW_MODE_LABELS = {
  custom: "Custom review provider",
  google_places: "Google Places",
  none: "None",
};

const StatusPill = ({ ok, warn, labelOk, labelBad, testId }) => (
  <span
    data-testid={testId}
    className={`inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide px-1.5 py-0.5 rounded-sm border whitespace-nowrap ${
      ok
        ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
        : warn
        ? "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
        : "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400"
    }`}
  >
    {ok ? (
      <CheckCircle2 size={11} />
    ) : warn ? (
      <AlertCircle size={11} />
    ) : (
      <XCircle size={11} />
    )}
    {ok ? labelOk : labelBad}
  </span>
);

const SettingRow = ({ icon: Icon, title, detail, children, testId }) => (
  <div
    className="flex items-start justify-between gap-3 rounded-sm border bg-muted/20 px-3 py-2.5"
    data-testid={testId}
  >
    <div className="flex items-start gap-2.5 min-w-0">
      <Icon size={15} className="mt-0.5 shrink-0 text-muted-foreground" />
      <div className="min-w-0">
        <div className="text-xs font-medium">{title}</div>
        <div className="text-[11px] text-muted-foreground leading-relaxed">{detail}</div>
      </div>
    </div>
    <div className="shrink-0 pt-0.5">{children}</div>
  </div>
);

const SectionTitle = ({ children }) => (
  <div className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground mt-1 mb-1.5">
    {children}
  </div>
);

/**
 * Read-only environment / configuration overview for outreach, scraping and
 * review sync, driven by GET /config.
 */
export default function OutreachSettingsDialog({
  open,
  onOpenChange,
  config,
  configLoading = false,
  configError = "",
  onRefresh,
  returnFocusRef,
}) {
  const warnings = configWarnings(config);
  const reviewMode = config?.review_provider_mode || "none";
  const reviewOk = Boolean(config?.review_provider_configured);
  const reviewName = config?.review_provider_name || REVIEW_MODE_LABELS[reviewMode] || "";

  const handleOpenChange = (next) => {
    if (!next) {
      setTimeout(() => returnFocusRef?.current?.focus?.(), 0);
    }
    onOpenChange?.(next);
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        className="max-w-2xl w-[95vw] max-h-[88vh] flex flex-col"
        data-testid="outreach-settings-dialog"
      >
        <DialogHeader className="pr-8">
          <DialogTitle className="flex items-center gap-2 font-heading text-lg tracking-tight">
            <Settings2 size={18} className="text-muted-foreground" />
            Outreach &amp; Review Settings
          </DialogTitle>
          <DialogDescription className="text-xs">
            Server-side integration status. Values come from backend environment
            variables and are read-only here.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs" data-testid="outreach-settings-summary">
            {configLoading && !config ? (
              <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                <Loader2 size={13} className="animate-spin" /> Checking configuration...
              </span>
            ) : warnings.length === 0 && config ? (
              <span className="inline-flex items-center gap-1.5 text-emerald-600 dark:text-emerald-400">
                <ShieldCheck size={14} /> All integrations configured
              </span>
            ) : warnings.length > 0 ? (
              <span className="inline-flex items-center gap-1.5 text-amber-600 dark:text-amber-400">
                <AlertCircle size={14} />
                {warnings.length} setting{warnings.length === 1 ? "" : "s"} need
                attention
              </span>
            ) : (
              <span className="text-muted-foreground">Configuration unavailable</span>
            )}
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-8 text-xs font-body"
            onClick={onRefresh}
            disabled={configLoading}
            data-testid="outreach-settings-refresh-btn"
          >
            {configLoading ? (
              <Loader2 size={13} className="mr-1.5 animate-spin" />
            ) : (
              <RefreshCw size={13} className="mr-1.5" />
            )}
            Refresh
          </Button>
        </div>

        <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 space-y-3">
          {configError && (
            <div
              className="rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive-foreground flex items-start gap-2"
              data-testid="outreach-settings-error"
            >
              <AlertCircle size={14} className="mt-0.5 shrink-0" />
              <span>{configError}</span>
            </div>
          )}

          {configLoading && !config && (
            <div
              className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground"
              data-testid="outreach-settings-loading"
            >
              <Loader2 size={16} className="animate-spin" /> Loading configuration...
            </div>
          )}

          {config && (
            <>
              {warnings.length > 0 && (
                <div
                  className="rounded-sm border border-amber-500/40 bg-amber-500/10 px-3 py-2.5 space-y-1.5"
                  data-testid="outreach-settings-warnings"
                >
                  <div className="text-xs font-semibold text-amber-700 dark:text-amber-400 inline-flex items-center gap-1.5">
                    <AlertCircle size={14} /> Configuration warnings
                  </div>
                  <ul className="space-y-1">
                    {warnings.map((w) => (
                      <li
                        key={w.key}
                        className="text-[11px] text-amber-800/90 dark:text-amber-200/90 leading-relaxed"
                        data-testid={`settings-warning-${w.key}`}
                      >
                        <span className="font-medium">{w.label}:</span> {w.detail}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              <div>
                <SectionTitle>Scraping</SectionTitle>
                <div className="space-y-2">
                  <SettingRow
                    icon={Database}
                    title="Scraper readiness"
                    detail="Whether the backend can accept and run scrape jobs."
                    testId="setting-scraper-ready"
                  >
                    <StatusPill
                      ok={Boolean(config.scraper_ready)}
                      labelOk="Ready"
                      labelBad="Not ready"
                      testId="config-scraper-ready"
                    />
                  </SettingRow>
                  <SettingRow
                    icon={Globe}
                    title="Google Places API"
                    detail="Used to discover businesses and to sync Google reviews when no custom provider is set."
                    testId="setting-google-places"
                  >
                    <StatusPill
                      ok={Boolean(config.google_places_configured)}
                      labelOk="Configured"
                      labelBad="Missing"
                      testId="config-google-places"
                    />
                  </SettingRow>
                </div>
              </div>

              <div>
                <SectionTitle>Outreach email (Resend)</SectionTitle>
                <div className="space-y-2">
                  <SettingRow
                    icon={Mail}
                    title="Resend API key"
                    detail="Required to send outreach emails and unsubscribe links."
                    testId="setting-resend"
                  >
                    <StatusPill
                      ok={Boolean(config.resend_configured)}
                      labelOk="Configured"
                      labelBad="Missing"
                      testId="config-resend"
                    />
                  </SettingRow>
                  <SettingRow
                    icon={ShieldCheck}
                    title="Resend webhook"
                    detail="Processes delivery, bounce, complaint and unsubscribe events automatically."
                    testId="setting-resend-webhook"
                  >
                    <StatusPill
                      ok={Boolean(config.resend_webhook_configured)}
                      warn={!config.resend_webhook_configured && Boolean(config.resend_configured)}
                      labelOk="Configured"
                      labelBad="Missing"
                      testId="config-resend-webhook"
                    />
                  </SettingRow>
                  <SettingRow
                    icon={Globe}
                    title="Public base URL"
                    detail="PUBLIC_BASE_URL. When missing, unsubscribe links fall back to the request origin, which may not be reachable from an inbox."
                    testId="setting-public-base-url"
                  >
                    <StatusPill
                      ok={Boolean(config.public_base_url_configured)}
                      warn={!config.public_base_url_configured}
                      labelOk="Configured"
                      labelBad="Missing"
                      testId="config-public-base-url"
                    />
                  </SettingRow>
                  <SettingRow
                    icon={MessageSquareReply}
                    title="Reply-To address"
                    detail="OUTREACH_REPLY_TO. When missing, replies go to the Resend sender address."
                    testId="setting-reply-to"
                  >
                    <StatusPill
                      ok={Boolean(config.reply_to_configured)}
                      warn={!config.reply_to_configured}
                      labelOk="Configured"
                      labelBad="Missing"
                      testId="config-reply-to"
                    />
                  </SettingRow>
                </div>
              </div>

              <div>
                <SectionTitle>Review sync</SectionTitle>
                <div className="space-y-2">
                  <SettingRow
                    icon={Sparkles}
                    title="Review provider"
                    detail={
                      reviewOk
                        ? `Active provider: ${reviewName || REVIEW_MODE_LABELS[reviewMode] || "configured"}.`
                        : "No review provider is configured. Review sync is disabled; owner reviews and manual review notes still work."
                    }
                    testId="setting-review-provider"
                  >
                    <div className="flex flex-col items-end gap-1">
                      <StatusPill
                        ok={reviewOk}
                        warn={!reviewOk}
                        labelOk="Configured"
                        labelBad="Not configured"
                        testId="config-review-provider"
                      />
                      <span className="text-[10px] font-mono text-muted-foreground">
                        {REVIEW_MODE_LABELS[reviewMode] || reviewMode}
                      </span>
                    </div>
                  </SettingRow>
                </div>
              </div>

              <p className="text-[10px] text-muted-foreground leading-relaxed pb-1">
                Missing settings are configured through backend environment
              variables (e.g. <code className="font-mono">GOOGLE_PLACES_KEY</code>,{" "}
                <code className="font-mono">RESEND_API_KEY</code>,{" "}
                <code className="font-mono">RESEND_WEBHOOK_SECRET</code>,{" "}
                <code className="font-mono">PUBLIC_BASE_URL</code>,{" "}
                <code className="font-mono">OUTREACH_REPLY_TO</code>,{" "}
                <code className="font-mono">REVIEW_PROVIDER_URL</code>). Restart the
                backend after changing them.
              </p>
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
