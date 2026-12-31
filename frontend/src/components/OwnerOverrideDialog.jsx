import React, { useEffect, useState } from "react";
import axios from "axios";
import { toast } from "sonner";
import { Loader2, UserCheck, AlertCircle } from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  API, CONFIDENCE_OPTIONS, REVIEWER_NAME, errorDetail,
} from "@/lib/api";

const EMPTY_FORM = {
  owner_name: "",
  owner_title: "",
  email: "",
  phone: "",
  linkedin_url: "",
  evidence: "",
  evidence_url: "",
  confidence: "default",
  note: "",
  reviewer: REVIEWER_NAME,
};

const seedFromLead = (lead, initialValues) => {
  const owner = lead?.owner_info || {};
  const override = lead?.owner_review?.override || {};
  const src = initialValues || override || {};
  const pick = (key, fallbackKey) => {
    if (src[key] !== undefined && src[key] !== null && src[key] !== "") return src[key];
    if (fallbackKey && owner[fallbackKey]) return owner[fallbackKey];
    return "";
  };
  const confidenceValue = (() => {
    const raw = src.confidence ?? owner.confidence ?? "";
    const lowered = String(raw).trim().toLowerCase();
    if (["high", "medium", "low"].includes(lowered)) return lowered;
    return "default";
  })();
  return {
    ...EMPTY_FORM,
    owner_name: pick("owner_name", "owner_name"),
    owner_title: pick("owner_title", "owner_title"),
    email: pick("email", "personal_email"),
    phone: pick("phone", "personal_phone"),
    linkedin_url: pick("linkedin_url", "linkedin_url"),
    evidence: pick("evidence", "evidence"),
    evidence_url: pick("evidence_url", "evidence_url"),
    confidence: confidenceValue,
    note: lead?.owner_review?.note || "",
    reviewer: REVIEWER_NAME,
  };
};

/**
 * Manual owner override form. Used from the lead expanded row and the review
 * queue. Submits PATCH /leads/{id}/owner-review with action="override".
 */
