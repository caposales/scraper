import { useState, useMemo } from "react";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  ArrowUpDown,
  Star,
  ExternalLink,
  Phone,
  Mail,
  ChevronDown,
  ChevronRight,
  AlertTriangle,
  Lightbulb,
  Quote,
} from "lucide-react";

function ScoreBadge({ score }) {
  let cls = "text-red-700 bg-red-50 border-red-200";
  if (score >= 70) cls = "text-emerald-700 bg-emerald-50 border-emerald-200";
  else if (score >= 40) cls = "text-amber-700 bg-amber-50 border-amber-200";

  return (
    <span
      className={`inline-flex items-center font-mono text-xs font-semibold px-2 py-0.5 border ${cls}`}
      data-testid="lead-score-badge"
    >
      {score}
    </span>
  );
}

function EmailStatus({ email, status }) {
  if (email) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <a
            href={`mailto:${email}`}
            className="text-xs font-mono text-primary hover:underline truncate max-w-[160px] block"
            data-testid="lead-email-link"
          >
            {email}
          </a>
        </TooltipTrigger>
        <TooltipContent>{email}</TooltipContent>
      </Tooltip>
    );
  }

  const statusMap = {
    pending: { label: "Pending", cls: "text-muted-foreground bg-muted" },
    found: { label: "Found", cls: "text-emerald-700 bg-emerald-50" },
    not_found: { label: "Not Found", cls: "text-amber-700 bg-amber-50" },
    no_website: { label: "No Site", cls: "text-red-700 bg-red-50" },
    error: { label: "Error", cls: "text-red-700 bg-red-50" },
  };
  const s = statusMap[status] || statusMap.pending;
  return (
    <span className={`text-[10px] font-mono px-1.5 py-0.5 ${s.cls}`}>
      {s.label}
    </span>
  );
}

function IntelBadge({ review_analysis }) {
  if (!review_analysis || review_analysis.status !== "completed") return null;
  const count = review_analysis.pain_points?.length || 0;
  if (count === 0) return <span className="text-[10px] text-muted-foreground font-mono">Clean</span>;

  return (
    <span
      className="inline-flex items-center gap-1 text-[10px] font-mono font-semibold px-1.5 py-0.5 text-amber-700 bg-amber-50 border border-amber-200"
      data-testid="intel-badge"
    >
      <AlertTriangle size={10} />
      {count} issue{count > 1 ? "s" : ""}
    </span>
  );
}

