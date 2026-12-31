import { useState, useEffect, useCallback } from "react";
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
  Bug, RefreshCw, ChevronDown, ChevronUp,
} from "lucide-react";
import LeadTable from "@/components/LeadTable";

const API = `${process.env.REACT_APP_BACKEND_URL}/api`;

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
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [googlePlacesConfigured, setGooglePlacesConfigured] = useState(false);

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
  const [highlightLeadId, setHighlightLeadId] = useState(null);

  const fetchJobs = useCallback(async () => {
    try {
      const res = await axios.get(`${API}/scrape/jobs`);
      setJobs(res.data);
    } catch (e) {
      console.error("Failed to fetch jobs", e);
    }
  }, []);

  const fetchStats = useCallback(async () => {
    try {
      const res = await axios.get(`${API}/scrape/stats`);
      setStats(res.data);
    } catch (e) {
      console.error("Failed to fetch stats", e);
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
      if (!silent) {
        setErrorLogLoadError(
          e.response?.data?.detail || "Could not load the error log"
        );
      }
    } finally {
      if (!silent) setErrorLogLoading(false);
    }
  }, []);

  useEffect(() => {
    const checkConfig = async () => {
      try {
        const res = await axios.get(`${API}/config`);
        setGooglePlacesConfigured(res.data.google_places_configured);
      } catch (e) {
        console.error(e);
      }
    };
    checkConfig();
    fetchJobs();
    fetchStats();
    fetchSchedules();
  }, [fetchJobs, fetchStats]);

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


  const fetchSchedules = async () => {
    try {
      const res = await axios.get(`${API}/schedules`);
      setSchedules(res.data);
    } catch (e) { console.error(e); }
  };

  const openGlobalView = async (filterType) => {
    setGlobalView(filterType);
    setGlobalPage(1);
    setGlobalLoading(true);
    try {
      const res = await axios.get(`${API}/leads/all?filter_type=${filterType}&page=1&per_page=50`);
      setGlobalLeads(res.data.leads);
      setGlobalTotal(res.data.total);
    } catch (e) { console.error(e); }
    setGlobalLoading(false);
  };

  const loadGlobalPage = async (pg) => {
    setGlobalPage(pg);
    setGlobalLoading(true);
    try {
      const res = await axios.get(`${API}/leads/all?filter_type=${globalView}&page=${pg}&per_page=50`);
      setGlobalLeads(res.data.leads);
      setGlobalTotal(res.data.total);
    } catch (e) { console.error(e); }
    setGlobalLoading(false);
  };

  const navigateToLead = (lead) => {
    setGlobalView(null);
    setSelectedJobId(lead.job_id);
    setHighlightLeadId(lead.id);
    // Clear highlight after 4 seconds
    setTimeout(() => setHighlightLeadId(null), 4000);
  };

  // Poll selected job
  useEffect(() => {
    if (!selectedJobId) return;
    let active = true;

    const poll = async () => {
      try {
        const res = await axios.get(`${API}/scrape/jobs/${selectedJobId}`);
        if (!active) return;
        setSelectedJob(res.data);
        if (
          res.data.status === "completed" ||
          res.data.status === "error"
        ) {
          fetchJobs();
          fetchStats();
        }
      } catch (e) {
        console.error(e);
      }
    };

    poll();
    const interval = setInterval(poll, 3000);
    return () => {
      active = false;
      clearInterval(interval);
    };
  }, [selectedJobId, fetchJobs, fetchStats]);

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
        setSelectedJobId(res.data.id);
        toast.success(`Batch scrape started: ${validLocs.length} locations`);
        fetchJobs();
      } catch (e) {
        toast.error(e.response?.data?.detail || "Failed to start batch scrape");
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
        setSelectedJobId(res.data.id);
        toast.success("Scrape started");
        fetchJobs();
      } catch (e) {
        toast.error(e.response?.data?.detail || "Failed to start scrape");
      }
      setIsLoading(false);
    }
  };

  const updateLeadStatus = async (leadId, newStatus) => {
    try {
      await axios.patch(`${API}/leads/${leadId}/status`, { status: newStatus });
      // Refresh the job to get updated leads
      if (selectedJobId) {
        const res = await axios.get(`${API}/scrape/jobs/${selectedJobId}`);
        setSelectedJob(res.data);
      }
    } catch (e) {
      toast.error("Failed to update lead status");
    }
  };

  const startEmailExtraction = async () => {
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/extract-emails`
      );
      toast.success("Email extraction started");
    } catch (e) {
      toast.error("Failed to start email extraction");
    }
  };

  const startReviewAnalysis = async () => {
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/analyze-reviews`
      );
      toast.success("Review analysis started");
    } catch (e) {
      toast.error(
        e.response?.data?.detail || "Failed to start review analysis"
      );
    }
  };

  const startEnrichment = async () => {
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/enrich`
      );
      toast.success("Data enrichment started - Googling each lead for missing info");
    } catch (e) {
      toast.error("Failed to start enrichment");
    }
  };

  const startInvestigation = async () => {
    try {
      await axios.post(
        `${API}/scrape/jobs/${selectedJobId}/investigate`
      );
      toast.success("Owner investigation started - checking SOS records, Google, LinkedIn");
    } catch (e) {
      toast.error("Failed to start investigation");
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
      link.setAttribute(
        "download",
        `${selectedJob?.category || "leads"}_${selectedJob?.location || "export"}.csv`
      );
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (e) {
      toast.error("Failed to download CSV");
    }
  };

  const deleteJob = async (jobId) => {
    try {
      await axios.delete(`${API}/scrape/jobs/${jobId}`);
      if (selectedJobId === jobId) {
        setSelectedJobId(null);
        setSelectedJob(null);
      }
      fetchJobs();
      fetchStats();
      toast.success("Job deleted");
    } catch (e) {
      toast.error("Failed to delete job");
    }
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
      toast.error(e.response?.data?.detail || "Failed to create schedule");
    }
  };

  const toggleSchedule = async (id, enabled) => {
    try {
      await axios.put(`${API}/schedules/${id}`, { enabled });
      fetchSchedules();
    } catch (e) { toast.error("Failed to update schedule"); }
  };

  const deleteSchedule = async (id) => {
    try {
      await axios.delete(`${API}/schedules/${id}`);
      fetchSchedules();
      toast.success("Schedule deleted");
    } catch (e) { toast.error("Failed to delete schedule"); }
  };

  const isJobActive = selectedJob && !["completed", "error"].includes(selectedJob.status);
  const leads = selectedJob?.leads || [];

  const statusColor = {
    pending: "text-muted-foreground",
    scraping: "text-primary",
    extracting_emails: "text-primary",
    analyzing_reviews: "text-primary",
    enriching: "text-primary",
    investigating: "text-primary",
    completed: "text-emerald-700",
    error: "text-red-600",
  };

  const statusLabel = {
    pending: "Queued",
    scraping: "Scraping...",
    extracting_emails: "Extracting Emails...",
    analyzing_reviews: "Analyzing Reviews...",
    enriching: "Enriching Data...",
    investigating: "Finding Owners...",
    completed: "Done",
    error: "Error",
  };

  return (
    <TooltipProvider delayDuration={200}>
      <div className="flex h-screen overflow-hidden">
        {/* Mobile toggle */}
        <button
          data-testid="sidebar-toggle-btn"
          className="fixed top-3 left-3 z-50 lg:hidden p-2 border bg-background"
          onClick={() => setSidebarOpen(!sidebarOpen)}
        >
          {sidebarOpen ? <X size={18} /> : <Menu size={18} />}
        </button>

        {/* Sidebar */}
        <aside
          className={`${
            sidebarOpen ? "translate-x-0" : "-translate-x-full"
          } fixed lg:relative lg:translate-x-0 z-40 w-[320px] h-screen border-r bg-background flex flex-col transition-transform duration-150`}
        >
          {/* Logo */}
          <div className="p-4 border-b flex items-start justify-between gap-2">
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
              onClick={() => {
                setShowErrorLog(true);
                fetchErrors();
              }}
              title="View application error log"
              className={`mt-0.5 shrink-0 inline-flex items-center gap-1 text-[10px] font-mono uppercase tracking-wide border px-2 py-1.5 transition-colors ${
                errorLogTotal > 0
                  ? "border-red-200 bg-red-50 text-red-700 hover:bg-red-100"
                  : "text-muted-foreground hover:bg-secondary hover:text-foreground"
              }`}
            >
              <Bug size={12} />
              Error Log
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
              <label className="text-xs font-medium text-muted-foreground uppercase tracking-wider mb-1 block">
                Category
              </label>
              <div className="relative">
                <Search
                  size={14}
                  className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground"
                />
                <Input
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
                <label className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
                  {batchMode ? "Locations" : "Location"}
                </label>
                <button
                  data-testid="batch-mode-toggle"
                  onClick={() => {
                    setBatchMode(!batchMode);
                    if (!batchMode) setLocations([location || ""]);
                    else setLocation(locations[0] || "");
                  }}
                  className={`text-[10px] font-mono px-1.5 py-0.5 border transition-colors ${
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
                          data-testid={`remove-location-${i}`}
                          onClick={() => setLocations(locations.filter((_, j) => j !== i))}
                          className="p-1 text-muted-foreground hover:text-destructive"
                        >
                          <X size={14} />
                        </button>
                      )}
                    </div>
                  ))}
                  {locations.length < 10 && (
                    <button
                      data-testid="add-location-btn"
                      onClick={() => setLocations([...locations, ""])}
                      className="text-[11px] text-primary hover:underline flex items-center gap-1 font-body"
                    >
                      <Plus size={12} />Add location
                    </button>
                  )}
                </div>
              ) : (
                <div className="relative">
                  <MapPin size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
                  <Input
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
                  key={cat}
                  data-testid={`quick-cat-${cat.toLowerCase()}`}
                  onClick={() => setCategory(cat)}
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
                    data-testid="open-schedule-btn"
                    variant="outline"
                    onClick={() => setShowScheduleDialog(true)}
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
          </div>

          {/* Active Schedules */}
          {schedules.length > 0 && (
            <div className="border-b">
              <div className="p-3 border-b">
                <span className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
                  Schedules ({schedules.length})
                </span>
              </div>
              {schedules.map((s) => (
                <div key={s.id} className="group flex items-center gap-2 px-3 py-2 border-b" data-testid={`schedule-item-${s.id}`}>
                  <Switch
                    data-testid={`schedule-toggle-${s.id}`}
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
                    data-testid={`delete-schedule-${s.id}`}
                    onClick={() => deleteSchedule(s.id)}
                    className="opacity-0 group-hover:opacity-100 p-1 hover:text-destructive transition-all"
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
            {jobs.length === 0 ? (
              <div className="p-4 text-center text-xs text-muted-foreground">
                No jobs yet. Start a scrape above.
              </div>
            ) : (
              jobs.map((job) => (
                <div
                  key={job.id}
                  data-testid={`job-item-${job.id}`}
                  onClick={() => setSelectedJobId(job.id)}
                  className={`group flex items-center gap-2 px-3 py-2.5 border-b cursor-pointer transition-colors ${
                    selectedJobId === job.id
                      ? "bg-secondary"
                      : "hover:bg-secondary/50"
                  }`}
                >
                  <div className="flex-1 min-w-0">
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
                      {job.total_leads > 0 && (
                        <span className="text-[10px] text-muted-foreground font-mono">
                          {job.total_leads} leads
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-1">
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <button
                          data-testid={`delete-job-${job.id}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            deleteJob(job.id);
                          }}
                          className="opacity-0 group-hover:opacity-100 p-1 hover:text-destructive transition-all"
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
        <main className="flex-1 flex flex-col overflow-hidden">
          {/* KPI Bar */}
          <div className="border-b grid grid-cols-3 lg:grid-cols-5 divide-x">
            <KpiCard
              label="Total Leads"
              value={stats.total_leads}
              icon={<Users size={16} />}
              testId="kpi-total-leads"
              onClick={() => openGlobalView("all")}
            />
            <KpiCard
              label="Emails Found"
              value={stats.total_emails}
              icon={<AtSign size={16} />}
              testId="kpi-total-emails"
              onClick={() => openGlobalView("emails")}
            />
            <KpiCard
              label="Phones Found"
              value={stats.total_phones}
              icon={<Phone size={16} />}
              testId="kpi-total-phones"
              onClick={() => openGlobalView("phones")}
            />
            <KpiCard
              label="Avg Score"
              value={stats.avg_lead_score}
              icon={<Target size={16} />}
              testId="kpi-avg-score"
              mono
            />
            <KpiCard
              label="Total Jobs"
              value={stats.total_jobs}
              icon={<BarChart3 size={16} />}
              testId="kpi-total-jobs"
            />
          </div>

          {/* Content */}
          {!selectedJob ? (
            <EmptyState />
          ) : (
            <div className="flex-1 flex flex-col overflow-hidden">
              {/* Toolbar */}
              <div className="flex items-center justify-between px-4 py-2.5 border-b bg-background">
                <div className="flex items-center gap-3">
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
                <div className="flex items-center gap-2">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        data-testid="extract-emails-btn"
                        variant="outline"
                        size="sm"
                        onClick={startEmailExtraction}
                        disabled={isJobActive || leads.length === 0}
                        className="h-7 text-xs font-body rounded-sm"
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
                        data-testid="analyze-reviews-btn"
                        variant="outline"
                        size="sm"
                        onClick={startReviewAnalysis}
                        disabled={isJobActive || leads.length === 0}
                        className="h-7 text-xs font-body rounded-sm"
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
                        data-testid="enrich-data-btn"
                        variant="outline"
                        size="sm"
                        onClick={startEnrichment}
                        disabled={isJobActive || leads.length === 0}
                        className="h-7 text-xs font-body rounded-sm"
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
                        data-testid="find-owners-btn"
                        variant="outline"
                        size="sm"
                        onClick={startInvestigation}
                        disabled={isJobActive || leads.length === 0}
                        className="h-7 text-xs font-body rounded-sm"
                      >
                        <UserSearch size={13} className="mr-1.5" />
                        Find Owners
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>
                      Find business owners via SOS records, Google, LinkedIn
                    </TooltipContent>
                  </Tooltip>

                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        data-testid="export-csv-btn"
                        variant="outline"
                        size="sm"
                        onClick={downloadCSV}
                        disabled={leads.length === 0}
                        className="h-7 text-xs font-body rounded-sm"
                      >
                        <Download size={13} className="mr-1.5" />
                        CSV
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>Export leads to CSV</TooltipContent>
                  </Tooltip>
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
                      onClick={() => {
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

              {/* Table */}
              <div className="flex-1 overflow-auto custom-scrollbar">
                {isJobActive && leads.length === 0 ? (
                  <div className="p-8 space-y-3">
                    {[...Array(8)].map((_, i) => (
                      <Skeleton key={i} className="h-8 w-full rounded-none" />
                    ))}
                  </div>
                ) : (
                  <LeadTable leads={leads} onStatusChange={updateLeadStatus} highlightLeadId={highlightLeadId} />
                )}
              </div>
            </div>
          )}
        </main>
      </div>

      {/* Global Leads View Dialog */}
      <Dialog open={!!globalView} onOpenChange={() => setGlobalView(null)}>
        <DialogContent className="max-w-4xl max-h-[85vh] flex flex-col">
          <DialogHeader>
            <DialogTitle className="font-heading">
              {globalView === "all" && "All Leads"}
              {globalView === "emails" && "Leads with Emails"}
              {globalView === "phones" && "Leads with Phone Numbers"}
              <span className="text-muted-foreground font-body font-normal text-sm ml-2">
                ({globalTotal} total)
              </span>
            </DialogTitle>
            <DialogDescription>
              Across all scrape jobs, sorted by lead score
            </DialogDescription>
          </DialogHeader>

          <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6">
            {globalLoading ? (
              <div className="space-y-2 py-4">
                {[...Array(8)].map((_, i) => <Skeleton key={i} className="h-10 w-full" />)}
              </div>
            ) : (
              <table className="w-full text-sm" data-testid="global-leads-table">
                <thead className="sticky top-0 bg-background z-10">
                  <tr className="border-b text-left">
                    <th className="py-2 pr-3 text-xs font-medium text-muted-foreground">#</th>
                    <th className="py-2 pr-3 text-xs font-medium text-muted-foreground">Name</th>
                    <th className="py-2 pr-3 text-xs font-medium text-muted-foreground">Phone</th>
                    <th className="py-2 pr-3 text-xs font-medium text-muted-foreground">Email</th>
                    <th className="py-2 pr-3 text-xs font-medium text-muted-foreground">Score</th>
                    <th className="py-2 pr-3 text-xs font-medium text-muted-foreground">Pipeline</th>
                    <th className="py-2 pr-3 text-xs font-medium text-muted-foreground">Source</th>
                    <th className="py-2 text-xs font-medium text-muted-foreground">Scraped</th>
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
                      <tr key={lead.id} className="border-b hover:bg-secondary/30 transition-colors cursor-pointer" data-testid={`global-lead-row-${idx}`} onClick={() => navigateToLead(lead)}>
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
                            <a href={`mailto:${lead.email}`} className="font-mono text-primary hover:underline">{lead.email}</a>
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
            <div className="flex items-center justify-between pt-3 border-t">
              <span className="text-[11px] text-muted-foreground font-mono">
                {(globalPage - 1) * 50 + 1}-{Math.min(globalPage * 50, globalTotal)} of {globalTotal}
              </span>
              <div className="flex gap-1">
                <Button variant="ghost" size="sm" className="h-7 text-xs" disabled={globalPage <= 1} onClick={() => loadGlobalPage(globalPage - 1)}>Prev</Button>
                <Button variant="ghost" size="sm" className="h-7 text-xs" disabled={globalPage * 50 >= globalTotal} onClick={() => loadGlobalPage(globalPage + 1)}>Next</Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Schedule Dialog */}
      <Dialog open={showScheduleDialog} onOpenChange={setShowScheduleDialog}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle className="font-heading">Schedule Recurring Scrape</DialogTitle>
            <DialogDescription>
              Set up automatic scraping on a schedule. Make sure you have a category and location filled in.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div>
              <label className="text-xs font-medium text-muted-foreground mb-1 block">Category</label>
              <Input value={category} onChange={(e) => setCategory(e.target.value)} placeholder="e.g., Dentists" className="h-8 text-sm" data-testid="schedule-category-input" />
            </div>
            <div>
              <label className="text-xs font-medium text-muted-foreground mb-1 block">Location</label>
              <Input value={location} onChange={(e) => setLocation(e.target.value)} placeholder="e.g., Spokane, WA" className="h-8 text-sm" data-testid="schedule-location-input" />
            </div>
            <div>
              <label className="text-xs font-medium text-muted-foreground mb-1 block">Frequency</label>
              <Select value={schedFreq} onValueChange={setSchedFreq}>
                <SelectTrigger className="h-8 text-sm" data-testid="schedule-freq-select">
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
            <Button variant="outline" onClick={() => setShowScheduleDialog(false)} className="text-sm h-8">Cancel</Button>
            <Button onClick={createSchedule} className="text-sm h-8" data-testid="create-schedule-btn">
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
            ) : errorLogLoadError ? (
              <div className="p-3 border border-destructive/30 bg-red-50 text-xs text-red-700 flex items-start gap-2">
                <AlertCircle size={14} className="shrink-0 mt-0.5" />
                <span>{errorLogLoadError}</span>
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
  return (
    <div
      className={`px-4 py-3 flex items-center gap-3 ${onClick ? "cursor-pointer hover:bg-secondary/50 transition-colors" : ""}`}
      data-testid={testId}
      onClick={onClick}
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

function EmptyState() {
  return (
    <div className="flex-1 flex items-center justify-center">
      <div className="text-center max-w-sm space-y-3">
        <div className="mx-auto w-12 h-12 border-2 border-dashed border-border flex items-center justify-center">
          <Globe size={20} className="text-muted-foreground" />
        </div>
        <h3 className="font-heading text-base font-semibold">
          No job selected
        </h3>
        <p className="text-sm text-muted-foreground font-body">
          Enter a business category and location in the sidebar, then hit
          &quot;Start Scrape&quot; to find leads from Google Maps.
        </p>
      </div>
    </div>
  );
}
