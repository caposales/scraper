import React, { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  AlertCircle, Building2, ChevronDown, ChevronRight, ExternalLink, Globe, Layers,
  ListChecks, Loader2, Mail, MapPin, Phone, RefreshCw, ScanSearch, SearchCheck,
  SearchX, User, UserCheck,
} from "lucide-react";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";
import BusinessAffiliationList, {
  AFFILIATION_SCOPE_NOTE,
  MANUAL_BUSINESS_LOOKUP_LINKS,
} from "@/components/BusinessAffiliationList";
import {
  errorDetail,
  formatDateTime,
  getBusinessRegistryStatus,
  lookupBusinessAffiliations,
  reviewStatusMeta,
  runCrossCheck,
} from "@/lib/api";

const CSV_COLUMNS = [
  "name", "address", "phone", "email", "website",
  "owner_name", "owner_phone", "owner_email",
];

const TEXTAREA_PLACEHOLDER = [
  "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, owner@acme.com",
  "Jane Doe | owner: Jane Doe | 509-555-0199 | jane@example.com",
  "",
  `Or paste CSV with a header row: ${CSV_COLUMNS.join(",")}`,
].join("\n");

const BADGE_BASE =
  "inline-flex items-center gap-1 text-[9px] font-mono font-semibold uppercase tracking-wide px-1.5 py-0.5 border rounded-sm";

const FIELD_ORDER = [
  "name", "address", "phone", "email", "website",
  "owner_name", "owner_title", "owner_phone", "owner_email",
];

const FIELD_LABELS = {
  name: "Name",
  address: "Address",
  phone: "Phone",
  email: "Email",
  website: "Website",
  owner_name: "Owner",
  owner_title: "Owner title",
  owner_phone: "Owner phone",
  owner_email: "Owner email",
};

const SIGNAL_LABELS = {
  phone: "Phone",
  phones: "Phone",
  phone_match: "Phone",
  email: "Email",
  email_match: "Email",
  name: "Name",
  name_match: "Name",
  name_fuzzy: "Similar name",
  address: "Address",
  address_match: "Address",
  name_address: "Name + address",
  name_and_address: "Name + address",
  "name+address": "Name + address",
  "name_fuzzy+address": "Similar name + address",
  name_address_match: "Name + address",
  website: "Website",
  website_match: "Website",
  domain: "Domain",
  domain_match: "Domain",
  owner: "Owner",
  owner_name: "Owner name",
  owner_email: "Owner email",
  owner_phone: "Owner phone",
  owner_name_fuzzy: "Similar owner name",
  owner_name_email: "Owner name + email",
  owner_name_phone: "Owner name + phone",
  owner_name_address: "Owner name + address",
  shared_phone: "Shared phone",
  shared_email: "Shared email",
  shared_website: "Shared website",
  shared_domain: "Shared domain",
  shared_address: "Shared address",
  shared_name_address: "Shared name + address",
  fuzzy_name: "Similar name",
  fuzzy_address: "Similar address",
  fuzzy_name_address: "Similar name + address",
};

const CONFIDENCE_STYLES = {
  high: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  medium: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400",
  low: "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400",
  unknown: "border-slate-400/40 bg-slate-500/10 text-slate-600 dark:text-slate-300",
};

