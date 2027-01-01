import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  AlertCircle,
  Building2,
  ChevronDown,
  ChevronUp,
  Database,
  ExternalLink,
  FileSpreadsheet,
  Loader2,
  RefreshCw,
  Search,
  Trash2,
  Upload,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import OwnerDataImportDialog from "@/components/OwnerDataImportDialog";
import BusinessAffiliationList, {
  AFFILIATION_SCOPE_NOTE,
  MANUAL_BUSINESS_LOOKUP_LINKS,
} from "@/components/BusinessAffiliationList";
import {
  deleteOwnerDataset,
  errorDetail,
  formatDateTime,
  getBusinessRegistryStatus,
  listOwnerDatasets,
  lookupOwnerBusinesses,
  searchOwnerRecords,
  syncBusinessRegistry,
} from "@/lib/api";

const WA_SOS_URL = "https://ccfs.sos.wa.gov/#/AdvancedSearch";
const WA_DOR_URL = "https://secure.dor.wa.gov/gteunauth/?Link=Lookup";

const FIELD_LABELS = {
  name: "Owner name",
  business_name: "Business / LLC",
  registration_id: "Registration / UBI",
  registration_status: "Registration status",
  phone: "Phone",
  email: "Email",
  address: "Address",
  address2: "Address line 2",
  city: "City",
  state: "State",
  zip: "ZIP",
  county: "County",
};

const EMPTY_FILTERS = {
  q: "",
  name: "",
  phone: "",
  email: "",
  business: "",
  registration: "",
  address: "",
  city: "",
  zip: "",
  county: "",
  match: "all",
  business_match: "all",
};

const FILTER_DEFS = [
  { key: "name", label: "Owner name", placeholder: "e.g. Jane Doe", availability: ["name"] },
  {
    key: "phone",
    label: "Phone",
    placeholder: "e.g. 509-555-0100",
    availability: ["phone"],
    inputMode: "tel",
  },
  {
    key: "email",
    label: "Email",
    placeholder: "e.g. jane@example.com",
    availability: ["email"],
    inputMode: "email",
  },
  {
    key: "business",
    label: "Business / LLC",
    placeholder: "e.g. Acme Roofing LLC",
    availability: ["business_name"],
  },
  {
    key: "registration",
    label: "Registration / UBI",
    placeholder: "e.g. UBI-123 or Active",
    availability: ["registration_id", "registration_status"],
  },
  {
    key: "address",
    label: "Address",
    placeholder: "e.g. 123 Main St",
    availability: ["address", "address2"],
  },
  { key: "city", label: "City", placeholder: "e.g. Spokane", availability: ["city"] },
  { key: "zip", label: "ZIP", placeholder: "e.g. 99201", availability: ["zip"] },
  { key: "county", label: "County", placeholder: "e.g. Spokane", availability: ["county"] },
];

const numberFormat = new Intl.NumberFormat("en-US");

const formatCount = (value) => numberFormat.format(Number.isFinite(Number(value)) ? Number(value) : 0);

const formatPhone = (value) => {
  const raw = String(value || "").trim();
  const digits = raw.replace(/\D/g, "");
  if (digits.length === 10) {
    return `(${digits.slice(0, 3)}) ${digits.slice(3, 6)}-${digits.slice(6)}`;
  }
  if (digits.length === 11 && digits.startsWith("1")) {
    return `+1 (${digits.slice(1, 4)}) ${digits.slice(4, 7)}-${digits.slice(7)}`;
  }
  return raw || "—";
};

const webSearchUrl = (record) => {
  const parts = [record.name, record.business_name, record.city, record.state, "LLC business email"]
    .filter(Boolean)
    .join(" ");
  return `https://www.google.com/search?q=${encodeURIComponent(parts)}`;
};

const isFilterEnabled = (def, datasetFields) =>
  def.availability.some((field) => datasetFields.has(field));

const hasDraftFilters = (filters) =>
  Object.entries(filters).some(([key, value]) =>
    key === "match" || key === "business_match"
      ? value !== "all"
      : Boolean(String(value || "").trim())
  );

const DetailValue = ({ label, value, missing = false }) => (
  <div className="min-w-0">
    <dt className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground">
      {label}
    </dt>
    <dd
      className={`text-xs break-words mt-0.5 ${
        missing ? "text-muted-foreground italic" : "text-foreground"
      }`}
    >
      {value || "—"}
    </dd>
  </div>
);

