# LeadHunter

LeadHunter is a local-business lead discovery and outreach workspace. It finds
businesses on Google Maps, enriches them with owner and email information,
analyzes customer reviews, and manages the outreach workflow from first contact
through unsubscribe compliance.

The application is split into:

- **Backend** — FastAPI + MongoDB (Motor), Playwright/BeautifulSoup scraping,
  and Resend for email delivery and webhooks.
- **Frontend** — React (Create React App + CRACO), Tailwind CSS, and Radix/shadcn
  UI components.

This README covers setup, configuration, the human-review / lead-operations /
outreach-safety features, the cross-check lookup tool, and the Owner & Business
Lookup workspace.

---

## Feature overview

### Core lead platform

- Scrape Google Maps listings with Playwright (no API key required) or with the
  optional Google Places API.
- Batch scraping across up to 10 locations and recurring scrape schedules.
- Website crawling for emails and owner investigation with confidence scoring.
- Review pain-point analysis mapped to service opportunities.
- Lead scoring, filtering, pagination, notes, and pipeline statuses
  (`new`, `contacted`, `interested`, `closed_won`, `closed_lost`).
- Email generation, Resend delivery, open/click tracking, and CSV export.

### Human owner review

- Per-owner confidence score and evidence snippets.
- Owner review decisions: approve, reject, flag for review, and reset.
- Manual owner overrides that snapshot and preserve the auto-detected owner.
- A worst-first review queue with reason and status filters.

### Lead operations

- Cross-job duplicate detection and merge with a dry-run preview.
- Selected, filtered, or all-jobs CSV export with spreadsheet-safe cells.
- Cooperative cancel and retry for scrape jobs.
- Persistent audit history for jobs, leads, exports, lookups, and email events.

### Outreach safety and review sync

- Address-level email suppression with priority-ordered reasons.
- Send-time checks that block suppressed or opted-out recipients.
- Resend webhook handling for delivered, opened, clicked, bounced, complained,
  and unsubscribed events with idempotent processing.
- Visible unsubscribe links plus RFC 8058 one-click unsubscribe headers.
- Manual opt-out and suppression-list UI.
- Review-provider sync for Google Places or a custom HTTP provider.

### Cross-check / lookup tool

- Paste leads, CSV rows, or owner contacts and match them against stored leads.
- Deterministic matching signals with scores, confidence, and evidence.
- Clustering of inputs and leads that share identifiers across jobs.
- Optional lookup of registered Washington L&I contractor affiliations for
  clearly identified people in the parsed inputs; this is a separate opt-in
  action and does not change the lead cross-check results.
- Read-only operation with an audit event summarizing the run.

### Owner & Business Lookup

- Import .xlsx (first visible worksheet) or .csv owner, contact, and business
  registration lists.
- Search and cross-filter by owner name, phone, email, business/LLC name,
  registration number or status, address, city, ZIP, and county.
- Privacy-limited import: only allow-listed owner/contact and
  business-registration fields are mapped and stored; consumer-finance and
  demographic columns are ignored.
- Cross-reference records with stored LeadHunter leads by phone, email, owner
  name, business/LLC name, and owner name + address.
- Sync a local index from official Washington L&I contractor-license open data
  and match owner names to registered business affiliations, with confidence
  scores, corroborating details, and “not proof of ownership” wording.
- Filter, sort, and summarize records by L&I lookup status; per-record manual
  lookup links open the WA Department of Revenue business lookup, the WA
  Secretary of State advanced business search, and web search.
- A workspace-level UI that is available even with no job selected; the global
  **Cross-check a list** dialog is available there too.

---

## Architecture and repository layout

```text
.
├── backend/
│   ├── server.py              # FastAPI app, scraping, enrichment, and all APIs
│   ├── owner_data.py          # Owner spreadsheet parser, search, and lead-match helpers
│   ├── requirements.txt       # Pinned Python dependencies
│   └── tests/                 # Backend test suite (in-memory fakes)
├── frontend/
│   ├── src/
│   │   ├── components/        # Dashboard, LeadTable, OwnerDataExplorer, dialogs, etc.
│   │   └── lib/api.js         # Axios API helpers and CSV/download utilities
│   ├── package.json
│   └── public/
├── tests/                     # Root-level regression tests
├── memory/PRD.md              # Product notes
├── test_result.md             # Testing protocol and history
└── README.md
```

MongoDB collections used by the newer workflows:

| Collection | Purpose |
| --- | --- |
| `scrape_jobs`, `leads`, `schedules` | Core scraping and lead data |
| `audit_events` | Append-only human-readable activity trail |
| `email_suppressions` | Address-level do-not-email list (unique `email_lower`) |
| `unsubscribe_tokens` | Per-recipient unsubscribe tokens (unique `token`) |
| `email_tracking`, `email_events` | Outbound message tracking and raw webhook events |
| `owner_datasets` | Imported owner dataset metadata, field mappings, and ignored-column counts |
| `owner_records` | Privacy-limited owner records (canonical fields plus normalized match keys) |

---

## Getting started

### Prerequisites

- Python 3.10+ (tested with Python 3.12)
- Node.js 18+ and npm (tested with Node 22)
- A running MongoDB instance (local or Atlas)
- Chromium for Playwright (only needed for scraping and owner lookup)
- Optional: Resend account/API key for real email delivery and webhooks
- Optional: Google Places API key, or a custom review-provider endpoint

### 1. Create the backend environment file

The backend loads `backend/.env` (relative to `backend/server.py`) at import
time. Create it from the variable reference below. Never commit real secrets —
`.env`, `.env.*`, and `*.env` are git-ignored.

At minimum, the backend needs a MongoDB URL and database name:

```dotenv
MONGO_URL=mongodb://127.0.0.1:27017
DB_NAME=leadhunter_local
```

