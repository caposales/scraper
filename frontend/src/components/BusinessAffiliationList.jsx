import { Building2, ExternalLink, MapPin, Phone } from "lucide-react";
import { Badge } from "@/components/ui/badge";

export const MANUAL_BUSINESS_LOOKUP_LINKS = [
  {
    shortLabel: "WA DOR business lookup",
    name: "WA Department of Revenue business lookup",
    url: "https://secure.dor.wa.gov/gteunauth/?Link=Lookup",
  },
  {
    shortLabel: "WA SOS advanced business search",
    name: "WA Secretary of State advanced business search",
    url: "https://ccfs.sos.wa.gov/#/AdvancedSearch",
  },
];

export const AFFILIATION_SCOPE_NOTE =
  "Registered affiliations from Washington L&I contractor-license data — not proof of ownership. A missing match is not proof that a person owns no business.";

const ROLE_LABELS = {
  principal: "Principal",
  primary_principal: "Primary principal",
};

const CONFIDENCE_STYLES = {
  high: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  medium: "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400",
  low: "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-400",
};

const textOf = (value) => (value == null ? "" : String(value).trim());

const dateOnly = (value) => {
  const text = textOf(value);
  return text ? text.split("T")[0] : "";
};

const phoneText = (value) => {
  const raw = textOf(value);
  const digits = raw.replace(/\D/g, "");
  if (digits.length === 10) return `(${digits.slice(0, 3)}) ${digits.slice(3, 6)}-${digits.slice(6)}`;
  if (digits.length === 11 && digits.startsWith("1")) {
    return `+1 (${digits.slice(1, 4)}) ${digits.slice(4, 7)}-${digits.slice(7)}`;
  }
  return raw;
};

/**
 * Render ranked, source-labelled registered affiliations for one person.
 * Callers own the "no match" and "not checked" wording around this list.
 */
export default function BusinessAffiliationList({
  affiliations,
  testIdPrefix = "business-affiliation",
}) {
  const items = Array.isArray(affiliations) ? affiliations : [];
  if (items.length === 0) return null;
  return (
    <div className="space-y-2" data-testid={`${testIdPrefix}-list`}>
      {items.map((affiliation, index) => {
        const item = affiliation && typeof affiliation === "object" ? affiliation : {};
        const businessName = textOf(item.business_name) || "Registered business";
        const confidence = textOf(item.confidence).toLowerCase() || "low";
        const score = item.confidence_score ?? item.score;
        const reasonLabels = (Array.isArray(item.reasons) ? item.reasons : []).map(textOf).filter(Boolean);
        const roles = (Array.isArray(item.roles) ? item.roles : [])
          .map((role) => ROLE_LABELS[role] || textOf(role))
          .filter(Boolean);
        const licenseNumbers = (Array.isArray(item.license_numbers) ? item.license_numbers : [item.license_number])
          .map(textOf)
          .filter(Boolean);
        const licenseTypes = (Array.isArray(item.license_types) ? item.license_types : [])
          .map((entry) => textOf(entry?.description || entry?.code))
          .filter(Boolean);
        if (licenseTypes.length === 0 && textOf(item.license_type)) {
          licenseTypes.push(textOf(item.license_type));
        }
        const licenseStatus = textOf(item.license_status);
        const street = [textOf(item.address), textOf(item.address2)].filter(Boolean).join(" ");
        const cityLine = [textOf(item.city), textOf(item.state), textOf(item.zip)].filter(Boolean).join(", ");
        const start = dateOnly(item.principal_start_date);
        const end = dateOnly(item.principal_end_date);
        const datasetUrls = (Array.isArray(item.source_urls) ? item.source_urls : [])
          .map(textOf)
          .filter((url) => /^https?:\/\//i.test(url));
        return (
          <article
            key={`${textOf(item.ubi) || textOf(item.license_number) || businessName}-${index}`}
            data-testid={`${testIdPrefix}-${index}`}
            className="rounded-sm border bg-background p-2.5 space-y-2"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-start gap-1.5 text-xs font-semibold">
                  <Building2 size={13} className="mt-0.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                  <span className="break-words">{businessName}</span>
                </div>
                <div className="mt-0.5 text-[11px] font-body text-muted-foreground">
                  {roles.length ? roles.join(" · ") : "Registered role"}
                  {item.corroborated ? " · corroborated" : " · name-only candidate"}
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                <Badge
                  variant="outline"
                  className={`text-[10px] font-mono ${CONFIDENCE_STYLES[confidence] || CONFIDENCE_STYLES.low}`}
                >
                  {confidence} confidence
                  {score != null && score !== "" ? ` · ${score}` : ""}
                </Badge>
                <Badge variant="outline" className="text-[10px] font-body font-normal">
                  {item.active ? "Active license" : "Inactive / historical"}
                </Badge>
              </div>
            </div>

            {reasonLabels.length > 0 && (
              <div className="flex flex-wrap gap-1">
                {reasonLabels.map((label) => (
                  <Badge key={label} variant="secondary" className="text-[10px] font-body font-normal">
                    {label}
                  </Badge>
                ))}
              </div>
            )}

            <dl className="grid gap-x-4 gap-y-1 text-[11px] font-body sm:grid-cols-2">
              <div className="min-w-0">
                <dt className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">UBI</dt>
                <dd className="break-words">{textOf(item.ubi) || "—"}</dd>
              </div>
              <div className="min-w-0">
                <dt className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">License</dt>
                <dd className="break-words">
                  {licenseNumbers.length ? licenseNumbers.join(", ") : "—"}
                  {licenseStatus ? ` · ${licenseStatus}` : ""}
                </dd>
              </div>
              <div className="min-w-0">
                <dt className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">License / business type</dt>
                <dd className="break-words">
                  {[licenseTypes.join("; "), textOf(item.business_type)].filter(Boolean).join(" · ") || "—"}
                </dd>
              </div>
              <div className="min-w-0">
                <dt className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">Principal dates</dt>
                <dd>
                  {start || end
                    ? `${start || "—"} to ${end || "present"}`
                    : "Not reported"}
                </dd>
              </div>
              {(street || cityLine) && (
                <div className="min-w-0 sm:col-span-2">
                  <dt className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">License address</dt>
                  <dd className="flex items-start gap-1">
                    <MapPin size={11} className="mt-0.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                    <span className="break-words">
                      {[street, cityLine].filter(Boolean).join(", ")}
                    </span>
                  </dd>
                </div>
              )}
              {textOf(item.phone) && (
                <div className="min-w-0 sm:col-span-2">
                  <dt className="text-[9px] font-mono uppercase tracking-wide text-muted-foreground">License phone</dt>
                  <dd className="flex items-center gap-1">
                    <Phone size={11} className="shrink-0 text-muted-foreground" aria-hidden="true" />
                    {phoneText(item.phone)}
                  </dd>
                </div>
              )}
            </dl>

            {datasetUrls.length > 0 && (
              <div className="flex flex-wrap gap-x-3 gap-y-1 border-t pt-1.5">
                {datasetUrls.map((url) => (
                  <a
                    key={url}
                    href={url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-[10px] font-body text-primary hover:underline"
                  >
                    L&amp;I source dataset
                    <ExternalLink size={10} aria-hidden="true" />
                  </a>
                ))}
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}