const PIPELINE_STYLES = {
  new: { label: "New", className: "border-slate-400/40 bg-slate-500/10 text-slate-600 dark:text-slate-300" },
  contacted: { label: "Contacted", className: "border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-400" },
  interested: { label: "Interested", className: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400" },
  closed_won: { label: "Won", className: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400" },
  closed_lost: { label: "Lost", className: "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400" },
};

const OVERRIDE_BADGE_STYLE =
  "border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-400";

const REVIEW_STATUS_KEYS = ["unreviewed", "needs_review", "approved", "overridden", "rejected"];

const asArray = (value) => (Array.isArray(value) ? value : []);

const textOf = (value) => {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return "";
};

const numberOr = (value, fallback = 0) => {
  if (value == null || value === "") return fallback;
  const num = Number(value);
  return Number.isFinite(num) ? num : fallback;
};

const humanize = (value) =>
  textOf(value)
    .replace(/[._-]+/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());

const formatScore = (value) => {
  if (value == null || value === "") return "";
  const num = Number(value);
  if (!Number.isFinite(num)) return "";
  return Number.isInteger(num) ? String(num) : num.toFixed(1);
};

const telHref = (value) => `tel:${String(value || "").replace(/[^\d+]/g, "")}`;

const websiteHref = (value) => {
  const raw = textOf(value);
  if (!raw) return "";
  if (/^https?:\/\//i.test(raw)) return raw;
  return `https://${raw}`;
};

const jobLabel = (job) => {
  if (!job || typeof job !== "object") return "";
  const category = textOf(job.category);
  const location = textOf(job.location);
  if (category && location) return `${category} — ${location}`;
  if (category) return category;
  if (location) return location;
  const fallback = textOf(job.label) || textOf(job.name);
  if (fallback) return fallback;
  const id = textOf(job.id);
  return id ? `Job ${id.slice(0, 8)}` : "";
};

const formatSource = (source) => {
  const key = textOf(source).toLowerCase();
  if (!key) return "";
  if (["row", "rows", "csv", "csv_row", "csv_rows"].includes(key)) return "CSV row";
  if (["line", "lines", "text", "text_line", "text_lines", "paste", "pasted"].includes(key)) return "Text line";
  if (key === "json") return "JSON";
  return humanize(key);
};

const formatSignal = (signal) => {
  if (signal == null) return "";
  if (typeof signal === "object") {
    const explicit = textOf(signal.label) || textOf(signal.name);
    if (explicit) return explicit;
  }
  const raw = typeof signal === "string"
    ? signal
    : (signal.code || signal.signal || signal.type || signal.key || "");
  const key = textOf(raw);
  if (!key) return "";
  return SIGNAL_LABELS[key.toLowerCase()] || humanize(key);
};

const signalLabels = (signals) => {
  const seen = new Set();
  const labels = [];
  asArray(signals).forEach((signal) => {
    const label = formatSignal(signal);
    if (!label) return;
    const dedupeKey = label.toLowerCase();
    if (seen.has(dedupeKey)) return;
    seen.add(dedupeKey);
    labels.push(label);
  });
  return labels;
};

const confidenceMeta = (value) => {
  const key = textOf(value).toLowerCase();
  if (!key) return null;
  const label = key.charAt(0).toUpperCase() + key.slice(1);
  return {
    label: humanize(label),
    className: CONFIDENCE_STYLES[key] || CONFIDENCE_STYLES.unknown,
  };
};

const pipelineMeta = (status) => {
  const key = textOf(status).toLowerCase() || "new";
  if (PIPELINE_STYLES[key]) return PIPELINE_STYLES[key];
  return { label: humanize(key) || "New", className: PIPELINE_STYLES.new.className };
};

const reviewMeta = (status) => {
  const key = textOf(status).toLowerCase();
  if (!key) return null;
  if (REVIEW_STATUS_KEYS.includes(key)) return reviewStatusMeta(key);
  return { label: humanize(key), className: CONFIDENCE_STYLES.unknown };
};

const toDisplayValue = (value) => {
  if (value == null) return "";
  if (typeof value === "string" || typeof value === "number") return String(value).trim();
  if (typeof value === "object") {
    return textOf(
      value.value ?? value.email ?? value.phone ?? value.name ?? value.domain ?? value.address
    );
  }
  return "";
};

const orderedFieldEntries = (fields) => {
  if (!fields || typeof fields !== "object") return [];
  return Object.entries(fields)
    .filter(([, value]) => value != null && textOf(value) !== "")
    .sort(([a], [b]) => {
      const ai = FIELD_ORDER.indexOf(a);
      const bi = FIELD_ORDER.indexOf(b);
      return (ai === -1 ? FIELD_ORDER.length : ai) - (bi === -1 ? FIELD_ORDER.length : bi);
    });
};

const PERSON_NAME_SUFFIXES = new Set([
  "jr", "sr", "ii", "iii", "iv", "md", "phd", "esq",
]);

const BUSINESS_ENTITY_TOKENS = new Set([
  "llc", "llp", "lllp", "pllc", "pllp", "lp", "pc", "ps", "inc", "incorporated",
  "corp", "corporation", "company", "co", "ltd", "limited", "dba", "enterprise",
  "enterprises", "holdings", "group", "partners", "associates", "industries",
  "services", "solutions", "systems", "supply", "store", "shops", "contracting",
  "contractors", "construction", "roofing", "plumbing", "electric", "electrical",
  "heating", "cooling", "hvac", "landscaping", "painting", "remodeling", "realty",
  "properties", "property", "development", "developments", "builders", "building",
  "restaurant", "salon", "cleaning", "flooring", "concrete", "fencing", "excavation",
  "mechanical", "auto", "repair", "trucking", "logistics", "transport", "moving",
  "storage", "rentals", "rental", "sales", "manufacturing", "distribution",
]);

/**
 * Cross-check's free-text ``name`` is usually a business; only use it as a
 * person name when it looks like one. An explicit owner_name is always used.
 */
const looksLikePersonName = (value) => {
  const text = textOf(value).replace(/\s+/g, " ");
  if (!text || text.length > 200) return false;
  if (/[0-9@/\\]|&/.test(text)) return false;
  if (/https?:|www\.|\.(com|net|org|biz|info)\b/i.test(text)) return false;
  const rawTokens = text.split(/[\s,]+/).filter(Boolean);
  if (rawTokens.length < 2 || rawTokens.length > 5) return false;
  const tokens = rawTokens.map((token) => token.toLowerCase().replace(/[^a-z]/g, ""));
  if (tokens.some((token) => BUSINESS_ENTITY_TOKENS.has(token))) return false;
  const meaningful = tokens.filter(
    (token) => token && !PERSON_NAME_SUFFIXES.has(token)
  );
  return meaningful.length >= 2 && meaningful.every((token) => token.length >= 1);
};

const clippedField = (value, limit) => textOf(value).slice(0, limit);

/** Convert parsed cross-check inputs into the ad-hoc L&I lookup payload. */
const affiliationPeopleFromInputs = (inputs) => {
  const people = [];
  asArray(inputs).forEach((input, position) => {
    const item = input && typeof input === "object" ? input : {};
    const fields = item.fields && typeof item.fields === "object" ? item.fields : {};
    const ownerName = clippedField(fields.owner_name, 200);
    const sourceName = clippedField(fields.name, 200);
    const name = ownerName || (looksLikePersonName(sourceName) ? sourceName : "");
    if (!name) return;
    const numericIndex = Number(item.input_index);
    const index =
      Number.isInteger(numericIndex) && numericIndex >= 0 && numericIndex < 500
        ? numericIndex
        : position;
    const person = {
      index,
      name,
      phone: clippedField(fields.owner_phone || fields.phone, 50),
      email: clippedField(fields.owner_email || fields.email, 320),
      address: clippedField(fields.owner_address || fields.address, 300),
    };
    // When the row names a business separately from its owner, it can
    // corroborate a name match. Never pass a person name as the business name.
    const businessName = clippedField(
      fields.business_name ||
        (sourceName && sourceName !== name && !looksLikePersonName(sourceName)
          ? sourceName
          : ""),
      300
    );
    if (businessName) person.business_name = businessName;
    people.push(person);
  });
  return people;
};

const SHARED_GROUPS = [
  { key: "emails", label: "Emails", icon: Mail, href: (value) => `mailto:${value}` },
  { key: "phones", label: "Phones", icon: Phone, href: (value) => telHref(value) },
  { key: "domains", label: "Domains", icon: Globe, href: (value) => websiteHref(value) },
  { key: "addresses", label: "Addresses", icon: MapPin },
  { key: "owner_names", label: "Owners", icon: User },
  { key: "owner_emails", label: "Owner emails", icon: Mail, href: (value) => `mailto:${value}` },
  { key: "owner_phones", label: "Owner phones", icon: Phone, href: (value) => telHref(value) },
];

/**
 * Normalise a POST /lookup/cross-check response into the shape the dialog
 * renders. Every count falls back to client-side derivation so a partial or
 * older payload never produces `undefined` in the UI.
 */
const summarizeCrossCheck = (result) => {
  const data = result && typeof result === "object" ? result : {};
  const summary = data.summary && typeof data.summary === "object" ? data.summary : {};
  const scope = data.scope && typeof data.scope === "object" ? data.scope : {};
  const inputs = asArray(data.inputs);
  const clusters = asArray(data.clusters);
  const unmatched = asArray(data.unmatched);
  const matchedFlagCount = inputs.filter((input) => input && input.matched === true).length;
  const unmatchedFromInputs = inputs.filter((input) => input && input.matched === false).length;
  const clusterInputIndexes = new Set();
  clusters.forEach((cluster) => {
    asArray(cluster && cluster.input_indexes).forEach((idx) => clusterInputIndexes.add(idx));
  });
  const clusterInputCount = clusters.reduce(
    (sum, cluster) => sum + numberOr(cluster && cluster.input_count, asArray(cluster && cluster.input_indexes).length),
    0
  );
  const inputsCount = numberOr(summary.inputs, inputs.length);
  const matchedInputs = numberOr(
    summary.matched_inputs,
    inputs.length > 0 ? matchedFlagCount : (clusterInputIndexes.size || clusterInputCount)
  );
  const unmatchedFallback = inputs.length > 0
    ? (unmatched.length > 0 ? unmatched.length : unmatchedFromInputs)
    : Math.max(0, inputsCount - matchedInputs);
  const unmatchedCount = numberOr(summary.unmatched_inputs, unmatchedFallback);
  const matchedLeads = numberOr(
    summary.matched_leads,
    clusters.reduce(
      (sum, cluster) => sum + numberOr(cluster && cluster.lead_count, asArray(cluster && cluster.leads).length),
      0
    )
  );
  const clusterCount = numberOr(summary.clusters, clusters.length);
  const crossJobClusters = numberOr(
    summary.cross_job_clusters,
    clusters.filter((cluster) => cluster && cluster.cross_job === true).length
  );
  const scannedLeads = numberOr(summary.scanned_leads, numberOr(scope.scanned_leads, 0));
  const truncatedInputs = numberOr(summary.truncated_inputs, 0);
  const generatedAt = data.generated_at || "";
  return {
    inputs,
    clusters,
    unmatched,
    inputsCount,
    matchedInputs,
    unmatchedCount,
    matchedLeads,
    clusterCount,
    crossJobClusters,
    scannedLeads,
    truncatedInputs,
    generatedAt,
  };
};

const resolveScopeLabel = (result, lastRun, currentJob) => {
  const scope = result && typeof result === "object" && result.scope && typeof result.scope === "object"
    ? result.scope
    : {};
  const allJobs = scope.all_jobs != null
    ? Boolean(scope.all_jobs)
    : lastRun?.scope !== "current";
  if (allJobs) return "All jobs";
  if (typeof scope.job === "string" && scope.job.trim()) return scope.job.trim();
  if (scope.job && typeof scope.job === "object") {
    const label = jobLabel(scope.job);
    if (label) return label;
  }
  if (lastRun?.jobLabel) return lastRun.jobLabel;
  if (currentJob) {
    const label = jobLabel(currentJob);
    if (label) return label;
  }
  return "Current job";
};

function FieldChips({ fields }) {
  const entries = orderedFieldEntries(fields);
  if (entries.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-1">
      {entries.map(([key, value]) => (
        <span
          key={key}
          className="inline-flex items-baseline gap-1 max-w-full px-1.5 py-0.5 border rounded-sm bg-muted/30 text-[10px] font-body"
        >
          <span className="shrink-0 text-[9px] font-mono uppercase tracking-wide text-muted-foreground">
            {FIELD_LABELS[key] || humanize(key)}
          </span>
          <span className="min-w-0 break-all">{textOf(value) || String(value)}</span>
        </span>
      ))}
    </div>
  );
}

function SharedContacts({ shared }) {
  if (!shared || typeof shared !== "object") return null;
  const groups = SHARED_GROUPS.map((group) => {
    const seen = new Set();
    const values = asArray(shared[group.key])
      .map(toDisplayValue)
      .filter((value) => {
        if (!value) return false;
        const dedupeKey = value.toLowerCase();
        if (seen.has(dedupeKey)) return false;
        seen.add(dedupeKey);
        return true;
      });
    return { ...group, values };
  }).filter((group) => group.values.length > 0);
  if (groups.length === 0) return null;
  return (
    <div className="rounded-sm border bg-muted/20 px-2 py-1.5 space-y-1" data-testid="cross-check-shared">
      <div className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">
        Shared contact signals
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-1">
        {groups.map((group) => {
          const Icon = group.icon;
          return (
            <div key={group.key} className="flex flex-wrap items-center gap-1 min-w-0 max-w-full text-[10px] font-body">
              <span className="inline-flex shrink-0 items-center gap-1 text-muted-foreground">
                <Icon size={10} /> {group.label}:
              </span>
              {group.values.map((value) => {
                const href = group.href ? group.href(value) : "";
                return href ? (
                  <a key={value} href={href} className="text-primary hover:underline break-all">
                    {value}
                  </a>
                ) : (
                  <span key={value} className="break-all">{value}</span>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function OwnerSummary({ owner, testId }) {
  if (!owner || typeof owner !== "object") return null;
  const name = textOf(owner.name) || textOf(owner.owner_name);
  const title = textOf(owner.title) || textOf(owner.owner_title);
  const email = textOf(owner.email) || textOf(owner.owner_email);
  const phone = textOf(owner.phone) || textOf(owner.owner_phone);
  const confMeta = confidenceMeta(owner.confidence);
  const score = formatScore(owner.confidence_score);
  const statusValues = [];
  const singleStatus = textOf(owner.review_status) || textOf(owner.status);
  if (singleStatus) statusValues.push(singleStatus);
  asArray(owner.review_statuses).forEach((status) => {
    const value = textOf(status);
    if (value && !statusValues.includes(value)) statusValues.push(value);
  });
  const origin = textOf(owner.origin);
  const overridden = owner.overridden === true || origin === "manual_override";
  const hasOverriddenStatus = statusValues.some((status) => status.toLowerCase() === "overridden");
  if (!name && !title && !email && !phone && !confMeta && statusValues.length === 0 && !overridden) {
    return null;
  }
  return (
    <div
      data-testid={testId || undefined}
      className="min-w-0 rounded-sm border bg-muted/20 px-2 py-1.5 space-y-1"
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <UserCheck size={11} className="shrink-0 text-muted-foreground" />
        <span className="text-[11px] font-body font-medium break-words">{name || "Owner"}</span>
        {title && <span className="text-[10px] font-body text-muted-foreground break-words">{title}</span>}
        {confMeta && (
          <span className={cn(BADGE_BASE, confMeta.className)}>
            {confMeta.label} confidence{score ? ` · ${score}` : ""}
          </span>
        )}
        {statusValues.map((status) => {
          const meta = reviewMeta(status);
          return meta ? (
            <span key={status} className={cn(BADGE_BASE, meta.className)}>{meta.label}</span>
          ) : null;
        })}
        {overridden && !hasOverriddenStatus && (
          <span className={cn(BADGE_BASE, OVERRIDE_BADGE_STYLE)}>Manual override</span>
        )}
      </div>
      {(email || phone) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] font-body">
          {email && (
            <a
              href={`mailto:${email}`}
              className="inline-flex min-w-0 items-center gap-1 text-primary hover:underline break-all"
            >
              <Mail size={10} className="shrink-0" /> {email}
            </a>
          )}
          {phone && (
            <a
              href={telHref(phone)}
              className="inline-flex items-center gap-1 text-primary hover:underline"
            >
              <Phone size={10} className="shrink-0" /> {phone}
            </a>
          )}
        </div>
      )}
    </div>
  );
}

function LeadMatchCard({ lead, testId }) {
  if (!lead || typeof lead !== "object") return null;
  const name = textOf(lead.name) || "Unnamed lead";
  const pipeline = pipelineMeta(lead.pipeline_status);
  const score = formatScore(lead.match_score);
  const matchedOn = signalLabels(lead.matched_on || lead.signals);
  const jobText = jobLabel(lead.job) || (textOf(lead.job_id) ? `Job ${textOf(lead.job_id).slice(0, 8)}` : "");
  const address = textOf(lead.address);
  const phone = textOf(lead.phone);
  const email = textOf(lead.email);
  const website = textOf(lead.website);
  const leadConfMeta = confidenceMeta(lead.confidence);
  const rawOwner = (lead.owner && typeof lead.owner === "object" ? lead.owner : null)
    || (lead.owner_info && typeof lead.owner_info === "object" ? lead.owner_info : null);
  const ownerReview = lead.owner_review && typeof lead.owner_review === "object" ? lead.owner_review : null;
  const owner = rawOwner
    ? {
      ...rawOwner,
      review_status: textOf(rawOwner.review_status) || textOf(ownerReview?.status),
      overridden: rawOwner.overridden != null
        ? Boolean(rawOwner.overridden)
        : Boolean(ownerReview?.override) || textOf(rawOwner.origin) === "manual_override",
    }
    : null;
  return (
    <div
      data-testid={testId || undefined}
      className="rounded-sm border bg-background px-2.5 py-2 space-y-1"
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <Building2 size={12} className="shrink-0 text-muted-foreground" />
        <span className="text-xs font-body font-semibold break-words">{name}</span>
        <span className={cn(BADGE_BASE, pipeline.className)}>{pipeline.label}</span>
        {score && (
          <span className={cn(BADGE_BASE, "border-primary/40 bg-primary/10 text-primary")}>
            Match {score}
          </span>
        )}
        {leadConfMeta && (
          <span className={cn(BADGE_BASE, leadConfMeta.className)}>{leadConfMeta.label} confidence</span>
        )}
        {jobText && (
          <span className="inline-flex min-w-0 items-center gap-1 text-[10px] font-body text-muted-foreground">
            <Layers size={10} className="shrink-0" />
            <span className="break-words">{jobText}</span>
          </span>
        )}
      </div>
      {matchedOn.length > 0 && (
        <div className="flex flex-wrap items-center gap-1">
          <span className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">Matched on</span>
          {matchedOn.map((label) => (
            <span
              key={label}
              className="inline-flex items-center px-1 py-0.5 border rounded-sm bg-muted/30 text-[9px] font-mono"
            >
              {label}
            </span>
          ))}
        </div>
      )}
      {(address || phone || email || website) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] font-body">
          {address && (
            <span className="inline-flex min-w-0 max-w-full items-start gap-1 break-words">
              <MapPin size={10} className="mt-0.5 shrink-0 text-muted-foreground" />
              <span>{address}</span>
            </span>
          )}
          {phone && (
            <a href={telHref(phone)} className="inline-flex items-center gap-1 text-primary hover:underline">
              <Phone size={10} className="shrink-0" /> {phone}
            </a>
          )}
          {email && (
            <a
              href={`mailto:${email}`}
              className="inline-flex min-w-0 items-center gap-1 text-primary hover:underline break-all"
            >
              <Mail size={10} className="shrink-0" /> {email}
            </a>
          )}
          {website && (
            <a
              href={websiteHref(website)}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-w-0 items-center gap-1 text-primary hover:underline break-all"
            >
              <Globe size={10} className="shrink-0" /> {website}
              <ExternalLink size={9} className="shrink-0" />
            </a>
          )}
        </div>
      )}
      {owner && <OwnerSummary owner={owner} testId={testId ? `${testId}-owner` : undefined} />}
    </div>
  );
}

function ClusterCard({ cluster, index }) {
  if (!cluster || typeof cluster !== "object") return null;
  const leads = asArray(cluster.leads).filter((lead) => lead && typeof lead === "object");
  const owners = asArray(cluster.owners).filter((owner) => owner && typeof owner === "object");
  const inputIndexes = asArray(cluster.input_indexes);
  const inputCount = numberOr(cluster.input_count, inputIndexes.length);
  const leadCount = numberOr(cluster.lead_count, leads.length);
  const jobs = asArray(cluster.jobs).filter(
    (job) => job && typeof job === "object"
      && (textOf(job.category) || textOf(job.location) || textOf(job.label) || textOf(job.id))
  );
  const confMeta = confidenceMeta(cluster.confidence);
  const maxScore = formatScore(cluster.match_score_max);
  const signals = signalLabels(cluster.signals);
  const label = textOf(cluster.label) || "Matched cluster";
  return (
    <div
      data-testid={`cross-check-cluster-${index}`}
      className="rounded-sm border bg-background p-2.5 space-y-2"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-sm border bg-muted/40 px-1 text-[9px] font-mono font-semibold text-muted-foreground">
              #{index + 1}
            </span>
            <h3 className="text-sm font-heading font-semibold break-words">{label}</h3>
            {confMeta && (
              <span className={cn(BADGE_BASE, confMeta.className)}>{confMeta.label} confidence</span>
            )}
            {cluster.cross_job === true && (
              <span className={cn(BADGE_BASE, "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400")}>
                Cross-job
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] font-body text-muted-foreground">
            <span>{leadCount} lead{leadCount === 1 ? "" : "s"}</span>
            <span>·</span>
            <span>{inputCount} input{inputCount === 1 ? "" : "s"}</span>
            {jobs.length > 0 && (
              <>
                <span>·</span>
                <span className="inline-flex min-w-0 flex-wrap items-center gap-1">
                  <Layers size={10} className="shrink-0" />
                  {jobs.map((job, jobIndex) => {
                    const labelText = jobLabel(job);
                    if (!labelText) return null;
                    return (
                      <span
                        key={`${textOf(job.id) || "job"}-${jobIndex}`}
                        className="inline-flex items-center px-1 py-0.5 border rounded-sm bg-muted/30 text-[9px] font-mono text-foreground/80"
                      >
                        {labelText}
                      </span>
                    );
                  })}
                </span>
              </>
            )}
          </div>
        </div>
        {maxScore && (
          <span className={cn(BADGE_BASE, "shrink-0 border-primary/40 bg-primary/10 text-primary")}>
            Max match {maxScore}
          </span>
        )}
      </div>
      {signals.length > 0 && (
        <div className="flex flex-wrap items-center gap-1">
          <span className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">Signals</span>
          {signals.map((signal) => (
            <span
              key={signal}
              className="inline-flex items-center px-1 py-0.5 border rounded-sm bg-muted/30 text-[9px] font-mono"
            >
              {signal}
            </span>
          ))}
        </div>
      )}
      <SharedContacts shared={cluster.shared} />
      {owners.length > 0 && (
        <div className="space-y-1">
          <div className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">Owners</div>
          <div className="grid gap-1 sm:grid-cols-2">
            {owners.map((owner, ownerIndex) => (
              <OwnerSummary
                key={ownerIndex}
                owner={owner}
                testId={`cross-check-owner-${index}-${ownerIndex}`}
              />
            ))}
          </div>
        </div>
      )}
      {leads.length > 0 && (
        <div className="space-y-1">
          <div className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">Matched leads</div>
          <div className="space-y-1">
            {leads.map((lead, leadIndex) => (
              <LeadMatchCard
                key={`${textOf(lead.lead_id) || textOf(lead.id) || "lead"}-${leadIndex}`}
                lead={lead}
                testId={`cross-check-lead-${index}-${leadIndex}`}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * Cross-Check / Lookup tool: paste business rows, CSV with a header row, or
 * owner contact details and match them against leads already stored in one
 * job or across all jobs. Purely read-only — run via POST /api/lookup/cross-check.
 */
export default function CrossCheckDialog({
  open,
  onOpenChange,
  currentJobId = null,
  currentJob = null,
  returnFocusRef = null,
}) {
  const [text, setText] = useState("");
  const [scope, setScope] = useState("all");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const [lastRun, setLastRun] = useState(null);
  const [showParsedInputs, setShowParsedInputs] = useState(false);
  const [registryStatus, setRegistryStatus] = useState(null);
  const [registryLoading, setRegistryLoading] = useState(false);
  const [registryError, setRegistryError] = useState("");
  const [affiliationsLoading, setAffiliationsLoading] = useState(false);
  const [affiliationsError, setAffiliationsError] = useState("");
  const [affiliationsResult, setAffiliationsResult] = useState(null);
  const requestIdRef = useRef(0);
  const registryRequestIdRef = useRef(0);
  const affiliationRequestIdRef = useRef(0);

  // Start every open with a clean form; ignore any in-flight response from a
  // previous dialog session via the request id guard.
  useEffect(() => {
    if (!open) {
      registryRequestIdRef.current += 1;
      affiliationRequestIdRef.current += 1;
      return;
    }
    requestIdRef.current += 1;
    registryRequestIdRef.current += 1;
    affiliationRequestIdRef.current += 1;
    setText("");
    setScope("all");
    setRunning(false);
    setError("");
    setResult(null);
    setLastRun(null);
    setShowParsedInputs(false);
    setRegistryStatus(null);
    setRegistryLoading(false);
    setRegistryError("");
    setAffiliationsLoading(false);
    setAffiliationsError("");
    setAffiliationsResult(null);
  }, [open, currentJobId]);

  const refreshRegistryStatus = useCallback(async () => {
    const requestId = registryRequestIdRef.current + 1;
    registryRequestIdRef.current = requestId;
    setRegistryLoading(true);
    setRegistryError("");
    try {
      const status = await getBusinessRegistryStatus();
      if (registryRequestIdRef.current !== requestId) return;
      setRegistryStatus(status && typeof status === "object" ? status : null);
    } catch (err) {
      if (registryRequestIdRef.current !== requestId) return;
      setRegistryError(
        errorDetail(err, "Could not check whether the L&I index is ready")
      );
      setRegistryStatus(null);
    } finally {
      if (registryRequestIdRef.current === requestId) setRegistryLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    refreshRegistryStatus();
  }, [open, currentJobId, refreshRegistryStatus]);

  const currentJobLabel = currentJob ? jobLabel(currentJob) : "";
  const canUseCurrentJob = Boolean(currentJobId);
  const currentScopeOptionLabel = currentJobLabel || "Current job";
  const trimmedText = text.trim();

  const run = useCallback(async () => {
    if (running || !trimmedText) return;
    const effectiveScope = scope === "current" && canUseCurrentJob ? "current" : "all";
    const payload = effectiveScope === "current"
      ? { text: trimmedText, job_id: currentJobId, all_jobs: false }
      : { text: trimmedText, all_jobs: true };
    const runScopeLabel = effectiveScope === "current" ? currentScopeOptionLabel : "All jobs";
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    affiliationRequestIdRef.current += 1;
    setRunning(true);
    setError("");
    setResult(null);
    setLastRun(null);
    setShowParsedInputs(false);
    setAffiliationsLoading(false);
    setAffiliationsError("");
    setAffiliationsResult(null);
    try {
      const data = await runCrossCheck(payload);
      if (requestIdRef.current !== requestId) return;
      const safeData = data && typeof data === "object" ? data : {};
      setResult(safeData);
      setLastRun({ scope: effectiveScope, jobLabel: runScopeLabel });
      const summary = summarizeCrossCheck(safeData);
      if (summary.matchedInputs > 0) {
        toast.success(
          `Cross-check complete — ${summary.matchedInputs} of ${summary.inputsCount} input${summary.inputsCount === 1 ? "" : "s"} matched`
        );
      } else {
        toast.info("Cross-check complete — no matching leads found");
      }
    } catch (e) {
      if (requestIdRef.current !== requestId) return;
      const message = errorDetail(e, "Cross-check failed");
      setError(message);
      toast.error(message);
    } finally {
      if (requestIdRef.current === requestId) setRunning(false);
    }
  }, [running, trimmedText, scope, canUseCurrentJob, currentJobId, currentScopeOptionLabel]);

  const handleOpenChange = (next) => {
    if (!next) {
      // Invalidate any in-flight request so a late response cannot mutate the
      // reopened dialog; the open effect resets the form anyway.
      requestIdRef.current += 1;
      registryRequestIdRef.current += 1;
      affiliationRequestIdRef.current += 1;
      setRunning(false);
    }
    if (typeof onOpenChange === "function") onOpenChange(next);
  };

  const view = result ? summarizeCrossCheck(result) : null;

  let unmatchedItems = [];
  let parsedInputCount = 0;
  if (view) {
    const inputByIndex = {};
    view.inputs.forEach((input, index) => {
      if (!input || typeof input !== "object") return;
      const key = input.input_index != null ? String(input.input_index) : String(index);
      inputByIndex[key] = input;
    });
    const sourceItems = view.unmatched.length > 0
      ? view.unmatched
      : view.inputs.filter((input) => input && input.matched === false);
    unmatchedItems = sourceItems
      .filter((item) => item != null)
      .map((item, index) => {
        const isObject = typeof item === "object";
        const lookup = isObject && item.input_index != null
          ? inputByIndex[String(item.input_index)]
          : null;
        const rawValue = isObject
          ? (item.raw != null ? item.raw : (item.text != null ? item.text : lookup?.raw))
          : item;
        const fieldsValue = isObject && item.fields && typeof item.fields === "object"
          ? item.fields
          : (lookup?.fields && typeof lookup.fields === "object" ? lookup.fields : null);
        return {
          key: isObject && item.input_index != null ? `input-${item.input_index}-${index}` : `unmatched-${index}`,
          raw: rawValue == null ? "" : String(rawValue),
          fields: fieldsValue,
        };
      });
    parsedInputCount = view.inputs.length;
  }

  const scopeLabel = resolveScopeLabel(result, lastRun, currentJob);
  const generatedLabel = view?.generatedAt ? formatDateTime(view.generatedAt) : "";
  const affiliationPeople = view ? affiliationPeopleFromInputs(view.inputs) : [];
  const registryReady = Boolean(registryStatus?.ready);
  const registryBusy = registryStatus?.sync?.status === "running";
  const registrySource = affiliationsResult?.source || registryStatus?.source || null;
  const businessSummary = affiliationsResult?.summary || {};
  const businessResults = Array.isArray(affiliationsResult?.results)
    ? affiliationsResult.results
    : [];
  const affiliationLookupDisabled =
    affiliationsLoading ||
    !registryReady ||
    registryBusy ||
    affiliationPeople.length === 0;

  const runAffiliationLookup = async () => {
    if (affiliationLookupDisabled) return;
    const requestId = affiliationRequestIdRef.current + 1;
    affiliationRequestIdRef.current = requestId;
    setAffiliationsLoading(true);
    setAffiliationsError("");
    setAffiliationsResult(null);
    try {
      const data = await lookupBusinessAffiliations(affiliationPeople);
      if (affiliationRequestIdRef.current !== requestId) return;
      const safeData = data && typeof data === "object" ? data : {};
      setAffiliationsResult(safeData);
      const summary = safeData.summary || {};
      toast.success(
        `L&I lookup complete — ${numberOr(summary.matched, 0)} of ${numberOr(
          summary.checked,
          0
        )} people checked have registered affiliations`
      );
    } catch (err) {
      if (affiliationRequestIdRef.current !== requestId) return;
      const message = errorDetail(err, "Could not check people against the L&I index");
      setAffiliationsError(message);
      toast.error(message);
      refreshRegistryStatus();
    } finally {
      if (affiliationRequestIdRef.current === requestId) setAffiliationsLoading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        data-testid="cross-check-dialog"
        className="max-w-5xl max-h-[88vh] gap-3 flex flex-col"
        onCloseAutoFocus={(e) => {
          const trigger = returnFocusRef?.current;
          if (trigger && typeof trigger.focus === "function") {
            e.preventDefault();
            trigger.focus();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle className="font-heading flex items-center gap-2">
            <ScanSearch size={18} /> Cross-Check / Lookup
          </DialogTitle>
          <DialogDescription className="text-xs font-body">
            Paste businesses, CSV rows, or owner contacts to find matching leads already stored in
            this job or across all jobs. Matching is read-only — no leads are modified.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-2">
          <div className="space-y-1">
            <label
              htmlFor="cross-check-input"
              className="text-[11px] font-body font-medium text-foreground"
            >
              Businesses, CSV rows, or owner contacts
            </label>
            <Textarea
              id="cross-check-input"
              data-testid="cross-check-textarea"
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                  e.preventDefault();
                  run();
                }
              }}
              placeholder={TEXTAREA_PLACEHOLDER}
              disabled={running}
              rows={4}
              aria-label="Businesses, CSV rows, or owner contacts to cross-check"
              aria-describedby="cross-check-format-note"
              className="min-h-[96px] resize-y text-xs font-mono leading-relaxed custom-scrollbar"
            />
            <p
              id="cross-check-format-note"
              data-testid="cross-check-format-note"
              className="text-[10px] font-body leading-relaxed text-muted-foreground"
            >
              One business per line, or paste CSV with a header row:{" "}
              <code className="font-mono text-[10px] text-foreground/80 break-all">
                {CSV_COLUMNS.join(",")}
              </code>
              . Owner-only lines such as{" "}
              <code className="font-mono text-[10px] text-foreground/80">Jane Doe | owner: jane@example.com</code>{" "}
              are matched too. Press Ctrl/Cmd+Enter to run.
            </p>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <div className="flex flex-col gap-1">
              <label
                htmlFor="cross-check-job-trigger"
                className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground"
              >
                Scope
              </label>
              <Select value={scope} onValueChange={setScope} disabled={running}>
                <SelectTrigger
                  id="cross-check-job-trigger"
                  data-testid="cross-check-job"
                  className="h-8 w-auto min-w-[170px] max-w-[320px] text-xs font-body"
                  aria-label="Cross-check scope"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all" className="text-xs">All jobs</SelectItem>
                  {canUseCurrentJob && (
                    <SelectItem value="current" className="text-xs">
                      {currentScopeOptionLabel}
                    </SelectItem>
                  )}
                </SelectContent>
              </Select>
            </div>
            {text && !running && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  setText("");
                  setError("");
                  setResult(null);
                  setLastRun(null);
                  setShowParsedInputs(false);
                }}
                className="h-8 px-2 text-xs font-body"
                data-testid="cross-check-clear"
              >
                Clear
              </Button>
            )}
            <div className="flex-1" />
            <Button
              type="button"
              onClick={run}
              disabled={running || !trimmedText}
              className="h-8 text-xs font-body rounded-sm"
              data-testid="cross-check-run"
              aria-label={running ? "Running cross-check" : "Run cross-check"}
            >
              {running ? (
                <Loader2 size={13} className="mr-1.5 animate-spin" />
              ) : (
                <SearchCheck size={13} className="mr-1.5" />
              )}
              {running ? "Checking..." : "Run cross-check"}
            </Button>
          </div>
        </div>

        <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 space-y-2">
          {result && view ? (
            <div data-testid="cross-check-results" className="space-y-2 pb-1">
              <div
                data-testid="cross-check-summary"
                className="rounded-sm border bg-muted/20 px-2.5 py-2 space-y-1"
              >
                <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] font-body leading-snug">
                  <span className="inline-flex items-center gap-1 font-medium">
                    <ListChecks size={12} /> {view.inputsCount} input{view.inputsCount === 1 ? "" : "s"}
                  </span>
                  <span className="text-muted-foreground">·</span>
                  <span>{view.matchedInputs} matched / {view.unmatchedCount} unmatched</span>
                  <span className="text-muted-foreground">·</span>
                  <span>{view.matchedLeads} matched lead{view.matchedLeads === 1 ? "" : "s"}</span>
                  <span className="text-muted-foreground">·</span>
                  <span>{view.clusterCount} cluster{view.clusterCount === 1 ? "" : "s"}</span>
                  <span className="text-muted-foreground">·</span>
                  <span>{view.crossJobClusters} cross-job cluster{view.crossJobClusters === 1 ? "" : "s"}</span>
                  <span className="text-muted-foreground">·</span>
                  <span>{view.scannedLeads} lead{view.scannedLeads === 1 ? "" : "s"} scanned</span>
                </p>
                <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] font-mono text-muted-foreground">
                  <span className="inline-flex items-center gap-1">
                    <MapPin size={10} /> Scope: {scopeLabel}
                  </span>
                  {generatedLabel && <span>· Generated {generatedLabel}</span>}
                  {view.truncatedInputs > 0 && (
                    <span className="text-amber-700 dark:text-amber-400">
                      · {view.truncatedInputs} input{view.truncatedInputs === 1 ? "" : "s"} truncated
                    </span>
                  )}
                </p>
              </div>

              <section
                data-testid="cross-check-business-section"
                className="rounded-sm border bg-card px-2.5 py-2.5 space-y-2"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0 space-y-0.5">
                    <h3 className="flex items-center gap-1.5 text-[11px] font-heading font-semibold">
                      <Building2 size={13} aria-hidden="true" />
                      Business affiliations (WA L&amp;I)
                    </h3>
                    <p className="text-[10px] font-body leading-relaxed text-muted-foreground max-w-2xl">
                      {AFFILIATION_SCOPE_NOTE}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={refreshRegistryStatus}
                      disabled={registryLoading}
                      data-testid="cross-check-business-status-btn"
                      className="h-7 text-[11px]"
                    >
                      {registryLoading ? (
                        <Loader2 size={11} className="mr-1 animate-spin" />
                      ) : (
                        <RefreshCw size={11} className="mr-1" />
                      )}
                      Refresh status
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={runAffiliationLookup}
                      disabled={affiliationLookupDisabled}
                      data-testid="cross-check-business-lookup-btn"
                      className="h-auto min-h-7 py-1 text-[11px] whitespace-normal text-left"
                    >
                      {affiliationsLoading ? (
                        <Loader2 size={11} className="mr-1 animate-spin" />
                      ) : (
                        <Building2 size={11} className="mr-1" />
                      )}
                      {affiliationsLoading
                        ? "Looking up registered businesses..."
                        : "Look up registered businesses for people"}
                    </Button>
                  </div>
                </div>

                {registrySource && (
                  <p className="text-[10px] font-body text-muted-foreground leading-relaxed">
                    Source:{" "}
                    <span className="text-foreground">
                      {registrySource.attribution ||
                        "Washington State Department of Labor & Industries"}
                    </span>
                    {registrySource.license && (
                      <>
                        {" "}
                        ·{" "}
                        <a
                          href={
                            registrySource.license_url ||
                            "https://opendatacommons.org/licenses/pddl/1-0/"
                          }
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-primary hover:underline"
                        >
                          {registrySource.license}
                        </a>
                      </>
                    )}
                    {(registrySource.datasets || []).map((dataset, index) => (
                      <Fragment key={dataset.id}>
                        {" "}
                        ·{" "}
                        <a
                          href={dataset.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-primary hover:underline"
                        >
                          {dataset.name} ({dataset.id})
                        </a>
                      </Fragment>
                    ))}
                  </p>
                )}

                <p
                  data-testid="cross-check-business-eligible"
                  className="text-[10px] font-body text-muted-foreground"
                >
                  {affiliationPeople.length} of {view.inputsCount} input
                  {view.inputsCount === 1 ? "" : "s"} provide an owner name (or
                  person-like name) usable for L&amp;I matching. Business-only rows
                  are skipped.
                </p>

                {registryLoading && !registryStatus && (
                  <p
                    data-testid="cross-check-business-registry-loading"
                    role="status"
                    className="flex items-center gap-1.5 text-[11px] font-body text-muted-foreground"
                  >
                    <Loader2 size={12} className="animate-spin" />
                    Checking whether the local L&amp;I contractor index is ready...
                  </p>
                )}

                {registryError && (
                  <div
                    role="alert"
                    data-testid="cross-check-business-registry-error"
                    className="rounded-sm border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 font-body"
                  >
                    {registryError}
                  </div>
                )}

                {!registryLoading && !registryError && registryStatus && !registryReady && (
                  <p
                    data-testid="cross-check-business-registry-unavailable"
                    className="rounded-sm border border-sky-200 bg-sky-50 px-2.5 py-2 text-[11px] text-sky-900 font-body"
                  >
                    {registryBusy
                      ? "The L&I contractor index is syncing. Try again when the sync finishes."
                      : "The L&I contractor index is not synced yet. Open Owner & Business Lookup to sync it, then return here and refresh status."}
                  </p>
                )}

                {affiliationsError && (
                  <div
                    role="alert"
                    data-testid="cross-check-business-error"
                    className="flex items-start gap-1.5 rounded-sm border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 font-body"
                  >
                    <AlertCircle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
                    <span className="break-words">{affiliationsError}</span>
                  </div>
                )}

                {affiliationsResult && (
                  <div
                    data-testid="cross-check-business-results"
                    className="space-y-2 border-t pt-2"
                  >
                    <div
                      data-testid="cross-check-business-summary"
                      className="rounded-sm border bg-muted/20 px-2 py-1.5 text-[10px] font-body space-y-0.5"
                    >
                      <p className="flex flex-wrap gap-x-2 gap-y-0.5 text-[11px] leading-snug">
                        <span className="inline-flex items-center gap-1 font-medium">
                          <Building2 size={11} /> {numberOr(businessSummary.checked, 0)}{" "}
                          checked
                        </span>
                        <span className="text-muted-foreground">·</span>
                        <span>
                          {numberOr(businessSummary.matched, 0)} with registered
                          affiliations ({numberOr(businessSummary.corroborated, 0)}{" "}
                          corroborated, {numberOr(businessSummary.name_only, 0)} name-only)
                        </span>
                        <span className="text-muted-foreground">·</span>
                        <span>{numberOr(businessSummary.unmatched, 0)} no index match</span>
                        <span className="text-muted-foreground">·</span>
                        <span>
                          {numberOr(businessSummary.skipped_no_name, 0)} skipped (no usable
                          name)
                        </span>
                        <span className="text-muted-foreground">·</span>
                        <span>{numberOr(businessSummary.affiliations, 0)} affiliations found</span>
                      </p>
                      <p className="flex flex-wrap gap-x-2 text-[9px] font-mono text-muted-foreground">
                        {affiliationsResult.generated_at && (
                          <span>
                            Checked {formatDateTime(affiliationsResult.generated_at)}
                          </span>
                        )}
                        {affiliationsResult.last_synced_at && (
                          <span>
                            · Index synced {formatDateTime(affiliationsResult.last_synced_at)}
                          </span>
                        )}
                      </p>
                    </div>

                    <div className="space-y-1.5">
                      {businessResults.map((entry, position) => {
                        const person =
                          entry && typeof entry === "object" ? entry : {};
                        const numericIndex = Number(person.index);
                        const index =
                          Number.isInteger(numericIndex) && numericIndex >= 0
                            ? numericIndex
                            : position;
                        const checked = person.checked === true;
                        const matched = checked && person.matched === true;
                        const affiliations = Array.isArray(person.affiliations)
                          ? person.affiliations
                          : [];
                        const total = numberOr(person.total, affiliations.length);
                        const corroboratedCount = numberOr(
                          person.corroborated_count,
                          0
                        );
                        const nameOnlyCount = numberOr(person.name_only_count, 0);
                        return (
                          <div
                            key={`${index}-${position}`}
                            data-testid={`cross-check-business-person-${index}`}
                            className="rounded-sm border bg-background p-2 space-y-1.5"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="inline-flex items-center gap-1 text-[11px] font-body font-medium">
                                <User size={11} aria-hidden="true" />
                                {textOf(person.name) || "Unnamed person"}
                              </span>
                              <span className="text-[9px] font-mono text-muted-foreground">
                                Input #{index + 1}
                              </span>
                              {!checked ? (
                                <span
                                  className={cn(
                                    BADGE_BASE,
                                    "border-slate-500/40 bg-slate-500/10 text-slate-700 dark:text-slate-300"
                                  )}
                                >
                                  Not checked
                                </span>
                              ) : matched ? (
                                <span
                                  className={cn(
                                    BADGE_BASE,
                                    person.corroborated
                                      ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                                      : "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-400"
                                  )}
                                >
                                  {total} affiliation{total === 1 ? "" : "s"}
                                  {person.corroborated ? " · corroborated" : " · name-only"}
                                </span>
                              ) : (
                                <span
                                  className={cn(
                                    BADGE_BASE,
                                    "border-slate-500/40 bg-slate-500/10 text-slate-700 dark:text-slate-300"
                                  )}
                                >
                                  No L&amp;I index match
                                </span>
                              )}
                            </div>

                            {!checked ? (
                              <p
                                data-testid={`cross-check-business-unchecked-${index}`}
                                className="text-[11px] font-body text-muted-foreground"
                              >
                                {person.reason === "name_not_matchable"
                                  ? "Not checked: the owner name could not be normalized for matching."
                                  : "Not checked: no usable person name was found for this input."}
                              </p>
                            ) : !matched ? (
                              <p
                                data-testid={`cross-check-business-none-${index}`}
                                className="text-[11px] font-body text-muted-foreground leading-relaxed"
                              >
                                No L&amp;I contractor index match for this person. This is
                                not proof that they own no business; automatic coverage is
                                limited to registered Washington contractor licenses.
                              </p>
                            ) : (
                              <>
                                {(corroboratedCount > 0 || nameOnlyCount > 0) && (
                                  <p className="text-[10px] font-body text-muted-foreground">
                                    {corroboratedCount} corroborated (phone, address, or
                                    business corroboration) · {nameOnlyCount} name-only
                                    candidate{nameOnlyCount === 1 ? "" : "s"}
                                  </p>
                                )}
                                {nameOnlyCount > 0 && (
                                  <p className="text-[10px] font-body text-amber-800 dark:text-amber-400">
                                    Name-only candidates are not corroborated. Confirm
                                    identity and ownership before relying on them.
                                  </p>
                                )}
                                <BusinessAffiliationList
                                  affiliations={affiliations}
                                  testIdPrefix={`cross-check-affiliation-${index}`}
                                />
                                {person.affiliations_truncated && (
                                  <p className="text-[10px] font-body text-muted-foreground">
                                    Showing the first {affiliations.length} of {total}{" "}
                                    registered affiliations.
                                  </p>
                                )}
                              </>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                <div
                  data-testid="cross-check-business-manual-links"
                  className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t pt-2 text-[10px] font-body"
                >
                  <span className="text-muted-foreground">
                    Manual links only (never automated):
                  </span>
                  {MANUAL_BUSINESS_LOOKUP_LINKS.map((link) => (
                    <a
                      key={link.url}
                      href={link.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      title={link.name}
                      className="inline-flex items-center gap-1 text-primary hover:underline"
                    >
                      {link.shortLabel}
                      <ExternalLink size={10} aria-hidden="true" />
                    </a>
                  ))}
                </div>
              </section>

              {view.matchedInputs === 0 && (
                <div
                  data-testid="cross-check-no-matches"
                  className="rounded-sm border border-dashed px-4 py-6 text-center font-body space-y-1"
                >
                  <SearchX size={20} className="mx-auto text-muted-foreground" />
                  <div className="text-sm font-medium">No matching leads found</div>
                  <div className="text-xs text-muted-foreground">
                    The inputs were parsed, but none matched leads in the selected scope. Try
                    switching the scope to All jobs, or review the parsed inputs below.
                  </div>
                </div>
              )}

              {view.clusters.length > 0 && (
                <div className="space-y-1.5">
                  <h3 className="inline-flex items-center gap-1.5 text-[10px] font-mono uppercase tracking-wide text-muted-foreground">
                    <Layers size={12} /> Match clusters ({view.clusters.length})
                  </h3>
                  <div className="space-y-2">
                    {view.clusters.map((cluster, index) => (
                      <ClusterCard
                        key={`${textOf(cluster?.cluster_id) || "cluster"}-${index}`}
                        cluster={cluster}
                        index={index}
                      />
                    ))}
                  </div>
                </div>
              )}

              <div
                data-testid="cross-check-unmatched"
                className="rounded-sm border bg-background p-2.5 space-y-1.5"
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="inline-flex items-center gap-1 text-[11px] font-heading font-semibold">
                    <SearchX
                      size={12}
                      className={unmatchedItems.length > 0 ? "text-rose-600 dark:text-rose-400" : "text-muted-foreground"}
                    />
                    Unmatched inputs
                  </span>
                  <span className="inline-flex items-center rounded-sm border bg-muted/30 px-1.5 py-0.5 text-[9px] font-mono text-muted-foreground">
                    {unmatchedItems.length}
                  </span>
                </div>
                {unmatchedItems.length === 0 ? (
                  <p className="text-[11px] font-body text-muted-foreground">
                    All inputs matched at least one lead.
                  </p>
                ) : (
                  <ul className="space-y-1">
                    {unmatchedItems.map((item, index) => (
                      <li
                        key={item.key}
                        data-testid={`cross-check-unmatched-item-${index}`}
                        className="rounded-sm border border-dashed px-2 py-1.5 space-y-1"
                      >
                        <pre className="whitespace-pre-wrap break-words font-mono text-[10px]">
                          {item.raw || "(empty input)"}
                        </pre>
                        <FieldChips fields={item.fields} />
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              {parsedInputCount > 0 && (
                <div className="rounded-sm border bg-background">
                  <button
                    type="button"
                    onClick={() => setShowParsedInputs((prev) => !prev)}
                    aria-expanded={showParsedInputs}
                    data-testid="cross-check-toggle-inputs"
                    className="flex w-full items-center justify-between gap-2 px-2.5 py-2 text-left transition-colors hover:bg-muted/40"
                  >
                    <span className="inline-flex items-center gap-1.5 text-[11px] font-body font-medium">
                      {showParsedInputs ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                      {showParsedInputs ? "Hide" : "Show"} parsed inputs ({parsedInputCount})
                    </span>
                    <span className="text-[9px] font-mono text-muted-foreground">raw + fields</span>
                  </button>
                  {showParsedInputs && (
                    <ul className="space-y-1 border-t px-2.5 py-2">
                      {view.inputs.map((input, index) => {
                        const item = input && typeof input === "object" ? input : {};
                        const matched = item.matched === true;
                        const sourceLabel = formatSource(item.source);
                        const matchCount = numberOr(item.match_count, 0);
                        return (
                          <li
                            key={`input-${index}`}
                            data-testid={`cross-check-input-${index}`}
                            className="rounded-sm border px-2 py-1.5 space-y-1"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="text-[9px] font-mono text-muted-foreground">#{index + 1}</span>
                              <span
                                className={cn(
                                  BADGE_BASE,
                                  matched
                                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"
                                    : "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400"
                                )}
                              >
                                {matched ? "Matched" : "Unmatched"}
                              </span>
                              {sourceLabel && (
                                <span className="text-[9px] font-mono text-muted-foreground">{sourceLabel}</span>
                              )}
                              {matched && matchCount > 0 && (
                                <span className="text-[9px] font-mono text-muted-foreground">
                                  {matchCount} match{matchCount === 1 ? "" : "es"}
                                </span>
                              )}
                            </div>
                            <pre className="whitespace-pre-wrap break-words font-mono text-[10px]">
                              {textOf(item.raw) || "(empty input)"}
                            </pre>
                            <FieldChips fields={item.fields} />
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              )}
            </div>
          ) : running ? (
            <div
              data-testid="cross-check-loading"
              role="status"
              className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground font-body"
            >
              <Loader2 size={16} className="animate-spin" /> Cross-checking pasted inputs against stored leads...
            </div>
          ) : error ? (
            <div
              data-testid="cross-check-error"
              role="alert"
              className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/10 px-3 py-3 text-sm text-destructive font-body"
            >
              <AlertCircle size={16} className="mt-0.5 shrink-0" />
              <div className="min-w-0">
                <div className="font-semibold">Cross-check failed</div>
                <div className="mt-0.5 break-words text-xs">{error}</div>
              </div>
            </div>
          ) : (
            <div
              data-testid="cross-check-empty"
              className="rounded-sm border border-dashed px-4 py-10 text-center font-body space-y-1.5"
            >
              <ScanSearch size={22} className="mx-auto text-muted-foreground" />
              <div className="text-sm font-medium">Find existing leads before you prospect</div>
              <div className="mx-auto max-w-md text-xs text-muted-foreground">
                Paste one business per line, CSV with a header row, or owner contact details. Inputs
                are matched against stored leads by phone, email, website/domain, name, address,
                and owner details.
              </div>
            </div>
          )}
        </div>

        <DialogFooter className="gap-2 border-t pt-2">
          <p className="mr-auto self-center text-[10px] font-body text-muted-foreground">
            Matches are grouped by shared business identity and never change lead data.
          </p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => handleOpenChange(false)}
            className="h-7 text-xs font-body rounded-sm"
            data-testid="cross-check-close"
          >
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