Add the outreach, review-provider, and scraping variables you need using the
[Configuration reference](#configuration-reference).

### 2. Install and run the backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
uvicorn server:app --host 127.0.0.1 --port 8000
```

On macOS/Linux, use `source .venv/bin/activate` instead of the PowerShell
activation command.

The API is now at `http://127.0.0.1:8000`, with routes under `/api`, e.g.
`GET http://127.0.0.1:8000/api/config` and
`GET http://127.0.0.1:8000/docs` for the generated OpenAPI UI.

On startup the backend creates useful indexes and attempts to recover
interrupted tasks. If a scrape was interrupted by a restart, the job is
recovered so the UI is not left waiting on a stale running state.

### 3. Install and run the frontend

```powershell
cd frontend
npm install
$env:REACT_APP_BACKEND_URL = "http://127.0.0.1:8000"
npm start
```

The development server runs at `http://localhost:3000`.

`REACT_APP_BACKEND_URL` is baked in at build time and must be the backend
origin **without** a trailing slash; the frontend calls
`${REACT_APP_BACKEND_URL}/api`. For a production build:

```powershell
$env:CI = "false"
npm run build
```

`CI=false` keeps Create React App from treating lint warnings as build errors.
The static bundle is written to `frontend/build/`.

---

## Configuration reference

All backend variables live in `backend/.env` unless you inject them through
your process manager. Only variable names and safe sample values are shown.

### Backend

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `MONGO_URL` | Yes | — | MongoDB connection string. Read at import time. |
| `DB_NAME` | Yes | — | Database name. Read at import time. |
| `GOOGLE_PLACES_KEY` | No | `""` | Enables Google Places API scraping and the Google Places review provider. |
| `RESEND_API_KEY` | No | `""` | Resend API key. Without it, `POST /api/leads/{id}/send-email` returns 400. |
| `SENDER_EMAIL` | No | `onboarding@resend.dev` | From address used for outreach. Use a verified domain in production. |
| `RESEND_WEBHOOK_SECRET` | No | `""` | Svix signing secret for `POST /api/webhooks/resend`. When unset, the webhook returns 503 (fails closed). |
| `OUTREACH_REPLY_TO` | No | `""` | Optional reply-to address on outreach emails. |
| `PUBLIC_BASE_URL` | No | `""` (falls back to `PUBLIC_API_URL`) | Public origin that serves `/api/unsubscribe/...` pages. Set this to your externally reachable backend origin, e.g. `https://api.example.com`; a trailing `/api` is stripped automatically. |
| `PUBLIC_API_URL` | No | `""` | Fallback for `PUBLIC_BASE_URL`. |
| `REVIEW_PROVIDER_URL` | No | `""` | Custom review provider endpoint. Takes precedence over Google Places. |
| `REVIEW_PROVIDER_API_KEY` | No | `""` | Optional bearer token sent to the custom review provider. |
| `REVIEW_PROVIDER_NAME` | No | provider-specific | Display name used in the UI, stored review sources, and audit events. |
| `CORS_ORIGINS` | No | `*` | Comma-separated list of allowed browser origins. |
| `LEADHUNTER_DISABLE_ERROR_LOG` | No | unset | Set to `1` to disable the file error log (useful for tests). |
| `LEADHUNTER_ERROR_LOG_FILE` | No | `backend/logs/error.log` | Path for the rotating error log. |
| `LEADHUNTER_OWNER_CONCURRENCY` | No | `6` | Maximum concurrent owner investigations. Minimum 1. |
| `LEADHUNTER_OWNER_FETCH_TIMEOUT` | No | `7` | Per-fetch timeout in seconds for website owner discovery. |
| `LEADHUNTER_OWNER_LEAD_TIMEOUT` | No | `25` | Per-lead timeout in seconds for the owner investigation step. |
| `WA_OPEN_DATA_APP_TOKEN` | No | `""` | Optional Socrata app token for the WA open-data business-registry sync. It raises Socrata rate limits; the sync works without it. Read at import time. |

Notes:

- Unsubscribe links are built as `{PUBLIC_BASE_URL}/api/unsubscribe/{token}`.
  If `PUBLIC_BASE_URL` is unset, the backend falls back to the request origin
  at send time. That may be a local or internal address that recipients cannot
  reach, so set `PUBLIC_BASE_URL` before sending real email.
- Resend webhooks must reach `POST /api/webhooks/resend`. Configure the webhook
  URL in Resend and put the signing secret in `RESEND_WEBHOOK_SECRET`.
- `GOOGLE_PLACES_KEY` and `REVIEW_PROVIDER_URL` are read at import time; restart
  the backend after changing them.
- The WA L&I registry sync only needs outbound HTTPS access to `data.wa.gov`.
  `WA_OPEN_DATA_APP_TOKEN` is optional. Do not commit a token to `.env` or source
  files; supply it through the process environment.

### Frontend

| Variable | Required | Purpose |
| --- | --- | --- |
| `REACT_APP_BACKEND_URL` | Yes | Backend origin, e.g. `http://127.0.0.1:8000`. The API base is `${REACT_APP_BACKEND_URL}/api`. Loaded at build/start time. |

---

## HTTP API overview

All routes are prefixed with `/api`. Request and response bodies are JSON unless
noted. Validation failures return 422; business-rule failures return 400, 404,
409, or 5xx with a human-readable `detail`.

Routes added for review, operations, outreach safety, and lookup:

| Method | Path | Purpose |
| --- | --- | --- |
| `PATCH` | `/leads/{lead_id}/owner-review` | Approve, reject, flag, override, or reset owner review |
| `GET` | `/review/queue` | Worst-first list of leads needing an owner decision |
| `GET` | `/duplicates` | Detect cross-job duplicate groups |
| `POST` | `/duplicates/resolve` | Preview or merge duplicate groups |
| `POST` | `/leads/export` | Export selected or filtered leads as CSV |
| `POST` | `/scrape/jobs/{job_id}/cancel` | Cancel a pending job or request cooperative cancellation |
| `POST` | `/scrape/jobs/{job_id}/retry` | Start a fresh job from a failed or cancelled one |
| `GET` | `/audit` | List audit events with filters |
| `GET` | `/leads/{lead_id}/history` | Audit history for one lead |
| `POST` | `/leads/{lead_id}/reviews/sync` | Pull latest reviews from the configured provider |
| `POST` | `/leads/{lead_id}/opt-out` | Suppress the lead's email and opt it out |
| `GET` | `/outreach/suppressions` | List masked address suppressions |
| `GET` | `/unsubscribe/{token}` | Unsubscribe confirmation page or JSON; `?confirm=1` confirms |
| `POST` | `/unsubscribe/{token}` | RFC 8058 one-click unsubscribe |
| `POST` | `/webhooks/resend` | Resend event webhook (signed) |
| `POST` | `/lookup/cross-check` | Cross-check pasted or structured leads against stored leads |
| `GET` | `/owner-data/datasets` | List imported owner datasets, newest first |
| `POST` | `/owner-data/import` | Import .xlsx/.csv owner records (`filename` and optional `name` query params; raw file body) |
| `GET` | `/owner-data/records` | Search/filter owner records and compute LeadHunter cross-matches |
| `DELETE` | `/owner-data/datasets/{dataset_id}` | Delete an imported owner dataset and its records |
| `GET` | `/business-registry/status` | L&I registry availability, sync progress, counts, and source attribution |
| `POST` | `/business-registry/sync` | Start a background rebuild of the local L&I affiliation index (202; 409 when a sync is running) |
| `POST` | `/owner-data/business-lookup` | Check all named records in one imported dataset against the active L&I index and persist the results |
| `POST` | `/business-registry/lookup` | Ad-hoc lookup of up to 500 people against the active L&I index; does not persist results |
| `GET` | `/config` | Feature/configuration flags used by the UI |

Core routes for scraping, jobs, leads, schedules, tracking, and email remain
under `/api` as before.

---

## Human owner review

### Owner confidence and evidence

Each lead's effective owner lives in `owner_info`. The backend decorates leads
before returning them to the client:

- `owner_info` — the effective owner record (auto-detected or overridden).
- `owner_review` — the human decision record:
  `{status, note, reviewer, reviewed_at, override}`.
- `confidence_score` — owner confidence from 0 to 100.
- `evidence_snippets` — up to five `{text, source, url}` snippets built from
  `owner_info.evidence`, `owner_info.website_email`, the owner source, and the
  evidence URL.

Confidence scoring for an owner:

1. If `confidence_score` is present, use it clamped to 0–100.
2. Otherwise map the label: `high` → 90, `medium` → 70, `low` → 45.
3. Otherwise, if the owner status is `found` or `partial` and an owner name
   exists, use 60.
4. Otherwise 0.

Confidence labels derived from a numeric score are `high` at 85+, `medium` at
60–84, and `low` below 60. Human-set overrides use `high` → 90,
`medium` → 70, `low` → 45, or an explicit 0–100 number rounded and labeled with
the same thresholds. An override with no confidence value defaults to
`high` / 90.

Owner review statuses are `unreviewed`, `approved`, `overridden`, `rejected`,
and `needs_review`. `approved`, `overridden`, and `rejected` are considered
done; reviewed leads drop out of the default actionable queue.

### `PATCH /api/leads/{lead_id}/owner-review`

Request body fields:

| Field | Notes |
| --- | --- |
| `action` | Required: `approve`, `reject`, `needs_review`, `override`, or `reset`. |
| `note` | Optional decision note, up to 2,000 characters. |
| `reviewer` | Optional reviewer name, up to 120 characters. Defaults to `Manual reviewer`. |
| `owner_name` | Required for `override`; up to 160 characters. |
| `owner_title` | Optional, up to 160 characters. |
| `email` | Optional valid email, up to 254 characters. |
| `phone` | Optional, up to 60 characters. |
| `linkedin_url` | Optional `http(s)` URL, up to 500 characters. |
| `evidence` | Optional evidence text, up to 2,000 characters. |
| `evidence_url` | Optional `http(s)` URL, up to 1,000 characters. |
| `confidence` | Optional `high`, `medium`, `low`, or 0–100. |

Action behavior:

- **`approve`** — Requires a non-empty effective owner name. Sets the review
  status to `approved`, or keeps `overridden` if the current owner came from a
  manual override. Keeps any existing override payload.
- **`reject`** — Sets `rejected`. The auto-detected owner remains effective:
  if `auto_owner_info` exists it is restored as `owner_info`; otherwise a
  manual override is cleared. Any existing `auto_owner_info` snapshot is kept
  so the auto-detected owner can be restored again.
- **`needs_review`** — Sets `needs_review` and keeps any existing override.
- **`override`** — Requires `owner_name`. The previous owner (or existing
  `auto_owner_info` snapshot) is preserved in `auto_owner_info`: the first
  override copies the current owner into the snapshot, and later overrides keep
  that original auto-detected owner. The new
  `owner_info` is marked `origin: "manual_override"`, `status: "found"`,
  `source: "Manual review"`, with the supplied title, email, phone, LinkedIn
  URL, evidence, evidence URL, confidence label/score, and timestamps. The
  review status becomes `overridden`.
- **`reset`** — Clears the decision back to `unreviewed`, restores
  `auto_owner_info` when present, removes the override, and removes the
  `auto_owner_info` snapshot. Use this to undo a review/override and return to
  the auto-detected owner.

The response contains `status: "updated"`, `lead_id`, the decorated `lead`,
and top-level `owner_review`, `owner_info`, `confidence_score`, and
`evidence_snippets` for convenience. Missing leads return 404; invalid actions
or missing required owner names return 400/422.

Every action writes an audit event: `owner.review.approved`,
`owner.review.rejected`, `owner.review.needs_review`, `owner.review.overridden`,
or `owner.review.reset`. Audit details contain reviewer and status; override
events include a masked email and whether evidence was supplied.

### `GET /api/review/queue`

Returns leads that deserve a human owner decision, ordered worst-first.

Query parameters:

| Parameter | Default | Notes |
| --- | --- | --- |
| `job_id` | none | Restrict to one job (404 if the job does not exist). Without it, all jobs are scanned. |
| `reason` | `all` | `all`, a queue reason, or an owner review status. |
| `status` | `all` | `all` or one of the owner review statuses. |
| `page` | `1` | Must be 1 or greater. |
| `per_page` | `50` | 1–200. |
| `include_reviewed` | `false` | Include approved/overridden/rejected leads. |

Queue reasons are computed per lead, in this precedence order:

- `needs_review` — the lead is flagged `needs_review`.
- `error` — the owner lookup errored, or no owner exists for a failed job.
- `partial` — the owner lookup returned partial contact information.
- `not_found` — the owner lookup found no owner (also used when an owner
  investigation was attempted but produced no owner).
- `low_confidence` — an owner was found, but its confidence score is below 60.
- `unreviewed` — appended when the review status is `unreviewed` and another
  reason applies.

By default, only leads with at least one queue reason are returned; confidently
resolved owners and leads whose owner has not been investigated are omitted.
Setting `include_reviewed=true` or filtering on a done review status
(`approved`, `overridden`, `rejected`) switches the pool to all leads in scope
and then applies the status/reason filters; leads without queue reasons sort by
their review status rank.

Sorting: lowest severity rank first — `error` (0), `not_found` (1),
`needs_review` (2), `low_confidence` (3), `partial` (4), `unreviewed` (5) —
then highest `lead_score`, then name and id.

Response fields: `items`, `total`, `page`, `per_page`, `total_pages`, `counts`,
plus top-level `by_status`, `by_reason`, `by_review_status`, and the applied
`job_id`, `reason`, `status`, and `include_reviewed`. `total` is the number of
rows matching the filters; `counts.total` and `counts.all` are the scoped lead
count; `counts.actionable` is the number of scoped leads with at least one queue
reason. `by_status` / `by_review_status` count scoped leads per review status
(including `all`), and `by_reason` counts scoped leads per queue reason (with
`all` equal to `actionable`; a lead can contribute to several reason buckets).
Each item is a decorated lead with `job` and `queue_reasons` attached.

### Review queue and owner-review UI

- Each lead's owner panel shows the confidence badge, evidence snippets, and
  the review status. Controls: **Approve**, **Reject**, **Needs review**,
  **Reset**, **Manual override**, **Sync reviews**, **History**, and
  **Mark opt-out**.
- **Review Queue** in the dashboard toolbar opens the queue dialog. It
  supports job, reason, and status filters, a page size selector, pagination,
  an include-reviewed toggle, and inline Approve, Reject, Needs review, Reset,
  and Manual override actions.
- **Manual override** opens a form for owner name/title, email, phone, LinkedIn
  URL, evidence, evidence URL, reviewer, note, and confidence.
- The cross-check dialog also displays each lead's owner review status and
  whether an owner is flagged as overridden.

---

## Lead operations

### Duplicate detection

`GET /api/duplicates?job_id=&limit=100` scans leads and builds groups by
identity keys. Two leads are linked when they share:

- a normalized phone number (digits, extension stripped, last 10 digits), or
- the same normalized business name **and** normalized address (address longer
  than 10 characters).

Groups are transitively closed. Only groups containing leads from **at least
two different jobs** are returned; `job_id` filters to groups that include that
job. `limit` is 1–500 and caps the number of groups returned.

Response fields: `groups`, `total_groups`, `total_duplicate_leads`,
`scanned_leads`, `limit`, `job_id`, and `jobs`. Each group includes a stable
`id`, ordered `lead_ids` and decorated `leads`, `recommended_primary_id` and
`recommended_primary_name`, `match_reasons`, `shared_phones`,
`shared_name_addresses`, and contributing `jobs`.

The recommended primary prefers leads with contact data, an identified owner,
an approved/overridden review, a non-`new` pipeline status, and existing
outreach history; it then prefers the earliest `created_at` and smallest id.
The UI shows this recommendation but lets the reviewer choose the primary.

### Duplicate merge

`POST /api/duplicates/resolve`

```json
{
  "dry_run": true,
  "groups": [
    {
      "primary_lead_id": "lead-keep",
      "duplicate_lead_ids": ["lead-dup-1", "lead-dup-2"]
    }
  ]
}
```

Validation and limits:

- Up to 100 groups and up to 200 duplicates per group.
- A lead may appear only once across all groups; a primary cannot also be a
  duplicate in its own group.
- Every lead must exist (404 otherwise), and every primary/duplicate pair must
  belong to the same detected duplicate component (400 otherwise).
- Duplicate lead ids are deduplicated, but an empty duplicate list is rejected.

With `"dry_run": true` the endpoint returns a preview with `status: "preview"`,
`merged_count: 0`, `would_merge_count`, and per-group `preview`,
`fields_changed`, and duplicate ids. Nothing is written.

With a real merge (`dry_run: false`):

- Missing scalar fields on the primary are filled from each duplicate (name,
  address, phone, website, place/source identifiers, email, category/location,
  rating/review count, owner and review data when the primary has none).
- The stronger email tracking state wins; outreach history is unioned and
  capped at the most recent 100 entries; a non-`new` pipeline status and its
  notes are adopted when the primary is `new`; pipe notes are appended
  otherwise; missing opt-out/suppression/unsubscribe fields are copied.
- `merged_from` records the merged lead ids.
- Identity fields and the lead score are recomputed on the primary.
- Tracking records, email events, and unsubscribe tokens pointing at duplicates
  are reassigned to the primary; duplicate leads are deleted.
- Audit events are written: `lead.merged` per merged duplicate and
  `duplicates.resolved` per primary, with changed fields and lead ids.

Response: `status` (`preview` or `merged`), `dry_run`, `merged_count` (or
`would_merge_count`), `groups` previews, and `primary`.

**Merging is destructive for duplicate lead documents** (records are moved to
the primary and the duplicates are deleted). Use the dry-run preview first. The
merge is intended to be performed by a human after reviewing the group.

### CSV export

`POST /api/leads/export` returns a UTF-8 CSV as an attachment.

Request fields:

| Field | Default | Notes |
| --- | --- | --- |
| `job_id` | `null` | Scope for filtered exports or for selected ids when `all_jobs` is false. |
| `lead_ids` | `null` | Up to 5,000 unique ids. When present, selected export mode is used and filters/sorting are not applied. |
| `all_jobs` | `false` | Export all jobs. With no `job_id`, all jobs are used regardless. |
| `search` | `""` | Free-text filter over lead fields (for filtered exports). |
| `score_filter` | `all` | `all`, `hot`, `warm`, or `cold`. |
| `email_filter` | `all` | `all`, `found`, or `missing`. |
| `site_filter` | `all` | `all`, `has`, or `none`. |
| `status_filter` | `all` | `all` or a pipeline status (`new`, `contacted`, `interested`, `closed_won`, `closed_lost`). |
| `sort_field` | `lead_score` | `lead_score`, `name`, `rating`, `review_count`, or `created_at`. |
| `sort_dir` | `desc` | `asc` or `desc`. |
| `filename_prefix` | `leadhunter` | Sanitized to at most 40 characters; a default descriptive name is generated when omitted/`leadhunter`. |

Behavior:

- Selected mode keeps the requested id order and skips unknown ids or leads
  outside the requested job scope.
- Filtered mode applies the search/filter set and sorting; `all_jobs` or a
  missing `job_id` exports across jobs.
- If no leads match, the endpoint returns 404 with `"No leads found for export"`.
- CSV text cells beginning with `=`, `+`, `-`, `@`, tab, or carriage return are
  prefixed with `'` to neutralize spreadsheet formula injection.
- Response headers include `Content-Disposition` and `X-Export-Count`; CORS
  exposes both so the UI can display the server filename/count.
- An audit event `leads.exported` records the count, scope, filters, sort,
  filename, and relevant job id.

The exported columns (`CSV_EXPORT_FIELDS`) are:

`name`, `address`, `phone`, `website`, `email`, `rating`, `review_count`,
`lead_score`, `pipeline_status`, `score_reasons`, `pain_points`,
`service_opportunities`, `sample_quotes`, `job_id`, `job_category`,
`job_location`, `place_id`, `owner_name`, `owner_title`, `owner_confidence`,
`owner_confidence_score`, `owner_source`, `owner_evidence`, `owner_evidence_url`,
`owner_review_status`, `owner_review_note`, `email_status`,
`email_tracking_status`, `email_opted_out`, `reviews_source`,
`reviews_synced_at`.

UI:

- The job toolbar **CSV** button is the original one-click download of the
  selected job's CSV through `GET /api/scrape/jobs/{job_id}/csv`.
- **Export filtered** in the lead table opens an export dialog for the current
  search/filter/sort, with an option to export matching leads from all jobs.
- **Export selected (N)** appears in the bulk-action bar when rows are selected
  and exports those leads in selection order.
- New exports show the server-reported count and filename; errors are surfaced
  inline or via toast.

### Cancelling a scrape job

`POST /api/scrape/jobs/{job_id}/cancel`

- A **pending** job with no active task or owner investigation is marked
  `cancelled` immediately (`mode: "pending"`), with progress reset and a
  cancellation message. The response is `status: "cancelled"`.
- A running job receives a cooperative cancellation request and the response is
  `status: "cancelling"`, with `mode` set to `owner`, `derived`, or `scrape`
  depending on what is active. The scrape/owner workers observe the request and
  stop.
- Already terminal jobs with nothing running return 409 `"Job is not running"`.
- Unknown jobs return 404. Audit events are `job.cancelled` (pending) or
  `job.cancel_requested` (cooperative), with the mode and job details.

### Retrying a scrape job

`POST /api/scrape/jobs/{job_id}/retry`

- Only jobs with status `error` or `cancelled` can be retried; anything else is
  409. A job still running an active task/owner investigation is also 409.
- A **new job** is created with a new id and the same category, location,
  locations/batch flag, and schedule linkage. It starts immediately through the
  same path as a normal scrape (Places API, Playwright, or batch) and is
  returned in the response.
- The original job records `retried_as_job_id` and `last_retried_at`; the new
  job records `retried_from_job_id`.
- `job.retried` audit event links the original and new job ids.

### Audit history

`GET /api/audit?job_id=&lead_id=&entity_type=&action=&limit=100&skip=0`

- All filters are optional; `limit` is 1–500 and `skip` is 0 or greater.
- Returns `{events, total, limit, skip}` sorted newest first (`created_at`
  descending, then `id`). Events contain id, action, summary, timestamp, actor,
  entity type/id, job/lead ids, and structured details.
- `GET /api/leads/{lead_id}/history?limit=100` returns `{lead_id, events, total}`
  for one lead (404 for an unknown lead; limit 1–200).

Action names include:

`owner.review.approved`, `owner.review.rejected`, `owner.review.needs_review`,
`owner.review.overridden`, `owner.review.reset`, `owner.investigation.cancelled`,
`job.created`, `job.cancelled`, `job.cancel_requested`, `job.retried`,
`job.deleted`, `leads.exported`, `lead.merged`, `duplicates.resolved`,
`lead.status.changed`, `lead.notes.updated`, `reviews.synced`,
`lookup.cross_checked`, `email.sent`, `email.bounced`, `email.complained`,
`email.unsubscribed`, `email.suppressed`, `email.opted_out`, `task.started`,
and `task.cancelled`.

Audit events intentionally avoid raw secrets: emails are masked in event
details/summaries, unsubscribe tokens are never included, and the cross-check
event stores counts only.

UI:

- **Audit** in the dashboard toolbar opens **Audit History** with job filter,
  action preset/manual action input, refresh, and load-more paging.
- Each lead has a **History** button opening **Lead History**.
- New actions appear in the audit action filter, including cross-check lookups
  ("Cross-check lookup run").

---

## Outreach safety and review sync

### Suppression model

Suppressions are stored per lowercase address in `email_suppressions`. Reasons
have a strength priority, and the strongest known reason is retained:

| Reason | Priority | Typical source |
| --- | --- | --- |
| `manual` | 1 | Manual opt-out / internal do-not-contact |
| `unsubscribed` | 2 | Unsubscribe link, one-click POST, webhook unsubscribe |
| `bounced` | 3 | Resend bounce webhook |
| `complained` | 4 | Resend complaint webhook |

Repeated suppression updates refresh `last_reason`, `last_seen_at`, and
`updated_at`; the stored `reason` only changes when a stronger reason arrives.
Docs also carry the original email, lead/job ids, source, and minimal details.

On the lead itself, opt-out and deliverability flags are maintained:
`email_opt_out`, `email_opt_out_at`, `email_opt_out_reason`,
`email_suppressed`, `email_suppressed_at`, and `email_suppressed_reason`.
Unsubscribing a lead also moves its tracking status to `unsubscribed`.

### Send-time checks

`POST /api/leads/{lead_id}/send-email` validates and sends outreach through
Resend. Body: `lead_id` (must match the URL), `recipient_email`, `subject`
(single line, up to 300 characters), and `body_html` (up to 100,000
characters).

Before sending, the endpoint returns 409 if:

- the recipient address is in `email_suppressions` (any reason),
- the lead has `email_opt_out`,
- the lead's own email is flagged suppressed, or
- the recipient matches a previous tracking recipient whose status is
  `bounced`, `complained`, or `unsubscribed` (or is marked suppressed).

It also returns 409 when the exact same recipient + subject + body content was
already sent to that lead, preventing accidental duplicate sends. The Resend
key must be configured (400 otherwise).

On a successful send:

- An unsubscribe token is created/reused for the recipient.
- The HTML body gets a visible unsubscribe footer; a plain-text alternative is
  generated; `List-Unsubscribe` and
  `List-Unsubscribe-Post: List-Unsubscribe=One-Click` headers are attached;
  `reply_to` is set when `OUTREACH_REPLY_TO` is configured.
- Tracking fields are initialized (`sent`), the content hash is added to
  `outreach_history` (last 100 kept), and the pipeline status is promoted from
  empty/`new` to `contacted` without overwriting later manual states.
- `email.sent` is audited with a masked recipient.
- If Resend fails or returns no message id, the endpoint returns 502 and does
  **not** mark anything as sent.

### Resend webhook

`POST /api/webhooks/resend` handles signed Resend events.

- Fails closed: 503 when `RESEND_WEBHOOK_SECRET` is unset; 401 for an invalid
  Svix signature; 400 for malformed JSON/body/event.
- Deduplicates retries by the `svix-id` header (or a hash of the raw body when
  the header is absent) before processing.
- Tracks `email.sent`, `email.delivered`, `email.opened`, `email.clicked`,
  `email.bounced`, `email.complained`, and `email.unsubscribed` /
  `email.unsubscribe`.
- Tracking is monotonic: delivered → opened → clicked, while bounced,
  complained, and unsubscribed are terminal states that are not regressed by
  late opens/clicks. Open/click counters increment. Tracking updates use
  optimistic concurrency (`_rev`) and return 503 if repeated conflicts exhaust
  retries so Resend can retry.
- Compliance side effects:
  - `email.bounced` → `bounced` suppression and lead suppression flags; audit
    `email.bounced`.
  - `email.complained` → `complained` suppression, opt-out flags, and audit
    `email.complained`.
  - `email.unsubscribed` / `email.unsubscribe` → `unsubscribed` suppression,
    lead opt-out, and audit `email.unsubscribed`.
  - Newly created suppressions also write `email.suppressed`.
- A real click on a live lead promotes `new`/`contacted` (or empty) pipeline
  status to `interested` with a note. Offline/terminal tracking is not
  promoted.
- Unknown message ids or missing leads are acknowledged as `ignored` so Resend
  does not retry forever.

### Unsubscribe links

- `GET /api/unsubscribe/{token}` — returns a confirmation page for browsers
  (`Accept: text/html`) or JSON with `valid`, `unsubscribed`,
  `already_unsubscribed`, `masked_email`, `lead_id`, and `suppression_reason`.
  Adding `?confirm=1` (also `true`, `yes`, `confirm`, or `y`) confirms the
  unsubscribe directly.
- `POST /api/unsubscribe/{token}` — RFC 8058 one-click endpoint used by mailbox
  providers; idempotent.
- Confirmation records an `unsubscribed` suppression and opts out the lead.
  The suppression survives even if the lead was deleted. Reusing an already
  used token returns `already_unsubscribed: true` rather than failing.
- Invalid, empty, or overlong tokens return 404 (HTML or JSON based on
  `Accept`).
- Tokens are random URL-safe secrets. Lead API responses strip
  `unsubscribe_token` and `unsubscribe_token_created_at`.

### Manual opt-out and suppression list

- `POST /api/leads/{lead_id}/opt-out` with
  `{ "reason": "manual" | "unsubscribe", "note": "optional" }` requires the
  lead to have an email (400 otherwise). It adds an address-level suppression
  (`manual` or `unsubscribed`), marks the lead opted out/suppressed and stops
  its tracking, and writes `email.opted_out`. The response includes
  `already_suppressed` and a masked email.
- `GET /api/outreach/suppressions?limit=100` lists suppressions newest first,
  with masked addresses only. `limit` is 1–500. Items include masked email,
  reason, last reason, source, lead/job ids, and timestamps.

UI:

- Each lead's owner/review panel has **Mark opt-out** (reason + note) and shows
  opt-out and suppressed badges.
- **Suppressions** in the dashboard toolbar opens the masked suppression list.
- **Outreach & review settings** (`Outreach & Review Settings` dialog) loads
  `/api/config` and shows warnings for missing or risky configuration such as
  Resend, webhook secret, review provider, public base URL, and reply-to.
- Send failures (including 409 suppression and duplicate-content blocks) are
  shown as error toasts from the send dialog.

### Review provider sync

`POST /api/leads/{lead_id}/reviews/sync` pulls the latest reviews, recomputes
review insights and the lead score, and returns:

`status: "synced"`, `provider`, `reviews_synced`, `review_count`, `rating`,
`review_analysis`, `lead_score`, `score_reasons`, and `synced_at`.

Provider selection at import time:

1. **Custom provider** when `REVIEW_PROVIDER_URL` is set. The backend sends
   `POST` JSON with `name`, `address`, `phone`, `website`, `place_id`, and
   `place_url`. If `REVIEW_PROVIDER_API_KEY` is set, it sends
   `Authorization: Bearer <key>`. Requests time out after 15 seconds.
2. **Google Places** when `GOOGLE_PLACES_KEY` is set and no custom URL is
   configured. The backend extracts a place id from `place_id` or the Maps URL
   (`query_place_id`, `place_id`, or `place_id:` segments) and calls the Places
   v1 details endpoint. A lead without a resolvable place id returns 400.
3. Otherwise the sync endpoint returns 503 `"Review provider is not configured"`.

Accepted provider payload shapes (custom provider contract):

- A JSON list of review objects, or an object with a `reviews` list at the top
  level, under `data`, under `result`, or a `data` list.
- Each review object needs a numeric `rating` / `stars` / `score` from 1 to 5
  and one non-empty text field among `text`, `snippet`, `comment`, `content`,
  `review`, `review_text` (or the nested object form with those keys).
- Optional review fields: author/name (`author`, `author_name`,
  `authorAttribution`, `reviewer`, `user`, …) and published timestamp
  (`published_at`, `publishTime`, `publishedAt`, `time`, `date`, `created_at`).
- Optional top-level metadata: `rating` / `average_rating` /
  `averageRating` / `google_rating`; `review_count` / `userRatingCount` /
  `user_rating_count` / `total_reviews` / `totalRatings` / `rating_count`;
  and `source_url` / `url` / `googleMapsUri` / `provider_url`.

The backend keeps at most 50 valid reviews, normalizes rating/count if
available, analyzes review pain points and service opportunities, updates
`reviews`, `reviews_source`, `reviews_synced_at`, `reviews_synced_count`,
`reviews_provider`, `review_analysis`, `rating`, `review_count`, and the lead
score, then audits `reviews.synced`. Provider timeouts return 504; provider
errors return 502; a generic error is logged to the Error Log and returned as
502.

UI: the owner panel's **Reviews Sync** section shows a **Sync reviews** button
when a provider is configured, or "Not configured" otherwise. The backend can
also return 503/400 if configuration is missing or the lead lacks a place id.

---

## Cross-check / lookup tool

The cross-checker correlates a pasted list or structured rows against stored
leads and jobs. It is **read-only** and never changes leads or jobs. Results
are returned as clusters of leads (and their owners) that match the inputs or
share identifiers with each other.

### Endpoint

`POST /api/lookup/cross-check`

Request body:

| Field | Default | Notes |
| --- | --- | --- |
| `text` | `""` | Pasted leads, CSV/TSV/semicolon/pipe rows, or freeform lines. Up to 50,000 characters and 500 non-empty lines. |
| `rows` | `null` | Structured rows: `{name, address, phone, email, website, owner_name, owner_phone, owner_email}`. Up to 500 rows. String fields are trimmed/collapsed and truncated to field limits. |
| `job_id` | `""` | Restrict matching to one job. Ignored when `all_jobs` is true. Unknown jobs return 404. |
| `all_jobs` | `false` | Force all-jobs scope even when `job_id` is set. Without `job_id`, scope is all jobs. |
| `max_results` | `50` | 1–200. Maximum matches stored per input; `matches_truncated` flags when more were found. |

At least one of `text` or `rows` must be supplied. `text` and `rows` may be
combined. Empty requests, too many rows/lines/inputs, invalid lengths, or text
with no valid rows return 400. Between 1 and 500 total inputs are allowed.

Successful response shape:

```json
{
  "generated_at": "2026-01-01T12:00:00+00:00",
  "scope": {
    "all_jobs": true,
    "job_id": null,
    "job": null,
    "scanned_leads": 428
  },
  "summary": {
    "inputs": 2,
    "matched_inputs": 1,
    "unmatched_inputs": 1,
    "matched_leads": 2,
    "clusters": 1,
    "cross_job_clusters": 1,
    "scanned_leads": 428,
    "truncated_inputs": 0
  },
  "inputs": [
    {
      "input_index": 0,
      "source": "text",
      "raw": "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, info@acme.example",
      "fields": {
        "name": "Acme Roofing",
        "address": "123 Main St, Spokane, WA",
        "phone": "509-555-0100",
        "email": "info@acme.example",
        "website": "",
        "owner_name": "",
        "owner_phone": "",
        "owner_email": ""
      },
      "matched": true,
      "match_count": 2,
      "matches_truncated": false,
      "matches": ["…lead summaries…"],
      "cluster_ids": ["cluster-1"]
    }
  ],
  "clusters": ["…clusters…"],
  "unmatched": [
    {
      "input_index": 1,
      "source": "text",
      "raw": "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA",
      "fields": {"…": "…"}
    }
  ]
}
```

### Parsing input text

Detection order for delimiters is tab, pipe, semicolon, then comma; quoted CSV
fields are honored. The first line is treated as a header only when:

- it maps at least two cells to known fields, or
- it is a single-cell header (for example `name`) that does not look like an
  email, URL, or phone number.

If no header is recognized, every non-empty line is parsed as a data row with
the same freeform extractor: emails, phones, and URLs/domains are recognized,
remaining text is classified into name, address, and owner fields, and owner
prefixes (`Owner:`, `Owner email:`, `Owner phone:`) are honored. Headerless
multi-cell rows are not assigned to columns by position. A single-cell
identifier (an email, phone, URL, or domain) is a valid input too.

Recognized header aliases (case/punctuation-insensitive):

| Canonical field | Accepted headers |
| --- | --- |
| `name` | `name`, `business`, `business name`, `company`, `company name`, `lead`, `lead name`, `organization`, `org` |
| `address` | `address`, `address line 1`, `street`, `street address`, `location`, `addr`, `full address` |
| `phone` | `phone`, `phone number`, `business phone`, `tel`, `telephone`, `main phone`, `company phone` |
| `email` | `email`, `e-mail`, `business email`, `email address`, `company email` |
| `website` | `website`, `web`, `site`, `url`, `website url`, `web site`, `domain` |
| `owner_name` | `owner`, `owner name`, `contact`, `contact name`, `principal`, `proprietor`, `owner contact` |
| `owner_phone` | `owner phone`, `owner mobile`, `owner cell`, `personal phone`, `contact phone`, `owner phone number` |
| `owner_email` | `owner email`, `personal email`, `contact email`, `owner e-mail`, `owner email address` |

Examples of accepted text:

```text
name,address,phone,email,website,owner_name,owner_email
Acme Roofing,123 Main St, Spokane WA,509-555-0100,info@acme.example,acme.example,Jane Doe,jane@acme.example

# Tab-separated or pipe-separated rows also work.
Acme Roofing	123 Main St, Spokane WA	(509) 555-0100

# Headerless freeform lines and identifier-only lines work.
Jane Doe, Owner, jane@acme.example, 509-555-0199
info@acme.example
```

### Matching signals

Candidate leads are gathered through inverted indexes, then each candidate is
scored from the input fields. Scores are summed, capped at 100, and a lead is
returned only when the total is at least 50. Signals and their weights:

| Signal code | Weight | When it applies |
| --- | --- | --- |
| `email` | 100 / 90 | Input email equals a lead email (100) or an owner email field equals a lead email (90). |
| `owner_email` | 90 | Input email or owner email equals a lead owner email. |
| `phone` | 100 / 85, or 90 / 85 | Input phone vs lead phone (full/partial); or input owner phone vs lead phone (90 full / 85 partial). A full match requires the same 10-digit normalized number; partial matches use the last 7 digits when both have at least 7. |
| `owner_phone` | 100 / 85, or 90 / 80 | Input owner phone vs lead owner phone (100/85); or input phone vs lead owner phone (90/80). Phone normalization strips non-digits and a leading US `1`. |
| `website` | 90 | Normalized domains match (scheme, `www.`, and path ignored). |
| `name+address` | 90 | Normalized business name and normalized address match. |
| `name_fuzzy+address` | 85 | Similar business name (same first token, both at least 6 characters, similarity ratio ≥ 0.9) and an address match. |
| `owner_name` | 80 | Input owner name matches a lead owner's normalized name (order-insensitive token set); a business name in the `name` field that doesn't match the lead business name can also match an owner name. |
| `name` | 55 | Normalized business names match (case/punctuation/legal suffix insensitive). |
| `owner_name_fuzzy` | 55 (50 from `name`) | Similar person names: matching first or last token plus string similarity of at least 0.88. |
| `name_fuzzy` | 50 | Similar business name as described above. |
| `address` | 50 | Addresses match and **no name** was provided in the input. |

Name normalization removes case, punctuation, `&`/`and`, and trailing legal
suffixes such as LLC, Inc, Co, Corp, Ltd. Address matching is token-based using
the street portion (street suffixes are canonicalized; stop tokens such as
city/state/zip truncate the comparison). Normalized addresses must match
exactly, or one may be a prefix of the other when the shorter normalized
address is at least 12 characters.

Every returned match carries `matched_on` (ordered signal codes),
`match_score`, `confidence` (`high` ≥ 90, `medium` ≥ 60, `low` otherwise),
and `evidence` (one human-readable sentence per signal, in the same order).

### Clustering

Matching inputs and their capped matches are linked with union-find. Clusters
form when:

- an input matches the same lead,
- one input matches multiple leads (bridging them), or
- matched leads share any identity key: email, owner email, phone, owner
  phone, website domain, normalized name + address, or normalized owner name.

Cluster behavior:

- Only matched inputs/leads are included. Inputs with no matches appear in
  `unmatched`.
- Leads in a cluster are ordered by lead id; inputs by input index. Each lead's
  best score and merged signal evidence across the cluster's inputs are shown.
- `shared` aggregates unique emails, phones, domains, addresses, owner names,
  owner emails, and owner phones across the cluster.
- `owners` aggregates distinct owners across the cluster leads (by normalized
  name, else email, else phone). Each owner supplies a name, title, email,
  phone, `lead_ids`, `lead_count`, contributing `jobs`, the highest confidence
  score/label, the set of `review_statuses`, and `overridden` when any source
  was manually overridden. Owners sort by lead count descending, then name and
  email.
- Jobs are sorted by category, location, then id. `cross_job` is true when the
  cluster's leads come from more than one job. The cluster's confidence is
  derived from its maximum lead match score; `signals` is the union of its
  leads' matched signals.
- Clusters sort by lead count, input count, label, then first lead id.
  `cluster_id` values are assigned `cluster-1`, `cluster-2`, … in that order,
  and each input's `cluster_ids` references them.
- A cluster's `label` is the best available lead/input name for display.

Cluster fields: `cluster_id`, `label`, `confidence`, `match_score_max`,
`cross_job`, `signals`, `input_indexes`, `input_count`, `lead_count`,
`lead_ids`, `jobs`, `leads`, `owners`, and `shared`.

Each item in `leads` and `matches` is a whitelisted lead summary:
`lead_id`, `name`, `address`, `phone`, `email`, `website`, `rating`,
`review_count`, `lead_score`, `pipeline_status`, `job_id`, `job` (`id`,
`category`, `location`), `owner` (`name`, `title`, `email`, `phone`,
`confidence`, `confidence_score`, `review_status`, `origin`), `matched_on`,
`match_score`, `confidence`, and `evidence`.

### Read-only guarantee, privacy, and audit

- Only reads from `leads`, `scrape_jobs`, and (when job-scoped) the job record.
- Output is assembled from whitelisted fields. It never returns MongoDB `_id`,
  unsubscribe tokens, raw internal lead documents, notes, or internal lookup
  data. Unmatched input echoes only the submitted fields.
- Owner contact data in results is visible to API callers; protect access to
  the app accordingly.
- The run writes one audit event: action `lookup.cross_checked`,
  `entity_type: "lookup"`, with counts (inputs, matched inputs, unmatched
  inputs, matched leads, clusters, cross-job clusters, truncated inputs),
  scope, scanned lead count, and `max_results`. No raw contact details are
  stored in the event. Audit persistence failures never break the lookup.

### UI

- The workspace toolbar above the KPI row always exposes **Owner & Business
  Lookup** and **Cross-check a list** — even on a fresh page with no job
  selected. The "No job selected" empty state also offers both actions. The
  in-table **Cross-check** button appears with the lead table toolbar once a
  job is selected.
- In a job's lead table toolbar, click **Cross-check** (or use the global
  **Cross-check a list** button). The dialog opens clean each time and lets you:
  - paste leads/CSV rows into the text area,
  - choose scope: all jobs or the current job (displayed as
    `Category — Location` when available),
  - run the check, with loading and error states,
  - review the summary and clusters, including shared contacts, owners,
    matched leads, and per-lead owner details,
  - review unmatched inputs and expand parsed input rows,
  - see the input format hint and clear the form.
