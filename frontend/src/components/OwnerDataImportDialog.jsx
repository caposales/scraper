import { useEffect, useState } from "react";
import { toast } from "sonner";
import { FileSpreadsheet, Loader2, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { errorDetail, importOwnerDataset } from "@/lib/api";

const MAX_FILE_BYTES = 10 * 1024 * 1024;

export default function OwnerDataImportDialog({ open, onOpenChange, onImported }) {
  const [file, setFile] = useState(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setFile(null);
    setName("");
    setBusy(false);
    setError("");
  }, [open]);

  const handleOpenChange = (next) => {
    if (busy && !next) return;
    if (typeof onOpenChange === "function") onOpenChange(next);
  };

  const handleFileChange = (event) => {
    const nextFile = event.target.files?.[0] || null;
    setError("");
    if (nextFile) {
      const lowerName = nextFile.name.toLowerCase();
      if (!lowerName.endsWith(".xlsx") && !lowerName.endsWith(".csv")) {
        setError("Choose an .xlsx workbook or a .csv file.");
        event.target.value = "";
        setFile(null);
        return;
      }
      if (nextFile.size > MAX_FILE_BYTES) {
        setError("File is too large. Imports are limited to 10 MB.");
        event.target.value = "";
        setFile(null);
        return;
      }
    }
    setFile(nextFile);
    if (nextFile) {
      setName(
        nextFile.name
          .replace(/\.(xlsx|csv)$/i, "")
          .replace(/[_-]+/g, " ")
          .trim()
          .slice(0, 120)
      );
    }
  };

  const submit = async () => {
    if (!file || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await importOwnerDataset(file, name.trim());
      toast.success(
        `Imported ${Number(result.imported || 0).toLocaleString()} owner records`
      );
      if (typeof onImported === "function") onImported(result.dataset, result);
      if (typeof onOpenChange === "function") onOpenChange(false);
    } catch (err) {
      setError(errorDetail(err, "Could not import this file"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        data-testid="owner-import-dialog"
        className="sm:max-w-lg"
      >
        <DialogHeader>
          <DialogTitle className="font-heading flex items-center gap-2">
            <FileSpreadsheet size={18} aria-hidden="true" />
            Import owner data
          </DialogTitle>
          <DialogDescription className="text-xs font-body">
            Upload an Excel workbook (first visible worksheet) or CSV of owners,
            contacts, or business registrations. You can search it immediately after import.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 py-1">
          <div className="space-y-1">
            <label
              htmlFor="owner-import-file"
              className="text-[11px] font-body font-medium text-foreground"
            >
              Spreadsheet file
            </label>
            <Input
              id="owner-import-file"
              data-testid="owner-import-file"
              type="file"
              accept=".xlsx,.csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv"
              onChange={handleFileChange}
              disabled={busy}
              className="h-auto py-1.5 text-xs file:mr-3 file:border-0 file:bg-transparent file:text-xs file:font-medium"
            />
            <p className="text-[11px] text-muted-foreground font-body">
              .xlsx or .csv · up to 10 MB and 50,000 data rows
            </p>
          </div>

          <div className="space-y-1">
            <label
              htmlFor="owner-import-name"
              className="text-[11px] font-body font-medium text-foreground"
            >
              Dataset name
            </label>
            <Input
              id="owner-import-name"
              data-testid="owner-import-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              maxLength={120}
              placeholder="e.g. Spokane County owners"
              disabled={busy}
              className="h-8 text-xs"
            />
          </div>

          <div className="rounded-sm border bg-muted/20 p-2.5 text-[11px] font-body text-muted-foreground leading-relaxed">
            <span className="font-medium text-foreground">Privacy boundary:</span>{" "}
            only owner/contact and business-registration columns are imported
            (name, phone, email, business/LLC, registration number/status,
            address, city, state, ZIP, county). Recognized columns are mapped
            automatically; all other source columns are ignored and never stored.
            The raw uploaded file is not kept.
          </div>

          {error && (
            <div
              role="alert"
              data-testid="owner-import-error"
              className="rounded-sm border border-destructive/30 bg-destructive/5 px-2.5 py-2 text-xs text-destructive break-words"
            >
              {error}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={() => handleOpenChange(false)}
            disabled={busy}
            data-testid="owner-import-cancel-btn"
          >
            Cancel
          </Button>
          <Button
            type="button"
            onClick={submit}
            disabled={!file || busy}
            data-testid="owner-import-submit-btn"
          >
            {busy ? (
              <Loader2 size={14} className="mr-1.5 animate-spin" />
            ) : (
              <Upload size={14} className="mr-1.5" />
            )}
            {busy ? "Importing..." : "Import"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
