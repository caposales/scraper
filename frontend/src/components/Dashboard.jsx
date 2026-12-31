import { useState, useEffect, useCallback, useRef } from "react";
import axios from "axios";
import { toast } from "sonner";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Tooltip, TooltipContent, TooltipProvider, TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter,
} from "@/components/ui/dialog";
import {
  Search, MapPin, Download, Mail, Trash2, Globe, Loader2, AlertCircle,
  Users, AtSign, Target, Menu, X, ChevronRight, MessageSquareWarning,
  BarChart3, Plus, Clock, CalendarClock, Pause, Play, Phone, Sparkles, UserSearch,
  Bug, RefreshCw, ChevronDown, ChevronUp, CheckCircle2,
  ClipboardList, GitMerge, History, Settings2, ShieldOff, XCircle, RotateCcw,
  Database, ScanSearch,
} from "lucide-react";
import LeadTable from "@/components/LeadTable";
import CrossCheckDialog from "@/components/CrossCheckDialog";
import OwnerDataExplorer from "@/components/OwnerDataExplorer";
import ReviewQueueDialog from "@/components/ReviewQueueDialog";
import DuplicatesDialog from "@/components/DuplicatesDialog";
import AuditHistoryDialog from "@/components/AuditHistoryDialog";
import SuppressionsDialog from "@/components/SuppressionsDialog";
import OutreachSettingsDialog from "@/components/OutreachSettingsDialog";
import {
  API, errorDetail, configWarnings, filenameFromDisposition, safeDownloadFilename,
} from "@/lib/api";

const OWNER_HEARTBEAT_STALE_MS = 5 * 60 * 1000;
const JOB_TERMINAL_STATUSES = ["completed", "error", "cancelled"];
const JOB_ACTIVE_STATUSES = [
  "pending",
  "scraping",
  "extracting_emails",
  "enriching",
  "analyzing_reviews",
  "investigating",
];

const jobIsCancelable = (job) => {
  if (!job || job.cancel_requested) return false;
  if (JOB_ACTIVE_STATUSES.includes(job.status)) return true;
  if (job.owner_status === "running" && !job.owner_cancel_requested) return true;
  if (job.active_task) return true;
  return false;
};

const jobIsRetryable = (job) =>
  !!job &&
  ["error", "cancelled"].includes(job.status) &&
  job.owner_status !== "running" &&
  !job.active_task;

const jobIsCancelling = (job) =>
  !!job &&
  (!!job.cancel_requested ||
    (job.owner_status === "running" && !!job.owner_cancel_requested));

const csvFallbackFilename = (job) => {
  const raw = `${job?.category || "leads"}_${job?.location || "export"}`;
  const clean = raw
    .replace(/[^A-Za-z0-9._-]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 120);
  const base = clean || "leads_export";
  return base.toLowerCase().endsWith(".csv") ? base : `${base}.csv`;
};

const QUICK_CATEGORIES = [
  "Dentists",
  "Chiropractors",
  "Landscaping",
  "Plumbing",
  "HVAC",
  "Roofing",
  "Auto Repair",
  "Restaurants",
  "Real Estate",
  "Attorneys",
];