- After a cross-check result is shown, the dialog also offers an optional
  **Look up registered businesses for people** action. It sends parsed inputs
  whose owner name is explicitly a person (or whose `name` has a conservative
  2–5-token person shape and no business-entity or service terms) to the L&I
  affiliation lookup. Business-only rows and rows without a usable person name
  are skipped rather than guessed at. This action is separate from the lead
  cross-check; it is not run automatically, and each person's matches are
  shown under that input with the same confidence, corroboration, source, and
  “not proof of ownership” wording as the Owner & Business Lookup workspace.
  Manual WA DOR and WA SOS advanced-search links are shown beside it.
- The current-job scope option is only offered when a job is open. Results are
  read-only; the dialog does not modify leads.
- Runs can be reviewed in **Audit** with action `lookup.cross_checked`
  ("Cross-check lookup run").

---

## Owner & Business Lookup

### Entry points and workspace behaviour

- The workspace toolbar above the KPI row is always rendered, even on a fresh
  load with no job selected. It contains **Leads**, **Owner & Business
  Lookup**, and **Cross-check a list**.
- **Owner & Business Lookup** is a full-height workspace view backed by
  `OwnerDataExplorer.jsx`; the import form is `OwnerDataImportDialog.jsx`.
- If no job is selected, the **No job selected** empty state also shows
  **Owner & Business Lookup** and **Cross-check a list** buttons. The old
  behaviour (nothing but a "select a job" message) is gone.