export default function OwnerDataExplorer({ onOpenLead }) {
  const [datasets, setDatasets] = useState([]);
  const [datasetsLoading, setDatasetsLoading] = useState(true);
  const [datasetsError, setDatasetsError] = useState("");
  const [datasetId, setDatasetId] = useState("");
  const [filters, setFilters] = useState({ ...EMPTY_FILTERS });
  const [appliedFilters, setAppliedFilters] = useState({ ...EMPTY_FILTERS });
  const [sort, setSort] = useState("source");
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(50);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [reloadTick, setReloadTick] = useState(0);
  const [expandedId, setExpandedId] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState("");
  const [deletingId, setDeletingId] = useState("");
  const [registryStatus, setRegistryStatus] = useState(null);
  const [registryLoading, setRegistryLoading] = useState(true);
  const [registryError, setRegistryError] = useState("");
  const [registrySyncing, setRegistrySyncing] = useState(false);
  const [businessRunning, setBusinessRunning] = useState(false);
  const requestIdRef = useRef(0);

  const loadDatasets = useCallback(async (preferredId = "") => {
    setDatasetsLoading(true);
    setDatasetsError("");
    try {
      const res = await listOwnerDatasets();
      const list = Array.isArray(res?.datasets) ? res.datasets : [];
      setDatasets(list);
      setDatasetId((current) => {
        if (preferredId && list.some((item) => item.id === preferredId)) return preferredId;
        if (current && list.some((item) => item.id === current)) return current;
        return list[0]?.id || "";
      });
    } catch (err) {
      setDatasetsError(errorDetail(err, "Could not load owner datasets"));
    } finally {
      setDatasetsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDatasets();
  }, [loadDatasets]);

  const loadRegistryStatus = useCallback(async (silent = false) => {
    if (!silent) {
      setRegistryLoading(true);
      setRegistryError("");
    }
    try {
      const res = await getBusinessRegistryStatus();
      setRegistryStatus(res);
      return res;
    } catch (err) {
      if (!silent) {
        setRegistryError(errorDetail(err, "Could not load the L&I registry status"));
      }
      return null;
    } finally {
      if (!silent) setRegistryLoading(false);
    }
  }, []);

  useEffect(() => {
    loadRegistryStatus();
  }, [loadRegistryStatus]);

  const registrySyncState = registryStatus?.sync?.status || "not_synced";
  const registryReady = Boolean(registryStatus?.ready);
  const registryBusy = registrySyncing || registrySyncState === "running";

  // Poll while the server rebuilds the index. The interval is recursive so a
  // slow status request never stacks another one behind it.
  useEffect(() => {
    if (registrySyncState !== "running") return undefined;
    let cancelled = false;
    let timer = null;
    const check = async () => {
      const next = await loadRegistryStatus(true);
      if (cancelled) return;
      if (next && next.sync?.status !== "running") {
        setRegistrySyncing(false);
        if (next.sync?.status === "synced") {
          toast.success("L&I business registry index is ready");
        } else if (next.sync?.status === "error") {
          toast.error(
            next.ready
              ? "L&I index refresh failed. The previous index is still available."
              : "L&I index sync failed. Check the error and try again."
          );
        }
        setReloadTick((tick) => tick + 1);
        return;
      }
      timer = setTimeout(check, 2000);
    };
    timer = setTimeout(check, 1500);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [registrySyncState, loadRegistryStatus]);

  const selectedDataset = datasets.find((item) => item.id === datasetId) || null;
  const datasetFields = new Set(selectedDataset?.fields || []);
  const hasField = useCallback(
    (field) => datasetFields.has(field),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [selectedDataset?.fields]
  );

  const resetListingState = () => {
    setFilters({ ...EMPTY_FILTERS });
    setAppliedFilters({ ...EMPTY_FILTERS });
    setSort("source");
    setPage(1);
    setPerPage(50);
    setExpandedId("");
    setConfirmDeleteId("");
  };

  useEffect(() => {
    if (!datasetId) {
      requestIdRef.current += 1;
      setData(null);
      setLoading(false);
      setLoadError("");
      return undefined;
    }
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    setLoading(true);
    setLoadError("");
    const params = {
      dataset_id: datasetId,
      page,
      per_page: perPage,
      sort,
      match: appliedFilters.match,
      business_match: appliedFilters.business_match,
    };
    Object.entries(appliedFilters).forEach(([key, value]) => {
      if (
        key !== "match" &&
        key !== "business_match" &&
        String(value || "").trim()
      ) {
        params[key] = String(value).trim();
      }
    });
    searchOwnerRecords(params)
      .then((res) => {
        if (requestId !== requestIdRef.current) return;
        setData(res);
        if (res?.page && res.page !== page) setPage(res.page);
      })
      .catch((err) => {
        if (requestId !== requestIdRef.current) return;
        setLoadError(errorDetail(err, "Could not load owner records"));
        setData(null);
      })
      .finally(() => {
        if (requestId === requestIdRef.current) setLoading(false);
      });
    return undefined;
  }, [datasetId, appliedFilters, sort, page, perPage, reloadTick]);

  const handleDatasetChange = (nextId) => {
    resetListingState();
    setDatasetId(nextId);
  };

  const handleImported = async (dataset) => {
    resetListingState();
    if (dataset?.id) setDatasetId(dataset.id);
    setReloadTick((tick) => tick + 1);
    await loadDatasets(dataset?.id || "");
  };

  const refreshAll = async () => {
    await loadDatasets(datasetId);
    setReloadTick((tick) => tick + 1);
  };

  const applyFilters = (event) => {
    event.preventDefault();
    setPage(1);
    setExpandedId("");
    setAppliedFilters({ ...filters });
  };

  const clearFilters = () => {
    setFilters({ ...EMPTY_FILTERS });
    setAppliedFilters({ ...EMPTY_FILTERS });
    setPage(1);
    setExpandedId("");
  };

  const startRegistrySync = async () => {
    if (registryBusy) return;
    setRegistrySyncing(true);
    setRegistryError("");
    try {
      const res = await syncBusinessRegistry();
      if (res?.status) setRegistryStatus(res.status);
      toast.info("Syncing Washington L&I contractor data in the background...");
    } catch (err) {
      setRegistrySyncing(false);
      toast.error(errorDetail(err, "Could not start the L&I registry sync"));
      // A 409 can mean another tab already started a sync; load that state so
      // this page resumes polling and shows its progress.
      await loadRegistryStatus(true);
    }
  };

  const runBusinessLookup = async () => {
    if (!selectedDataset || businessRunning) return;
    if (!registryReady || registryBusy) {
      toast.info("Sync the Washington L&I contractor index first.");
      return;
    }
    setBusinessRunning(true);
    try {
      const res = await lookupOwnerBusinesses(selectedDataset.id);
      const result = res?.summary || {};
      toast.success(
        `Checked ${formatCount(result.business_checked || 0)} records: ${formatCount(
          result.business_matched || 0
        )} with registered affiliations, ${formatCount(
          result.business_unmatched || 0
        )} with no L&I index match`
      );
      setReloadTick((tick) => tick + 1);
    } catch (err) {
      toast.error(errorDetail(err, "Could not check owners against the L&I index"));
      await loadRegistryStatus(true);
    } finally {
      setBusinessRunning(false);
    }
  };

  const removeDataset = async () => {
    if (!selectedDataset || deletingId) return;
    setDeletingId(selectedDataset.id);
    try {
      const result = await deleteOwnerDataset(selectedDataset.id);
      toast.success(
        `Removed dataset and ${formatCount(result.records_deleted || 0)} owner records`
      );
      resetListingState();
      setDatasetId("");
      setData(null);
      await loadDatasets();
    } catch (err) {
      toast.error(errorDetail(err, "Could not remove this dataset"));
    } finally {
      setDeletingId("");
    }
  };

  const filtersActive = hasDraftFilters(appliedFilters);
  const draftDirty = hasDraftFilters(filters) || hasDraftFilters(appliedFilters);
  const summary = data?.summary || {};
  const total = data?.total || 0;
  const itemCount = data?.items?.length || 0;
  const staleBusinessCount = (data?.items || []).filter(
    (item) => item.business_stale
  ).length;
  const firstItem = itemCount ? (data.page - 1) * data.per_page + 1 : 0;
  const lastItem = itemCount ? firstItem + itemCount - 1 : 0;
  const missingRequested = [];
  if (selectedDataset) {
    if (!hasField("email")) missingRequested.push("email");
    if (!hasField("business_name") && !hasField("registration_id") && !hasField("registration_status")) {
      missingRequested.push("LLC / business registration");
    }
  }
  const ignoredCount = selectedDataset?.ignored_columns?.length || 0;

  const showEmailColumn = hasField("email");
  const showBusinessColumn =
    hasField("business_name") || hasField("registration_id") || hasField("registration_status");
  const tableColumns = ["owner", "phone"];
  if (showEmailColumn) tableColumns.push("email");
  if (showBusinessColumn) tableColumns.push("business");
  tableColumns.push(
    "address",
    "county",
    "matches",
    "businesses",
    "registry",
    "details"
  );
  const columnLabels = {
    owner: "Owner",
    phone: "Phone",
    email: "Email",
    business: "Business / registration",
    address: "Address",
    county: "County",
    matches: "LeadHunter matches",
    businesses: "Registered businesses",
    registry: "Manual lookup",
    details: "Details",
  };

  const toggleExpanded = (recordId) => {
    setExpandedId((current) => (current === recordId ? "" : recordId));
  };

  const renderMatch = (record, match, index) => (
    <div
      key={`${record.id}-${match.lead_id || index}`}
      data-testid={`owner-match-${record.id}-${match.lead_id || index}`}
      className="rounded-sm border bg-background p-2.5 space-y-1.5"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-xs font-medium break-words">
            {match.lead_name || "Unnamed lead"}
          </div>
          <div className="text-[11px] text-muted-foreground font-body">
            {[match.job?.category, match.job?.location].filter(Boolean).join(" · ") ||
              "Stored LeadHunter lead"}
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <Badge
            variant={match.confidence === "high" ? "default" : "secondary"}
            className="text-[10px] font-mono"
          >
            {match.confidence || "match"} · {match.score ?? "—"}
          </Badge>
          {typeof onOpenLead === "function" && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-6 text-[11px] px-2"
              onClick={() => onOpenLead(match)}
              data-testid={`owner-match-open-${record.id}-${match.lead_id || index}`}
            >
              Open lead
            </Button>
          )}
        </div>
      </div>
      <div className="flex flex-wrap gap-1">
        {(match.reasons || []).map((reason) => (
          <Badge
            key={reason.label}
            variant="outline"
            className="text-[10px] font-body font-normal"
          >
            {reason.label}
          </Badge>
        ))}
      </div>
      <div className="grid gap-x-4 gap-y-0.5 text-[11px] font-body text-muted-foreground sm:grid-cols-2">
        {match.lead_phone && (
          <span>
            Lead phone: <span className="text-foreground">{formatPhone(match.lead_phone)}</span>
          </span>
        )}
        {match.lead_email && (
          <span>
            Lead email: <span className="text-foreground break-all">{match.lead_email}</span>
          </span>
        )}
        {match.lead_address && (
          <span className="sm:col-span-2">
            Lead address: <span className="text-foreground">{match.lead_address}</span>
          </span>
        )}
        {match.owner_name && (
          <span>
            Owner: <span className="text-foreground">{match.owner_name}</span>
          </span>
        )}
        {match.owner_phone && (
          <span>
            Owner phone: <span className="text-foreground">{formatPhone(match.owner_phone)}</span>
          </span>
        )}
        {match.owner_email && (
          <span>
            Owner email: <span className="text-foreground break-all">{match.owner_email}</span>
          </span>
        )}
      </div>
    </div>
  );

  const renderRegistryPanel = () => {
    const sync = registryStatus?.sync || {};
    const source = registryStatus?.source || {};
    const counts = registryStatus?.counts || {};
    const status = registryStatus ? sync.status || "not_synced" : "loading";
    let statusLabel = "Not synced";
    let statusClass =
      "border-slate-500/40 bg-slate-500/10 text-slate-700 dark:text-slate-300";
    if (status === "loading") {
      statusLabel = "Checking status";
    } else if (sync.status === "running") {
      statusLabel = "Syncing";
      statusClass =
        "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-400";
    } else if (registryReady && sync.status === "error") {
      statusLabel = "Ready · refresh failed";
      statusClass =
        "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-400";
    } else if (registryReady) {
      statusLabel = "Ready";
      statusClass =
        "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400";
    } else if (sync.status === "error") {
      statusLabel = "Sync failed";
      statusClass =
        "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-400";
    }
    const fetched = Number(sync.rows_fetched || 0);
    const rowsTotal = Number(sync.rows_total || 0);
    const percent =
      rowsTotal > 0 ? Math.max(0, Math.min(100, Math.round((fetched / rowsTotal) * 100))) : 0;
    const errorText = registryError || sync.error;
    const sourceUpdated = formatDateTime(registryStatus?.source_updated_at);
    const lastSynced = formatDateTime(registryStatus?.last_synced_at);
    return (
      <section
        data-testid="business-registry-panel"
        className="rounded-sm border bg-card p-3 space-y-2.5"
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="flex items-center gap-1.5 font-heading text-xs font-semibold">
                <Building2 size={14} aria-hidden="true" />
                WA L&amp;I contractor affiliations
              </h2>
              <Badge
                variant="outline"
                data-testid="business-registry-status"
                data-status={status}
                className={`text-[10px] font-mono ${statusClass}`}
              >
                {statusLabel}
              </Badge>
            </div>
            <p className="text-[11px] text-muted-foreground font-body leading-relaxed max-w-3xl">
              Locally synced index of Washington licensed-contractor registrations.
              Matching runs on this server; no DOR or SOS lookup is automated.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => loadRegistryStatus()}
              disabled={registryLoading}
              data-testid="business-registry-refresh-status-btn"
              className="h-7 text-[11px]"
            >
              <RefreshCw
                size={11}
                className={`mr-1 ${registryLoading ? "animate-spin" : ""}`}
              />
              Refresh status
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={startRegistrySync}
              disabled={registryBusy || registryLoading}
              data-testid="business-registry-sync-btn"
              className="h-7 text-[11px]"
            >
              {registryBusy || registrySyncing ? (
                <Loader2 size={11} className="mr-1 animate-spin" />
              ) : (
                <RefreshCw size={11} className="mr-1" />
              )}
              {registryBusy
                ? "Syncing..."
                : registryReady
                  ? "Refresh L&I index"
                  : "Sync L&I index"}
            </Button>
          </div>
        </div>

        {sync.status === "running" && (
          <div
            data-testid="business-registry-progress"
            role="status"
            aria-live="polite"
            className="rounded-sm border border-sky-200 bg-sky-50 px-2.5 py-2 space-y-1.5 text-sky-900"
          >
            <div className="flex flex-wrap items-center justify-between gap-1 text-[11px] font-body">
              <span>{sync.message || "Syncing the Washington L&I index..."}</span>
              <span className="font-mono">
                {formatCount(fetched)} / {formatCount(rowsTotal)} rows · {percent}%
              </span>
            </div>
            <div
              className="h-1.5 overflow-hidden rounded-full bg-sky-200"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent}
              aria-label="L&I index sync progress"
            >
              <div
                className="h-full rounded-full bg-sky-600 transition-[width] duration-500"
                style={{ width: `${percent}%` }}
              />
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-0.5 text-[10px] font-mono">
              <span>
                General licenses: {formatCount(sync.datasets?.general?.rows_fetched || 0)}
                {sync.datasets?.general?.rows_total
                  ? ` / ${formatCount(sync.datasets.general.rows_total)}`
                  : ""}
              </span>
              <span>
                Principals: {formatCount(sync.datasets?.principals?.rows_fetched || 0)}
                {sync.datasets?.principals?.rows_total
                  ? ` / ${formatCount(sync.datasets.principals.rows_total)}`
                  : ""}
              </span>
            </div>
            {registryReady && (
              <p className="text-[10px] font-body text-sky-800">
                The previously synced index stays stored while this refresh runs, but
                matching is paused until it finishes.
              </p>
            )}
          </div>
        )}

        {errorText && (
          <div
            role="alert"
            data-testid="business-registry-error"
            className="flex items-start gap-1.5 rounded-sm border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-900 font-body"
          >
            <AlertCircle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
            <div className="min-w-0 space-y-0.5">
              <div className="break-words">{errorText}</div>
              {registryReady && (
                <div className="text-amber-800">
                  The previously completed index is still active and can be used for
                  lookups. Sync again to refresh it.
                </div>
              )}
            </div>
          </div>
        )}

        {registryReady && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] font-body">
            <Badge variant="secondary" className="text-[10px] font-mono">
              {formatCount(counts.affiliations || 0)} affiliations
            </Badge>
            <span className="text-muted-foreground">
              {formatCount(counts.active_affiliations || 0)} active licenses
            </span>
            <span className="text-muted-foreground/60">·</span>
            <span className="text-muted-foreground">
              {formatCount(counts.source_rows || 0)} L&amp;I source rows
            </span>
            {lastSynced && (
              <>
                <span className="text-muted-foreground/60">·</span>
                <span className="text-muted-foreground">Last synced {lastSynced}</span>
              </>
            )}
            {sourceUpdated && (
              <>
                <span className="text-muted-foreground/60">·</span>
                <span className="text-muted-foreground">Source updated {sourceUpdated}</span>
              </>
            )}
          </div>
        )}

        <div className="space-y-1 text-[11px] font-body text-muted-foreground leading-relaxed">
          <p>
            Source:{" "}
            <span className="text-foreground">
              {source.attribution || "Washington State Department of Labor & Industries"}
            </span>
            {source.license && (
              <>
                {" "}
                ·{" "}
                <a
                  href={source.license_url || "https://opendatacommons.org/licenses/pddl/1-0/"}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-primary hover:underline"
                >
                  {source.license}
                </a>
              </>
            )}
            {(source.datasets || []).length > 0 && (
              <>
                {" "}
                ·{" "}
                {source.datasets.map((dataset, index) => (
                  <Fragment key={dataset.id}>
                    {index > 0 ? " · " : ""}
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
              </>
            )}
          </p>
          <p>
            {source.coverage_note ||
              "Automatic coverage is limited to Washington licensed contractors."}{" "}
            {AFFILIATION_SCOPE_NOTE}
          </p>
          <p className="text-[10px] text-muted-foreground">
            Registered affiliations are not proof of ownership. A missing match means
            no match in the L&amp;I contractor index, not that the person owns no
            business.
          </p>
        </div>

        <div
          data-testid="business-registry-manual-links"
          className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t pt-2 text-[10px] font-body"
        >
          <span className="text-muted-foreground">Manual links only (never automated):</span>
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
    );
  };

  const renderRowDetail = (record) => {
    const missing = (field) => !hasField(field);
    const fullAddress = [
      record.address,
      record.address2,
      [record.city, record.state, record.zip].filter(Boolean).join(", "),
    ]
      .filter(Boolean)
      .join(", ");
    const registrationText = [
      record.registration_id,
      record.registration_status ? `(${record.registration_status})` : "",
    ]
      .filter(Boolean)
      .join(" ");
    return (
      <tr
        id={`owner-detail-${record.id}`}
        data-testid={`owner-row-detail-${record.id}`}
        className="border-b bg-muted/15"
      >
        <td colSpan={tableColumns.length} className="px-4 py-3">
          <div className="space-y-3">
            <dl className="grid gap-x-6 gap-y-2.5 sm:grid-cols-2 xl:grid-cols-3">
              <DetailValue
                label="Email"
                value={missing("email") ? "Not in this dataset" : record.email || "—"}
                missing={missing("email") || !record.email}
              />
              <DetailValue
                label="Business / LLC"
                value={
                  missing("business_name") ? "Not in this dataset" : record.business_name || "—"
                }
                missing={missing("business_name") || !record.business_name}
              />
              <DetailValue
                label="Registration / UBI"
                value={
                  missing("registration_id") && missing("registration_status")
                    ? "Not in this dataset"
                    : registrationText || "—"
                }
                missing={
                  (missing("registration_id") && missing("registration_status")) ||
                  !registrationText
                }
              />
              <DetailValue label="Full address" value={fullAddress} />
              <DetailValue
                label="County"
                value={missing("county") ? "Not in this dataset" : record.county || "—"}
                missing={missing("county") || !record.county}
              />
              <DetailValue
                label="Phone"
                value={record.phone ? formatPhone(record.phone) : "—"}
              />
            </dl>

            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="text-[11px] font-body font-medium text-foreground">
                Manual public-records lookup
              </span>
              <a
                href={WA_DOR_URL}
                target="_blank"
                rel="noopener noreferrer"
                data-testid={`owner-dor-detail-link-${record.id}`}
                className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline font-body"
              >
                WA DOR business lookup
                <ExternalLink size={11} aria-hidden="true" />
              </a>
              <a
                href={WA_SOS_URL}
                target="_blank"
                rel="noopener noreferrer"
                data-testid={`owner-registry-detail-link-${record.id}`}
                className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline font-body"
              >
                WA SOS advanced business search
                <ExternalLink size={11} aria-hidden="true" />
              </a>
              <a
                href={webSearchUrl(record)}
                target="_blank"
                rel="noopener noreferrer"
                data-testid={`owner-web-search-link-${record.id}`}
                className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline font-body"
              >
                Web search for business / email
                <ExternalLink size={11} aria-hidden="true" />
              </a>
              <span className="text-[11px] text-muted-foreground font-body">
                Opens externally — no lookup runs automatically.
              </span>
            </div>

            <div
              data-testid={`owner-business-detail-${record.id}`}
              className="space-y-2 border-t pt-3"
            >
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold">
                  <Building2 size={14} aria-hidden="true" />
                  Registered businesses (WA L&amp;I)
                </div>
                {record.business_checked && (
                  <Badge variant="outline" className="text-[10px] font-mono">
                    {record.business_match_count || 0} affiliation
                    {(record.business_match_count || 0) === 1 ? "" : "s"}
                  </Badge>
                )}
                {record.business_stale && (
                  <Badge
                    variant="outline"
                    className="border-amber-500/40 bg-amber-500/10 text-[10px] font-body text-amber-800 dark:text-amber-400"
                  >
                    Checked against an older index
                  </Badge>
                )}
              </div>
              {!record.business_checked ? (
                <p
                  data-testid={`owner-business-detail-unchecked-${record.id}`}
                  className="text-[11px] text-muted-foreground font-body"
                >
                  Not checked against the local L&amp;I contractor index. Use “Find
                  businesses for owners” after the index is ready.
                </p>
              ) : record.business_match_count > 0 ? (
                <>
                  <p className="text-[11px] text-muted-foreground font-body leading-relaxed">
                    {AFFILIATION_SCOPE_NOTE}
                  </p>
                  {record.business_stale && (
                    <p
                      data-testid={`owner-business-stale-detail-${record.id}`}
                      className="rounded-sm border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-900 font-body"
                    >
                      These results were checked against an older L&amp;I index. Run
                      “Find businesses for owners” again to refresh them.
                    </p>
                  )}
                  <BusinessAffiliationList
                    affiliations={record.business_affiliations}
                    testIdPrefix={`owner-business-affiliation-${record.id}`}
                  />
                  {(record.business_name_only_count || 0) > 0 && (
                    <p className="text-[11px] text-amber-800 dark:text-amber-400 font-body">
                      {record.business_name_only_count} name-only candidate
                      {record.business_name_only_count === 1 ? "" : "s"} matched only by
                      name. Confirm identity and ownership before relying on them.
                    </p>
                  )}
                  {record.business_matches_truncated && (
                    <p className="text-[11px] text-muted-foreground font-body">
                      Showing the first {record.business_affiliations?.length || 0} of{" "}
                      {record.business_match_count} registered affiliations for this
                      person.
                    </p>
                  )}
                </>
              ) : (
                <p
                  data-testid={`owner-business-detail-none-${record.id}`}
                  className="text-[11px] text-muted-foreground font-body leading-relaxed"
                >
                  No L&amp;I contractor index match for this owner name. This is not
                  proof that the person owns no business: the automatic index covers
                  registered WA contractor licenses only, and matching requires a
                  usable name. Use the manual DOR and SOS links for broader coverage.
                </p>
              )}
              {record.business_checked && record.business_checked_at && (
                <p className="text-[10px] font-mono text-muted-foreground">
                  Checked {formatDateTime(record.business_checked_at)}
                </p>
              )}
            </div>

            <div className="space-y-2 border-t pt-3">
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold">
                  <Building2 size={14} aria-hidden="true" />
                  LeadHunter cross-reference
                </div>
                <Badge variant="outline" className="text-[10px] font-mono">
                  {record.match_count || 0} match{record.match_count === 1 ? "" : "es"}
                </Badge>
              </div>
              {(record.matches || []).length === 0 ? (
                <p className="text-[11px] text-muted-foreground font-body">
                  No stored lead matched by owner phone, email, owner name, or business/LLC name.
                </p>
              ) : (
                <div className="space-y-2">
                  {record.matches.map((match, index) => renderMatch(record, match, index))}
                  {record.match_count > record.matches.length && (
                    <p className="text-[11px] text-muted-foreground font-body">
                      Showing the first {record.matches.length} of {record.match_count} matches.
                    </p>
                  )}
                </div>
              )}
            </div>
          </div>
        </td>
      </tr>
    );
  };

  const renderCell = (column, record) => {
    const isExpanded = expandedId === record.id;
    switch (column) {
      case "owner":
        return (
          <div className="min-w-0">
            <div className="text-sm font-medium break-words">{record.name || "—"}</div>
            {record.registration_status && !record.business_name && (
              <div className="text-[11px] text-muted-foreground">
                {record.registration_status}
              </div>
            )}
          </div>
        );
      case "phone":
        return <span className="text-xs font-mono whitespace-nowrap">{formatPhone(record.phone)}</span>;
      case "email":
        return (
          <span className="text-xs break-all">{record.email || "—"}</span>
        );
      case "business":
        return (
          <div className="min-w-0 space-y-0.5">
            <div className="text-xs break-words">{record.business_name || "—"}</div>
            {record.registration_id && (
              <div className="text-[11px] font-mono text-muted-foreground break-words">
                {record.registration_id}
                {record.registration_status ? ` · ${record.registration_status}` : ""}
              </div>
            )}
            {!record.registration_id && record.registration_status && (
              <div className="text-[11px] text-muted-foreground">{record.registration_status}</div>
            )}
          </div>
        );
      case "address": {
        const cityLine = [record.city, record.state, record.zip].filter(Boolean).join(", ");
        return (
          <div className="min-w-[180px]">
            <div className="text-xs">
              {record.address || "—"}
              {record.address2 ? ` ${record.address2}` : ""}
            </div>
            {cityLine && (
              <div className="text-[11px] text-muted-foreground font-body">{cityLine}</div>
            )}
          </div>
        );
      }
      case "county":
        return <span className="text-xs">{record.county || "—"}</span>;
      case "matches":
        return record.match_count > 0 ? (
          <Badge
            variant="secondary"
            className="text-[10px] font-mono whitespace-nowrap"
            title="Stored LeadHunter leads matched by phone, email, owner name, or business name"
          >
            {record.match_count} match{record.match_count === 1 ? "" : "es"}
          </Badge>
        ) : (
          <span className="text-[11px] text-muted-foreground">No match</span>
        );
      case "businesses":
        if (!record.business_checked) {
          return (
            <span
              data-testid={`owner-business-unchecked-${record.id}`}
              className="text-[11px] text-muted-foreground whitespace-nowrap"
            >
              Not checked
            </span>
          );
        }
        if (!(record.business_match_count > 0)) {
          return (
            <span
              data-testid={`owner-business-none-${record.id}`}
              title="No match in the Washington L&I contractor index. This is not proof that the person owns no business."
              className="text-[11px] text-muted-foreground whitespace-nowrap"
            >
              No L&amp;I match
            </span>
          );
        }
        return (
          <div className="space-y-0.5" data-testid={`owner-business-${record.id}`}>
            <Badge
              variant="secondary"
              data-testid={`owner-business-badge-${record.id}`}
              title="Registered L&I affiliations; not proof of ownership"
              className="text-[10px] font-mono whitespace-nowrap"
            >
              {record.business_match_count} affiliation
              {record.business_match_count === 1 ? "" : "s"}
            </Badge>
            {(record.business_corroborated_count || 0) > 0 && (
              <div className="text-[10px] text-emerald-700 dark:text-emerald-400">
                {record.business_corroborated_count} corroborated
              </div>
            )}
            {(record.business_name_only_count || 0) > 0 && (
              <div className="text-[10px] text-amber-800 dark:text-amber-400">
                {record.business_name_only_count} name-only
              </div>
            )}
            {record.business_stale && (
              <div
                data-testid={`owner-business-stale-${record.id}`}
                className="text-[10px] text-amber-800 dark:text-amber-400"
              >
                Older index
              </div>
            )}
          </div>
        );
      case "registry":
        return (
          <div className="flex flex-col items-start gap-1">
            <a
              href={WA_DOR_URL}
              target="_blank"
              rel="noopener noreferrer"
              data-testid={`owner-dor-link-${record.id}`}
              title="Open the WA Department of Revenue business lookup; search the owner or business name manually"
              className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline font-body whitespace-nowrap"
            >
              WA DOR
              <ExternalLink size={11} aria-hidden="true" />
            </a>
            <a
              href={WA_SOS_URL}
              target="_blank"
              rel="noopener noreferrer"
              data-testid={`owner-registry-link-${record.id}`}
              title="Open the WA Secretary of State advanced business search; search the owner or business name manually"
              className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline font-body whitespace-nowrap"
            >
              WA SOS
              <ExternalLink size={11} aria-hidden="true" />
            </a>
          </div>
        );
      case "details":
        return (
          <button
            type="button"
            onClick={() => toggleExpanded(record.id)}
            aria-expanded={isExpanded}
            aria-controls={`owner-detail-${record.id}`}
            data-testid={`owner-row-toggle-${record.id}`}
            className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline font-body whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            {isExpanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
            {isExpanded ? "Hide" : "Details"}
          </button>
        );
      default:
        return null;
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="owner-data-view">
      <header className="shrink-0 border-b bg-background px-4 py-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Database size={18} className="text-primary shrink-0" aria-hidden="true" />
              <h1 className="font-heading text-lg font-semibold tracking-tight">
                Owner &amp; Business Lookup
              </h1>
            </div>
            <p className="text-xs text-muted-foreground font-body mt-1 max-w-2xl leading-relaxed">
              Search imported owners, contacts, and business registrations. Optionally
              cross-reference records with your stored LeadHunter leads by phone, email,
              owner name, or business/LLC name, and check registered Washington L&amp;I
              contractor affiliations. DOR and SOS searches stay manual links.
            </p>
          </div>
          <Button
            type="button"
            size="sm"
            onClick={() => setImportOpen(true)}
            data-testid="owner-data-import-btn"
            className="h-8 text-xs shrink-0"
          >
            <Upload size={13} className="mr-1.5" />
            Import spreadsheet
          </Button>
        </div>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-[1440px] space-y-3 p-4">
          {datasetsError && (
            <div
              role="alert"
              data-testid="owner-datasets-error"
              className="rounded-sm border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 flex flex-wrap items-center justify-between gap-2"
            >
              <span className="flex items-start gap-1.5">
                <AlertCircle size={14} className="shrink-0 mt-0.5" />
                Could not load owner datasets: {datasetsError}
              </span>
              <button
                type="button"
                onClick={() => loadDatasets(datasetId)}
                className="underline font-medium hover:text-amber-950"
              >
                Retry
              </button>
            </div>
          )}

          {datasetsLoading && datasets.length === 0 ? (
            <div
              className="flex items-center justify-center gap-2 rounded-sm border bg-card px-4 py-12 text-sm text-muted-foreground"
              data-testid="owner-datasets-loading"
            >
              <Loader2 size={16} className="animate-spin" aria-hidden="true" />
              Loading owner datasets...
            </div>
          ) : datasets.length === 0 && !datasetsError ? (
            <>
              <div
                className="rounded-sm border border-dashed bg-card px-4 py-10 text-center space-y-3"
                data-testid="owner-data-empty"
              >
              <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full border border-dashed">
                <FileSpreadsheet size={20} className="text-muted-foreground" aria-hidden="true" />
              </div>
              <div className="space-y-1">
                <h2 className="font-heading text-base font-semibold">
                  Import an owner or business spreadsheet to start
                </h2>
                <p className="text-xs text-muted-foreground font-body max-w-lg mx-auto">
                  Upload .xlsx or .csv files with owner/contact columns and, when you have
                  them, business/LLC and registration columns. The original file is not kept.
                </p>
              </div>
              <Button
                type="button"
                size="sm"
                onClick={() => setImportOpen(true)}
                data-testid="owner-data-empty-import-btn"
                className="h-8 text-xs"
              >
                <Upload size={13} className="mr-1.5" />
                Import spreadsheet
              </Button>
              <p className="text-[11px] text-muted-foreground font-body max-w-lg mx-auto">
                Consumer-finance and demographic columns (income, credit band, home value,
                age, gender, marital status) are ignored at import and never stored or searched.
              </p>
              </div>
              {renderRegistryPanel()}
            </>
          ) : (
            <>
              {selectedDataset && (
                <section className="rounded-sm border bg-card p-3 space-y-2.5">
                  <div className="flex flex-wrap items-end gap-2">
                    <div className="min-w-[220px] flex-1 max-w-[460px] space-y-1">
                      <label
                        htmlFor="owner-dataset-select"
                        className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground"
                      >
                        Imported dataset
                      </label>
                      <Select
                        value={selectedDataset.id}
                        onValueChange={handleDatasetChange}
                        disabled={deletingId === selectedDataset.id}
                      >
                        <SelectTrigger
                          id="owner-dataset-select"
                          data-testid="owner-dataset-select"
                          className="h-8 text-xs"
                          aria-label="Imported owner dataset"
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {datasets.map((dataset) => (
                            <SelectItem key={dataset.id} value={dataset.id}>
                              {dataset.name} · {formatCount(dataset.record_count)} records
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={refreshAll}
                      disabled={datasetsLoading}
                      data-testid="owner-data-refresh-btn"
                      className="h-8 text-xs"
                    >
                      <RefreshCw
                        size={12}
                        className={`mr-1.5 ${datasetsLoading ? "animate-spin" : ""}`}
                      />
                      Refresh
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={runBusinessLookup}
                      disabled={
                        !registryReady ||
                        registryBusy ||
                        businessRunning ||
                        deletingId === selectedDataset.id
                      }
                      title={
                        registryReady
                          ? "Match owner names in this dataset against the local L&I contractor index"
                          : "Sync the L&I index before checking businesses"
                      }
                      data-testid="owner-business-lookup-btn"
                      className="h-8 text-xs"
                    >
                      {businessRunning ? (
                        <Loader2 size={12} className="mr-1.5 animate-spin" />
                      ) : (
                        <Building2 size={12} className="mr-1.5" />
                      )}
                      {businessRunning ? "Checking owners..." : "Find businesses for owners"}
                    </Button>
                    {confirmDeleteId === selectedDataset.id ? (
                      <div className="flex items-center gap-1.5">
                        <span className="text-[11px] text-destructive font-body">
                          Remove dataset and its records?
                        </span>
                        <Button
                          type="button"
                          variant="destructive"
                          size="sm"
                          onClick={removeDataset}
                          disabled={deletingId === selectedDataset.id}
                          data-testid="owner-dataset-remove-confirm-btn"
                          className="h-8 text-xs"
                        >
                          {deletingId === selectedDataset.id ? (
                            <Loader2 size={12} className="mr-1 animate-spin" />
                          ) : (
                            <Trash2 size={12} className="mr-1" />
                          )}
                          Remove
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          onClick={() => setConfirmDeleteId("")}
                          disabled={Boolean(deletingId)}
                          data-testid="owner-dataset-remove-cancel-btn"
                          className="h-8 text-xs"
                        >
                          Cancel
                        </Button>
                      </div>
                    ) : (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => setConfirmDeleteId(selectedDataset.id)}
                        data-testid="owner-dataset-remove-btn"
                        className="h-8 text-xs text-muted-foreground"
                      >
                        <Trash2 size={12} className="mr-1.5" />
                        Remove dataset
                      </Button>
                    )}
                  </div>

                  {registryStatus && !registryReady && !registryBusy && (
                    <p
                      data-testid="owner-business-sync-hint"
                      className="text-[11px] text-muted-foreground font-body"
                    >
                      Sync the WA L&amp;I contractor index in the panel below to check this
                      dataset for registered business affiliations.
                    </p>
                  )}
                  {registryBusy && (
                    <p className="text-[11px] text-muted-foreground font-body">
                      The L&amp;I index is being refreshed. Owner business lookup is
                      available when the sync finishes.
                    </p>
                  )}

                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-muted-foreground font-body">
                    <Badge variant="secondary" className="text-[10px] font-mono">
                      {formatCount(selectedDataset.record_count)} records
                    </Badge>
                    <span>
                      Source: <span className="text-foreground">{selectedDataset.filename}</span>
                    </span>
                    <span className="text-muted-foreground/60">·</span>
                    <span>
                      Fields:{" "}
                      <span className="text-foreground">
                        {(selectedDataset.fields || [])
                          .map((field) => FIELD_LABELS[field] || field)
                          .join(", ")}
                      </span>
                    </span>
                    {ignoredCount > 0 && (
                      <>
                        <span className="text-muted-foreground/60">·</span>
                        <span>
                          {ignoredCount} unsupported source column{ignoredCount === 1 ? "" : "s"}{" "}
                          ignored
                        </span>
                      </>
                    )}
                  </div>

                  {missingRequested.length > 0 && (
                    <div
                      data-testid="owner-missing-fields-note"
                      className="rounded-sm border border-sky-200 bg-sky-50 px-2.5 py-2 text-[11px] text-sky-900 font-body leading-relaxed"
                    >
                      This dataset has no {missingRequested.join(" or ")} column. Those
                      filters are disabled here. Use the <span className="font-medium">WA SOS</span>{" "}
                      or web-search links on a record for manual verification, or import a
                      spreadsheet that includes those columns to search them directly.
                    </div>
                  )}
                </section>
              )}

              {selectedDataset && renderRegistryPanel()}

              {selectedDataset && (
                <form
                  onSubmit={applyFilters}
                  data-testid="owner-filter-form"
                  className="rounded-sm border bg-card p-3 space-y-3"
                >
                  <div className="space-y-1">
                    <label
                      htmlFor="owner-filter-q"
                      className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground"
                    >
                      Search all fields
                    </label>
                    <div className="relative">
                      <Search
                        size={13}
                        className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground"
                        aria-hidden="true"
                      />
                      <Input
                        id="owner-filter-q"
                        data-testid="owner-data-search"
                        value={filters.q}
                        onChange={(event) =>
                          setFilters((current) => ({ ...current, q: event.target.value }))
                        }
                        placeholder="Search owner name, phone, email, LLC, registration, or address..."
                        className="h-8 pl-8 text-xs"
                        maxLength={300}
                      />
                    </div>
                  </div>

                  <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
                    {FILTER_DEFS.map((def) => {
                      const enabled = isFilterEnabled(def, datasetFields);
                      return (
                        <div key={def.key} className="space-y-1">
                          <label
                            htmlFor={`owner-filter-${def.key}`}
                            className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground block"
                          >
                            {def.label}
                          </label>
                          <Input
                            id={`owner-filter-${def.key}`}
                            data-testid={`owner-filter-${def.key}`}
                            value={filters[def.key]}
                            onChange={(event) =>
                              setFilters((current) => ({
                                ...current,
                                [def.key]: event.target.value,
                              }))
                            }
                            placeholder={enabled ? def.placeholder : "Not in this dataset"}
                            disabled={!enabled}
                            title={
                              enabled
                                ? undefined
                                : `This dataset has no ${def.label.toLowerCase()} column`
                            }
                            inputMode={def.inputMode}
                            maxLength={300}
                            className="h-8 text-xs disabled:bg-muted/40 disabled:text-muted-foreground"
                          />
                        </div>
                      );
                    })}
                    <div className="space-y-1">
                      <label
                        htmlFor="owner-filter-match"
                        className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground block"
                      >
                        LeadHunter match
                      </label>
                      <Select
                        value={filters.match}
                        onValueChange={(value) =>
                          setFilters((current) => ({ ...current, match: value }))
                        }
                      >
                        <SelectTrigger
                          id="owner-filter-match"
                          data-testid="owner-filter-match"
                          className="h-8 text-xs"
                          aria-label="Filter by LeadHunter match"
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="all">Any match status</SelectItem>
                          <SelectItem value="matched">Matched to LeadHunter leads</SelectItem>
                          <SelectItem value="unmatched">No LeadHunter match</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-1">
                      <label
                        htmlFor="owner-filter-business-match"
                        className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground block"
                      >
                        Registered businesses (L&amp;I)
                      </label>
                      <Select
                        value={filters.business_match}
                        onValueChange={(value) =>
                          setFilters((current) => ({ ...current, business_match: value }))
                        }
                      >
                        <SelectTrigger
                          id="owner-filter-business-match"
                          data-testid="owner-filter-business-match"
                          className="h-8 text-xs"
                          aria-label="Filter by L&I registered business affiliation"
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="all">Any business check status</SelectItem>
                          <SelectItem value="matched">Has L&amp;I affiliation match</SelectItem>
                          <SelectItem value="corroborated">
                            Corroborated affiliation (medium/high)
                          </SelectItem>
                          <SelectItem value="unmatched">Checked, no index match</SelectItem>
                          <SelectItem value="unchecked">Not checked / unusable name</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      type="submit"
                      size="sm"
                      data-testid="owner-filter-apply"
                      className="h-8 text-xs"
                    >
                      <Search size={12} className="mr-1.5" />
                      Apply filters
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={clearFilters}
                      disabled={!draftDirty}
                      data-testid="owner-filter-clear"
                      className="h-8 text-xs"
                    >
                      Clear filters
                    </Button>
                    {filtersActive && !loading && (
                      <span className="text-[11px] text-muted-foreground font-body">
                        Filters are applied
                      </span>
                    )}
                  </div>
                </form>
              )}

              {selectedDataset && (
                <section className="rounded-sm border bg-card">
                  <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 border-b">
                    <div
                      className="text-xs text-muted-foreground font-body min-w-0"
                      data-testid="owner-results-summary"
                    >
                      {data ? (
                        <>
                          {total > 0 ? (
                            <>
                              Showing{" "}
                              <span className="text-foreground font-medium">
                                {formatCount(firstItem)}–{formatCount(lastItem)}
                              </span>{" "}
                              of{" "}
                              <span className="text-foreground font-medium">
                                {formatCount(total)}
                              </span>{" "}
                              {filtersActive ? "filtered records" : "records"}
                            </>
                          ) : (
                            <>No records match the current filters</>
                          )}
                          <span className="mx-1.5 text-muted-foreground/50">·</span>
                          <span data-testid="owner-records-total">
                            {formatCount(summary.records || 0)} total
                          </span>
                          <span className="mx-1.5 text-muted-foreground/50">·</span>
                          <span data-testid="owner-records-matched">
                            {formatCount(summary.matched || 0)} matched to stored leads
                          </span>
                        </>
                      ) : loading ? (
                        "Loading owner records..."
                      ) : (
                        "Owner records"
                      )}
                      {data && (
                        <div
                          data-testid="owner-business-summary"
                          className="mt-1 text-[11px] font-body text-muted-foreground leading-snug"
                        >
                          L&amp;I index:{" "}
                          <span className="text-foreground">
                            {formatCount(summary.business_checked || 0)} checked
                          </span>{" "}
                          · {formatCount(summary.business_matched || 0)} with registered
                          affiliations ({formatCount(summary.business_corroborated || 0)}{" "}
                          corroborated, {formatCount(summary.business_name_only || 0)}{" "}
                          name-only) · {formatCount(summary.business_unmatched || 0)} no
                          index match · {formatCount(summary.business_unchecked || 0)} not
                          checked
                        </div>
                      )}
                      {staleBusinessCount > 0 && (
                        <div
                          data-testid="owner-business-stale-notice"
                          className="mt-1 text-[11px] font-body text-amber-800 dark:text-amber-400"
                        >
                          {staleBusinessCount} record{staleBusinessCount === 1 ? "" : "s"} on
                          this page {staleBusinessCount === 1 ? "was" : "were"} checked against
                          an older L&amp;I index. Run “Find businesses for owners” again to
                          refresh.
                        </div>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <div className="flex items-center gap-1.5">
                        <span className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground">
                          Sort
                        </span>
                        <Select
                          value={sort}
                          onValueChange={(value) => {
                            setSort(value);
                            setPage(1);
                            setExpandedId("");
                          }}
                        >
                          <SelectTrigger
                            data-testid="owner-sort-select"
                            className="h-7 w-[132px] text-xs"
                            aria-label="Sort owner records"
                          >
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="source">Source order</SelectItem>
                            <SelectItem value="name">Name A–Z</SelectItem>
                            <SelectItem value="city">City A–Z</SelectItem>
                            <SelectItem value="zip">ZIP</SelectItem>
                          </SelectContent>
                        </Select>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[10px] font-mono uppercase tracking-wide text-muted-foreground">
                          Rows
                        </span>
                        <Select
                          value={String(perPage)}
                          onValueChange={(value) => {
                            setPerPage(Number(value));
                            setPage(1);
                            setExpandedId("");
                          }}
                        >
                          <SelectTrigger
                            data-testid="owner-per-page-select"
                            className="h-7 w-[72px] text-xs"
                            aria-label="Owner records per page"
                          >
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="25">25</SelectItem>
                            <SelectItem value="50">50</SelectItem>
                            <SelectItem value="100">100</SelectItem>
                          </SelectContent>
                        </Select>
                      </div>
                    </div>
                  </div>

                  {loadError && (
                    <div
                      role="alert"
                      data-testid="owner-records-error"
                      className="m-3 rounded-sm border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 flex flex-wrap items-center justify-between gap-2"
                    >
                      <span className="flex items-start gap-1.5">
                        <AlertCircle size={14} className="shrink-0 mt-0.5" />
                        {loadError}
                      </span>
                      <button
                        type="button"
                        onClick={() => setReloadTick((tick) => tick + 1)}
                        className="underline font-medium hover:text-amber-950"
                      >
                        Retry
                      </button>
                    </div>
                  )}

                  {loading && !data ? (
                    <div
                      className="flex items-center justify-center gap-2 px-4 py-10 text-xs text-muted-foreground"
                      data-testid="owner-records-loading"
                    >
                      <Loader2 size={15} className="animate-spin" aria-hidden="true" />
                      Loading owner records...
                    </div>
                  ) : data && data.items?.length > 0 ? (
                    <>
                      <div className="overflow-x-auto">
                        <table
                          className="w-full min-w-[1120px] text-left"
                          data-testid="owner-data-table"
                        >
                          <thead className="border-b bg-muted/30">
                            <tr>
                              {tableColumns.map((column) => (
                                <th
                                  key={column}
                                  scope="col"
                                  className="px-3 py-2 text-[10px] font-mono uppercase tracking-wide text-muted-foreground whitespace-nowrap"
                                >
                                  {columnLabels[column]}
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {data.items.map((record) => {
                              const isExpanded = expandedId === record.id;
                              return (
                                <Fragment key={record.id}>
                                  <tr
                                    data-testid={`owner-row-${record.id}`}
                                    className={`border-b align-top ${
                                      isExpanded ? "bg-muted/20" : "hover:bg-muted/20"
                                    }`}
                                  >
                                    {tableColumns.map((column) => (
                                      <td key={column} className="px-3 py-2">
                                        {renderCell(column, record)}
                                      </td>
                                    ))}
                                  </tr>
                                  {isExpanded && renderRowDetail(record)}
                                </Fragment>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2.5">
                        <div className="text-[11px] text-muted-foreground font-body">
                          Page{" "}
                          <span className="text-foreground font-medium">{data.page}</span> of{" "}
                          <span className="text-foreground font-medium">{data.total_pages}</span>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => {
                              setPage((current) => Math.max(1, current - 1));
                              setExpandedId("");
                            }}
                            disabled={data.page <= 1 || loading}
                            data-testid="owner-prev-page"
                            className="h-7 text-xs"
                          >
                            Previous
                          </Button>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => {
                              setPage((current) => Math.min(data.total_pages, current + 1));
                              setExpandedId("");
                            }}
                            disabled={data.page >= data.total_pages || loading}
                            data-testid="owner-next-page"
                            className="h-7 text-xs"
                          >
                            Next
                          </Button>
                        </div>
                      </div>
                    </>
                  ) : data ? (
                    <div
                      className="px-4 py-8 text-center space-y-2"
                      data-testid="owner-records-empty"
                    >
                      <p className="text-sm font-medium">No owner records match these filters.</p>
                      <p className="text-xs text-muted-foreground font-body">
                        Try a shorter search term or clear the filters.
                      </p>
                      {draftDirty && (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={clearFilters}
                          className="h-7 text-xs"
                        >
                          Clear filters
                        </Button>
                      )}
                    </div>
                  ) : null}
                </section>
              )}
            </>
          )}
        </div>
      </div>

      <OwnerDataImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onImported={handleImported}
      />
    </div>
  );
}