export default function OwnerOverrideDialog({
  open,
  onOpenChange,
  lead,
  initialValues,
  onSaved,
}) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (open) {
      setForm(seedFromLead(lead, initialValues));
      setError("");
    }
    // Seed only when the dialog opens or a different lead is targeted.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, lead?.id]);

  const setField = (key) => (event) => {
    const value = event?.target ? event.target.value : event;
    setForm((prev) => ({ ...prev, [key]: value }));
    if (error) setError("");
  };

  const validate = () => {
    const ownerName = form.owner_name.trim();
    if (!ownerName) return "Owner name is required for a manual override.";
    if (form.email.trim() && !/^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(form.email.trim())) {
      return "Email must be a valid email address.";
    }
    for (const [key, label] of [["linkedin_url", "LinkedIn URL"], ["evidence_url", "Evidence URL"]]) {
      const value = form[key].trim();
      if (value && !/^https?:\/\//i.test(value)) return `${label} must start with http:// or https://.`;
    }
    if (form.evidence.length > 2000) return "Evidence must be 2000 characters or fewer.";
    if (form.note.length > 2000) return "Review note must be 2000 characters or fewer.";
    return "";
  };

  const submit = async () => {
    const problem = validate();
    if (problem) {
      setError(problem);
      return;
    }
    if (!lead?.id) return;
    setSaving(true);
    setError("");
    try {
      const payload = {
        action: "override",
        owner_name: form.owner_name.trim(),
        owner_title: form.owner_title.trim(),
        email: form.email.trim(),
        phone: form.phone.trim(),
        linkedin_url: form.linkedin_url.trim(),
        evidence: form.evidence.trim(),
        evidence_url: form.evidence_url.trim(),
        confidence: form.confidence === "default" ? "" : form.confidence,
        note: form.note.trim(),
        reviewer: form.reviewer.trim() || REVIEWER_NAME,
      };
      const res = await axios.patch(`${API}/leads/${lead.id}/owner-review`, payload);
      toast.success(`Owner override saved for ${form.owner_name.trim()}`);
      onSaved?.(res.data?.lead || res.data, res.data);
      onOpenChange?.(false);
    } catch (e) {
      const message = errorDetail(e, "Failed to save owner override");
      setError(message);
      toast.error(message);
    }
    setSaving(false);
  };

  const owner = lead?.owner_info || {};
  const autoOwner = lead?.auto_owner_info || {};

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!saving) onOpenChange?.(next); }}>
      <DialogContent
        data-testid="owner-override-dialog"
        className="max-w-xl max-h-[88vh] flex flex-col"
      >
        <DialogHeader>
          <DialogTitle className="font-heading flex items-center gap-2">
            <UserCheck size={18} /> Manual Owner Override
          </DialogTitle>
          <DialogDescription className="text-xs">
            {lead?.name ? (
              <>Set a verified owner for <span className="font-medium text-foreground">{lead.name}</span>. The current auto-detected owner is kept as a snapshot and this decision is marked as a manual override.</>
            ) : (
              "Set a verified owner. The current auto-detected owner is kept as a snapshot and this decision is marked as a manual override."
            )}
          </DialogDescription>
        </DialogHeader>

        <div className="flex-1 overflow-auto custom-scrollbar -mx-6 px-6 space-y-3">
          {(autoOwner.owner_name || owner.owner_name) && (
            <div className="rounded-sm border bg-muted/30 px-3 py-2 text-[11px] font-body">
              <span className="font-mono uppercase tracking-wide text-[9px] text-muted-foreground block mb-0.5">
                {owner.origin === "manual_override" ? "Current override" : "Auto-detected owner"}
              </span>
              <span className="font-medium">{owner.owner_name || autoOwner.owner_name}</span>
              {(owner.owner_title || autoOwner.owner_title) && (
                <span className="text-muted-foreground"> — {owner.owner_title || autoOwner.owner_title}</span>
              )}
              {(owner.confidence || autoOwner.confidence) && (
                <span className="text-muted-foreground"> · confidence {owner.confidence || autoOwner.confidence}</span>
              )}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="override-owner-name" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Owner name <span className="text-destructive">*</span>
              </Label>
              <Input
                id="override-owner-name"
                data-testid="override-owner-name"
                value={form.owner_name}
                onChange={setField("owner_name")}
                placeholder="e.g., Jane Smith"
                className="h-8 text-sm"
                autoFocus
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="override-owner-title" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Title / role
              </Label>
              <Input
                id="override-owner-title"
                data-testid="override-owner-title"
                value={form.owner_title}
                onChange={setField("owner_title")}
                placeholder="e.g., Owner"
                className="h-8 text-sm"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="override-confidence" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Confidence
              </Label>
              <Select value={form.confidence} onValueChange={setField("confidence")}>
                <SelectTrigger id="override-confidence" data-testid="override-confidence" className="h-8 text-sm">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {CONFIDENCE_OPTIONS.map((option) => (
                    <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="override-email" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Email
              </Label>
              <Input
                id="override-email"
                data-testid="override-email"
                type="email"
                value={form.email}
                onChange={setField("email")}
                placeholder="owner@business.com"
                className="h-8 text-sm"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="override-phone" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Phone
              </Label>
              <Input
                id="override-phone"
                data-testid="override-phone"
                value={form.phone}
                onChange={setField("phone")}
                placeholder="(555) 123-4567"
                className="h-8 text-sm"
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="override-linkedin" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                LinkedIn URL
              </Label>
              <Input
                id="override-linkedin"
                data-testid="override-linkedin"
                value={form.linkedin_url}
                onChange={setField("linkedin_url")}
                placeholder="https://www.linkedin.com/in/..."
                className="h-8 text-sm"
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="override-evidence" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Evidence
              </Label>
              <Textarea
                id="override-evidence"
                data-testid="override-evidence"
                value={form.evidence}
                onChange={setField("evidence")}
                placeholder="What proves this person is the owner? Quote the source or describe the check."
                className="min-h-[64px] text-sm"
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="override-evidence-url" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Evidence URL
              </Label>
              <Input
                id="override-evidence-url"
                data-testid="override-evidence-url"
                value={form.evidence_url}
                onChange={setField("evidence_url")}
                placeholder="https://..."
                className="h-8 text-sm"
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="override-note" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Review note
              </Label>
              <Textarea
                id="override-note"
                data-testid="override-note"
                value={form.note}
                onChange={setField("note")}
                placeholder="Why is this override needed?"
                className="min-h-[52px] text-sm"
              />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="override-reviewer" className="text-[11px] font-mono uppercase tracking-wide text-muted-foreground">
                Reviewer
              </Label>
              <Input
                id="override-reviewer"
                data-testid="override-reviewer"
                value={form.reviewer}
                onChange={setField("reviewer")}
                className="h-8 text-sm"
              />
            </div>
          </div>

          {error && (
            <div
              role="alert"
              data-testid="override-error"
              className="flex items-start gap-1.5 rounded-sm border border-destructive/40 bg-destructive/10 px-2.5 py-2 text-[11px] text-destructive font-body"
            >
              <AlertCircle size={13} className="mt-0.5 shrink-0" />
              <span>{error}</span>
            </div>
          )}
        </div>

        <DialogFooter className="gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-8 text-sm"
            onClick={() => onOpenChange?.(false)}
            disabled={saving}
          >
            Cancel
          </Button>
          <Button
            type="button"
            size="sm"
            className="h-8 text-sm"
            data-testid="override-submit-btn"
            onClick={submit}
            disabled={saving}
          >
            {saving ? <Loader2 size={14} className="mr-1.5 animate-spin" /> : <UserCheck size={14} className="mr-1.5" />}
            {saving ? "Saving..." : "Save Override"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