- Selecting a job in the sidebar or opening a lead returns to the Leads view.
  From a matched record, **Open lead** switches to the Leads view and highlights
  the matched stored lead.
- The global **Cross-check a list** button opens the existing cross-check dialog
  with or without a selected job. When a job is selected, the dialog's current
  job scope is enabled; otherwise it checks all jobs. The in-table
  **Cross-check** button remains in the lead table toolbar
  (`aria-label="Lead table toolbar"`) when a job and its leads are loaded.

### Supported files and limits

- `.xlsx` — the first visible worksheet is read (later worksheets are ignored).
  Inline strings, shared strings, numbers, booleans, and blank cells are
  handled. Password-protected or damaged workbooks are rejected.
- `.csv` — comma, semicolon, tab, and pipe delimiters are detected with
  `csv.Sniffer`; UTF-8 (with or without BOM), cp1252, and latin-1 encodings are
  supported.
- Limits: 10 MB upload, 50,000 data rows, 200 columns, and a header row found
  within the first 12 rows. Old binary `.xls` files and `.xlsm` files are not
  accepted.
- Blank rows are skipped. Rows with no name, business/LLC, phone, email, or
  registration value are skipped and counted in `skipped_rows`.
- Filter strings are limited to 300 characters; page size is 1–200 (UI offers
  25/50/100).