export default function LeadTable({ leads }) {
  const [sortField, setSortField] = useState("lead_score");
  const [sortDir, setSortDir] = useState("desc");
  const [expandedRow, setExpandedRow] = useState(null);

  const toggleSort = (field) => {
    if (sortField === field) {
      setSortDir(sortDir === "asc" ? "desc" : "asc");
    } else {
      setSortField(field);
      setSortDir("desc");
    }
  };

  const sorted = useMemo(() => {
    return [...leads].sort((a, b) => {
      let aVal = a[sortField];
      let bVal = b[sortField];
      if (aVal == null) aVal = sortDir === "asc" ? Infinity : -Infinity;
      if (bVal == null) bVal = sortDir === "asc" ? Infinity : -Infinity;
      if (typeof aVal === "string") return sortDir === "asc" ? aVal.localeCompare(bVal) : bVal.localeCompare(aVal);
      return sortDir === "asc" ? aVal - bVal : bVal - aVal;
    });
  }, [leads, sortField, sortDir]);

  if (leads.length === 0) {
    return (
      <div className="p-8 text-center text-sm text-muted-foreground">
        No leads yet.
      </div>
    );
  }

  const SortHeader = ({ field, children, className }) => (
    <TableHead
      className={`cursor-pointer select-none hover:text-foreground transition-colors whitespace-nowrap ${className || ""}`}
      onClick={() => toggleSort(field)}
    >
      <span className="inline-flex items-center gap-1">
        {children}
        <ArrowUpDown
          size={11}
          className={sortField === field ? "text-primary" : "text-muted-foreground/40"}
        />
      </span>
    </TableHead>
  );

  return (
    <Table data-testid="leads-table">
      <TableHeader className="sticky top-0 bg-background z-10">
        <TableRow className="hover:bg-transparent">
          <TableHead className="w-8 px-2">#</TableHead>
          <SortHeader field="name">Name</SortHeader>
          <TableHead className="whitespace-nowrap">Address</TableHead>
          <TableHead className="whitespace-nowrap">Phone</TableHead>
          <TableHead className="whitespace-nowrap">Website</TableHead>
          <TableHead className="whitespace-nowrap">Email</TableHead>
          <SortHeader field="rating">Rating</SortHeader>
          <SortHeader field="review_count">Reviews</SortHeader>
          <SortHeader field="lead_score" className="text-right">
            Score
          </SortHeader>
          <TableHead className="whitespace-nowrap">Intel</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {sorted.map((lead, idx) => {
          const isExpanded = expandedRow === lead.id;
          const review = lead.review_analysis;
          const hasIntel =
            review?.status === "completed" &&
            review?.service_opportunities?.length > 0;

          return (
            <>
              <TableRow
                key={lead.id}
                data-testid={`lead-row-${idx}`}
                className={`cursor-pointer ${isExpanded ? "bg-secondary" : ""}`}
                onClick={() =>
                  setExpandedRow(isExpanded ? null : lead.id)
                }
              >
                <TableCell className="px-2 font-mono text-[11px] text-muted-foreground">
                  {idx + 1}
                </TableCell>
                <TableCell className="font-medium text-sm max-w-[180px] truncate">
                  <div className="flex items-center gap-1.5">
                    {hasIntel ? (
                      <ChevronDown size={12} className="text-amber-600 shrink-0" />
                    ) : (
                      <ChevronRight size={12} className="text-muted-foreground/40 shrink-0" />
                    )}
                    <span className="truncate">{lead.name}</span>
                  </div>
                </TableCell>
                <TableCell className="text-xs text-muted-foreground max-w-[200px] truncate">
                  {lead.address || "-"}
                </TableCell>
                <TableCell className="text-xs font-mono whitespace-nowrap">
                  {lead.phone ? (
                    <span className="flex items-center gap-1">
                      <Phone size={10} className="text-muted-foreground" />
                      {lead.phone}
                    </span>
                  ) : (
                    <span className="text-muted-foreground/50">-</span>
                  )}
                </TableCell>
                <TableCell className="max-w-[140px]">
                  {lead.website ? (
                    <a
                      href={lead.website}
                      target="_blank"
                      rel="noopener noreferrer"
                      onClick={(e) => e.stopPropagation()}
                      className="text-xs text-primary hover:underline flex items-center gap-1 truncate"
                      data-testid="lead-website-link"
                    >
                      <ExternalLink size={10} className="shrink-0" />
                      <span className="truncate">
                        {lead.website.replace(/^https?:\/\/(www\.)?/, "").split("/")[0]}
                      </span>
                    </a>
                  ) : (
                    <span className="text-[10px] text-red-600 font-mono">
                      No Site
                    </span>
                  )}
                </TableCell>
                <TableCell>
                  <EmailStatus email={lead.email} status={lead.email_status} />
                </TableCell>
                <TableCell className="text-xs font-mono">
                  {lead.rating ? (
                    <span className="flex items-center gap-1">
                      <Star
                        size={11}
                        className="text-amber-500 fill-amber-500"
                      />
                      {lead.rating}
                    </span>
                  ) : (
                    <span className="text-muted-foreground/50">-</span>
                  )}
                </TableCell>
                <TableCell className="text-xs font-mono text-center">
                  {lead.review_count || "-"}
                </TableCell>
                <TableCell className="text-right">
                  <ScoreBadge score={lead.lead_score} />
                </TableCell>
                <TableCell>
                  <IntelBadge review_analysis={lead.review_analysis} />
                </TableCell>
              </TableRow>

              {/* Expanded Row - Review Insights */}
              {isExpanded && (
                <TableRow
                  key={`${lead.id}-detail`}
                  className="hover:bg-transparent"
                >
                  <TableCell colSpan={10} className="p-0">
                    <div className="expand-content bg-secondary/50 border-t px-6 py-4">
                      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                        {/* Score breakdown */}
                        <div>
                          <h4 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-2">
                            Lead Score Breakdown
                          </h4>
                          <div className="flex flex-wrap gap-1.5">
                            {(lead.score_reasons || []).map((r, i) => (
                              <Badge
                                key={i}
                                variant="outline"
                                className="text-[10px] font-mono rounded-sm"
                              >
                                {r}
                              </Badge>
                            ))}
                            {lead.score_reasons?.length === 0 && (
                              <span className="text-xs text-muted-foreground">
                                Low priority - business appears well-optimized
                              </span>
                            )}
                          </div>
                        </div>

                        {/* Review Intel */}
                        <div>
                          <h4 className="text-xs font-heading font-semibold uppercase tracking-wider text-muted-foreground mb-2 flex items-center gap-1.5">
                            <Lightbulb size={12} />
                            Sales Intelligence
                          </h4>
                          {!review || review.status !== "completed" ? (
                            <p className="text-xs text-muted-foreground">
                              Run &quot;Analyze Reviews&quot; to scan for pain
                              points and sales opportunities.
                            </p>
                          ) : review.service_opportunities?.length === 0 ? (
                            <p className="text-xs text-muted-foreground">
                              No specific pain points detected in reviews.
                            </p>
                          ) : (
                            <div className="space-y-2.5">
                              {review.service_opportunities.map((opp, i) => (
                                <div
                                  key={i}
                                  className="border bg-background p-2.5"
                                  data-testid={`intel-opportunity-${i}`}
                                >
                                  <div className="flex items-center justify-between mb-1">
                                    <span className="text-xs font-medium">
                                      {opp.label}
                                    </span>
                                    <span className="text-[10px] font-mono text-amber-700 bg-amber-50 px-1.5 py-0.5 border border-amber-200">
                                      {opp.mention_count}x mentioned
                                    </span>
                                  </div>
                                  <div className="text-[11px] text-primary font-medium mb-1">
                                    Sell: {opp.service}
                                  </div>
                                  <div className="text-[11px] text-muted-foreground italic">
                                    {opp.pitch_angle}
                                  </div>
                                  {opp.quotes?.length > 0 && (
                                    <div className="mt-1.5 space-y-1">
                                      {opp.quotes.map((q, qi) => (
                                        <div
                                          key={qi}
                                          className="flex items-start gap-1.5 text-[10px] text-muted-foreground bg-muted/50 p-1.5"
                                        >
                                          <Quote
                                            size={10}
                                            className="shrink-0 mt-0.5 text-muted-foreground/50"
                                          />
                                          <span className="italic line-clamp-2">
                                            &quot;{q}&quot;
                                          </span>
                                        </div>
                                      ))}
                                    </div>
                                  )}
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  </TableCell>
                </TableRow>
              )}
            </>
          );
        })}
      </TableBody>
    </Table>
  );
}