export default function Dashboard() {
  const [category, setCategory] = useState("");
  const [location, setLocation] = useState("");
  const [jobs, setJobs] = useState([]);
  const [selectedJobId, setSelectedJobId] = useState(null);
  const [selectedJob, setSelectedJob] = useState(null);
  const [stats, setStats] = useState({
    total_jobs: 0,
    total_leads: 0,
    total_emails: 0,
    total_phones: 0,
    avg_lead_score: 0,
  });
  const [isLoading, setIsLoading] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(() => {
    if (typeof window === "undefined") return true;
    return window.innerWidth >= 1024;
  });
  const [googlePlacesConfigured, setGooglePlacesConfigured] = useState(false);
  const [config, setConfig] = useState(null);
  const [configLoading, setConfigLoading] = useState(false);
  const [configError, setConfigError] = useState(null);
  const [jobsError, setJobsError] = useState(null);
  const [statsError, setStatsError] = useState(null);
  const [statsLoaded, setStatsLoaded] = useState(false);
  const [schedulesError, setSchedulesError] = useState(null);
  const [jobLoadError, setJobLoadError] = useState(null);

  // Schedules
  const [schedules, setSchedules] = useState([]);
  const [showScheduleDialog, setShowScheduleDialog] = useState(false);
  const [schedFreq, setSchedFreq] = useState("weekly");

  // Batch mode
  const [batchMode, setBatchMode] = useState(false);
  const [locations, setLocations] = useState([""]);

  // Error log
  const [showErrorLog, setShowErrorLog] = useState(false);
  const [errors, setErrors] = useState([]);
  const [errorLogTotal, setErrorLogTotal] = useState(0);
  const [errorLogFile, setErrorLogFile] = useState("");
  const [errorLogLoading, setErrorLogLoading] = useState(false);
  const [errorLogLoadError, setErrorLogLoadError] = useState(null);
  const [expandedErrorId, setExpandedErrorId] = useState(null);

  // Global leads view (KPI click)
  const [globalView, setGlobalView] = useState(null); // "all" | "emails" | "phones" | null
  const [globalLeads, setGlobalLeads] = useState([]);
  const [globalTotal, setGlobalTotal] = useState(0);
  const [globalPage, setGlobalPage] = useState(1);
  const [globalLoading, setGlobalLoading] = useState(false);
  const [globalError, setGlobalError] = useState(null); // { message, page } | null
  const [highlightLeadId, setHighlightLeadId] = useState(null);

  // Workspace navigation and global actions that do not depend on a selected job
  const [mainView, setMainView] = useState("leads");
  const [showGlobalCrossCheck, setShowGlobalCrossCheck] = useState(false);

  // Review / outreach operations dialogs
  const [showReviewQueue, setShowReviewQueue] = useState(false);
  const [showDuplicates, setShowDuplicates] = useState(false);
  const [showAudit, setShowAudit] = useState(false);
  const [showSuppressions, setShowSuppressions] = useState(false);
  const [showSettings, setShowSettings] = useState(false);

  const selectedJobIdRef = useRef(null);
  const ownerSnapshotRef = useRef(null);
  const highlightTimerRef = useRef(null);
  const globalRequestRef = useRef(0);
  const errorLogTriggerRef = useRef(null);
  const scheduleTriggerRef = useRef(null);
  const globalTriggerRef = useRef(null);
  const reviewQueueTriggerRef = useRef(null);
  const duplicatesTriggerRef = useRef(null);
  const auditTriggerRef = useRef(null);
  const suppressionsTriggerRef = useRef(null);
  const settingsTriggerRef = useRef(null);
  const globalCrossCheckTriggerRef = useRef(null);

  const fetchJobs = useCallback(async () => {
    try {
      const res = await axios.get(`${API}/scrape/jobs`);
      setJobs(Array.isArray(res.data) ? res.data : []);
      setJobsError(null);
    } catch (e) {
      console.error("Failed to fetch jobs", e);
      setJobsError(errorDetail(e, "Could not load jobs"));
    }
  }, []);

  const fetchStats = useCallback(async () => {
    try {
      const res = await axios.get(`${API}/scrape/stats`);
      setStats(res.data);
      setStatsLoaded(true);
      setStatsError(null);
    } catch (e) {
      console.error("Failed to fetch stats", e);
      setStatsError(errorDetail(e, "Could not load summary stats"));
    }
  }, []);

  const fetchErrors = useCallback(async ({ silent = false } = {}) => {
    if (!silent) setErrorLogLoading(true);
    try {
      const res = await axios.get(`${API}/errors?limit=100`);
      setErrors(res.data.errors || []);
      setErrorLogTotal(res.data.total || 0);
      setErrorLogFile(res.data.log_file || "");
      setErrorLogLoadError(null);
    } catch (e) {
      console.error("Failed to fetch error log", e);
      setErrorLogLoadError(errorDetail(e, "Could not load the error log"));
    } finally {
      if (!silent) setErrorLogLoading(false);
    }
  }, []);

  const fetchSchedules = useCallback(async () => {
    try {
      const res = await axios.get(`${API}/schedules`);
      setSchedules(Array.isArray(res.data) ? res.data : []);
      setSchedulesError(null);
    } catch (e) {
      console.error("Failed to fetch schedules", e);
      setSchedulesError(errorDetail(e, "Could not load schedules"));
    }
  }, []);

  const fetchConfig = useCallback(async () => {
    setConfigLoading(true);
    try {
      const res = await axios.get(`${API}/config`);
      const data = res.data || null;
      setConfig(data);
      setGooglePlacesConfigured(!!data?.google_places_configured);
      setConfigError(null);
      return data;
    } catch (e) {
      console.error("Failed to fetch config", e);
      setConfigError(errorDetail(e, "Could not load outreach configuration"));
      return null;
    } finally {
      setConfigLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchConfig();
    fetchJobs();
    fetchStats();
    fetchSchedules();
  }, [fetchConfig, fetchJobs, fetchStats, fetchSchedules]);

  useEffect(() => {
    fetchErrors({ silent: true });
    const interval = setInterval(() => fetchErrors({ silent: true }), 15000);
    return () => clearInterval(interval);
  }, [fetchErrors]);

  // Report uncaught browser errors to the backend log so UI failures are visible too.
  useEffect(() => {
    const report = (message, stack, source) => {
      if (!message) return;
      const text = String(message);
      if (/ResizeObserver loop|PerformanceServerTiming/i.test(text)) return;
      axios.post(`${API}/errors/client`, {
        message: text.slice(0, 2000),
        stack: stack ? String(stack).slice(0, 8000) : null,
        source,
        context: { url: window.location.href },
      }).catch(() => {});
    };
    const onError = (event) => {
      report(event.message, event.error?.stack, "window.error");
    };
    const onUnhandledRejection = (event) => {
      const reason = event.reason;
      report(
        reason?.message || String(reason || "Unhandled promise rejection"),
        reason?.stack,
        "unhandledrejection"
      );
    };
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onUnhandledRejection);
    return () => {
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onUnhandledRejection);
    };
  }, []);


  const loadGlobalPage = useCallback(async (pg, filterType = globalView) => {
    if (!filterType) return;
    const requestId = ++globalRequestRef.current;
    setGlobalLoading(true);
    setGlobalError(null);
    try {
      const res = await axios.get(
        `${API}/leads/all?filter_type=${filterType}&page=${pg}&per_page=50`
      );
      if (requestId !== globalRequestRef.current) return;
      setGlobalLeads(res.data.leads || []);
      setGlobalTotal(res.data.total || 0);
      setGlobalPage(pg);
      setGlobalError(null);
    } catch (e) {
      if (requestId !== globalRequestRef.current) return;
      console.error("Failed to load global leads", e);
      setGlobalError({
        message: errorDetail(e, "Could not load leads. Please retry."),
        page: pg,
      });
    } finally {
      if (requestId === globalRequestRef.current) setGlobalLoading(false);
    }
  }, [globalView]);

  const openGlobalView = (filterType) => {
    globalTriggerRef.current = {
      all: "kpi-total-leads",
      emails: "kpi-total-emails",
      phones: "kpi-total-phones",
    }[filterType];
    globalRequestRef.current += 1;
    setGlobalView(filterType);
    setGlobalLeads([]);
    setGlobalTotal(0);
    setGlobalPage(1);
    setGlobalError(null);
    setGlobalLoading(true);
    loadGlobalPage(1, filterType);
  };

  const closeGlobalView = (open) => {
    if (!open) {
      globalRequestRef.current += 1;
      setGlobalView(null);
      setGlobalLoading(false);
    }
  };

  useEffect(() => {
    selectedJobIdRef.current = selectedJobId;
  }, [selectedJobId]);

  useEffect(
    () => () => {
      clearTimeout(highlightTimerRef.current);
    },
    []
  );

  const navigateToLead = (lead) => {
    setMainView("leads");
    setGlobalView(null);
    globalRequestRef.current += 1;
    clearTimeout(highlightTimerRef.current);
    if (lead.job_id !== selectedJobIdRef.current) {
      selectedJobIdRef.current = lead.job_id;
      setSelectedJobId(lead.job_id);
      setSelectedJob(null);
      setJobLoadError(null);
      ownerSnapshotRef.current = null;
    }
    setHighlightLeadId(lead.id);
    highlightTimerRef.current = setTimeout(() => setHighlightLeadId(null), 5000);
  };

  const selectJob = (jobId) => {
    setMainView("leads");
    if (jobId !== selectedJobIdRef.current) {
      clearTimeout(highlightTimerRef.current);
      setHighlightLeadId(null);
      selectedJobIdRef.current = jobId;
      setSelectedJobId(jobId);
      setSelectedJob(null);
      setJobLoadError(null);
      ownerSnapshotRef.current = null;
    }
    if (typeof window !== "undefined" && window.matchMedia("(max-width: 1023px)").matches) {
      setSidebarOpen(false);
    }
  };

  const handleJobData = useCallback((data) => {
    setSelectedJob(data);
    const prev = ownerSnapshotRef.current;
    const next = {
      jobId: data.id,
      status: data.status,
      owner_status: data.owner_status || null,
      owner_run_id: data.owner_run_id || null,
      owner_done: data.owner_done || 0,
      owner_found: data.owner_found || 0,
      owner_errors: data.owner_errors || 0,
    };
    if (prev && prev.jobId === data.id) {
      if (prev.status !== next.status) {
        fetchJobs();
        if (JOB_TERMINAL_STATUSES.includes(next.status)) fetchStats();
      }
      const ownerFinished =
        ["completed", "failed", "cancelled"].includes(next.owner_status) &&
        (prev.owner_status === "running" || prev.owner_run_id !== next.owner_run_id);
      if (ownerFinished) {
        if (next.owner_status === "completed") {
          toast.success(
            `Owner lookup finished — ${next.owner_found} owner${next.owner_found === 1 ? "" : "s"} found`
          );
        } else if (next.owner_status === "cancelled") {
          toast.info("Owner lookup cancelled");
        } else {
          toast.error("Owner lookup failed — check the job error banner");
        }
        fetchJobs();
        fetchErrors({ silent: true });
      } else if (
        next.owner_status === "running" &&
        prev.owner_status === "running" &&
        next.owner_errors > prev.owner_errors
      ) {
        fetchErrors({ silent: true });
      }
    }
    ownerSnapshotRef.current = next;
  }, [fetchJobs, fetchStats, fetchErrors]);

  const refreshSelectedJob = useCallback(
    async (jobId = selectedJobIdRef.current) => {
      if (!jobId) return null;
      try {
        const res = await axios.get(`${API}/scrape/jobs/${jobId}`);
        if (selectedJobIdRef.current !== jobId) return null;
        handleJobData(res.data);
        setJobLoadError(null);
        return res.data;
      } catch (e) {
        console.error("Failed to refresh selected job", e);
        if (selectedJobIdRef.current === jobId) {
          setJobLoadError(errorDetail(e, "Could not refresh this job"));
        }
        return null;
      }
    },
    [handleJobData]
  );

  // Keep polling while a job is non-terminal, or while a completed/terminal
  // job still has a running owner lookup or a derived task in flight.
  const selectedJobTerminal =
    !!selectedJob && JOB_TERMINAL_STATUSES.includes(selectedJob.status);
  const pollingActive =
    !!selectedJobId &&
    !(
      selectedJobTerminal &&
      selectedJob?.owner_status !== "running" &&
      !selectedJob?.active_task
    );

  // Poll selected job
  useEffect(() => {
    if (!pollingActive || !selectedJobId) return;
    let active = true;

    const poll = async () => {
      if (selectedJobIdRef.current !== selectedJobId) return;
      try {
        const res = await axios.get(`${API}/scrape/jobs/${selectedJobId}`);
        if (!active || selectedJobIdRef.current !== selectedJobId) return;
        handleJobData(res.data);
        setJobLoadError(null);
      } catch (e) {
        if (!active) return;
        console.error("Failed to poll selected job", e);
        if (selectedJobIdRef.current === selectedJobId) {
          setJobLoadError(errorDetail(e, "Could not load this job. Retrying automatically..."));
        }
      }
    };

    poll();
    const interval = setInterval(poll, 3000);
    return () => {
      active = false;
      clearInterval(interval);
    };
  }, [pollingActive, selectedJobId, handleJobData]);

  const startScrape = async () => {
    if (!category.trim()) {
      toast.error("Enter a category");
      return;
    }
    if (batchMode) {
      const validLocs = locations.filter(l => l.trim());
      if (validLocs.length === 0) {
        toast.error("Add at least one location");
        return;
      }
      setIsLoading(true);
      try {
        const res = await axios.post(`${API}/scrape/batch`, {
          category: category.trim(),
          locations: validLocs.map(l => l.trim()),
        });
        selectJob(res.data.id);
        toast.success(`Batch scrape started: ${validLocs.length} locations`);
        fetchJobs();
      } catch (e) {
        toast.error(errorDetail(e, "Failed to start batch scrape"));
      }
      setIsLoading(false);
    } else {
      if (!location.trim()) {
        toast.error("Enter a location");
        return;
      }
      setIsLoading(true);
      try {
        const res = await axios.post(`${API}/scrape`, {
          category: category.trim(),
          location: location.trim(),
        });
        selectJob(res.data.id);
        toast.success("Scrape started");
        fetchJobs();
      } catch (e) {
        toast.error(errorDetail(e, "Failed to start scrape"));
      }
      setIsLoading(false);
    }
  };

  const updateLeadStatus = async (leadId, newStatus) => {
    try {
      await axios.patch(`${API}/leads/${leadId}/status`, { status: newStatus });
      await refreshSelectedJob(selectedJobId);
    } catch (e) {
      toast.error(errorDetail(e, "Failed to update lead status"));
    }
  };

  const startEmailExtraction = async () => {
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/extract-emails`
      );
      toast.success("Email extraction started");
      await refreshSelectedJob(selectedJobId);
    } catch (e) {
      toast.error(errorDetail(e, "Failed to start email extraction"));
    }
  };

  const startReviewAnalysis = async () => {
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/analyze-reviews`
      );
      toast.success("Review analysis started");
      await refreshSelectedJob(selectedJobId);
    } catch (e) {
      toast.error(errorDetail(e, "Failed to start review analysis"));
    }
  };

  const startEnrichment = async () => {
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/enrich`
      );
      toast.success("Data enrichment started - Googling each lead for missing info");
      await refreshSelectedJob(selectedJobId);
    } catch (e) {
      toast.error(errorDetail(e, "Failed to start enrichment"));
    }
  };

  const startInvestigation = async (force = false) => {
    if (!selectedJobId) return false;
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/investigate${force ? "?force=true" : ""}`
      );
      toast.success(
        force
          ? "Owner re-check started for every lead in this job"
          : "Owner lookup started — checking business websites and available registries"
      );
      await refreshSelectedJob(selectedJobId);
      return true;
    } catch (e) {
      toast.error(errorDetail(e, "Failed to start owner lookup"));
      return false;
    }
  };

  const investigateSelected = async (leadIds) => {
    if (!selectedJobId || !leadIds?.length) return false;
    try {
      const res = await axios.post(`${API}/leads/investigate-bulk`, {
        lead_ids: leadIds,
      });
      const count = res.data?.count ?? leadIds.length;
      toast.success(
        `Owner lookup started for ${count} selected lead${count === 1 ? "" : "s"}`
      );
      await refreshSelectedJob(selectedJobId);
      return true;
    } catch (e) {
      toast.error(errorDetail(e, "Failed to start owner lookup for selected leads"));
      return false;
    }
  };

  const downloadCSV = async () => {
    try {
      const response = await axios.get(
        `${API}/scrape/jobs/${selectedJobId}/csv`,
        { responseType: "blob" }
      );
      const url = window.URL.createObjectURL(new Blob([response.data]));
      const link = document.createElement("a");
      link.href = url;
      const header =
        response.headers?.["content-disposition"] ||
        response.headers?.["Content-Disposition"] ||
        "";
      const filename =
        filenameFromDisposition(header) || csvFallbackFilename(selectedJob);
      link.setAttribute("download", safeDownloadFilename(filename, "leadhunter-leads.csv"));
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (e) {
      let message = errorDetail(e, "Failed to download CSV");
      if (e?.response?.data instanceof Blob) {
        try {
          const parsed = JSON.parse(await e.response.data.text());
          if (typeof parsed?.detail === "string") message = parsed.detail;
        } catch {
          // Keep the generic message when the error body is not JSON.
        }
      }
      toast.error(message);
    }
  };

  const deleteJob = async (jobId, jobLabel) => {
    const label = jobLabel || "this";
    if (
      !window.confirm(
        `Delete the ${label} job and all of its leads, notes, and email history? This cannot be undone.`
      )
    ) {
      return;
    }
    try {
      await axios.delete(`${API}/scrape/jobs/${jobId}`);
      if (selectedJobIdRef.current === jobId) {
        selectedJobIdRef.current = null;
        setSelectedJobId(null);
        setSelectedJob(null);
        setJobLoadError(null);
        ownerSnapshotRef.current = null;
        clearTimeout(highlightTimerRef.current);
        setHighlightLeadId(null);
      }
      fetchJobs();
      fetchStats();
      fetchErrors({ silent: true });
      toast.success("Job deleted");
    } catch (e) {
      toast.error(errorDetail(e, "Failed to delete job"));
    }
  };

  const cancelJob = async (jobId, jobLabel) => {
    if (!jobId) return;
    const label = jobLabel || "this";
    if (
      !window.confirm(
        `Cancel the ${label} job? Work stops after the current step and completed leads are kept.`
      )
    ) {
      return;
    }
    try {
      const res = await axios.post(`${API}/scrape/jobs/${jobId}/cancel`);
      const status = res.data?.status;
      toast.success(
        status === "cancelled"
          ? "Job cancelled"
          : "Cancellation requested — stopping after the current step"
      );
      await Promise.all([refreshSelectedJob(jobId), fetchJobs(), fetchStats()]);
    } catch (e) {
      toast.error(errorDetail(e, "Failed to cancel job"));
    }
  };

  const retryJob = async (jobId, jobLabel) => {
    if (!jobId) return;
    const label = jobLabel || "this";
    if (
      !window.confirm(
        `Retry the ${label} job? A new job will be queued with the same category and location.`
      )
    ) {
      return;
    }
    try {
      const res = await axios.post(`${API}/scrape/jobs/${jobId}/retry`);
      const newId = res.data?.id;
      toast.success("Retry job queued");
      await fetchJobs();
      fetchStats();
      if (newId) selectJob(newId);
    } catch (e) {
      toast.error(errorDetail(e, "Failed to retry job"));
    }
  };

  const handleDataChanged = useCallback(async () => {
    await Promise.all([fetchJobs(), refreshSelectedJob(), fetchStats()]);
  }, [fetchJobs, refreshSelectedJob, fetchStats]);

  const openLeadFromQueue = (lead) => {
    if (!lead?.id) return;
    setShowReviewQueue(false);
    navigateToLead(lead);
  };

  const createSchedule = async () => {
    if (!category.trim() || !location.trim()) {
      toast.error("Enter both category and location first");
      return;
    }
    try {
      await axios.post(`${API}/schedules`, {
        category: category.trim(),
        location: location.trim(),
        frequency: schedFreq,
      });
      toast.success(`Scheduled ${schedFreq} scrape`);
      setShowScheduleDialog(false);
      fetchSchedules();
    } catch (e) {
      toast.error(errorDetail(e, "Failed to create schedule"));
    }
  };

  const toggleSchedule = async (id, enabled) => {
    try {
      await axios.put(`${API}/schedules/${id}`, { enabled });
      fetchSchedules();
    } catch (e) { toast.error(errorDetail(e, "Failed to update schedule")); }
  };

  const deleteSchedule = async (id, scheduleLabel) => {
    if (
      !window.confirm(
        `Delete the scheduled scrape${scheduleLabel ? ` for ${scheduleLabel}` : ""}? Future runs will stop.`
      )
    ) {
      return;
    }
    try {
      await axios.delete(`${API}/schedules/${id}`);
      fetchSchedules();
      toast.success("Schedule deleted");
    } catch (e) { toast.error(errorDetail(e, "Failed to delete schedule")); }
  };

  const isJobActive = !!selectedJob && !JOB_TERMINAL_STATUSES.includes(selectedJob.status);
  const canCancelSelected = jobIsCancelable(selectedJob);
  const canRetrySelected = jobIsRetryable(selectedJob);
  const selectedJobCancelling = jobIsCancelling(selectedJob);
  const configWarningCount = configWarnings(config).length;
  const leads = selectedJob?.leads || [];
  const ownerStatus = selectedJob?.owner_status || null;
  const ownerHeartbeatMs = selectedJob?.owner_heartbeat
    ? Date.parse(selectedJob.owner_heartbeat)
    : NaN;
  const ownerStale =
    ownerStatus === "running" &&
    Number.isFinite(ownerHeartbeatMs) &&
    Date.now() - ownerHeartbeatMs > OWNER_HEARTBEAT_STALE_MS;
  const ownerRunning = ownerStatus === "running" && !ownerStale;
  const ownerDone = selectedJob?.owner_done || 0;
  const ownerTotal = selectedJob?.owner_total || 0;
  const ownerFound = selectedJob?.owner_found || 0;
  const ownerErrors = selectedJob?.owner_errors || 0;
  const ownerProgress = Math.max(
    0,
    Math.min(
      100,
      selectedJob?.owner_progress ??
        (ownerTotal > 0 ? Math.round((ownerDone / ownerTotal) * 100) : 0)
    )
  );

  const statusColor = {
    pending: "text-muted-foreground",
    scraping: "text-primary",
    extracting_emails: "text-primary",
    analyzing_reviews: "text-primary",
    enriching: "text-primary",
    investigating: "text-primary",
    cancelling: "text-amber-700",
    completed: "text-emerald-700",
    error: "text-red-600",
    cancelled: "text-amber-700",
  };

  const statusLabel = {
    pending: "Queued",
    scraping: "Scraping...",
    extracting_emails: "Extracting Emails...",
    analyzing_reviews: "Analyzing Reviews...",
    enriching: "Enriching Data...",
    investigating: "Finding Owners...",
    cancelling: "Cancelling...",
    completed: "Done",
    error: "Error",
    cancelled: "Cancelled",
  };

  return (
    <TooltipProvider delayDuration={200}>
      <div className="flex h-screen overflow-hidden">
        {/* Mobile toggle */}
        <button
          type="button"
          data-testid="sidebar-toggle-btn"
          className="fixed top-2 left-2 z-50 lg:hidden h-11 w-11 inline-flex items-center justify-center border bg-background shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          onClick={() => setSidebarOpen((open) => !open)}
          aria-label={sidebarOpen ? "Close menu" : "Open menu"}
          aria-expanded={sidebarOpen}
          aria-controls="app-sidebar"
          title={sidebarOpen ? "Close menu" : "Open menu"}
        >
          {sidebarOpen ? <X size={18} /> : <Menu size={18} />}
        </button>

        {sidebarOpen && (
          <div
            data-testid="sidebar-backdrop"
            className="fixed inset-0 bg-black/30 z-30 lg:hidden"
            onClick={() => setSidebarOpen(false)}
            aria-hidden="true"
          />
        )}

        {/* Sidebar */}
        <aside
          id="app-sidebar"
          aria-label="Scrape controls and job history"
          className={`${
            sidebarOpen ? "translate-x-0" : "-translate-x-full"
          } fixed lg:relative lg:translate-x-0 z-40 w-[320px] max-w-[85vw] h-screen border-r bg-background flex flex-col transition-transform duration-150`}
        >
          {/* Logo */}
          <div className="p-4 pl-14 lg:pl-4 border-b flex items-start justify-between gap-2">
            <div className="min-w-0">
              <h1 className="font-heading text-xl font-extrabold tracking-tight text-foreground">
                LEADHUNTER
              </h1>
              <p className="text-xs text-muted-foreground font-body mt-0.5">
                Google Maps Lead Scraper
              </p>
            </div>
            <button
              type="button"
              data-testid="open-error-log-btn"
              onClick={(e) => {
                errorLogTriggerRef.current = e.currentTarget;
                setShowErrorLog(true);
                fetchErrors();
              }}
              aria-label={
                errorLogLoadError
                  ? "View application error log (loading failed)"
                  : "View application error log"
              }
              title="View application error log"
              className={`mt-0.5 shrink-0 inline-flex items-center gap-1 text-[10px] font-mono uppercase tracking-wide border px-2 py-1.5 min-h-[32px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                errorLogLoadError
                  ? "border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100"
                  : errorLogTotal > 0
                  ? "border-red-200 bg-red-50 text-red-700 hover:bg-red-100"
                  : "text-muted-foreground hover:bg-secondary hover:text-foreground"
              }`}
            >
              <Bug size={12} />
              Error Log
              {errorLogLoadError && (
                <span
                  data-testid="error-log-load-error"
                  title={errorLogLoadError}
                  className="inline-flex items-center justify-center min-w-[16px] h-4 px-1 rounded-full bg-amber-500 text-white text-[9px] leading-none"
                >
                  !
                </span>
              )}
              {errorLogTotal > 0 && (
                <span
                  data-testid="error-log-count"
                  className="inline-flex items-center justify-center min-w-[16px] h-4 px-1 rounded-full bg-red-600 text-white text-[9px] leading-none"
                >
                  {errorLogTotal > 99 ? "99+" : errorLogTotal}
                </span>
              )}
            </button>
          </div>

          {/* Search Form */}
          <div className="p-4 border-b space-y-3">
            <div>
              <label htmlFor="category-input" className="text-xs font-medium text-muted-foreground uppercase tracking-wider mb-1 block">
                Category
              </label>
              <div className="relative">
                <Search
                  size={14}
                  className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground"
                />
                <Input
                  id="category-input"
                  data-testid="search-category-input"
                  value={category}
                  onChange={(e) => setCategory(e.target.value)}
                  placeholder="e.g., Dentists"
                  className="pl-8 h-9 text-sm font-body"
                  onKeyDown={(e) => e.key === "Enter" && startScrape()}
                />
              </div>
            </div>

            <div>
              <div className="flex items-center justify-between mb-1">
                <label
                  htmlFor={batchMode ? undefined : "location-input"}
                  className="text-xs font-medium text-muted-foreground uppercase tracking-wider"
                >
                  {batchMode ? "Locations" : "Location"}
                </label>
                <button
                  type="button"
                  data-testid="batch-mode-toggle"
                  aria-pressed={batchMode}
                  onClick={() => {
                    if (batchMode) {
                      setLocation(locations.find((v) => v.trim()) || location || "");
                      setBatchMode(false);
                    } else {
                      // Keep previously entered cities when toggling multi-city off and on.
                      setLocations((prev) =>
                        prev.some((v) => v.trim()) ? prev : [location || ""]
                      );
                      setBatchMode(true);
                    }
                  }}
                  className={`text-[10px] font-mono px-2 py-1 border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                    batchMode
                      ? "bg-primary text-primary-foreground border-primary"
                      : "text-muted-foreground hover:border-foreground/30"
                  }`}
                >
                  {batchMode ? "BATCH ON" : "MULTI-CITY"}
                </button>
              </div>

              {batchMode ? (
                <div className="space-y-1.5">
                  {locations.map((loc, i) => (
                    <div key={i} className="flex gap-1">
                      <div className="relative flex-1">
                        <MapPin size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
                        <Input
                          data-testid={`batch-location-${i}`}
                          aria-label={`Location ${i + 1}`}
                          value={loc}
                          onChange={(e) => {
                            const updated = [...locations];
                            updated[i] = e.target.value;
                            setLocations(updated);
                          }}
                          placeholder={`City ${i + 1}`}
                          className="pl-8 h-8 text-xs font-body"
                          onKeyDown={(e) => e.key === "Enter" && startScrape()}
                        />
                      </div>
                      {locations.length > 1 && (
                        <button
                          type="button"
                          data-testid={`remove-location-${i}`}
                          aria-label={`Remove location ${i + 1}`}
                          title="Remove location"
                          onClick={() => setLocations(locations.filter((_, j) => j !== i))}
                          className="h-8 w-8 shrink-0 inline-flex items-center justify-center text-muted-foreground hover:text-destructive focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                        >
                          <X size={14} />
                        </button>
                      )}
                    </div>
                  ))}
                  {locations.length < 10 && (
                    <button
                      type="button"
                      data-testid="add-location-btn"
                      onClick={() => setLocations([...locations, ""])}
                      className="text-[11px] text-primary hover:underline flex items-center gap-1 font-body py-1"
                    >
                      <Plus size={12} />Add location
                    </button>
                  )}
                </div>
              ) : (
                <div className="relative">
                  <MapPin size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    id="location-input"
                    data-testid="search-location-input"
                    value={location}
                    onChange={(e) => setLocation(e.target.value)}
                    placeholder="e.g., Spokane, WA"
                    className="pl-8 h-9 text-sm font-body"
                    onKeyDown={(e) => e.key === "Enter" && startScrape()}
                  />
                </div>
              )}
            </div>

            {/* Quick categories */}
            <div className="flex flex-wrap gap-1.5">
              {QUICK_CATEGORIES.map((cat) => (
                <button
                  type="button"
                  key={cat}
                  data-testid={`quick-cat-${cat.toLowerCase()}`}
                  onClick={() => setCategory(cat)}
                  aria-pressed={category === cat}
                  className={`text-[11px] px-2 py-0.5 border font-mono transition-colors ${
                    category === cat
                      ? "bg-primary text-primary-foreground border-primary"
                      : "bg-background text-muted-foreground hover:border-foreground/30"
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>

            <div className="flex gap-2">
              <Button
                type="button"
                data-testid="start-scrape-btn"
                onClick={startScrape}
                disabled={isLoading}
                className="flex-1 h-9 font-body text-sm rounded-sm"
              >
                {isLoading ? (
                  <Loader2 size={14} className="animate-spin mr-2" />
                ) : (
                  <Plus size={14} className="mr-2" />
                )}
                {isLoading ? "Starting..." : "Start Scrape"}
              </Button>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    data-testid="open-schedule-btn"
                    variant="outline"
                    aria-label="Schedule recurring scrape"
                    title="Schedule recurring scrape"
                    onClick={(e) => {
                      scheduleTriggerRef.current = e.currentTarget;
                      setShowScheduleDialog(true);
                    }}
                    className="h-9 px-2.5 rounded-sm"
                  >
                    <CalendarClock size={16} />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Schedule recurring scrape</TooltipContent>
              </Tooltip>
            </div>

            {googlePlacesConfigured ? (
              <div className="flex items-start gap-2 p-2 border border-emerald-200 bg-emerald-50 text-xs text-emerald-700">
                <Globe size={14} className="shrink-0 mt-0.5" />
                <span>Google Places API active (turbo mode)</span>
              </div>
            ) : (
              <div className="flex items-start gap-2 p-2 border border-border bg-muted/50 text-xs text-muted-foreground">
                <Globe size={14} className="shrink-0 mt-0.5" />
                <span>Using custom Playwright scraper (no API key needed)</span>
              </div>
            )}
            <button
              type="button"
              data-testid="outreach-settings-btn"
              onClick={(e) => {
                settingsTriggerRef.current = e.currentTarget;
                setShowSettings(true);
                fetchConfig();
              }}
              className={`w-full flex items-center justify-between gap-2 p-2 border text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                configWarningCount > 0
                  ? "border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100"
                  : "border-border bg-background text-muted-foreground hover:bg-secondary"
              }`}
            >
              <span className="inline-flex items-center gap-2">
                <Settings2 size={14} className="shrink-0" />
                Outreach &amp; review settings
              </span>
              {configWarningCount > 0 && (
                <span
                  data-testid="config-warning-count"
                  className="inline-flex items-center gap-1 text-[10px] font-mono font-semibold"
                  title={`${configWarningCount} configuration warning${configWarningCount === 1 ? "" : "s"}`}
                >
                  <AlertCircle size={11} />
                  {configWarningCount}
                </span>
              )}
            </button>
          </div>

          {/* Active Schedules */}
          {(schedules.length > 0 || schedulesError) && (
            <div className="border-b">
              <div className="p-3 border-b">
                <span className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
                  Schedules ({schedules.length})
                </span>
              </div>
              {schedulesError && (
                <div
                  role="alert"
                  data-testid="schedules-load-error"
                  className="m-2 p-2 border border-amber-200 bg-amber-50 text-[11px] text-amber-800 flex flex-wrap items-center justify-between gap-2"
                >
                  <span className="flex items-start gap-1.5">
                    <AlertCircle size={12} className="shrink-0 mt-0.5" />
                    {schedulesError}
                  </span>
                  <button
                    type="button"
                    onClick={fetchSchedules}
                    className="underline font-medium hover:text-amber-950"
                  >
                    Retry
                  </button>
                </div>
              )}
              {schedules.map((s) => (
                <div key={s.id} className="group flex items-center gap-2 px-3 py-2 border-b" data-testid={`schedule-item-${s.id}`}>
                  <Switch
                    data-testid={`schedule-toggle-${s.id}`}
                    aria-label={`${s.category} in ${s.location} schedule`}
                    checked={s.enabled}
                    onCheckedChange={(checked) => toggleSchedule(s.id, checked)}
                    className="scale-75"
                  />
                  <div className="flex-1 min-w-0">
                    <div className="text-xs font-medium truncate">{s.category}</div>
                    <div className="text-[10px] text-muted-foreground truncate flex items-center gap-1">
                      <MapPin size={8} />{s.location}
                    </div>
                    <div className="text-[10px] font-mono text-muted-foreground flex items-center gap-1">
                      <Clock size={8} />{s.frequency}
                      {s.enabled ? (
                        <span className="text-emerald-600"> &middot; active</span>
                      ) : (
                        <span className="text-muted-foreground"> &middot; paused</span>
                      )}
                    </div>
                  </div>
                  <button
                    type="button"
                    data-testid={`delete-schedule-${s.id}`}
                    aria-label={`Delete schedule for ${s.category} in ${s.location}`}
                    title="Delete schedule"
                    onClick={() => deleteSchedule(s.id, `${s.category} in ${s.location}`)}
                    className="h-8 w-8 shrink-0 inline-flex items-center justify-center text-muted-foreground opacity-70 group-hover:opacity-100 hover:opacity-100 hover:text-destructive focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary transition-all"
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {/* Job History */}
          <div className="flex-1 overflow-y-auto">
            <div className="p-3 border-b">
              <span className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
                Recent Jobs ({jobs.length})
              </span>
            </div>
            {jobsError && (
              <div
                role="alert"
                data-testid="jobs-load-error"
                className="m-2 p-2 border border-amber-200 bg-amber-50 text-[11px] text-amber-800 flex flex-wrap items-center justify-between gap-2"
              >
                <span className="flex items-start gap-1.5">
                  <AlertCircle size={12} className="shrink-0 mt-0.5" />
                  {jobsError}
                </span>
                <button
                  type="button"
                  onClick={fetchJobs}
                  className="underline font-medium hover:text-amber-950"
                >
                  Retry
                </button>
              </div>
            )}
            {!jobsError && jobs.length === 0 ? (
              <div className="p-4 text-center text-xs text-muted-foreground">
                No jobs yet. Start a scrape above.
              </div>
            ) : (
              jobs.map((job) => (
                <div
                  key={job.id}
                  className={`group flex items-center gap-1 pr-2 border-b transition-colors ${
                    selectedJobId === job.id
                      ? "bg-secondary"
                      : "hover:bg-secondary/50"
                  }`}
                >
                  <button
                    type="button"
                    data-testid={`job-item-${job.id}`}
                    aria-current={selectedJobId === job.id ? "true" : undefined}
                    onClick={() => selectJob(job.id)}
                    className="flex-1 min-w-0 text-left px-3 py-2.5 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary"
                  >
                    <div className="text-sm font-medium truncate">
                      {job.category}
                    </div>
                    <div className="text-[11px] text-muted-foreground truncate flex items-center gap-1">
                      <MapPin size={10} />
                      {job.location}
                    </div>
                    <div className="flex items-center gap-2 mt-0.5">
                      <span
                        className={`text-[10px] font-mono font-medium ${
                          statusColor[job.status] || "text-muted-foreground"
                        }`}
                      >
                        {statusLabel[job.status] || job.status}
                      </span>
                      {jobIsCancelling(job) && (
                        <span
                          data-testid={`job-cancelling-${job.id}`}
                          className="text-[10px] font-mono text-amber-700"
                        >
                          cancelling…
                        </span>
                      )}
                      {job.total_leads > 0 && (
                        <span className="text-[10px] text-muted-foreground font-mono">
                          {job.total_leads} leads
                        </span>
                      )}
                    </div>
                  </button>
                  <div className="flex items-center gap-0.5 shrink-0">
                    {jobIsCancelable(job) && (
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <button
                            type="button"
                            data-testid={`cancel-job-${job.id}`}
                            aria-label={`Cancel job ${job.category} in ${job.location}`}
                            title="Cancel job"
                            onClick={(e) => {
                              e.stopPropagation();
                              cancelJob(job.id, `${job.category} in ${job.location}`);
                            }}
                            className="h-8 w-8 inline-flex items-center justify-center text-muted-foreground opacity-70 group-hover:opacity-100 hover:opacity-100 hover:text-amber-700 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary transition-all"
                          >
                            <XCircle size={13} />
                          </button>
                        </TooltipTrigger>
                        <TooltipContent>Cancel job</TooltipContent>
                      </Tooltip>
                    )}
                    {jobIsRetryable(job) && (
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <button
                            type="button"
                            data-testid={`retry-job-${job.id}`}
                            aria-label={`Retry job ${job.category} in ${job.location}`}
                            title="Retry job"
                            onClick={(e) => {
                              e.stopPropagation();
                              retryJob(job.id, `${job.category} in ${job.location}`);
                            }}
                            className="h-8 w-8 inline-flex items-center justify-center text-muted-foreground opacity-70 group-hover:opacity-100 hover:opacity-100 hover:text-primary focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary transition-all"
                          >
                            <RotateCcw size={13} />
                          </button>
                        </TooltipTrigger>
                        <TooltipContent>Retry job</TooltipContent>
                      </Tooltip>
                    )}
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <button
                          type="button"
                          data-testid={`delete-job-${job.id}`}
                          aria-label={`Delete job ${job.category} in ${job.location}`}
                          title="Delete job"
                          onClick={(e) => {
                            e.stopPropagation();
                            deleteJob(job.id, `${job.category} in ${job.location}`);
                          }}
                          className="h-8 w-8 inline-flex items-center justify-center text-muted-foreground opacity-70 group-hover:opacity-100 hover:opacity-100 hover:text-destructive focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary transition-all"
                        >
                          <Trash2 size={13} />
                        </button>
                      </TooltipTrigger>
                      <TooltipContent>Delete job</TooltipContent>
                    </Tooltip>
                    <ChevronRight
                      size={14}
                      className="text-muted-foreground"
                    />
                  </div>
                </div>
              ))
            )}
          </div>
        </aside>

        {/* Main Content */}
        <main className="flex-1 flex flex-col overflow-hidden min-w-0">
          {/* Workspace toolbar: always available, even with no job selected */}
          <div
            role="toolbar"
            aria-label="Workspace toolbar"
            data-testid="workspace-toolbar"
            className="shrink-0 flex flex-wrap items-center justify-between gap-2 border-b bg-background pl-14 pr-4 py-2 lg:pl-4"
          >
            <div className="flex flex-wrap items-center gap-1" aria-label="Workspace views">
              <Button
                type="button"
                size="sm"
                variant={mainView === "leads" ? "default" : "ghost"}
                aria-pressed={mainView === "leads"}
                data-testid="workspace-view-leads"
                onClick={() => setMainView("leads")}
                className="h-8 text-xs"
              >
                <Users size={13} className="mr-1.5" />
                Leads
              </Button>
              <Button
                type="button"
                size="sm"
                variant={mainView === "owner-data" ? "default" : "ghost"}
                aria-pressed={mainView === "owner-data"}
                data-testid="workspace-view-owner-data"
                onClick={() => setMainView("owner-data")}
                className="h-8 text-xs"
              >
                <Database size={13} className="mr-1.5" />
                Owner &amp; Business Lookup
              </Button>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="global-cross-check-btn"
              onClick={(event) => {
                globalCrossCheckTriggerRef.current = event.currentTarget;
                setShowGlobalCrossCheck(true);
              }}
              className="h-8 text-xs"
            >
              <ScanSearch size={13} className="mr-1.5" />
              Cross-check a list
            </Button>
          </div>

          {mainView === "leads" && (
            <>
          {/* KPI Bar */}
          <div className="border-b grid grid-cols-3 lg:grid-cols-5 divide-x">
            <KpiCard
              label="Total Leads"
              value={statsError && !statsLoaded ? "—" : stats.total_leads}
              icon={<Users size={16} />}
              testId="kpi-total-leads"
              onClick={() => openGlobalView("all")}
            />
            <KpiCard
              label="Emails Found"
              value={statsError && !statsLoaded ? "—" : stats.total_emails}
              icon={<AtSign size={16} />}
              testId="kpi-total-emails"
              onClick={() => openGlobalView("emails")}
            />
            <KpiCard
              label="Phones Found"
              value={statsError && !statsLoaded ? "—" : stats.total_phones}
              icon={<Phone size={16} />}
              testId="kpi-total-phones"
              onClick={() => openGlobalView("phones")}
            />
            <KpiCard
              label="Avg Score"
              value={statsError && !statsLoaded ? "—" : stats.avg_lead_score}
              icon={<Target size={16} />}
              testId="kpi-avg-score"
              mono
            />
            <KpiCard
              label="Total Jobs"
              value={statsError && !statsLoaded ? "—" : stats.total_jobs}
              icon={<BarChart3 size={16} />}
              testId="kpi-total-jobs"
            />
          </div>
          {statsError && (
            <div
              role="alert"
              data-testid="stats-load-error"
              className="px-4 py-2 border-b border-amber-200 bg-amber-50 text-xs text-amber-800 flex flex-wrap items-center justify-between gap-2"
            >
              <span className="flex items-start gap-1.5">
                <AlertCircle size={14} className="shrink-0 mt-0.5" />
                Summary stats unavailable: {statsError}
              </span>
              <button
                type="button"
                onClick={fetchStats}
                className="underline font-medium hover:text-amber-950"
              >
                Retry
              </button>
            </div>
          )}
            </>
          )}

          {/* Content */}
          {mainView === "owner-data" ? (
            <div
              className="flex-1 min-h-0 overflow-hidden"
              data-testid="owner-data-panel"
            >
              <OwnerDataExplorer
                onOpenLead={(match) => {
                  setMainView("leads");
                  navigateToLead({ id: match.lead_id, job_id: match.job_id });
                }}
              />
            </div>
          ) : !selectedJobId ? (
            <EmptyState
              onOpenOwnerData={() => setMainView("owner-data")}
              onOpenCrossCheck={() => setShowGlobalCrossCheck(true)}
            />
          ) : !selectedJob ? (
            jobLoadError ? (
              <div className="flex-1 flex items-center justify-center p-6">
                <div
                  role="alert"
                  data-testid="job-load-error"
                  className="max-w-md w-full p-4 border border-amber-200 bg-amber-50 text-sm text-amber-900 space-y-2"
                >
                  <div className="flex items-start gap-2">
                    <AlertCircle size={16} className="shrink-0 mt-0.5" />
                    <div>
                      <div className="font-medium">Could not load this job</div>
                      <div className="text-xs mt-1 break-words">{jobLoadError}</div>
                    </div>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => refreshSelectedJob(selectedJobId)}
                    className="h-8 text-xs"
                  >
                    <RefreshCw size={12} className="mr-1.5" />
                    Retry
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex-1 p-6 space-y-3" data-testid="job-loading">
                <Skeleton className="h-10 w-full" />
                <Skeleton className="h-8 w-2/3" />
                {[...Array(6)].map((_, i) => (
                  <Skeleton key={i} className="h-8 w-full" />
                ))}
              </div>
            )
          ) : (
            <div className="flex-1 flex flex-col overflow-hidden">
              {jobLoadError && (
                <div
                  role="alert"
                  data-testid="job-load-error"
                  className="mx-4 mt-2 p-2.5 border border-amber-200 bg-amber-50 text-xs text-amber-800 flex flex-wrap items-center justify-between gap-2"
                >
                  <span className="flex items-start gap-1.5">
                    <AlertCircle size={14} className="shrink-0 mt-0.5" />
                    Could not refresh this job: {jobLoadError}
                  </span>
                  <button
                    type="button"
                    onClick={() => refreshSelectedJob(selectedJobId)}
                    className="underline font-medium hover:text-amber-950"
                  >
                    Retry
                  </button>
                </div>
              )}
              {/* Toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 border-b bg-background">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 min-w-0">
                  <h2 className="font-heading text-base font-semibold tracking-tight">
                    {selectedJob.category}{" "}
                    <span className="text-muted-foreground font-body font-normal text-sm">
                      in {selectedJob.location}
                    </span>
                  </h2>
                  <span
                    className={`text-xs font-mono font-medium ${
                      statusColor[selectedJob.status] || "text-muted-foreground"
                    }`}
                  >
                    {statusLabel[selectedJob.status] || selectedJob.status}
                  </span>
                  {selectedJob.total_leads > 0 && (
                    <Badge variant="secondary" className="text-[11px] font-mono">
                      {selectedJob.total_leads} leads
                    </Badge>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="extract-emails-btn"
                        variant="outline"
                        size="sm"
                        onClick={startEmailExtraction}
                        disabled={isJobActive || leads.length === 0}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <Mail size={13} className="mr-1.5" />
                        Extract Emails
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>Crawl websites for contact emails</TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="analyze-reviews-btn"
                        variant="outline"
                        size="sm"
                        onClick={startReviewAnalysis}
                        disabled={isJobActive || leads.length === 0}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <MessageSquareWarning size={13} className="mr-1.5" />
                        Reviews
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>
                      Scan reviews for pain points & sales opportunities
                    </TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="enrich-data-btn"
                        variant="outline"
                        size="sm"
                        onClick={startEnrichment}
                        disabled={isJobActive || leads.length === 0}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <Sparkles size={13} className="mr-1.5" />
                        Enrich
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>
                      Google each lead to find missing website, phone, email
                    </TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="find-owners-btn"
                        variant="outline"
                        size="sm"
                        onClick={() => startInvestigation(false)}
                        disabled={leads.length === 0 || ownerRunning}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        {ownerRunning ? (
                          <Loader2 size={13} className="mr-1.5 animate-spin" />
                        ) : (
                          <UserSearch size={13} className="mr-1.5" />
                        )}
                        {ownerRunning ? "Finding Owners..." : "Find Owners"}
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>
                      Look up owners from business websites and available public registries. Existing found owners are skipped.
                    </TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="recheck-owners-btn"
                        variant="outline"
                        size="sm"
                        onClick={() => startInvestigation(true)}
                        disabled={leads.length === 0 || ownerRunning}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                        aria-label="Re-check owners for every lead"
                      >
                        <RefreshCw size={13} className={`mr-1.5 ${ownerRunning ? "animate-spin" : ""}`} />
                        Re-check
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>
                      Re-run owner lookup for every lead, including already-found owners
                    </TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="export-csv-btn"
                        variant="outline"
                        size="sm"
                        onClick={downloadCSV}
                        disabled={leads.length === 0}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <Download size={13} className="mr-1.5" />
                        CSV
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>Export leads to CSV</TooltipContent>
                  </Tooltip>

                  <span className="mx-0.5 h-5 w-px bg-border hidden sm:block" aria-hidden="true" />

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="review-queue-open-btn"
                        variant="outline"
                        size="sm"
                        onClick={(e) => {
                          reviewQueueTriggerRef.current = e.currentTarget;
                          setShowReviewQueue(true);
                        }}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <ClipboardList size={13} className="mr-1.5" />
                        Review Queue
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>Triage leads that need an owner review</TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="duplicates-open-btn"
                        variant="outline"
                        size="sm"
                        onClick={(e) => {
                          duplicatesTriggerRef.current = e.currentTarget;
                          setShowDuplicates(true);
                        }}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <GitMerge size={13} className="mr-1.5" />
                        Duplicates
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>Review and merge duplicate leads</TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="audit-open-btn"
                        variant="outline"
                        size="sm"
                        onClick={(e) => {
                          auditTriggerRef.current = e.currentTarget;
                          setShowAudit(true);
                        }}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <History size={13} className="mr-1.5" />
                        Audit
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>Browse the audit trail for this job or every job</TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        type="button"
                        data-testid="suppressions-open-btn"
                        variant="outline"
                        size="sm"
                        onClick={(e) => {
                          suppressionsTriggerRef.current = e.currentTarget;
                          setShowSuppressions(true);
                        }}
                        className="h-9 lg:h-7 text-xs font-body rounded-sm"
                      >
                        <ShieldOff size={13} className="mr-1.5" />
                        Suppressions
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>View suppressed email addresses (masked)</TooltipContent>
                  </Tooltip>

                  {canCancelSelected && (
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <Button
                          type="button"
                          data-testid="cancel-selected-job-btn"
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            cancelJob(
                              selectedJob.id,
                              `${selectedJob.category} in ${selectedJob.location}`
                            )
                          }
                          className="h-9 lg:h-7 text-xs font-body rounded-sm text-amber-700 border-amber-300 hover:bg-amber-50 hover:text-amber-800"
                        >
                          <XCircle size={13} className="mr-1.5" />
                          {isJobActive
                            ? "Cancel job"
                            : ownerStatus === "running"
                            ? "Cancel lookup"
                            : "Cancel task"}
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent>
                        {isJobActive
                          ? "Stop this job after the current step"
                          : "Stop the running background task for this job"}
                      </TooltipContent>
                    </Tooltip>
                  )}

                  {canRetrySelected && (
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <Button
                          type="button"
                          data-testid="retry-selected-job-btn"
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            retryJob(
                              selectedJob.id,
                              `${selectedJob.category} in ${selectedJob.location}`
                            )
                          }
                          className="h-9 lg:h-7 text-xs font-body rounded-sm"
                        >
                          <RotateCcw size={13} className="mr-1.5" />
                          Retry job
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent>Queue a fresh job with the same category and location</TooltipContent>
                    </Tooltip>
                  )}
                </div>
              </div>

              {/* Progress */}
              {isJobActive && (
                <div className="px-4 py-2 border-b">
                  <div className="flex items-center gap-3">
                    <Loader2
                      size={14}
                      className="animate-spin text-primary"
                    />
                    <span className="text-xs text-muted-foreground font-body">
                      {statusLabel[selectedJob.status]} {selectedJob.progress}%
                    </span>
                    {selectedJobCancelling && (
                      <span
                        data-testid="cancel-requested-indicator"
                        className="text-[11px] font-medium text-amber-700"
                      >
                        Cancel requested — finishing the current step…
                      </span>
                    )}
                    <div className="flex-1">
                      <Progress
                        value={selectedJob.progress}
                        className="h-1 rounded-none"
                        data-testid="scrape-progress-bar"
                      />
                    </div>
                  </div>
                </div>
              )}

              {/* Owner lookup progress / outcome */}
              {ownerStatus && (
                <div className="px-4 py-2 border-b space-y-1.5" data-testid="owner-status-strip">
                  {ownerStatus === "running" && !ownerStale && (
                    <div data-testid="owner-progress-bar">
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                        <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                          <Loader2 size={13} className="animate-spin text-primary" />
                          Finding owners: {ownerDone} of {ownerTotal || "?"}
                        </span>
                        <span data-testid="owner-found-count">{ownerFound} found</span>
                        {ownerErrors > 0 && (
                          <span data-testid="owner-error-count" className="text-amber-700">
                            {ownerErrors} unavailable/errors
                          </span>
                        )}
                        <span className="text-[11px] font-mono">{ownerProgress}%</span>
                        {selectedJob.owner_cancel_requested && (
                          <span
                            data-testid="owner-cancel-requested"
                            className="text-[11px] font-medium text-amber-700"
                          >
                            Cancel requested — finishing the current lead…
                          </span>
                        )}
                      </div>
                      <Progress
                        value={ownerProgress}
                        className="h-1 rounded-none mt-1.5"
                      />
                    </div>
                  )}
                  {ownerStatus === "running" && ownerStale && (
                    <div
                      role="status"
                      data-testid="owner-stale-warning"
                      className="p-2 border border-amber-200 bg-amber-50 text-xs text-amber-800 flex items-start gap-2"
                    >
                      <AlertCircle size={14} className="shrink-0 mt-0.5" />
                      <span className="flex-1">
                        No progress update for over 5 minutes (last: {ownerDone} of {ownerTotal || "?"}, {ownerFound} found). The lookup may have been interrupted; use Re-check to restart it.
                      </span>
                    </div>
                  )}
                  {(ownerStatus === "completed" ||
                    ownerStatus === "failed" ||
                    ownerStatus === "cancelled") && (
                    <div
                      data-testid="owner-summary"
                      data-owner-status={ownerStatus}
                      className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground"
                    >
                      <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                        {ownerStatus === "completed" ? (
                          <CheckCircle2 size={13} className="text-emerald-600" />
                        ) : ownerStatus === "cancelled" ? (
                          <XCircle size={13} className="text-amber-600" />
                        ) : (
                          <AlertCircle size={13} className="text-red-600" />
                        )}
                        {ownerStatus === "completed"
                          ? "Owner lookup complete"
                          : ownerStatus === "cancelled"
                          ? "Owner lookup cancelled"
                          : "Owner lookup failed"}
                      </span>
                      <span>{ownerFound} found</span>
                      <span>{ownerDone} checked</span>
                      {ownerErrors > 0 && (
                        <span className="text-amber-700">{ownerErrors} unavailable/errors</span>
                      )}
                      {selectedJob.owner_completed_at && (
                        <span className="text-[11px] font-mono">
                          {new Date(selectedJob.owner_completed_at).toLocaleString()}
                        </span>
                      )}
                    </div>
                  )}
                  {(ownerStatus === "completed" || ownerStatus === "failed") &&
                    !selectedJob.owner_cancel_requested &&
                    selectedJob.owner_error && (
                    <div
                      role={ownerStatus === "failed" ? "alert" : "status"}
                      data-testid="owner-error-banner"
                      className={`p-2 border text-xs flex items-start gap-2 ${
                        ownerStatus === "failed"
                          ? "border-red-200 bg-red-50 text-red-700"
                          : "border-amber-200 bg-amber-50 text-amber-800"
                      }`}
                    >
                      <AlertCircle size={14} className="shrink-0 mt-0.5" />
                      <span className="break-words">{selectedJob.owner_error}</span>
                    </div>
                  )}
                  {selectedJob.owner_cancel_requested &&
                    ownerStatus === "running" &&
                    selectedJob.owner_error && (
                      <div
                        role="status"
                        data-testid="owner-cancel-note"
                        className="p-2 border border-amber-200 bg-amber-50 text-xs text-amber-800 flex items-start gap-2"
                      >
                        <AlertCircle size={14} className="shrink-0 mt-0.5" />
                        <span className="break-words">{selectedJob.owner_error}</span>
                      </div>
                    )}
                </div>
              )}

              {/* Error message */}
              {selectedJob.status === "error" && selectedJob.error_message && (
                <div
                  data-testid="job-error-banner"
                  className="mx-4 mt-2 p-2.5 border border-destructive/30 bg-red-50 text-xs text-red-700 flex items-start gap-2"
                >
                  <AlertCircle size={14} className="shrink-0 mt-0.5" />
                  <div className="flex-1 min-w-0">
                    {selectedJob.failed_stage && (
                      <div className="text-[10px] font-mono uppercase tracking-wide text-red-600/80 mb-1">
                        Failed during: {selectedJob.failed_stage}
                      </div>
                    )}
                    <div className="font-mono whitespace-pre-wrap break-words">
                      {selectedJob.error_message}
                    </div>
                    <button
                      type="button"
                      data-testid="job-error-log-btn"
                      onClick={(e) => {
                        errorLogTriggerRef.current = e.currentTarget;
                        setShowErrorLog(true);
                        fetchErrors();
                      }}
                      className="mt-1.5 inline-flex items-center gap-1 underline underline-offset-2 hover:text-red-900"
                    >
                      <Bug size={11} /> Open Error Log
                    </button>
                  </div>
                </div>
              )}

              {/* Cancelled job banner */}
              {selectedJob.status === "cancelled" && (
                <div
                  data-testid="job-cancelled-banner"
                  className="mx-4 mt-2 p-2.5 border border-amber-300 bg-amber-50 text-xs text-amber-900 flex flex-wrap items-start gap-2"
                >
                  <XCircle size={14} className="shrink-0 mt-0.5" />
                  <div className="flex-1 min-w-0">
                    <div className="font-semibold">Job cancelled</div>
                    <div className="font-mono whitespace-pre-wrap break-words mt-0.5">
                      {selectedJob.error_message || "Cancelled by user"}
                    </div>
                    {selectedJob.cancelled_at && (
                      <div className="text-[10px] font-mono text-amber-700 mt-1">
                        Cancelled at {new Date(selectedJob.cancelled_at).toLocaleString()}
                      </div>
                    )}
                  </div>
                  {canRetrySelected && (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      data-testid="job-cancelled-retry-btn"
                      onClick={() =>
                        retryJob(
                          selectedJob.id,
                          `${selectedJob.category} in ${selectedJob.location}`
                        )
                      }
                      className="h-7 text-xs font-body rounded-sm shrink-0"
                    >
                      <RotateCcw size={12} className="mr-1.5" />
                      Retry job
                    </Button>
                  )}
                </div>
              )}

              {/* Non-fatal task cancellation / warning banner */}
              {selectedJob.status !== "cancelled" &&
                (selectedJob.last_task_cancelled || selectedJob.warning_message) && (
                  <div
                    data-testid="job-warning-banner"
                    role="status"
                    className="mx-4 mt-2 p-2.5 border border-amber-200 bg-amber-50 text-xs text-amber-800 flex items-start gap-2"
                  >
                    <AlertCircle size={14} className="shrink-0 mt-0.5" />
                    <div className="flex-1 min-w-0">
                      <div className="font-semibold">
                        {selectedJob.last_task_cancelled
                          ? "Background task cancelled"
                          : "Job warning"}
                      </div>
                      <div className="whitespace-pre-wrap break-words mt-0.5">
                        {selectedJob.warning_message ||
                          "The last background task was cancelled before it finished. Completed work was kept."}
                      </div>
                      {selectedJob.task_cancelled_at && (
                        <div className="text-[10px] font-mono text-amber-700 mt-1">
                          {new Date(selectedJob.task_cancelled_at).toLocaleString()}
                        </div>
                      )}
                    </div>
                  </div>
                )}

              {/* Table */}
              <div className="flex-1 overflow-auto custom-scrollbar">
                {isJobActive && leads.length === 0 ? (
                  <div className="p-8 space-y-3">
                    {[...Array(8)].map((_, i) => (
                      <Skeleton key={i} className="h-8 w-full rounded-none" />
                    ))}
                  </div>
                ) : (
                  <LeadTable
                    key={selectedJob.id}
                    leads={leads}
                    onStatusChange={updateLeadStatus}
                    highlightLeadId={highlightLeadId}
                    onLeadRefresh={() => refreshSelectedJob(selectedJob.id)}
                    onInvestigateSelected={investigateSelected}
                    ownerRunning={ownerRunning}
                    jobId={selectedJob.id}
                    currentJob={selectedJob}
                    config={config}
                  />
                )}
              </div>
            </div>
          )}
        </main>
      </div>

      {/* Global Leads View Dialog */}
      <Dialog open={!!globalView} onOpenChange={closeGlobalView}>
        <DialogContent
          data-testid="global-leads-dialog"
          className="max-w-4xl max-h-[85vh] flex flex-col"
          onCloseAutoFocus={(e) => {
            const trigger = globalTriggerRef.current
              ? document.querySelector(`[data-testid="${globalTriggerRef.current}"]`)
              : null;
            if (trigger) {
              e.preventDefault();
              trigger.focus();
            }
          }}
        >
          <DialogHeader>
            <DialogTitle className="font-heading">
              {globalView === "all" && "All Leads"}
              {globalView === "emails" && "Leads with Emails"}
              {globalView === "phones" && "Leads with Phone Numbers"}
              {!globalLoading && !globalError && (
                <span className="text-muted-foreground font-body font-normal text-sm ml-2">
                  ({globalTotal} total)
                </span>
              )}
            </DialogTitle>
            <DialogDescription>
              Across all scrape jobs, sorted by lead score
            </DialogDescription>
          </DialogHeader>

          <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6">
            {globalError && (
              <div
                role="alert"
                data-testid="global-load-error"
                className="my-3 p-3 border border-red-200 bg-red-50 text-xs text-red-700 flex flex-wrap items-start justify-between gap-2"
              >
                <span className="flex items-start gap-2 flex-1 min-w-[200px]">
                  <AlertCircle size={14} className="shrink-0 mt-0.5" />
                  <span>
                    {globalError.message}
                    {globalLeads.length > 0 && ` Showing page ${globalPage} from before the failure.`}
                  </span>
                </span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => loadGlobalPage(globalError.page)}
                  className="h-8 text-xs shrink-0"
                >
                  <RefreshCw size={12} className="mr-1.5" />
                  Retry
                </Button>
              </div>
            )}
            {globalLoading && globalLeads.length === 0 ? (
              <div className="space-y-2 py-4">
                {[...Array(8)].map((_, i) => <Skeleton key={i} className="h-10 w-full" />)}
              </div>
            ) : globalLeads.length === 0 ? (
              !globalError && (
                <div
                  data-testid="global-empty-state"
                  className="py-12 text-center text-sm text-muted-foreground"
                >
                  {globalView === "emails" && "No leads with emails found."}
                  {globalView === "phones" && "No leads with phone numbers found."}
                  {globalView === "all" && "No leads yet."}
                </div>
              )
            ) : (
              <table className="w-full text-sm" data-testid="global-leads-table">
                <thead className="sticky top-0 bg-background z-10">
                  <tr className="border-b text-left">
                    <th scope="col" className="py-2 pr-3 text-xs font-medium text-muted-foreground">#</th>
                    <th scope="col" className="py-2 pr-3 text-xs font-medium text-muted-foreground">Name</th>
                    <th scope="col" className="py-2 pr-3 text-xs font-medium text-muted-foreground">Phone</th>
                    <th scope="col" className="py-2 pr-3 text-xs font-medium text-muted-foreground">Email</th>
                    <th scope="col" className="py-2 pr-3 text-xs font-medium text-muted-foreground">Score</th>
                    <th scope="col" className="py-2 pr-3 text-xs font-medium text-muted-foreground">Pipeline</th>
                    <th scope="col" className="py-2 pr-3 text-xs font-medium text-muted-foreground">Source</th>
                    <th scope="col" className="py-2 text-xs font-medium text-muted-foreground">Scraped</th>
                  </tr>
                </thead>
                <tbody>
                  {globalLeads.map((lead, idx) => {
                    const src = lead.source_job || {};
                    const pipelineCls = {
                      new: "text-muted-foreground bg-muted",
                      contacted: "text-blue-700 bg-blue-50",
                      interested: "text-amber-700 bg-amber-50",
                      closed_won: "text-emerald-700 bg-emerald-50",
                      closed_lost: "text-red-700 bg-red-50",
                    }[lead.pipeline_status || "new"] || "text-muted-foreground bg-muted";
                    return (
                      <tr
                        key={lead.id}
                        tabIndex={0}
                        className="border-b hover:bg-secondary/30 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary"
                        data-testid={`global-lead-row-${idx}`}
                        onClick={() => navigateToLead(lead)}
                        onKeyDown={(e) => {
                          if ((e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) {
                            e.preventDefault();
                            navigateToLead(lead);
                          }
                        }}
                        aria-label={`Open lead ${lead.name}`}
                      >
                        <td className="py-2 pr-3 font-mono text-[11px] text-muted-foreground">
                          {(globalPage - 1) * 50 + idx + 1}
                        </td>
                        <td className="py-2 pr-3 font-medium max-w-[180px] truncate">
                          {lead.name}
                          {lead.is_duplicate && (
                            <span className="text-[9px] font-mono ml-1 px-1 border border-purple-200 bg-purple-50 text-purple-700">DUP</span>
                          )}
                        </td>
                        <td className="py-2 pr-3 font-mono text-xs">
                          {lead.phone || <span className="text-muted-foreground/40">-</span>}
                        </td>
                        <td className="py-2 pr-3 text-xs max-w-[180px] truncate">
                          {lead.email ? (
                            <a
                              href={`mailto:${lead.email}`}
                              onClick={(e) => e.stopPropagation()}
                              className="font-mono text-primary hover:underline"
                            >
                              {lead.email}
                            </a>
                          ) : (
                            <span className="text-muted-foreground/40">-</span>
                          )}
                        </td>
                        <td className="py-2 pr-3">
                          <span className={`font-mono text-xs font-semibold px-1.5 py-0.5 border ${
                            lead.lead_score >= 70 ? "text-emerald-700 bg-emerald-50 border-emerald-200" :
                            lead.lead_score >= 40 ? "text-amber-700 bg-amber-50 border-amber-200" :
                            "text-red-700 bg-red-50 border-red-200"
                          }`}>{lead.lead_score}</span>
                        </td>
                        <td className="py-2 pr-3">
                          <span className={`text-[10px] font-mono font-semibold px-1.5 py-0.5 ${pipelineCls}`}>
                            {(lead.pipeline_status || "new").replace("_", " ")}
                          </span>
                        </td>
                        <td className="py-2 pr-3 text-[11px] text-muted-foreground max-w-[140px] truncate">
                          {src.category && `${src.category} in ${src.location}`}
                        </td>
                        <td className="py-2 text-[11px] font-mono text-muted-foreground whitespace-nowrap">
                          {src.created_at ? new Date(src.created_at).toLocaleDateString() : "-"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>

          {/* Pagination */}
          {globalTotal > 50 && (
            <div className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t">
              <span className="text-[11px] text-muted-foreground font-mono">
                {(globalPage - 1) * 50 + 1}-{Math.min(globalPage * 50, globalTotal)} of {globalTotal}
              </span>
              <div className="flex gap-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid="global-prev-btn"
                  className="h-9 lg:h-7 text-xs"
                  aria-label="Previous page"
                  disabled={globalLoading || globalPage <= 1}
                  onClick={() => loadGlobalPage(globalPage - 1)}
                >
                  Prev
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid="global-next-btn"
                  className="h-9 lg:h-7 text-xs"
                  aria-label="Next page"
                  disabled={globalLoading || globalPage * 50 >= globalTotal}
                  onClick={() => loadGlobalPage(globalPage + 1)}
                >
                  {globalLoading ? <Loader2 size={12} className="animate-spin" /> : "Next"}
                </Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Schedule Dialog */}
      <Dialog open={showScheduleDialog} onOpenChange={setShowScheduleDialog}>
        <DialogContent
          className="max-w-sm"
          onCloseAutoFocus={(e) => {
            const trigger = scheduleTriggerRef.current;
            if (trigger) {
              e.preventDefault();
              trigger.focus();
            }
          }}
        >
          <DialogHeader>
            <DialogTitle className="font-heading">Schedule Recurring Scrape</DialogTitle>
            <DialogDescription>
              Set up automatic scraping on a schedule. Make sure you have a category and location filled in.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div>
              <label htmlFor="schedule-category-input" className="text-xs font-medium text-muted-foreground mb-1 block">Category</label>
              <Input id="schedule-category-input" value={category} onChange={(e) => setCategory(e.target.value)} placeholder="e.g., Dentists" className="h-8 text-sm" data-testid="schedule-category-input" />
            </div>
            <div>
              <label htmlFor="schedule-location-input" className="text-xs font-medium text-muted-foreground mb-1 block">Location</label>
              <Input id="schedule-location-input" value={location} onChange={(e) => setLocation(e.target.value)} placeholder="e.g., Spokane, WA" className="h-8 text-sm" data-testid="schedule-location-input" />
            </div>
            <div>
              <label htmlFor="schedule-frequency-select" className="text-xs font-medium text-muted-foreground mb-1 block">Frequency</label>
              <Select value={schedFreq} onValueChange={setSchedFreq}>
                <SelectTrigger id="schedule-frequency-select" className="h-8 text-sm" data-testid="schedule-freq-select" aria-label="Frequency">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="daily">Daily</SelectItem>
                  <SelectItem value="weekly">Weekly</SelectItem>
                  <SelectItem value="monthly">Monthly</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setShowScheduleDialog(false)} className="text-sm h-8">Cancel</Button>
            <Button type="button" onClick={createSchedule} className="text-sm h-8" data-testid="create-schedule-btn">
              <CalendarClock size={14} className="mr-1.5" />Create Schedule
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Error Log Dialog */}
      <Dialog
        open={showErrorLog}
        onOpenChange={(open) => {
          setShowErrorLog(open);
          if (open) fetchErrors();
        }}
      >
        <DialogContent
          data-testid="error-log-dialog"
          className="max-w-3xl max-h-[85vh] flex flex-col"
          onCloseAutoFocus={(e) => {
            const trigger = errorLogTriggerRef.current;
            if (trigger) {
              e.preventDefault();
              trigger.focus();
            }
          }}
        >
          <DialogHeader>
            <DialogTitle className="font-heading flex items-center gap-2">
              <Bug size={18} /> Error Log
              <span className="text-sm font-mono font-normal text-muted-foreground">
                ({errorLogTotal})
              </span>
            </DialogTitle>
            <DialogDescription>
              Recent scrape failures, warnings, and uncaught app errors with stage details and tracebacks. The same entries are saved to the backend error log file.
            </DialogDescription>
          </DialogHeader>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <span
              data-testid="error-log-file"
              title={errorLogFile}
              className="text-[11px] font-mono text-muted-foreground break-all"
            >
              Log file: {errorLogFile || "backend/logs/error.log"}
            </span>
            <Button
              type="button"
              data-testid="refresh-error-log-btn"
              variant="outline"
              size="sm"
              onClick={() => fetchErrors()}
              disabled={errorLogLoading}
              className="h-7 text-xs font-body rounded-sm"
            >
              <RefreshCw size={12} className={`mr-1.5 ${errorLogLoading ? "animate-spin" : ""}`} />
              Refresh
            </Button>
          </div>

          <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 pb-1">
            {errorLogLoading && errors.length === 0 ? (
              <div className="space-y-2 py-2">
                {[...Array(4)].map((_, i) => (
                  <Skeleton key={i} className="h-20 w-full" />
                ))}
              </div>
            ) : errorLogLoadError && errors.length === 0 ? (
              <div
                role="alert"
                data-testid="error-log-dialog-error"
                className="p-3 border border-destructive/30 bg-red-50 text-xs text-red-700 flex flex-wrap items-start justify-between gap-2"
              >
                <span className="flex items-start gap-2">
                  <AlertCircle size={14} className="shrink-0 mt-0.5" />
                  <span>{errorLogLoadError}</span>
                </span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => fetchErrors()}
                  className="h-8 text-xs shrink-0"
                >
                  Retry
                </Button>
              </div>
            ) : errors.length === 0 ? (
              <div
                data-testid="error-log-empty"
                className="py-10 text-center space-y-1"
              >
                <p className="text-sm font-medium">No errors logged</p>
                <p className="text-xs text-muted-foreground">
                  Scrape failures and app errors will appear here.
                </p>
              </div>
            ) : (
              <div className="space-y-2">
                {errorLogLoadError && (
                  <div
                    role="alert"
                    data-testid="error-log-dialog-error"
                    className="p-3 border border-amber-200 bg-amber-50 text-xs text-amber-800 flex flex-wrap items-start justify-between gap-2"
                  >
                    <span className="flex items-start gap-2">
                      <AlertCircle size={14} className="shrink-0 mt-0.5" />
                      <span>{errorLogLoadError} Showing the last loaded entries.</span>
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => fetchErrors()}
                      className="h-8 text-xs shrink-0"
                    >
                      Retry
                    </Button>
                  </div>
                )}
                {errors.map((entry) => {
                  const isWarning = entry.level === "warning";
                  const isExpanded = expandedErrorId === entry.id;
                  const contextKeys = Object.keys(entry.context || {});
                  return (
                    <div
                      key={entry.id}
                      data-testid={`error-log-entry-${entry.id}`}
                      className="border rounded-sm overflow-hidden"
                    >
                      <button
                        type="button"
                        onClick={() => setExpandedErrorId(isExpanded ? null : entry.id)}
                        aria-expanded={isExpanded}
                        className="w-full text-left p-2.5 hover:bg-secondary/40 transition-colors flex items-start gap-2.5"
                      >
                        <Bug
                          size={14}
                          className={`shrink-0 mt-0.5 ${isWarning ? "text-amber-600" : "text-red-600"}`}
                        />
                        <div className="flex-1 min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span
                              className={`text-[10px] font-mono font-semibold uppercase px-1.5 py-0.5 border ${
                                isWarning
                                  ? "text-amber-700 bg-amber-50 border-amber-200"
                                  : "text-red-700 bg-red-50 border-red-200"
                              }`}
                            >
                              {entry.level || "error"}
                            </span>
                            <span className="text-[11px] font-mono text-muted-foreground">
                              {formatLogTimestamp(entry.timestamp)}
                            </span>
                            <span className="text-[10px] font-mono text-muted-foreground">
                              {entry.source || "app"}
                              {entry.stage ? ` / ${entry.stage}` : ""}
                            </span>
                          </div>
                          <div className="text-xs font-mono mt-1.5 break-words whitespace-pre-wrap">
                            {entry.message}
                          </div>
                          {(entry.category || entry.location) && (
                            <div className="text-[11px] text-muted-foreground mt-1">
                              {entry.category || "Unknown category"}
                              {entry.location ? ` in ${entry.location}` : ""}
                            </div>
                          )}
                        </div>
                        {isExpanded ? (
                          <ChevronUp size={14} className="shrink-0 mt-0.5 text-muted-foreground" />
                        ) : (
                          <ChevronDown size={14} className="shrink-0 mt-0.5 text-muted-foreground" />
                        )}
                      </button>
                      {isExpanded && (
                        <div className="border-t px-3 py-2.5 bg-muted/30 text-[11px] font-mono space-y-2">
                          {entry.job_id && (
                            <div>
                              <span className="text-muted-foreground">Job ID: </span>
                              <span data-testid="error-log-job-id">{entry.job_id}</span>
                            </div>
                          )}
                          {entry.error_type && (
                            <div>
                              <span className="text-muted-foreground">Error type: </span>
                              <span>{entry.error_type}</span>
                            </div>
                          )}
                          {contextKeys.length > 0 && (
                            <div>
                              <div className="text-muted-foreground">Context</div>
                              <pre className="mt-1 whitespace-pre-wrap break-all bg-background border p-2 max-h-40 overflow-auto">
                                {JSON.stringify(entry.context, null, 2)}
                              </pre>
                            </div>
                          )}
                          {entry.traceback ? (
                            <div>
                              <div className="text-muted-foreground">Traceback</div>
                              <pre
                                data-testid="error-log-traceback"
                                className="mt-1 whitespace-pre-wrap break-all bg-background border p-2 max-h-64 overflow-auto"
                              >
                                {entry.traceback}
                              </pre>
                            </div>
                          ) : (
                            <div className="text-muted-foreground">
                              No traceback was captured for this entry.
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* Global Cross-check Dialog: available with or without a selected job */}
      <CrossCheckDialog
        open={showGlobalCrossCheck}
        onOpenChange={setShowGlobalCrossCheck}
        currentJobId={selectedJobId}
        currentJob={selectedJob}
        returnFocusRef={globalCrossCheckTriggerRef}
      />

      {/* Review Queue Dialog */}
      <ReviewQueueDialog
        open={showReviewQueue}
        onOpenChange={setShowReviewQueue}
        currentJobId={selectedJobId}
        currentJob={selectedJob}
        onOpenLead={openLeadFromQueue}
        onDataChanged={handleDataChanged}
        returnFocusRef={reviewQueueTriggerRef}
      />

      {/* Duplicates Dialog */}
      <DuplicatesDialog
        open={showDuplicates}
        onOpenChange={setShowDuplicates}
        currentJobId={selectedJobId}
        currentJob={selectedJob}
        onRefresh={handleDataChanged}
        returnFocusRef={duplicatesTriggerRef}
      />

      {/* Audit History Dialog */}
      <AuditHistoryDialog
        open={showAudit}
        onOpenChange={setShowAudit}
        currentJobId={selectedJobId}
        currentJob={selectedJob}
        returnFocusRef={auditTriggerRef}
      />

      {/* Email Suppressions Dialog */}
      <SuppressionsDialog
        open={showSuppressions}
        onOpenChange={setShowSuppressions}
        returnFocusRef={suppressionsTriggerRef}
        onRefreshConfig={fetchConfig}
      />

      {/* Outreach & Review Settings Dialog */}
      <OutreachSettingsDialog
        open={showSettings}
        onOpenChange={setShowSettings}
        config={config}
        configLoading={configLoading}
        configError={configError || ""}
        onRefresh={fetchConfig}
        returnFocusRef={settingsTriggerRef}
      />
    </TooltipProvider>
  );
}

function formatLogTimestamp(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
}

function KpiCard({ label, value, icon, testId, mono, onClick }) {
  const interaction = onClick
    ? {
        role: "button",
        tabIndex: 0,
        "aria-label": `${label}: ${value}`,
        onClick,
        onKeyDown: (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onClick(e);
          }
        },
      }
    : {};
  return (
    <div
      className={`px-4 py-3 flex items-center gap-3 ${onClick ? "cursor-pointer hover:bg-secondary/50 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary" : ""}`}
      data-testid={testId}
      {...interaction}
    >
      <div className="text-muted-foreground">{icon}</div>
      <div>
        <div
          className={`text-lg font-semibold leading-none ${
            mono ? "font-mono" : "font-heading"
          }`}
        >
          {value}
        </div>
        <div className="text-[11px] text-muted-foreground font-body mt-0.5">
          {label}
          {onClick && <span className="text-primary ml-1">&rarr;</span>}
        </div>
      </div>
    </div>
  );
}

function EmptyState({ onOpenOwnerData, onOpenCrossCheck }) {
  return (
    <div className="flex-1 flex items-center justify-center">
      <div className="text-center max-w-lg space-y-3 px-4">
        <div className="mx-auto w-12 h-12 border-2 border-dashed border-border flex items-center justify-center">
          <Globe size={20} className="text-muted-foreground" />
        </div>
        <h2 className="font-heading text-base font-semibold">
          No job selected
        </h2>
        <p className="text-sm text-muted-foreground font-body">
          Enter a business category and location in the sidebar, then hit
          &quot;Start Scrape&quot; to find leads from Google Maps.
        </p>
        <p className="text-xs text-muted-foreground font-body">
          Or use a workspace tool now — no job is required:
        </p>
        <div className="flex flex-wrap items-center justify-center gap-2">
          <Button
            type="button"
            size="sm"
            onClick={onOpenOwnerData}
            data-testid="empty-open-owner-data"
            className="h-8 text-xs"
          >
            <Database size={13} className="mr-1.5" />
            Owner &amp; Business Lookup
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={onOpenCrossCheck}
            data-testid="empty-open-cross-check"
            className="h-8 text-xs"
          >
            <ScanSearch size={13} className="mr-1.5" />
            Cross-check a list
          </Button>
        </div>
        <p className="text-[11px] text-muted-foreground font-body">
          Select a job in the sidebar to reveal the lead table and its toolbar.
        </p>
      </div>
    </div>
  );
}