### Field mapping and privacy boundary

Headers are normalized (lowercased, punctuation collapsed to underscores) and
matched against an allow-list of aliases. Only these canonical fields are
imported:

| Field | Typical source headers | Notes |
| --- | --- | --- |
| `name` | `owner_name`, `owner`, `name`, `full_name`, `governor_name` | `first` + `last` are joined when no explicit name column exists |
| `business_name` | `business_name`, `company`, `llc`, `entity_name`, `dba` | Business / LLC / entity name |
| `registration_id` | `registration_number`, `llc_registration`, `entity_number`, `ubi`, `ubi_number`, `filing_number` | LLC / business registration number |
| `registration_status` | `registration_status`, `entity_status`, `business_status`, `llc_status` | e.g. Active / Inactive |
| `phone` | `phone`, `cell`, `cell_phone`, `mobile`, `telephone`, `owner_phone` | Formatted values are kept for display; a 10-digit key is stored for matching |
| `email` | `email`, `email_address`, `owner_email`, `contact_email` | Case-folded for matching |
| `address` | `address`, `address1`, `street_address`, `mailing_address`, `business_address` | Unit/suite words are dropped for address matching only |
| `address2` | `address2`, `suite`, `unit`, `apt` | Preserved for display |
| `city` | `city`, `town`, `municipality` | |
| `state` | `state`, `state_code`, `province` | |
| `zip` | `zip`, `zip_code`, `postal_code` | |
| `county` | `county`, `county_name` | |

