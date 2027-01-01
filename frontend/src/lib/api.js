import axios from "axios";

export const API = `${process.env.REACT_APP_BACKEND_URL}/api`;

export const REVIEWER_NAME = "Dashboard reviewer";

/** Extract a readable message from an axios / API error (JSON or Blob payloads). */
export const errorDetail = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail.map((item) => item?.msg || JSON.stringify(item)).join("; ");
  }
  return fallback;
};

export const filenameFromDisposition = (header) => {
  if (!header) return "";
  const utf8 = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header);
  if (utf8?.[1]) {
    try {
      return decodeURIComponent(utf8[1].trim().replace(/^"|"$/g, ""));
    } catch {
      return utf8[1].trim();
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header);
  return plain?.[1]?.trim() || "";
};

export const safeDownloadFilename = (name, fallback = "leadhunter-leads.csv") => {
  const cleaned = String(name || "")
    .replace(/[\\/:*?"<>|\r\n]+/g, "_")
    .trim();
  return cleaned || fallback;
};

export const triggerBlobDownload = (blob, filename) => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = safeDownloadFilename(filename);
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

/**
 * Download a CSV export from the backend. Throws an Error with the backend's
 * `detail` message when the request fails (including Blob error bodies).
 */
export const downloadLeadExport = async (payload) => {
  try {
    const res = await axios.post(`${API}/leads/export`, payload, {
      responseType: "blob",
    });
    const filename =
      filenameFromDisposition(res.headers?.["content-disposition"]) ||
      "leadhunter-leads.csv";
    const countHeader = res.headers?.["x-export-count"];
    const count = countHeader != null && countHeader !== "" ? Number(countHeader) : null;
    triggerBlobDownload(res.data, filename);
    return { filename, count: Number.isFinite(count) ? count : null };
  } catch (err) {
    let message = "";
    const data = err?.response?.data;
    if (data instanceof Blob) {
      try {
        const text = await data.text();
        try {
          const parsed = JSON.parse(text);
          const detail = parsed?.detail;
          if (typeof detail === "string") message = detail;
          else if (Array.isArray(detail)) {
            message = detail.map((item) => item?.msg || JSON.stringify(item)).join("; ");
          }
        } catch {
          message = text;
        }
      } catch {
        /* ignore body read failures */
      }
    } else if (typeof data?.detail === "string") {
      message = data.detail;
    }
    const error = new Error(message || "Export failed");
    error.status = err?.response?.status;
    throw error;
  }
};

/** Cross-check pasted businesses / CSV rows / owner contacts against stored leads. */
export const runCrossCheck = async (payload, options = {}) => {
  const res = await axios.post(`${API}/lookup/cross-check`, payload, options);
  return res.data;
};

/** Owner & Business Lookup: imported owner datasets and records. */
export const listOwnerDatasets = async (options = {}) => {
  const res = await axios.get(`${API}/owner-data/datasets`, options);
  return res.data;
};

/** Search imported owner records with optional LeadHunter cross-matches. */
export const searchOwnerRecords = async (params, options = {}) => {
  const res = await axios.get(`${API}/owner-data/records`, { ...options, params });
  return res.data;
};

/**
 * Upload an .xlsx/.csv as raw bytes. The backend reads the filename and
 * dataset name from the query string so the API does not need a multipart
 * parser dependency.
 */
export const importOwnerDataset = async (file, name = "", options = {}) => {
  const bytes = await file.arrayBuffer();
  const res = await axios.post(`${API}/owner-data/import`, bytes, {
    ...options,
    params: { filename: file.name || "owner-records", name: name || "" },
    headers: { "Content-Type": "application/octet-stream", ...(options.headers || {}) },
  });
  return res.data;
};

export const deleteOwnerDataset = async (datasetId) => {
  const res = await axios.delete(
    `${API}/owner-data/datasets/${encodeURIComponent(datasetId)}`
  );
  return res.data;
};

/** Washington L&I business-affiliation registry status and local sync. */
export const getBusinessRegistryStatus = async (options = {}) => {
  const res = await axios.get(`${API}/business-registry/status`, options);
  return res.data;
};

export const syncBusinessRegistry = async (options = {}) => {
  const res = await axios.post(`${API}/business-registry/sync`, {}, options);
  return res.data;
};

/** Match one imported owner dataset against the active L&I index. */
export const lookupOwnerBusinesses = async (datasetId, options = {}) => {
  const res = await axios.post(
    `${API}/owner-data/business-lookup`,
    { dataset_id: datasetId },
    options
  );
  return res.data;
};

/** Match up to 500 ad-hoc people (for example pasted cross-check rows). */
export const lookupBusinessAffiliations = async (people, options = {}) => {
  const res = await axios.post(
    `${API}/business-registry/lookup`,
    { people },
    options
  );
  return res.data;
};

export const formatDateTime = (value) => {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
};

export const formatDateShort = (value) => {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
};

/** Owner review status display metadata. */
export const REVIEW_STATUS_META = {
  unreviewed: {
    label: "Unreviewed",
    className: "border-slate-400/40 bg-slate-500/10 text-slate-600 dark:text-slate-300",
  },
  needs_review: {
    label: "Needs review",
    className: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400",
  },
  approved: {
    label: "Approved",
    className: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  },
  overridden: {
    label: "Overridden",
    className: "border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-400",
  },
  rejected: {
    label: "Rejected",
    className: "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400",
  },
};

export const reviewStatusMeta = (status) =>
  REVIEW_STATUS_META[status] || REVIEW_STATUS_META.unreviewed;

export const REVIEW_QUEUE_REASON_META = {
  error: { label: "Lookup error", className: "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400" },
  not_found: { label: "No owner found", className: "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400" },
  needs_review: { label: "Needs review", className: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400" },
  low_confidence: { label: "Low confidence", className: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400" },
  partial: { label: "Partial contact", className: "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400" },
  unreviewed: { label: "Unreviewed", className: "border-slate-400/40 bg-slate-500/10 text-slate-600 dark:text-slate-300" },
};

export const REVIEW_QUEUE_REASONS = [
  "error",
  "not_found",
  "needs_review",
  "low_confidence",
  "partial",
  "unreviewed",
];

export const OWNER_REVIEW_STATUSES = [
  "unreviewed",
  "needs_review",
  "approved",
  "overridden",
  "rejected",
];

/** Backend treats these as "done" and hides them from the default queue. */
export const OWNER_REVIEW_DONE_STATUSES = ["approved", "overridden", "rejected"];

export const OWNER_REVIEW_ACTION_LABELS = {
  approve: "Approved owner",
  reject: "Rejected owner",
  needs_review: "Marked needs review",
  override: "Saved manual owner override",
  reset: "Reset owner review",
};

export const CONFIDENCE_OPTIONS = [
  { value: "default", label: "Auto (high / 90)" },
  { value: "high", label: "High" },
  { value: "medium", label: "Medium" },
  { value: "low", label: "Low" },
];

export const OPT_OUT_REASON_OPTIONS = [
  { value: "manual", label: "Manual — requested / internal do-not-contact" },
  { value: "unsubscribe", label: "Unsubscribe — contact asked not to be emailed" },
];

/** Action prefixes shown with color-coded badges in audit/history views. */
export const auditActionTone = (action = "") => {
  if (action.startsWith("owner.review")) return "violet";
  if (action.startsWith("job.cancel") || action === "task.cancelled" || action.includes("cancel")) return "amber";
  if (action.startsWith("job.retried") || action === "task.started") return "sky";
  if (action.startsWith("leads.exported") || action.includes("download")) return "emerald";
  if (action.startsWith("lead.merged") || action.startsWith("duplicates.")) return "orange";
  if (action.startsWith("reviews.synced") || action.startsWith("review.")) return "teal";
  if (action.startsWith("email.") || action.includes("opt")) return "rose";
  if (action.startsWith("job.deleted")) return "rose";
  if (action.startsWith("owner_data.")) return "sky";
  if (action.startsWith("business_registry.")) return "emerald";
  if (action.startsWith("lookup.")) return "teal";
  return "slate";
};

export const AUDIT_TONE_CLASSES = {
  violet: "border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-400",
  amber: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400",
  sky: "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400",
  emerald: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  orange: "border-orange-500/40 bg-orange-500/10 text-orange-700 dark:text-orange-400",
  teal: "border-teal-500/40 bg-teal-500/10 text-teal-700 dark:text-teal-400",
  rose: "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400",
  slate: "border-slate-400/40 bg-slate-500/10 text-slate-600 dark:text-slate-300",
};

export const AUDIT_ACTION_FILTER_OPTIONS = [
  { value: "all", label: "All actions" },
  { value: "owner.review.approved", label: "Owner review — approved" },
  { value: "owner.review.rejected", label: "Owner review — rejected" },
  { value: "owner.review.needs_review", label: "Owner review — needs review" },
  { value: "owner.review.overridden", label: "Owner review — overridden" },
  { value: "owner.review.reset", label: "Owner review — reset" },
  { value: "owner.investigation.cancelled", label: "Owner investigation cancelled" },
  { value: "job.created", label: "Job created" },
  { value: "job.cancelled", label: "Job cancelled" },
  { value: "job.cancel_requested", label: "Job cancellation requested" },
  { value: "job.retried", label: "Job retried" },
  { value: "job.deleted", label: "Job deleted" },
  { value: "leads.exported", label: "Leads exported" },
  { value: "lead.merged", label: "Lead merged" },
  { value: "lead.status.changed", label: "Lead status changed" },
  { value: "lead.notes.updated", label: "Lead notes updated" },
  { value: "duplicates.resolved", label: "Duplicates resolved" },
  { value: "reviews.synced", label: "Reviews synced" },
  { value: "lookup.cross_checked", label: "Cross-check lookup run" },
  { value: "owner_data.imported", label: "Owner dataset imported" },
  { value: "owner_data.deleted", label: "Owner dataset deleted" },
  { value: "owner_data.business_lookup", label: "Owner dataset business lookup" },
  { value: "business_registry.synced", label: "Business registry synced" },
  { value: "lookup.business_affiliations", label: "Business affiliation lookup" },
  { value: "email.sent", label: "Email sent" },
  { value: "email.bounced", label: "Email bounced" },
  { value: "email.complained", label: "Email complained" },
  { value: "email.unsubscribed", label: "Email unsubscribed" },
  { value: "email.suppressed", label: "Email suppressed" },
  { value: "email.opted_out", label: "Email opted out" },
  { value: "task.started", label: "Task started" },
  { value: "task.cancelled", label: "Task cancelled" },
];

/**
 * Human-readable configuration gaps derived from GET /config.
 * Each entry has { key, label, detail, tone } and is shown in the settings
 * dialog and summarised on the Dashboard sidebar.
 */
export const configWarnings = (config) => {
  if (!config) return [];
  const warnings = [];
  if (config.scraper_ready === false) {
    warnings.push({
      key: "scraper_ready",
      label: "Scraper is not ready",
      detail: "New scrape jobs cannot start until the scraping service is available.",
      tone: "error",
    });
  }
  if (config.google_places_configured === false) {
    warnings.push({
      key: "google_places_configured",
      label: "Google Places is not configured",
      detail:
      "GOOGLE_PLACES_KEY is missing. Scraping and Google Places review sync are unavailable.",
      tone: "warn",
    });
  }
  if (config.resend_configured === false) {
    warnings.push({
      key: "resend_configured",
      label: "Resend is not configured",
      detail: "RESEND_API_KEY is missing. Outreach emails cannot be sent.",
      tone: "warn",
    });
  }
  if (config.resend_webhook_configured === false) {
    warnings.push({
      key: "resend_webhook_configured",
      label: "Resend webhook is not configured",
      detail:
        "RESEND_WEBHOOK_SECRET is missing. Delivery, bounce and complaint events will not be processed automatically.",
      tone: "warn",
    });
  }
  if (config.review_provider_configured === false) {
    warnings.push({
      key: "review_provider_configured",
      label: "Review provider is not configured",
      detail:
      "Neither REVIEW_PROVIDER_URL nor GOOGLE_PLACES_KEY is set. Review sync is disabled.",
      tone: "warn",
    });
  }
  if (config.public_base_url_configured === false) {
    warnings.push({
      key: "public_base_url_configured",
      label: "Public base URL is not configured",
      detail:
        "PUBLIC_BASE_URL is missing. Unsubscribe links fall back to the request origin, which may be unreachable from an inbox.",
      tone: "warn",
    });
  }
  if (config.reply_to_configured === false) {
    warnings.push({
      key: "reply_to_configured",
      label: "Reply-To is not configured",
      detail:
        "OUTREACH_REPLY_TO is missing. Replies will go to the Resend sender address instead of your inbox.",
      tone: "warn",
    });
  }
  return warnings;
};