**Columns outside this allow-list are ignored.** Their headers are reported in
`ignored_columns` (the UI shows only the count); their values are never mapped,
stored, searched, or returned. Consumer-finance and demographic source columns
such as home value, estimated income, summarized credit score, estimated age,
gender, marital status, and homeowner status are deliberately excluded. The raw
uploaded file is discarded after parsing; only canonical fields plus normalized
matching keys (`phone_norm`, `email_norm`, `address_norm`) are stored in
`owner_records`.

The UI shows the detected fields for the selected dataset. If it has no `email`
or no business/registration columns, those filter inputs are disabled and a note
explains that this information is not present rather than fabricating it.

### Search, cross-filtering, and results

- `q` is a free-text token search across all safe canonical fields plus the
  normalized phone and email keys. Every token must match.
- Targeted filters are available for **owner name**, **phone**, **email**,
  **business / LLC**, **registration / UBI** (matches number or status),
  **address**, **city**, **state** (API), **ZIP**, and **county**. Name, email,
  business, registration, address, city, state, and county use whole-token
  matching; phone strips non-digits and requires the digits to occur in the
  stored 10-digit phone key.
- **LeadHunter match** filters by `all`, `matched`, or `unmatched`.
- **Registered businesses (L&I)** filters by `all`, `matched`, `corroborated`
  (medium/high confidence), `unmatched` (checked with no index match), or
  `unchecked` (not yet checked or no usable person name). The filter applies
  after the LeadHunter cross-reference and uses the persisted lookup results,
  not a fresh network call.
- Sort by source order, name, city, or ZIP. Results are paginated server-side
  with the page count and total record/match counts shown above the table. A
  second summary line reports L&I counts: checked, with registered
  affiliations (corroborated and name-only), no index match, and not checked.
- Verified source data is never modified by searching. Searches do not write
  audit events; imports and deletions do (see below).

Rows show Owner, Phone, Address, County, LeadHunter matches, **Registered
businesses** (the L&I result), **Manual lookup** links to the WA DOR business
lookup and WA SOS advanced business search, and a **Details** expander. Email,
business/LLC, and business/registration columns appear only when the dataset
actually has those fields. The business cell says **Not checked**, **No L&I
match** (with a caveat title), or shows an affiliation badge with corroborated
and name-only counts; records checked against an older index generation are
marked **Older index**. Expanding a row shows the remaining fields, full
LeadHunter match evidence, and a **Registered businesses (WA L&I)** section
with unchecked/no-match wording, affiliation cards, scope caveats, truncation
notes when more than 10 matches exist, and the check timestamp. The table
scrolls horizontally on narrow screens (the side-browser panel).

### LeadHunter cross-reference

Every record in the selected dataset is compared with all stored leads,
regardless of which job or page is showing. Matching uses normalized,
deterministic signals and never edits either side:

| Signal | Score | Confidence | Notes |
| --- | --- | --- | --- |
| Owner name + matching street address | 98 | high | Record name matches an owner (primary, co-owner, or legacy owner field) and normalized street addresses match |
| Owner phone exact | 95 | high | Record phone matches `owner_info.personal_phone` / legacy `owner_phone` |
| Owner email exact | 95 | high | Record email matches `personal_email` / legacy `owner_email` |
| Business / LLC name exact | 90 | high | Normalized full name; legal suffix words are trimmed for a fallback key |
| Business / LLC name (legal suffix removed) | 86 | medium | e.g. `Smith Plumbing` vs `Smith Plumbing Inc` |
| Business phone exact | 85 | medium | Record phone matches the lead's business phone |
| Business email exact | 85 | medium | Record email matches lead email or `owner_info.website_email` |
| Owner name match | 80 | medium | Owner name variants (order, middle initial, suffix) match |

Confidence is `high` at 90+, `medium` at 75–89. The match score is the highest
signal score; all matching signals are listed as reasons. Names are
order/initial/suffix-tolerant but **not** edit-distance fuzzy: a different
person's similar name does not match. Co-owners in `owner_info.other_owners`
and legacy top-level `owner_name` / `owner_email` / `owner_phone` fields are
included. Address matching uses street-suffix normalization, drops
suite/unit suffixes, and accepts exact or prefix matches where the shorter
normalized address is at least 12 characters.

The API returns at most 10 match cards per record and reports the exact total
in `match_count`; the UI says when more matches exist. A record's `matches`
contain only whitelisted lead fields (lead name, address, phones/emails, owner
contacts, job category/location, score, confidence, reasons). Internal tokens,
notes, `_id`, and other unapproved fields are never included. Because
owner-name-only matches are medium confidence, treat them as candidates to
verify, not proof of identity.

### Registered business affiliations (WA L&I)

The business lookup is an optional, local-first check of registered
affiliations in official Washington State Department of Labor & Industries
(L&I) contractor-license open data. It is **not** a full business-ownership
registry, and it never calls the WA Department of Revenue (DOR) or Secretary of
State (SOS) systems.

#### Official source and scope

Two public Socrata datasets on `data.wa.gov` are used:

| Dataset | ID | Contents |
| --- | --- | --- |
| L&I Contractor License Data - General | `m8qx-ubtq` | Contractor license, business name, UBI, license type/status, business address/phone, and primary principal |
| L&I Contractor License - Principal Data | `4xk5-x9j6` | Principals associated with registered contractors, with principal start/end dates |

Source attribution is **Washington State Department of Labor & Industries**.
The data is published under the Open Data Commons Public Domain Dedication and
License (PDDL):
<https://opendatacommons.org/licenses/pddl/1-0/>. Dataset pages:
<https://data.wa.gov/d/m8qx-ubtq> and
<https://data.wa.gov/d/4xk5-x9j6>. The UI's registry panel shows the attribution,
license, dataset links, and coverage note.

Coverage is limited to **Washington licensed contractors** and their registered
principals as published in these files. Many businesses, out-of-state
entities, inactive affiliations, and people with no contractor license will not
appear. Results are reported as **registered affiliations**, not proof of
ownership, control, or current operation. A missing match means only “no match
in the L&I contractor index”; it is not proof that the person owns no
business. Use the manual DOR and SOS searches below for broader coverage and
verify ownership through official records.

#### Syncing the local index

- `GET /api/business-registry/status` reports readiness, sync status/progress,
  counts, last-sync/source-updated timestamps, and safe source metadata, even
  before the first sync.
- `POST /api/business-registry/sync` starts a full background rebuild and
  returns 202 with the generation and status. A sync already in progress
  returns 409. The UI disables lookup while a sync is running and polls status
  until it finishes.
- The sync fetches both datasets from `data.wa.gov` over outbound HTTPS in
  pages, joins principals to license rows, normalizes names/addresses/phones,
  and writes a new index generation with per-dataset progress counts. Network
  access is required only during sync; matching uses the local index.
- On success the new generation becomes active, old-generation affiliation
  documents are removed (best effort), and audit action
  `business_registry.synced` records counts, generation, and source timestamp
  only. If a refresh fails, the previously active generation remains usable
  for matching and the UI reports **Ready · refresh failed**; an initial sync
  failure shows **Sync failed** with no ready index.
- If the backend restarts during a sync, startup clears the stale running
  marker so the UI is not stuck and a new sync can be started. The last
  activated generation remains readable.
- `WA_OPEN_DATA_APP_TOKEN` is optional; it only supplies a Socrata app token to
  raise rate limits. Sync works without it. The registry refresh never calls
  DOR or SOS.

#### Matching, scores, and confidence

A person matches an affiliation only when a normalized owner-name key matches
the registered principal's name key. Names are order, middle-initial, and
suffix tolerant; reversed `LAST, FIRST MIDDLE` source names are normalized
before keying. There is no edit-distance or nickname fuzzy matching.

| Signal | Points |
| --- | --- |
| Name-key match (required) | 60 |
| Exact normalized 10-digit phone | +35 |
| Street address match | +40 |
| Business-name key match (person's supplied business name) | +30 |
| Same five-digit ZIP | +20 |
| Same city | +15 |

Scores are capped at 100. Confidence is **high** at 90+, **medium** at 75–89,
and **low** at 60–74. Only medium/high affiliations are counted as
**corroborated**; low-confidence matches are name-only. Every result carries
its score, confidence, matched signals, readable reasons, and source dataset
links so the user can judge it. Each person returns at most 10 affiliations in
deterministic order (corroborated first, then active relationships, then
highest score, most recent principal start date, and a name/key tie-break),
while exact totals and truncation flags are reported.

Affiliation rows are deduplicated by normalized UBI first, then license number,
then normalized business name + address. Merged results combine roles,
licenses, license types/statuses, business type, sources, and principal dates;
active status is preferred. A card shows business name, active/inactive state,
roles, confidence and corroboration, UBI, licenses/statuses, principal dates,
address/phone, and source links.

#### Checking imported datasets and pasted lists

- In the Owner & Business Lookup workspace, select a dataset and click **Find
  businesses for owners** (enabled only when the L&I index is ready). The
  backend checks every record with a usable owner name in that dataset, up to
  the 50,000-record import cap, and upserts one result document per checked
  record. Records with blank or unmatchable names are left unchecked; stale
  affiliation documents for records that no longer have usable names are
  removed. The request is
  `POST /api/owner-data/business-lookup` with `{"dataset_id": "..."}`.
- Results are stored in `owner_business_affiliations` with `dataset_id`,
  `record_id`, `registry_generation`, `checked_at`, `checked`, and the public
  match fields. They do not change `owner_records`. Re-running the lookup
  against a newer generation updates the stored results; existing results
  whose generation differs from the active one are shown as **Older index**
  (stale) with a prompt to run the lookup again, so an index refresh never
  silently rewrites prior evidence.
- `GET /api/owner-data/records` accepts `business_match=all|matched|corroborated|unmatched|unchecked`
  in addition to the existing filters. Its response attaches per-record
  business fields (check state, counts, affiliations up to 10, truncation and
  stale markers), summary business counts, and top-level `business_registry`
  readiness/source metadata. A blank-name record is `unchecked`; a checked
  record with no index match is `unmatched` and is not described as having no
  business.
- The **Cross-check a list** dialog offers an opt-in **Look up registered
  businesses for people** action after a cross-check. It sends up to 500
  parsed person candidates to `POST /api/business-registry/lookup` and shows
  results per input without persisting them. Only explicit person names or
  conservatively person-shaped 2–5-token names without digits, URLs, `&`,
  business-entity words, or service/business terms are considered; business
  rows are skipped. The action is not performed unless the user clicks it and
  does not affect the lead cross-check result.
- `POST /api/business-registry/lookup` accepts 1–500 people and requires the
  synced local index (409 when not synced or while a sync is running). Each
  person may supply name, business name, phone, email, address, city, state,
  and ZIP; field lengths are validated. Results report `checked`, `matched`,
  `corroborated`, `name_only`, and exact `total` counts plus `affiliations`
  and per-affiliation matched signals/reasons, with a summary and source
  metadata. It is read-only and never persists affiliations.
- Both lookup actions record audits with counts and registry generation only:
  `owner_data.business_lookup` and `lookup.business_affiliations`. No names,
  phones, addresses, or other contact values are put in audit details.

### Import, storage, and lifecycle

- Upload uses a raw-body request instead of multipart form data, so the backend
  needs no `python-multipart` dependency:

  ```powershell
  curl.exe -X POST "http://127.0.0.1:8000/api/owner-data/import?filename=owners.xlsx&name=Spokane%20sample" `
    -H "Content-Type: application/octet-stream" `
    --data-binary "@owners.xlsx"
  ```

  The frontend helper reads the selected file into an `ArrayBuffer` and sends
  the same request.
- Each import creates a dataset (`owner_datasets`) with a UUID, name, filename,
  format, record count, detected fields, source-column mapping, ignored-column
  list, and timestamp, then inserts canonical `owner_records` documents with
  `dataset_id`, per-dataset record ids, and source order. The raw file is not
  saved.
- Storage is all-or-nothing: if record insertion fails, inserted records and the
  dataset metadata are removed and the API returns 500.
- Imports write audit action `owner_data.imported`; deleting writes
  `owner_data.deleted`. Events contain counts and filenames/dataset names, not
  imported contact values. Both actions are available in the Audit filters.
  Business lookup writes `owner_data.business_lookup`,
  `lookup.business_affiliations`, and (for a successful index rebuild)
  `business_registry.synced`; these events contain counts, generations, and
  timestamps only, never contact values.
- `DELETE /api/owner-data/datasets/{dataset_id}` removes the dataset metadata
  and all of its owner records, plus its persisted `owner_business_affiliations`
  documents (reported as `business_affiliations_deleted`). The UI exposes
  **Remove dataset** with an inline confirmation. Removing a dataset never
  removes the shared L&I index or other datasets' lookup results.
- `GET /api/owner-data/records` accepts `dataset_id`, `q`, `name`, `phone`,
  `email`, `business`, `registration`, `address`, `city`, `state`, `zip`,
  `county`, `match` (`all|matched|unmatched`), `business_match`
  (`all|matched|corroborated|unmatched|unchecked`), `sort`
  (`source|name|city|zip`), `page`, and `per_page`. Omitting `dataset_id`
  searches across all imported datasets. The response includes whitelisted
  items, pagination metadata, dataset metadata, and a summary with total,
  matched/unmatched, filtered, and L&I check/result counts; each item includes
  its persisted business fields and top-level `business_registry` describes
  index readiness/source.
- Storage for the business feature is separate from `owner_records`:
  `business_registry_state` (one registry state document with active
  generation, sync progress, counts, and timestamps),
  `business_registry_affiliations` (the synced local L&I index generation),
  and `owner_business_affiliations` (one persisted result per checked owner
  record, with dataset id, record id, generation, and checked timestamp).
  Startup creates best-effort uniqueness/supporting indexes (including unique
  owner result `record_id` and dataset/state ids, plus generation and
  name-key/UBI lookup indexes). The index itself is shared across all datasets
  and the ad-hoc lookup path; ad-hoc lookup results are not persisted.
- Request validation errors are 400/404; oversized uploads are 413; storage
  failures are 500. A lookup against an unavailable/running L&I index returns
  409; a missing dataset returns 404; blank `dataset_id` or over-limit lookups
  return 400.

### Manual registry lookup and missing columns

- The data file is not treated as an LLC registry. Each record links to the
  Washington Department of Revenue business lookup
  (`https://secure.dor.wa.gov/gteunauth/?Link=Lookup`), the Washington
  Secretary of State advanced business search
  (`https://ccfs.sos.wa.gov/#/AdvancedSearch`), and a web search for the
  owner/business. These are plain external links opened by the user; the app
  never calls DOR, SOS, or a search engine automatically from this screen.
  DOR may require browser cookies/interactive verification and SOS is an
  interactive entity search; neither offers an automated lookup used here.
- The backend's existing owner investigation still reports WA SOS and WA DOR as
  requiring manual/browser verification, so those registries are not scraped
  automatically. If a source spreadsheet includes real emails, LLC names,
  registration numbers, or statuses, map them through the supported columns and
  they become searchable. Where a column is absent, the corresponding filters
  are disabled and the UI says it is not in the dataset; values are never
  invented.
- Email discovery is not part of the owner import. A future spreadsheet with an
  `email` column is searchable immediately.
- The automated business lookup is different from these manual links: it uses
  only the local, synced WA L&I contractor-license index described above and
  never DOR or SOS. The registry panel also links both manual registries for
  broader coverage. A blank business/registration column in an imported file
  is not filled from the L&I lookup; lookup results appear in their own
  `owner_business_affiliations` section with source attribution.

### UI outline and test hooks

- Workspace toolbar: `workspace-toolbar`, `workspace-view-leads`,
  `workspace-view-owner-data`, `global-cross-check-btn`.
- Empty state (no job): `empty-open-owner-data`, `empty-open-cross-check`.
- Owner Lookup: `owner-data-view`, `owner-data-import-btn`,
  `owner-import-dialog`, `owner-import-file`, `owner-import-name`,
  `owner-import-error`; dataset controls `owner-dataset-select`,
  `owner-data-refresh-btn`, `owner-dataset-remove-btn`; missing-fields note
  `owner-missing-fields-note`.
- L&I registry panel: `business-registry-panel`, `business-registry-status`,
  `business-registry-refresh-status-btn`, `business-registry-sync-btn`,
  `business-registry-progress`, `business-registry-error`, and
  `business-registry-manual-links`; dataset lookup button
  `owner-business-lookup-btn`, sync hint `owner-business-sync-hint`.
- Filters: `owner-data-search`, `owner-filter-<field>` for `name`, `phone`,
  `email`, `business`, `registration`, `address`, `city`, `zip`, `county`;
  `owner-filter-match`, `owner-filter-business-match`, `owner-filter-apply`,
  `owner-filter-clear`.
- Results: `owner-results-summary`, `owner-sort-select`, `owner-per-page-select`,
  `owner-data-table`, `owner-row-<record_id>`, `owner-row-toggle-<record_id>`,
  `owner-row-detail-<record_id>`, `owner-registry-link-<record_id>`,
  `owner-prev-page`, `owner-next-page`, `owner-records-empty`,
  `owner-records-error`, `owner-records-loading`.
- Business results: `owner-business-summary`, `owner-business-stale-notice`,
  `owner-business-unchecked-<record_id>`, `owner-business-none-<record_id>`,
  `owner-business-<record_id>`, `owner-business-badge-<record_id>`,
  `owner-business-stale-<record_id>`, `owner-business-detail-<record_id>`,
  `owner-business-detail-unchecked-<record_id>`,
  `owner-business-detail-none-<record_id>`,
  `owner-business-stale-detail-<record_id>`, and manual links
  `owner-dor-link-<record_id>`, `owner-dor-detail-link-<record_id>`,
  `owner-registry-detail-link-<record_id>`.
- Match cards: `owner-match-<record_id>-<lead_id>` and
  `owner-match-open-<record_id>-<lead_id>`.
- Cross-check business lookup: `cross-check-business-section`,
  `cross-check-business-status-btn`, `cross-check-business-lookup-btn`,
  `cross-check-business-eligible`,
  `cross-check-business-registry-loading`,
  `cross-check-business-registry-error`,
  `cross-check-business-registry-unavailable`, `cross-check-business-error`,
  `cross-check-business-results`, `cross-check-business-summary`,
  `cross-check-business-person-<index>`,
  `cross-check-business-unchecked-<index>`, `cross-check-business-none-<index>`,
  and `cross-check-business-manual-links`. Affiliation cards use
  `cross-check-affiliation-<input_index>-<affiliation_index>`; the shared
  list also renders `<prefix>-list` and `<prefix>-<index>`, with prefix
  `owner-business-affiliation-<record_id>` in the owner detail section.

### Limitations

- Only the first visible worksheet of an `.xlsx` file is imported; there is no
  multi-sheet selector and no `.xls`/`.xlsm` support.
- The importer maps by header alias automatically; there is no interactive
  column-mapping step. Unrecognized headers must be renamed in the source file
  to one of the supported aliases.
- Cross-reference matches depend entirely on the LeadHunter owner/contact data
  already stored. A consumer/homeowner list will not normally contain the
  business names, LLC registrations, or owner emails of stored business leads.
- Matching is deterministic and conservative; it is not a people-search engine
  and does not do fuzzy edit-distance matching, credit/income filtering, or
  automated email discovery.
- Automated business lookup uses only the WA L&I contractor-license open-data
  index. It does not cover every WA business, does not prove ownership or
  current control, and may miss people with no contractor license. It needs
  network access only when syncing the local index; checking an imported
  dataset or pasted list is local and deterministic.
- WA DOR business lookup and WA SOS advanced business search require manual
  interaction and are not automated, scraped, or CAPTCHA-bypassed. Their
  links are offered for verification and broader coverage.
- Owner data is held in MongoDB without encryption or authentication at the app
  layer, like the rest of LeadHunter. Use it only in a trusted environment, and
  delete datasets when they are no longer needed.

---

## Testing

The backend suite uses in-memory fakes for MongoDB and does not require a
running database or external services. The root `tests/` suite connects to a
local MongoDB at `MONGO_URL` (default `mongodb://127.0.0.1:27017`); if MongoDB
is unavailable those modules skip and pytest exits non-zero, so start MongoDB
before treating the root suite as passed.

From the repository root, with the backend dependencies installed:

```powershell
$env:PYTHONPATH = "."
$env:LEADHUNTER_DISABLE_ERROR_LOG = "1"
python -m pytest backend/tests -q
python -m pytest tests -q
```

On macOS/Linux:

```bash
PYTHONPATH=. LEADHUNTER_DISABLE_ERROR_LOG=1 python -m pytest backend/tests -q
PYTHONPATH=. LEADHUNTER_DISABLE_ERROR_LOG=1 python -m pytest tests -q
```

At the time of writing:

- `backend/tests`: **255 passed** (4 FastAPI `on_event` deprecation warnings).
- `backend/tests/test_cross_check.py`: **96 passed**.
- `backend/tests/test_owner_data.py`: **22 passed**.
- `backend/tests/test_business_registry.py`: **13 passed**.
- Root `tests/`: **13 passed** (5 Starlette/anyio deprecation warnings).
- Frontend production build (`CI=false npm run build`): compiled successfully
  (main JS 227.28 kB gzip, CSS 12.58 kB gzip).

The cross-check tests cover parsing (CSV/TSV/pipe/semicolon, headers,
freeform, structured rows, validation limits), matching signals and weights,
fuzzy matches, scope, clustering and shared identifiers, owner aggregation,
response shape/security, and audit events. The owner-data tests cover XLSX
(shared and inline strings) and CSV parsing, first/last name joining, the
privacy boundary (sensitive columns are never stored or returned), all search
filters and sort modes, phone/email/name/address/business matching signals,
legacy and co-owner matching, match caps, pagination/clamping, import cleanup,
dataset deletion, validation errors, upload-size limits, route registration,
and audit events. The business-registry tests cover Socrata URL/metadata/fetch
helpers, principal joins, reversed last-name-first matching, scoring weights
and confidence, deduplication, deterministic ordering and caps, public-field
whitelisting, paginated sync with generation activation and audit, failed
refresh preserving the old index, interrupted-sync recovery, persistence and
business filters/stale markers/reruns, missing-name cleanup, dataset deletion,
audit details without contact PII, 409/cap/validation cases, and missing
dataset/record-cap handling. The review/ops/outreach tests cover owner review
actions and queue logic, duplicate detection and merge behavior, CSV export,
cancel/retry, audit, suppression and send blocks, webhook handling, tokens,
unsubscribe, provider sync, and edge cases.

---

## Operational and security notes

- **No built-in authentication or authorization.** This app is designed for a
  trusted local/team environment. Put it behind your own authentication and
  network controls before exposing it publicly. Do not expose MongoDB directly.
- **Lead data is personal data.** Emails, phones, owner names, and addresses
  are stored and exported. Handle retention, access, and deletion according to
  applicable law and your internal policy.
- **Imported owner data is also personal data.** `owner_records` stores names,
  phones, addresses, and (when supplied) emails and business registrations
  without app-level authentication or encryption. Only the allow-listed columns
  are imported and consumer-finance/demographic columns are dropped, but the
  remaining contact data is still sensitive. Delete datasets when no longer
  needed. The sample consumer workbook is a test file, not an authoritative
  source of business ownership.
- **WA L&I registry data and sync.** The local index is built only from the
  official WA L&I contractor-license open data on `data.wa.gov` (General
  `m8qx-ubtq` and Principal `4xk5-x9j6`), attributed to the Washington State
  Department of Labor & Industries and published under PDDL. Syncing requires
  outbound HTTPS access to `data.wa.gov`; matching and lookups are local.
  `business_registry_affiliations` stores public registered-business data
  (principal/business names, addresses, phones, UBI, licenses), and
  `owner_business_affiliations` stores per-record match results and generation.
  Treat these records as sensitive business/contact data and protect the local
  database accordingly. A token is optional and must be supplied through the
  environment, never committed.
- **Manual registry links.** WA DOR and WA SOS links and web-search links open
  externally and are never queried automatically by this feature. DOR may
  require browser cookies/interactive verification, and SOS is an interactive
  business search; neither is scraped or CAPTCHA-bypassed. Verify business
  ownership through official records before relying on it; a name-only match
  is a candidate, not proof that the person owns or controls the business.
- **Resend compliance.** Configure a verified sending domain, a real
  `OUTREACH_REPLY_TO`, `PUBLIC_BASE_URL`, and a webhook secret before sending
  real campaigns. The Resend sandbox sender (`onboarding@resend.dev`) is for
  testing only.
- **Webhook endpoint.** Configure Resend to POST to
  `https://<your-backend>/api/webhooks/resend`; preserve the raw body and Svix
  headers so signature verification succeeds.
- **Review providers.** Custom provider calls have a 15-second timeout and are
  not retried automatically; a failed sync is logged and surfaced as an error.
- **Merges are destructive.** Duplicate leads are deleted after their records
  and tracking references are moved to the primary. Always preview first.
- **Suppression list privacy.** The suppression endpoint masks addresses, but
  exports and lead data still contain raw email addresses. Restrict access
  accordingly.
- **Known limitations.** Real Resend delivery, Svix webhook delivery, Google
  Places, and custom review providers are not exercised by the automated test
  suite; it uses fakes, and the owner-data tests use synthetic fixtures rather
  than the sample workbook. Automated tests also do not call Socrata or DOR/SOS;
  the registry sync tests use local fixtures and the live sync depends on
  `data.wa.gov` availability and rate limits. Automated affiliations cover only
  WA licensed contractors and registered principals, not all Washington
  businesses. No rate limiting or per-user audit actor identity is implemented.
  Cross-check runs in-process over the scoped lead collection and is bounded by
  the request limits above. Owner matching loads the selected dataset and
  stored leads in process; datasets are capped at 50,000 records at import,
  dataset-wide business lookup checks that same cap, and ad-hoc person lookup is
  capped at 500 people. Error logging and scheduler behavior depend on the
  deployment environment.
- **Configuration changes** to environment variables are read at backend
  startup; restart `uvicorn` after editing `backend/.env`.
