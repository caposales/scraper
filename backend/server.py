from fastapi import FastAPI, APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import StreamingResponse, JSONResponse, HTMLResponse
from motor.motor_asyncio import AsyncIOMotorClient
from starlette.middleware.cors import CORSMiddleware
from pydantic import BaseModel, field_validator
from typing import Optional
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from pathlib import Path
from bs4 import BeautifulSoup
from urllib.parse import quote, unquote, urljoin, urlparse
from playwright.async_api import async_playwright
import os
import uuid
import logging
from logging.handlers import RotatingFileHandler
import re
import io
import csv
import difflib
import hashlib
import html
import tempfile
import time
import traceback
import httpx
import asyncio
import json
import hashlib
import secrets
import resend
from svix.webhooks import Webhook
from owner_data import (
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ROWS,
    OWNER_FIELD_ORDER,
    OWNER_FIELD_LIMITS,
    OwnerDataError,
    filter_owner_records,
    match_owner_records,
    owner_name_keys,
    parse_owner_spreadsheet,
    public_owner_record,
    sort_owner_records,
)
import business_registry

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

mongo_url = os.environ['MONGO_URL']
motor_client = AsyncIOMotorClient(mongo_url)
db = motor_client[os.environ['DB_NAME']]

GOOGLE_PLACES_KEY = os.environ.get('GOOGLE_PLACES_KEY', '')
RESEND_API_KEY = os.environ.get('RESEND_API_KEY', '')
SENDER_EMAIL = os.environ.get('SENDER_EMAIL', 'onboarding@resend.dev')

if RESEND_API_KEY:
    resend.api_key = RESEND_API_KEY

RESEND_WEBHOOK_SECRET = os.environ.get('RESEND_WEBHOOK_SECRET', '')
WA_OPEN_DATA_APP_TOKEN = os.environ.get('WA_OPEN_DATA_APP_TOKEN', '').strip()
REVIEW_PROVIDER_URL = os.environ.get('REVIEW_PROVIDER_URL', '').strip()
REVIEW_PROVIDER_API_KEY = os.environ.get('REVIEW_PROVIDER_API_KEY', '').strip()
REVIEW_PROVIDER_NAME = os.environ.get('REVIEW_PROVIDER_NAME', '').strip()
PUBLIC_BASE_URL = (
    os.environ.get('PUBLIC_BASE_URL', '').strip()
    or os.environ.get('PUBLIC_API_URL', '').strip()
)
OUTREACH_REPLY_TO = os.environ.get('OUTREACH_REPLY_TO', '').strip()

app = FastAPI()
api_router = APIRouter(prefix="/api")
_business_registry_sync_task = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

ERROR_LOG_FILE = Path(
    os.environ.get('LEADHUNTER_ERROR_LOG_FILE') or (ROOT_DIR / 'logs' / 'error.log')
)
ERROR_LOG_MAX_BYTES = 2 * 1024 * 1024
ERROR_LOG_BACKUP_COUNT = 3


def configure_error_logging(log_path=None):
    """Attach a rotating WARNING/ERROR file handler to the application logger."""
    path = Path(log_path) if log_path else ERROR_LOG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    target = os.path.normcase(str(path.resolve()))
    root_logger = logging.getLogger()
    for handler in root_logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            existing = os.path.normcase(getattr(handler, 'baseFilename', ''))
            if existing == target:
                return path

    handler = RotatingFileHandler(
        str(path),
        maxBytes=ERROR_LOG_MAX_BYTES,
        backupCount=ERROR_LOG_BACKUP_COUNT,
        encoding='utf-8',
    )
    handler.setLevel(logging.WARNING)
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
    root_logger.addHandler(handler)
    return path


if os.environ.get('LEADHUNTER_DISABLE_ERROR_LOG') != '1':
    configure_error_logging()


def _truncate_log_text(value, limit=12000):
    text = '' if value is None else str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + '\n...[truncated]'


async def record_error(
    source,
    message,
    *,
    level='error',
    stage=None,
    error=None,
    error_type=None,
    traceback_text=None,
    job_id=None,
    category=None,
    location=None,
    context=None,
):
    """Persist an error for the in-app log and write it to the rotating file."""
    if error is not None:
        if error_type is None:
            error_type = type(error).__name__
        if traceback_text is None:
            traceback_text = ''.join(
                traceback.format_exception(type(error), error, error.__traceback__)
            )

    entry = {
        'id': str(uuid.uuid4()),
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'level': 'warning' if level == 'warning' else 'error',
        'source': source,
        'stage': stage or '',
        'message': _truncate_log_text(message, 4000),
        'error_type': error_type or '',
        'traceback': _truncate_log_text(traceback_text) if traceback_text else None,
        'job_id': job_id,
        'category': category,
        'location': location,
        'context': dict(context or {}),
    }

    parts = [f'[{entry["source"]}]']
    if entry['stage']:
        parts.append(f'stage={entry["stage"]}')
    if job_id:
        parts.append(f'job={job_id}')
    if category or location:
        parts.append(f'target="{category or ""}" in "{location or ""}"')
    if entry['error_type']:
        parts.append(f'{entry["error_type"]}:')
    parts.append(entry['message'])
    if entry['traceback']:
        parts.append('\n' + entry['traceback'])
    log_method = logger.warning if entry['level'] == 'warning' else logger.error
    log_method(' '.join(parts))

    try:
        await asyncio.wait_for(db.error_logs.insert_one(dict(entry)), timeout=3)
    except Exception as persist_error:
        logger.error(f'Could not persist error log entry to MongoDB: {persist_error}')
    return entry


async def record_job_error(
    job_id,
    category,
    location,
    stage,
    error,
    *,
    source='scrape',
    level='error',
    context=None,
):
    return await record_error(
        source,
        str(error) or type(error).__name__,
        level=level,
        stage=stage,
        error=error,
        job_id=job_id,
        category=category,
        location=location,
        context=context,
    )


def configure_playwright_temp_dir(temp_root=None):
    """Point Playwright's Node driver at a temp directory Python knows is writable.

    Playwright creates its artifacts via Node's os.tmpdir(), which reads
    TEMP/TMP/TMPDIR directly. Python's tempfile module can settle on a different
    directory when the default temp folder is unusable (for example, its ACLs
    reject file creation under Windows sandboxing). Without this, Python starts
    fine but every browser launch fails with EPERM while creating
    `playwright-artifacts-*`.
    """
    root = Path(temp_root) if temp_root is not None else Path(tempfile.gettempdir())
    browser_temp = root / 'leadhunter-browser-temp'
    browser_temp.mkdir(parents=True, exist_ok=True)
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        os.environ[name] = str(browser_temp)
    return browser_temp

BROWSER_ARGS = [
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-dev-shm-usage',
    '--disable-gpu',
    '--disable-software-rasterizer',
    '--disable-extensions',
]

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'

# Google Maps can return the same place twice in one feed with a different
# coordinate precision and different tracking query parameters. The feature ID
# embedded in the URL path is stable for a place, so use it instead of the full
# href when deduplicating.
_MAPS_FEATURE_ID_RE = re.compile(r'!1s(0x[0-9a-fA-F]+:0x[0-9a-fA-F]+)')
_MAPS_CID_RE = re.compile(r'!19s([A-Za-z0-9_-]+)')


def canonical_place_key(place_url):
    """Return a stable identity for a Google Maps place URL, or '' if unavailable."""
    if not place_url:
        return ''
    for pattern in (_MAPS_FEATURE_ID_RE, _MAPS_CID_RE):
        match = pattern.search(place_url)
        if match:
            return 'google:' + match.group(1).lower()

    parsed = urlparse(place_url)
    path = f'{parsed.netloc}{parsed.path}'.strip().lower().rstrip('/')
    return f'url:{path}' if path else ''


def _normalize_identity_text(value):
    return re.sub(r'\s+', ' ', (value or '').strip()).casefold()


def lead_identity_fields(lead):
    """Canonical phone/name/address values used for cross-job duplicate checks."""
    phone_text = re.sub(
        r'\s*(?:ext\.?|extension|x)\s*\d+\s*$',
        '',
        str(lead.get('phone') or ''),
        flags=re.I,
    )
    phone_digits = re.sub(r'\D', '', phone_text)
    if len(phone_digits) >= 10:
        phone_digits = phone_digits[-10:]
    return {
        'phone_normalized': phone_digits,
        'name_normalized': _normalize_identity_text(lead.get('name')),
        'address_normalized': _normalize_identity_text(lead.get('address')),
    }


def scrape_result_identity(result):
    """Identity used to deduplicate results within a single scrape job.

    Prefer the stable Google place ID. When a listing has no place_url, fall
    back to name + address. Phone and address are intentionally not used on
    their own: separate practices can share a phone or a building.
    """
    place_key = canonical_place_key(result.get('place_url', ''))
    if place_key:
        return place_key
    name = _normalize_identity_text(result.get('name'))
    address = _normalize_identity_text(result.get('address'))
    if name:
        return f'name-address:{name}|{address}'
    return ''


def dedupe_feed_listings(listings):
    """Drop repeated cards for the same Google place before visiting them."""
    unique = []
    seen = set()
    for listing in listings:
        key = canonical_place_key(listing.get('href', ''))
        if not key:
            key = (
                f"name:{_normalize_identity_text(listing.get('name'))}"
                f"|url:{listing.get('href', '')}"
            )
        if key in seen:
            continue
        seen.add(key)
        unique.append(listing)
    return unique


def dedupe_scrape_results(results):
    """Drop repeated results for the same place from one scrape job."""
    unique = []
    seen = set()
    for result in results:
        key = scrape_result_identity(result)
        if key and key in seen:
            logger.info(f"Skipping duplicate scrape result: {result.get('name', '')}")
            continue
        if key:
            seen.add(key)
        unique.append(result)
    return unique


# --- Models ---
class ScrapeRequest(BaseModel):
    category: str
    location: str

    @field_validator('category', 'location')
    @classmethod
    def _validate_required_text(cls, value):
        value = (value or '').strip()
        if not value:
            raise ValueError('must not be blank')
        if len(value) > 120:
            raise ValueError('must be 120 characters or fewer')
        return value


class ScheduleRequest(BaseModel):
    category: str
    location: str
    frequency: str  # daily, weekly, monthly

    @field_validator('category', 'location')
    @classmethod
    def _validate_schedule_text(cls, value):
        value = (value or '').strip()
        if not value:
            raise ValueError('must not be blank')
        if len(value) > 120:
            raise ValueError('must be 120 characters or fewer')
        return value

    @field_validator('frequency')
    @classmethod
    def _validate_frequency(cls, value):
        value = (value or '').strip().lower()
        if value not in ('daily', 'weekly', 'monthly'):
            raise ValueError('must be daily, weekly, or monthly')
        return value


class ScheduleToggle(BaseModel):
    enabled: bool


class BatchScrapeRequest(BaseModel):
    category: str
    locations: list[str]  # ["Spokane, WA", "Seattle, WA", "Portland, OR"]

    @field_validator('category')
    @classmethod
    def _validate_batch_category(cls, value):
        value = (value or '').strip()
        if not value:
            raise ValueError('must not be blank')
        if len(value) > 120:
            raise ValueError('must be 120 characters or fewer')
        return value

    @field_validator('locations')
    @classmethod
    def _validate_locations(cls, values):
        if not values:
            raise ValueError('At least one location required')
        if len(values) > 10:
            raise ValueError('Maximum 10 locations per batch')
        cleaned = []
        seen = set()
        for location in values:
            location = (location or '').strip()
            if not location:
                raise ValueError('Locations must not be blank')
            if len(location) > 120:
                raise ValueError('Each location must be 120 characters or fewer')
            key = location.casefold()
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(location)
        return cleaned


class LeadStatusUpdate(BaseModel):
    status: str  # new, contacted, interested, closed_won, closed_lost


class LeadNotesUpdate(BaseModel):
    notes: str

    @field_validator('notes')
    @classmethod
    def _validate_notes(cls, value):
        if len(value) > 10000:
            raise ValueError('Notes must be 10000 characters or fewer')
        return value


class OutreachEmailRequest(BaseModel):
    lead_id: str
    recipient_email: str
    subject: str
    body_html: str

    @field_validator('recipient_email')
    @classmethod
    def _validate_recipient(cls, value):
        value = (value or '').strip()
        if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[A-Za-z]{2,}', value):
            raise ValueError('must be a valid email address')
        return value

    @field_validator('subject')
    @classmethod
    def _validate_subject(cls, value):
        value = (value or '').strip()
        if not value:
            raise ValueError('must not be blank')
        if len(value) > 300 or '\n' in value or '\r' in value:
            raise ValueError('must be a single line of at most 300 characters')
        return value

    @field_validator('body_html')
    @classmethod
    def _validate_body(cls, value):
        value = value or ''
        if not value.strip():
            raise ValueError('must not be blank')
        if len(value) > 100000:
            raise ValueError('must be 100000 characters or fewer')
        return value


class InvestigateRequest(BaseModel):
    lead_ids: list  # list of lead IDs to investigate
    force: bool = False


class ClientErrorRequest(BaseModel):
    message: str
    stack: Optional[str] = None
    source: Optional[str] = None
    context: Optional[dict] = None

    @field_validator('context')
    @classmethod
    def _validate_context(cls, value):
        if value is not None and len(json.dumps(value, default=str)) > 10000:
            raise ValueError('must serialize to 10000 characters or fewer')
        return value

    @field_validator('message')
    @classmethod
    def _validate_message(cls, value):
        value = (value or '').strip()
        if not value:
            raise ValueError('must not be blank')
        if len(value) > 2000:
            raise ValueError('must be 2000 characters or fewer')
        return value

    @field_validator('stack')
    @classmethod
    def _validate_stack(cls, value):
        if value is not None and len(value) > 20000:
            raise ValueError('must be 20000 characters or fewer')
        return value

    @field_validator('source')
    @classmethod
    def _validate_source(cls, value):
        if value is not None and len(value) > 200:
            raise ValueError('must be 200 characters or fewer')
        return value


class OwnerReviewRequest(BaseModel):
    action: str
    note: Optional[str] = ''
    reviewer: Optional[str] = ''
    owner_name: Optional[str] = ''
    owner_title: Optional[str] = ''
    email: Optional[str] = ''
    phone: Optional[str] = ''
    linkedin_url: Optional[str] = ''
    evidence: Optional[str] = ''
    evidence_url: Optional[str] = ''
    confidence: Optional[str] = ''

    @field_validator('action')
    @classmethod
    def _validate_action(cls, value):
        value = (value or '').strip().lower()
        if value not in ('approve', 'reject', 'needs_review', 'override', 'reset'):
            raise ValueError('must be approve, reject, needs_review, override, or reset')
        return value

    @field_validator('note')
    @classmethod
    def _validate_review_note(cls, value):
        value = (value or '').strip()
        if len(value) > 2000:
            raise ValueError('must be 2000 characters or fewer')
        return value

    @field_validator('reviewer', 'owner_name', 'owner_title', 'email', 'phone', 'linkedin_url', 'evidence', 'evidence_url', 'confidence')
    @classmethod
    def _validate_review_fields(cls, value, info):
        value = (value or '').strip()
        limits = {
            'reviewer': 120,
            'owner_name': 160,
            'owner_title': 160,
            'email': 254,
            'phone': 60,
            'linkedin_url': 500,
            'evidence': 2000,
            'evidence_url': 1000,
            'confidence': 20,
        }
        limit = limits.get(info.field_name, 500)
        if len(value) > limit:
            raise ValueError(f'must be {limit} characters or fewer')
        if info.field_name in ('linkedin_url', 'evidence_url') and value and not re.match(r'^https?://', value, re.IGNORECASE):
            raise ValueError('must be an http(s) URL')
        if info.field_name == 'email' and value and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[A-Za-z]{2,}', value):
            raise ValueError('must be a valid email address')
        return value


class LeadExportRequest(BaseModel):
    job_id: Optional[str] = None
    lead_ids: Optional[list[str]] = None
    all_jobs: bool = False
    search: Optional[str] = ''
    score_filter: Optional[str] = 'all'
    email_filter: Optional[str] = 'all'
    site_filter: Optional[str] = 'all'
    status_filter: Optional[str] = 'all'
    sort_field: Optional[str] = 'lead_score'
    sort_dir: Optional[str] = 'desc'
    filename_prefix: Optional[str] = 'leadhunter'

    @field_validator('lead_ids')
    @classmethod
    def _validate_export_ids(cls, value):
        if value is None:
            return None
        if len(value) > 5000:
            raise ValueError('at most 5000 lead IDs may be exported at once')
        cleaned = []
        seen = set()
        for lead_id in value:
            lead_id = (lead_id or '').strip()
            if not lead_id or lead_id in seen:
                continue
            seen.add(lead_id)
            cleaned.append(lead_id)
        return cleaned

    @field_validator('score_filter')
    @classmethod
    def _validate_score_filter(cls, value):
        value = (value or 'all').strip().lower()
        if value not in ('all', 'hot', 'warm', 'cold'):
            raise ValueError('must be all, hot, warm, or cold')
        return value

    @field_validator('email_filter')
    @classmethod
    def _validate_email_filter(cls, value):
        value = (value or 'all').strip().lower()
        if value not in ('all', 'found', 'missing'):
            raise ValueError('must be all, found, or missing')
        return value

    @field_validator('site_filter')
    @classmethod
    def _validate_site_filter(cls, value):
        value = (value or 'all').strip().lower()
        if value not in ('all', 'has', 'none'):
            raise ValueError('must be all, has, or none')
        return value

    @field_validator('status_filter')
    @classmethod
    def _validate_status_filter(cls, value):
        value = (value or 'all').strip().lower()
        if value not in ('all', 'new', 'contacted', 'interested', 'closed_won', 'closed_lost'):
            raise ValueError('must be all or a valid pipeline status')
        return value

    @field_validator('sort_field')
    @classmethod
    def _validate_sort_field(cls, value):
        value = (value or 'lead_score').strip().lower()
        if value not in ('lead_score', 'name', 'rating', 'review_count', 'created_at'):
            raise ValueError('must be lead_score, name, rating, review_count, or created_at')
        return value

    @field_validator('sort_dir')
    @classmethod
    def _validate_sort_dir(cls, value):
        value = (value or 'desc').strip().lower()
        if value not in ('asc', 'desc'):
            raise ValueError('must be asc or desc')
        return value

    @field_validator('filename_prefix')
    @classmethod
    def _validate_filename_prefix(cls, value):
        value = re.sub(r'[^A-Za-z0-9_-]+', '-', (value or 'leadhunter').strip()).strip('-')
        return value[:40] or 'leadhunter'


class DuplicateResolutionGroup(BaseModel):
    primary_lead_id: str
    duplicate_lead_ids: list[str]

    @field_validator('primary_lead_id')
    @classmethod
    def _validate_primary(cls, value):
        value = (value or '').strip()
        if not value:
            raise ValueError('primary_lead_id is required')
        return value

    @field_validator('duplicate_lead_ids')
    @classmethod
    def _validate_duplicates(cls, value):
        cleaned = []
        seen = set()
        for lead_id in value:
            lead_id = (lead_id or '').strip()
            if not lead_id or lead_id in seen:
                continue
            seen.add(lead_id)
            cleaned.append(lead_id)
        if not cleaned:
            raise ValueError('At least one duplicate lead ID is required')
        if len(cleaned) > 200:
            raise ValueError('At most 200 duplicates may be merged at once')
        return cleaned


class DuplicateResolveRequest(BaseModel):
    groups: list[DuplicateResolutionGroup]
    dry_run: bool = False

    @field_validator('groups')
    @classmethod
    def _validate_groups(cls, value):
        if not value:
            raise ValueError('At least one duplicate group is required')
        if len(value) > 100:
            raise ValueError('At most 100 groups may be resolved at once')
        return value


class LeadOptOutRequest(BaseModel):
    reason: Optional[str] = 'manual'
    note: Optional[str] = ''

    @field_validator('reason')
    @classmethod
    def _validate_reason(cls, value):
        value = (value or 'manual').strip().lower()
        if value not in ('manual', 'unsubscribe'):
            raise ValueError('must be manual or unsubscribe')
        return value

    @field_validator('note')
    @classmethod
    def _validate_note(cls, value):
        value = (value or '').strip()
        if len(value) > 500:
            raise ValueError('must be 500 characters or fewer')
        return value


# --- Pain Point Detection ---
PAIN_POINT_CATEGORIES = {
    "unreachable": {
        "label": "Communication Issues",
        "patterns": [
            "can't reach", "can not reach", "cannot reach",
            "never call back", "never called back", "no call back",
            "no answer", "didn't answer", "won't answer",
            "hard to get ahold", "hard to reach", "hard to contact",
            "didn't return my call", "unreachable", "can't get through",
            "never respond", "no response", "didn't respond",
            "voicemail", "goes to voicemail", "straight to voicemail",
            "no one picks up", "nobody answered", "phone just rings",
        ],
        "service": "Auto-Dialer / Answering Service",
        "pitch_angle": "Customers can't reach them - sell phone/communication solutions"
    },
    "slow_response": {
        "label": "Slow Response Time",
        "patterns": [
            "took forever", "took weeks", "took days", "waited weeks",
            "slow to respond", "slow response", "delayed",
            "still waiting", "never showed up", "no show",
            "missed appointment", "kept waiting", "stood me up",
            "late", "showed up late", "hours late", "days late",
        ],
        "service": "CRM / Scheduling Automation",
        "pitch_angle": "Slow response times - sell workflow automation"
    },
    "poor_website": {
        "label": "Website / Online Issues",
        "patterns": [
            "no website", "bad website", "outdated website",
            "couldn't find them online", "hard to find online",
            "website doesn't work", "website is down",
            "couldn't find information", "no online presence",
        ],
        "service": "Website Redesign / SEO / GBP Optimization",
        "pitch_angle": "Poor online presence - sell website & SEO services"
    },
    "scheduling": {
        "label": "Scheduling Difficulties",
        "patterns": [
            "hard to schedule", "hard to book", "couldn't schedule",
            "no online booking", "couldn't book online",
            "no availability", "no openings", "weeks out",
            "booked out", "fully booked", "couldn't get in",
        ],
        "service": "Online Booking System",
        "pitch_angle": "Scheduling is painful - sell booking automation"
    },
    "pricing_issues": {
        "label": "Pricing Transparency",
        "patterns": [
            "overpriced", "expensive", "overcharged",
            "hidden fees", "hidden charges", "surprise charge",
            "price went up", "bait and switch", "quoted one price",
            "charged more than", "way too much", "rip off", "ripoff",
        ],
        "service": "Transparent Quoting Tool / Pricing Page",
        "pitch_angle": "Pricing complaints - sell transparent pricing tools"
    },
    "unprofessional": {
        "label": "Professionalism Concerns",
        "patterns": [
            "unprofessional", "rude", "disrespectful",
            "didn't clean up", "messy", "sloppy work",
            "careless", "didn't care", "lazy",
            "inexperienced", "didn't know what",
        ],
        "service": "Staff Training / Customer Service Platform",
        "pitch_angle": "Professionalism issues - sell training/ops solutions"
    },
    "no_followup": {
        "label": "Lack of Follow-Up",
        "patterns": [
            "no follow up", "never followed up", "didn't follow up",
            "forgot about", "abandoned", "left hanging",
            "didn't check back", "never came back to finish",
            "incomplete work", "half done", "never finished",
        ],
        "service": "Automated Follow-Up / Email Marketing / CRM",
        "pitch_angle": "No follow-up game - sell CRM & automation"
    },
    "reputation": {
        "label": "Reputation Problems",
        "patterns": [
            "wouldn't recommend", "never again", "worst experience",
            "terrible", "horrible", "awful", "scam",
            "don't trust", "dishonest", "lied",
            "filed a complaint", "better business bureau",
        ],
        "service": "Reputation Management / Review Response",
        "pitch_angle": "Severe reputation issues - sell reputation management"
    }
}


# --- Lead Scoring ---
def calculate_lead_score(lead_data):
    score = 0
    reasons = []

    website = lead_data.get('website')
    if not website:
        score += 30
        reasons.append("No website")
    elif website and not str(website).startswith('https'):
        score += 15
        reasons.append("No SSL")

    rating = lead_data.get('rating') or 0
    if rating == 0:
        score += 20
        reasons.append("No rating")
    elif rating < 3.5:
        score += 20
        reasons.append("Low rating")
    elif rating < 4.0:
        score += 10
        reasons.append("Below avg rating")

    reviews = lead_data.get('review_count') or 0
    if reviews == 0:
        score += 20
        reasons.append("No reviews")
    elif reviews < 10:
        score += 15
        reasons.append("Very few reviews")
    elif reviews < 30:
        score += 5
        reasons.append("Few reviews")

    if not lead_data.get('phone'):
        score += 10
        reasons.append("No phone")

    return min(score, 100), reasons


def score_with_review_analysis(lead_data, review_analysis=None):
    """Recompute lead score deterministically, adding any review pain bonus once."""
    score, reasons = calculate_lead_score(lead_data)
    analysis = review_analysis if review_analysis is not None else lead_data.get('review_analysis')
    pain_points = (analysis or {}).get('pain_points') or []
    if pain_points:
        pain_bonus = min(len(pain_points) * 5, 25)
        score = min(score + pain_bonus, 100)
        reasons.append(f"{len(pain_points)} review pain points")
    return score, reasons


def analyze_review_text(reviews_list):
    """Analyze reviews for pain points and service opportunities."""
    pain_points = {}
    sample_quotes = {}
    negative_count = 0

    # Deduplicate reviews by text content
    seen_texts = set()
    unique_reviews = []
    for review in reviews_list:
        text = (review.get("snippet") or review.get("text") or "").strip().lower()
        if text and text not in seen_texts:
            seen_texts.add(text)
            unique_reviews.append(review)

    for review in unique_reviews:
        rating = review.get("rating", 5)
        text = (review.get("snippet") or review.get("text") or "").lower()

        if not text or rating > 3:
            continue

        negative_count += 1

        for category, data in PAIN_POINT_CATEGORIES.items():
            matched = False
            for pattern in data["patterns"]:
                if pattern in text:
                    matched = True
                    break
            if matched:
                if category not in pain_points:
                    pain_points[category] = {
                        "label": data["label"],
                        "service": data["service"],
                        "pitch_angle": data["pitch_angle"],
                        "count": 0,
                    }
                    sample_quotes[category] = []
                pain_points[category]["count"] += 1
                snippet = text[:250] + "..." if len(text) > 250 else text
                if len(sample_quotes[category]) < 2 and snippet not in sample_quotes[category]:
                    sample_quotes[category].append(snippet)

    service_opportunities = []
    for cat, data in pain_points.items():
        service_opportunities.append({
            "category": cat,
            "label": data["label"],
            "service": data["service"],
            "pitch_angle": data["pitch_angle"],
            "mention_count": data["count"],
            "quotes": sample_quotes.get(cat, []),
        })

    service_opportunities.sort(key=lambda x: x["mention_count"], reverse=True)

    return {
        "negative_count": negative_count,
        "pain_points": list(pain_points.keys()),
        "service_opportunities": service_opportunities,
    }


# --- Duplicate Detection ---
def _normalize_duplicate_text(value):
    """Normalize case and whitespace for duplicate comparisons."""
    return " ".join((value or "").split()).lower()


async def find_duplicate(lead_data, current_job_id):
    """Check if a lead already exists in another job. Match by phone or name+address."""
    identity = lead_identity_fields(lead_data)
    phone = identity['phone_normalized']
    name = identity['name_normalized']
    address = identity['address_normalized']
    projection = {"_id": 0, "id": 1, "job_id": 1, "name": 1, "address": 1, "phone": 1}

    if len(phone) >= 7:
        existing = await db.leads.find_one(
            {"phone_normalized": phone, "job_id": {"$ne": current_job_id}},
            projection,
        )
        if not existing:
            # Fallback for any pre-migration document without the normalized field.
            pattern = r'\D*'.join(list(phone))
            existing = await db.leads.find_one(
                {"phone": {"$regex": pattern}, "job_id": {"$ne": current_job_id}},
                projection,
            )
        if existing:
            return existing

    if name and len(address) > 10:
        existing = await db.leads.find_one(
            {
                "name_normalized": name,
                "address_normalized": {"$regex": '^' + re.escape(address[:20])},
                "job_id": {"$ne": current_job_id},
            },
            projection,
        )
        if not existing:
            # Fallback for any pre-migration document without normalized fields.
            # Scan every same-name candidate rather than one arbitrary document:
            # an unrelated business with the same name may sort first.
            name_pattern = r"^\s*" + r"\s+".join(re.escape(part) for part in name.split()) + r"\s*$"
            candidates = db.leads.find(
                {
                    "job_id": {"$ne": current_job_id},
                    "name": {"$regex": name_pattern, "$options": "i"},
                },
                {"_id": 0, "id": 1, "job_id": 1, "name": 1, "address": 1},
            )
            async for candidate in candidates:
                existing_name = _normalize_duplicate_text(candidate.get("name"))
                existing_addr = _normalize_duplicate_text(candidate.get("address"))
                if existing_name == name and address[:20] == existing_addr[:20]:
                    return candidate
        if existing:
            return existing

    return None


# --- Outreach Email Generation ---
def generate_outreach_email(lead):
    """Generate a personalized cold outreach email based on lead's pain points."""
    raw_name = re.sub(r'[\r\n]+', ' ', str(lead.get("name") or "")).strip()
    name = raw_name or "Business Owner"
    safe_name = html.escape(name)
    pain_points = []
    review = lead.get("review_analysis") or {}
    opportunities = review.get("service_opportunities", [])

    if opportunities:
        for opp in opportunities[:3]:
            pain_points.append({
                "label": opp["label"],
                "service": opp["service"],
                "pitch": opp["pitch_angle"],
                "quotes": opp.get("quotes", []),
            })

    score_reasons = lead.get("score_reasons", [])

    # Build personalized subject
    if pain_points:
        subject = f"Quick question about {name}'s online presence"
    elif "No website" in score_reasons:
        subject = f"{name} - are you getting leads online?"
    elif "No SSL" in score_reasons:
        subject = f"Quick security note about {name}'s website"
    else:
        subject = f"Growth opportunity for {name}"

    # Build HTML body
    opening = f"<p>Hi there,</p><p>I was researching <strong>{safe_name}</strong> and noticed a few things that caught my attention:</p>"

    findings = "<ul>"
    if "No website" in score_reasons:
        findings += "<li>You don't appear to have a website yet - that's a huge untapped opportunity for new customers finding you online.</li>"
    if "No SSL" in score_reasons:
        findings += "<li>Your website doesn't have SSL (https) - this can hurt your Google ranking and makes visitors see a 'Not Secure' warning.</li>"
    if "Low rating" in score_reasons or "Below avg rating" in score_reasons:
        findings += "<li>Your Google rating could use a boost - I have strategies that help businesses get more positive reviews.</li>"
    if "Very few reviews" in score_reasons or "No reviews" in score_reasons:
        findings += "<li>You have very few Google reviews - more reviews = more trust = more customers.</li>"

    for pp in pain_points:
        findings += f"<li><strong>{html.escape(str(pp['label']))}</strong>: {html.escape(str(pp['pitch']))}</li>"

    findings += "</ul>"

    if findings == "<ul></ul>":
        findings = "<p>I help local businesses like yours grow their online presence and get more customers through the door.</p>"

    closing = "<p>I'd love to have a quick 10-minute chat about how I can help. Would this week work?</p><p>Best regards</p>"

    body = opening + findings + closing
    return subject, body


def _csv_safe(value):
    """Neutralize spreadsheet formula injection for exported text cells."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


# ========================================================
# PLAYWRIGHT GOOGLE MAPS SCRAPER (Custom, no API keys)
# ========================================================

async def dismiss_consent(page):
    """Dismiss Google consent/cookie dialogs."""
    selectors = [
        'button:has-text("Accept all")',
        'button:has-text("Reject all")',
        'button:has-text("I agree")',
        'form[action*="consent"] button',
    ]
    for sel in selectors:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=2000):
                await btn.click()
                await page.wait_for_timeout(1000)
                return
        except Exception:
            continue


GOOGLE_MAPS_NAV_ATTEMPTS = 3
GOOGLE_MAPS_NAV_TIMEOUT_MS = 30000
GOOGLE_MAPS_READY_TIMEOUT_MS = 15000


async def load_maps_search(
    page,
    search_url,
    max_attempts=GOOGLE_MAPS_NAV_ATTEMPTS,
    timeout_ms=GOOGLE_MAPS_NAV_TIMEOUT_MS,
    ready_timeout_ms=GOOGLE_MAPS_READY_TIMEOUT_MS,
    backoff_ms=2000,
):
    """Open a Google Maps search, retrying slow or failed page loads.

    Google Maps occasionally takes longer than a single navigation timeout or
    returns a transient error page. Retry the search URL with a longer timeout
    and verify that either the results feed or a single place heading rendered
    before handing the page back to the scraper.
    """
    last_error = None
    for attempt in range(1, max_attempts + 1):
        started = time.monotonic()
        try:
            response = await page.goto(
                search_url, wait_until='domcontentloaded', timeout=timeout_ms
            )
            status = getattr(response, 'status', None)
            if status is not None and status >= 400:
                raise RuntimeError(f"Google Maps returned HTTP {status}")

            await dismiss_consent(page)

            try:
                await page.wait_for_selector(
                    '[role="feed"], h1', timeout=ready_timeout_ms
                )
            except Exception as ready_error:
                snippet = ''
                try:
                    snippet = (await page.locator('body').inner_text()).strip()[:200]
                except Exception:
                    pass
                detail = f"Google Maps did not render search results: {ready_error}"
                if snippet:
                    detail += f" (page starts with: {snippet!r})"
                raise RuntimeError(detail) from ready_error

            has_feed = await page.query_selector('[role="feed"]') is not None
            elapsed = time.monotonic() - started
            logger.info(
                f"Google Maps search loaded on attempt {attempt} in {elapsed:.1f}s "
                f"(feed={has_feed}): {search_url}"
            )
            return {
                'attempts': attempt,
                'has_feed': has_feed,
                'elapsed_seconds': round(elapsed, 2),
            }
        except Exception as e:
            last_error = e
            elapsed = time.monotonic() - started
            logger.warning(
                f"Google Maps search attempt {attempt}/{max_attempts} failed after "
                f"{elapsed:.1f}s: {type(e).__name__}: {e}"
            )
            if attempt < max_attempts:
                await page.wait_for_timeout(backoff_ms * attempt)

    raise RuntimeError(
        f"Google Maps search failed after {max_attempts} attempts "
        f"({type(last_error).__name__}): {last_error}"
    ) from last_error


async def scroll_feed(page, max_scrolls=12):
    """Scroll the results feed through the full budget.

    Google Maps often pauses loading for one or more scrolls and then resumes
    later, so an early stop based on "no new cards this scroll" can leave the
    result set truncated. Keep scrolling until the budget is spent or the feed
    itself disappears.
    """
    scrolls_done = 0
    for _ in range(max_scrolls):
        try:
            scrolled = await page.evaluate('''
                () => {
                    const feed = document.querySelector('[role="feed"]');
                    if (!feed) return false;
                    feed.scrollBy(0, 3000);
                    return true;
                }
            ''')
            if not scrolled:
                break
            scrolls_done += 1
            await page.wait_for_timeout(2000)
        except Exception:
            break
    return scrolls_done


async def extract_feed_listings(page):
    """Extract listing names and URLs from the Google Maps feed."""
    return await page.evaluate('''
        () => {
            const feed = document.querySelector('[role="feed"]');
            if (!feed) return [];
            const anchors = feed.querySelectorAll('a[href*="/maps/place/"]');
            const seen = new Set();
            const results = [];
            for (const a of anchors) {
                const href = a.href;
                if (seen.has(href)) continue;
                seen.add(href);
                results.push({
                    name: a.getAttribute('aria-label') || '',
                    href: href,
                });
            }
            return results;
        }
    ''')


async def extract_place_details(page):
    """Extract business details from a Google Maps place page."""
    return await page.evaluate('''
        () => {
            const r = { name: '', address: '', phone: '', website: '', rating: null, review_count: null };

            // Name
            const h1 = document.querySelector('h1');
            r.name = h1 ? h1.textContent.trim() : '';

            // Rating
            const imgs = document.querySelectorAll('[role="img"]');
            for (const img of imgs) {
                const label = img.getAttribute('aria-label') || '';
                const m = label.match(/([\\.\\d]+)\\s*star/i);
                if (m) { r.rating = parseFloat(m[1]); break; }
            }

            // Review count
            const btns = document.querySelectorAll('button');
            for (const btn of btns) {
                const txt = btn.textContent || '';
                const m = txt.match(/([\\d,]+)\\s*review/i);
                if (m) { r.review_count = parseInt(m[1].replace(/,/g, '')); break; }
            }

            // Address
            const addrBtn = document.querySelector('button[data-item-id="address"]');
            if (addrBtn) {
                r.address = (addrBtn.getAttribute('aria-label') || '').replace(/^Address:\\s*/i, '');
            }

            // Phone
            const phoneBtn = document.querySelector('button[data-item-id*="phone"]');
            if (phoneBtn) {
                r.phone = (phoneBtn.getAttribute('aria-label') || '').replace(/^Phone:\\s*/i, '');
            }

            // Website
            const webLink = document.querySelector('a[data-item-id="authority"]');
            if (webLink) {
                r.website = webLink.href || '';
            }

            return r;
        }
    ''')


async def wait_for_place_details(page, timeout_ms=10000):
    """Poll a Google Maps place page until its core details have hydrated."""
    deadline = time.monotonic() + timeout_ms / 1000
    details = await extract_place_details(page)
    while time.monotonic() < deadline:
        has_core = details.get('name') and (
            details.get('address') or details.get('phone') or details.get('website')
        )
        if has_core:
            return details
        await page.wait_for_timeout(500)
        details = await extract_place_details(page)
    return details


async def load_place_details(page, listing, max_attempts=3):
    """Visit one listing and extract its details, retrying transient failures."""
    href = listing.get('href', '')
    if not href:
        raise ValueError("Listing has no place URL")

    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = await page.goto(href, wait_until='domcontentloaded', timeout=25000)
            if response and response.status >= 400:
                raise RuntimeError(f"Google Maps returned HTTP {response.status}")
            details = await wait_for_place_details(page)
            if details.get('name'):
                return details
            last_error = "place details did not render"
        except Exception as e:
            last_error = e

        logger.warning(
            f"Attempt {attempt}/{max_attempts} failed for listing "
            f"'{listing.get('name', '')}': {last_error}"
        )
        if attempt < max_attempts:
            await page.wait_for_timeout(2000 * attempt)

    raise RuntimeError(
        f"Failed to load place details after {max_attempts} attempts: {last_error}"
    )


async def extract_reviews_from_page(page):
    """Extract reviews from a Google Maps place page."""
    # Click Reviews tab
    try:
        tabs = await page.locator('button[role="tab"]').all()
        for tab in tabs:
            text = await tab.text_content()
            if text and 'review' in text.lower():
                await tab.click()
                await page.wait_for_timeout(2000)
                break
    except Exception:
        pass

    # Scroll reviews feed
    for _ in range(3):
        await page.evaluate('''
            () => {
                const panels = document.querySelectorAll('.m6QErb.DxyBCb, [role="feed"]');
                for (const p of panels) { p.scrollBy(0, 2000); }
            }
        ''')
        await page.wait_for_timeout(1000)

    # Expand truncated reviews
    try:
        await page.evaluate('''
            () => {
                const btns = document.querySelectorAll('button[aria-label="See more"], button.w8nwRe');
                btns.forEach(b => b.click());
            }
        ''')
        await page.wait_for_timeout(500)
    except Exception:
        pass

    # Extract review data
    return await page.evaluate('''
        () => {
            const reviews = [];
            const els = document.querySelectorAll('[data-review-id]');
            for (const el of Array.from(els).slice(0, 25)) {
                let rating = 5;
                const imgEl = el.querySelector('[role="img"]');
                if (imgEl) {
                    const label = imgEl.getAttribute('aria-label') || '';
                    const m = label.match(/(\\d)/);
                    if (m) rating = parseInt(m[1]);
                }

                let text = '';
                const textEl = el.querySelector('.wiI7pd, .MyEned, [class*="review-full-text"]');
                if (textEl) text = textEl.textContent.trim();

                if (text) reviews.push({ rating, text });
            }
            return reviews;
        }
    ''')


# --- Secondary Source Enrichment ---
SKIP_DOMAINS = [
    'google.com', 'google.', 'gstatic.com', 'googleapis.com',
    'youtube.com', 'facebook.com', 'twitter.com', 'instagram.com',
    'linkedin.com', 'yelp.com', 'angi.com', 'bbb.org', 'mapquest.com',
    'yellowpages.com', 'whitepages.com', 'manta.com', 'thumbtack.com',
    'homeadvisor.com', 'angieslist.com', 'nextdoor.com', 'tripadvisor.com',
    'reddit.com', 'wikipedia.org', 'amazon.com', 'apple.com',
]


async def enrich_lead_from_google_search(page, name, location):
    """Search Google for a business to find missing phone/website/email."""
    enriched = {"phone": "", "website": "", "email": "", "rating": None, "review_count": None}

    try:
        query = f"{name} {location}"
        search_url = f"https://www.google.com/search?q={quote(query)}"
        await page.goto(search_url, wait_until='domcontentloaded')
        await page.wait_for_timeout(2500)

        skip_str = json.dumps(SKIP_DOMAINS)

        enriched = await page.evaluate(f'''
            () => {{
                const r = {{ phone: '', website: '', email: '', rating: null, review_count: null }};
                const skipDomains = {skip_str};
                const bodyText = document.body.innerText || '';

                // === WEBSITE ===
                // Strategy 1: Knowledge Panel "Website" button/link
                const allLinks = document.querySelectorAll('a[href]');
                for (const link of allLinks) {{
                    const text = (link.textContent || '').toLowerCase().trim();
                    const href = link.href || '';
                    if (text === 'website' && href.startsWith('http')) {{
                        r.website = href;
                        break;
                    }}
                }}

                // Strategy 2: First organic search result URL (most reliable)
                if (!r.website) {{
                    // Google wraps organic results in <a> tags with data-ved attribute
                    const organicLinks = document.querySelectorAll('#search a[href][data-ved], #rso a[href]');
                    for (const link of organicLinks) {{
                        const href = link.href || '';
                        if (!href.startsWith('http')) continue;
                        const dominated = skipDomains.some(d => href.includes(d));
                        if (!dominated && !href.includes('/search?') && !href.includes('/maps/')) {{
                            r.website = href;
                            break;
                        }}
                    }}
                }}

                // Strategy 3: Any link in the page that looks like a business website
                if (!r.website) {{
                    for (const link of allLinks) {{
                        const href = link.href || '';
                        if (!href.startsWith('http')) continue;
                        const dominated = skipDomains.some(d => href.includes(d));
                        if (!dominated && !href.includes('google') && !href.includes('/search') && !href.includes('/maps/')) {{
                            // Check if the link text or parent contains business-related content
                            const parentText = (link.closest('div') || {{}}).textContent || '';
                            if (parentText.length < 500) {{
                                r.website = href;
                                break;
                            }}
                        }}
                    }}
                }}

                // === PHONE ===
                // Check entire page text for phone patterns
                const phonePatterns = [
                    /\\(\\d{{3}}\\)\\s*\\d{{3}}[-.\\s]?\\d{{4}}/,
                    /\\d{{3}}[-.\\s]\\d{{3}}[-.\\s]\\d{{4}}/,
                ];
                for (const pattern of phonePatterns) {{
                    const m = bodyText.match(pattern);
                    if (m) {{ r.phone = m[0]; break; }}
                }}

                // === EMAIL ===
                const emailMatch = bodyText.match(/[a-zA-Z0-9._%+\\-]+@[a-zA-Z0-9.\\-]+\\.[a-zA-Z]{{2,}}/);
                if (emailMatch) {{
                    const email = emailMatch[0].toLowerCase();
                    const junk = ['example.com', 'google.com', 'sentry', 'wixpress', 'schema.org'];
                    if (!junk.some(j => email.includes(j))) {{
                        r.email = email;
                    }}
                }}

                // === RATING ===
                const ratingEls = document.querySelectorAll('[role="img"]');
                for (const el of ratingEls) {{
                    const label = el.getAttribute('aria-label') || '';
                    const m = label.match(/([\\.\\d]+).*(?:out of|star)/i);
                    if (m) {{ r.rating = parseFloat(m[1]); break; }}
                }}

                // === REVIEW COUNT ===
                const spans = document.querySelectorAll('span, a');
                for (const span of spans) {{
                    const t = span.textContent || '';
                    const m = t.match(/([\\d,]+)\\s*(?:review|Google review)/i);
                    if (m) {{ r.review_count = parseInt(m[1].replace(/,/g, '')); break; }}
                }}

                return r;
            }}
        ''')
    except Exception as e:
        logger.warning(f"Enrichment search failed for {name}: {e}")

    return enriched


async def extract_listing_result(page, listing, location):
    """Load a listing's detail page and optionally enrich missing contact info.

    Enrichment is best-effort: a failed secondary Google search should not
    discard details that were already read successfully from the place page.
    """
    details = await load_place_details(page, listing)
    result = {
        'name': details.get('name') or listing.get('name', 'Unknown'),
        'address': details.get('address', ''),
        'phone': details.get('phone', ''),
        'website': details.get('website', ''),
        'rating': details.get('rating'),
        'review_count': details.get('review_count'),
        'place_url': listing.get('href', ''),
    }

    if not result['phone'] or not result['website']:
        try:
            enriched = await enrich_lead_from_google_search(
                page, result['name'], location
            )
        except Exception as enrich_error:
            logger.warning(
                f"Enrichment failed for '{result['name']}': {enrich_error}"
            )
            enriched = {}
        if not result['phone'] and enriched.get('phone'):
            result['phone'] = enriched['phone']
        if not result['website'] and enriched.get('website'):
            result['website'] = enriched['website']
        if not result['rating'] and enriched.get('rating'):
            result['rating'] = enriched['rating']
        if not result['review_count'] and enriched.get('review_count'):
            result['review_count'] = enriched['review_count']

    return result


# ========================================================
# OWNER INVESTIGATION / SKIP TRACING
# ========================================================
#
# Owner lookup is intentionally fast and evidence-first:
#   * Business websites are fetched directly with httpx (no browser), the
#     homepage is scanned for about/team/story/contact links, and up to four
#     additional same-site pages are fetched concurrently.
#   * Candidates come from explicit statements ("Owner Jane Doe",
#     "Jane Doe - Owner", "founded by ..."), JSON-LD, and — as a clearly
#     labelled low-confidence fallback — a personal-looking email local part.
#   * Public registries are only used where they are reachable without
#     CAPTCHA/Turnstile. Washington SOS, WA DOR and general search engines
#     currently gate automated access, so those sources are reported as
#     unavailable instead of silently pretending a lookup happened.
#   * Every lead gets its own owner_info status/evidence; the scrape job's
#     status/progress fields are never touched.

COMMON_EMAIL_PROVIDERS = {
    'gmail.com', 'yahoo.com', 'hotmail.com', 'outlook.com', 'aol.com', 'icloud.com',
    'me.com', 'live.com', 'msn.com', 'comcast.net', 'protonmail.com', 'ymail.com',
}
SOCIAL_OR_DIRECTORY_HOSTS = (
    'facebook.com', 'instagram.com', 'linkedin.com', 'twitter.com', 'x.com', 'youtube.com',
    'tiktok.com', 'yelp.com', 'google.com', 'goo.gl', 'nextdoor.com', 'pinterest.com',
    'birdeye.com', 'mapquest.com', 'yellowpages.com', 'bbb.org', 'thumbtack.com', 'angi.com',
    'homeadvisor.com', 'houzz.com', 'alignable.com', 'bizapedia.com', 'manta.com',
)
OWNER_FETCH_TIMEOUT = float(os.environ.get('LEADHUNTER_OWNER_FETCH_TIMEOUT', '7'))
OWNER_LEAD_TIMEOUT = float(os.environ.get('LEADHUNTER_OWNER_LEAD_TIMEOUT', '25'))
OWNER_CONCURRENCY = max(1, int(os.environ.get('LEADHUNTER_OWNER_CONCURRENCY', '6')))
OWNER_MAX_PAGES = 5
OWNER_HEARTBEAT_STALE_SECONDS = 300
OWNER_HTTP_HEADERS = {
    'User-Agent': USER_AGENT,
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
}

NAME_PARTICLES = {'de', 'van', 'von', 'la', 'le', 'del', 'di', 'da', 'der', 'den', 'bin', 'al'}

# Words that commonly appear next to "owner"/"founded by" but are never a
# person's name. Kept deliberately focused on business/location/service words
# (common surnames such as Price, Hill, Lake, Wood, Park are intentionally not
# included).
PERSON_NAME_STOPWORDS = set("""
mountain home homes house houses property properties light lights lighting commercial
residential industrial spokane seattle tacoma boise idaho washington coeur alene valley
city cities north south east west northern southern eastern western greater american
pacific inland northwest northeast southwest southeast national international local
regional county state area downtown gutter gutters roofing roof roofs construction
remodeling exterior exteriors cleaning cleaners cleaner window windows pressure washing
service services company companies llc inc corp corporation ltd group partners partner
solutions systems specialists specialist expert experts pro pros best top premier elite
advanced extreme rapid flow clean king legendary heritage legacy eagle wood dalmatian
bling radiant serene custom built metals united owned operated established since years
year experience experienced licensed insured bonded free estimate estimates quote quotes
call today contact about page site website menu skip content privacy policy terms
conditions rights reserved copyright sitemap login search read more learn view all get
your you we are is of to in for with by on at from as an a or that this it be has have
was were will can not but if so up out into over under after before between through
during without within along across behind beyond near around among against upon off down
again further then once here there when where why how what which who whom whose each
every both few most other some such no nor only own same than too very just now also
even still yet already however therefore because while although though until unless
whether either neither much many less least well good great high low long short big
small large little right left next last new old young early late hard easy fast slow sure
true real full open close closed public private global special standard premium basic
simple modern classic original unique perfect complete total whole entire single
multiple various several certain available possible necessary important different
similar common popular famous known called named based located serving served serves
provide provides provided providing offer offers offered offering help helps helped
helping make makes made making take takes took taking give gives gave giving find finds
found finding keep keeps kept keeping work works worked working look looks looked
looking need needs needed want wants wanted like likes liked love loves loved use uses
used using start starts started starting begin begins began beginning continue continues
continued continuing grow grows grew growing grown build builds building create creates
created creating design designs designed designing install installs installed
installing installation repair repairs repaired repairing replace replaces replaced
replacing replacement cleans cleaned maintain maintains maintained maintaining
maintenance protect protects protected protecting protection improve improves improved
improving improvement improvements transform transforms transformed transforming
enhance enhances enhanced enhancing beautify beautifies beautified beautifying upgrade
upgrades upgraded upgrading renovate renovates renovated renovating renovation
renovations restore restores restored restoring restoration trust trusted trusts rely
relies relied relying recommend recommends recommended recommending choose chooses chose
choosing calls called calling contacts contacted contacting visit visits visited
visiting schedule schedules scheduled scheduling book books booked booking request
requests requested requesting gets got getting send sends sent sending receive receives
received receiving answer answers answered answering respond responds responded
responding response responses review reviews reviewed reviewing rate rates rated rating
ratings star stars five four three two one zero ten hundred thousand million billion
percent plus etc vs via per non pre post sub super ultra hyper micro macro multi semi
auto self eco bio geo friendly green blue red black white gray grey silver gold golden
brown orange yellow purple pink clear bright fresh cool warm hot cold dry wet soft
strong solid safe secure smart wise sharp smooth sleek fine nice neat tidy pure quick
swift speed speedy instant immediate prompt timely reliable dependable trustworthy honest
fair reasonable affordable competitive skilled qualified certified guaranteed warranty
warranties obligation cost price prices pricing fee fees pay payment payments financing
loan loans credit card cash check money save savings deal deals discount discounts sale
sales specials promotion promotions coupon coupons bonus reward rewards points club
membership member members plan plans package packages bundle bundles kit kits set sets
part parts piece pieces item items product products brand brands model models style
styles type types kind kinds form forms size sizes color colors colour colours finish
finishes material materials metal metals steel aluminum aluminium copper vinyl wooden
plastic rubber glass ceramic stone brick concrete cement asphalt shingle shingles tile
tiles downspout downspouts seamless box half round kstyle leaf guard guards leafguard
helmet screen screens mesh filter filters wash power door doors siding trim fascia soffit
eaves trough troughs spout spouts drain drains drainage water rain snow ice storm wind
hail fire smoke mold mildew moss algae dirt debris dust grime stain stains rust rot
damage leak leaks leaking clog clogs clogged overflow foundation basement attic crawl
crawlspace insulation vent vents ventilation energy efficiency solar panel panels
electrical plumbing hvac heating cooling air conditioning furnace heater pump pumps pipe
pipes sewer toilet sink shower bath bathroom kitchen room rooms floor floors flooring
carpet hardwood laminate ceiling ceilings wall walls paint painting staining drywall
plaster stucco masonry fence fences deck decks patio patios porch porches garage garages
shed sheds pool pools spa spas lawn lawns yard yards garden gardens landscape landscaping
tree trees shrub shrubs bush bushes grass sod mulch irrigation sprinkler sprinklers mow
mowing trimming prune pruning hedge hedges weed weeds pest pests termite termites rodent
rodents insect insects wildlife animal animals bird birds bat bats bee bees wasp wasps
hornet hornets ant ants spider spiders mosquito mosquitoes tick ticks flea fleas roach
roaches cockroach cockroaches bedbug bedbugs mouse mice rat rats squirrel squirrels
raccoon raccoons skunk skunks opossum possum mole moles gopher gophers vole voles snake
snakes dead remove removal control exterminator exterminating fumigation trapping
repellent barrier seal sealing exclusion sanitation disinfect disinfection sanitize
sanitizing deodorize deodorizing odor odors smell smells bacteria virus germ germs
allergen allergens mite mites dander pollen quality test testing inspect inspection
inspections inspector evaluate evaluation estimator consult consultation consulting
consultant advisor advisory agent agents agency broker brokers realtor realtors real
estate building buildings office offices retail store stores shop shops warehouse
warehouses facility facilities plant plants factory factories mill mills site sites
location locations region regions counties town towns village villages neighborhood
neighborhoods community communities states nation country countries world worldwide
locals nearby surrounding metro metropolitan urban suburban rural central upper lower
inner outer midtown uptown atlantic midwest summit canyon canyons stream streams creek
creeks pond ponds bay bays beach beaches coast coastal island islands meadow meadows
plain plains desert prairie trail trails road roads street streets avenue boulevard
highway drive court place loop circle square plaza center centers centre mall market
markets station stations port ports airport airports bridge bridges tunnel tunnels dam
dams gas oil electric electricity utility utilities telecom cable internet phone mobile
wireless network networks data cloud software hardware computer computers tech technology
technologies digital online web app apps media marketing advertising branding creative
studio studios firm firms corporation corporations incorporated limited partnership
associates associate groups holdings holding enterprises enterprise ventures venture
solution system servicing specialty specialties professionals masters gurus ninjas
heroes champions leaders teams crews staff employees employee workers worker contractors
contractor contracting builders builder remodelers remodeler installers installer
installations repairs restorations constructions developers developer development
engineering engineers engineer architects architect architecture surveyors surveyor
inspectors appraisers appraiser consultants managers manager management directors
director owners owner founders founder presidents president ceos ceo principals principal
proprietors proprietor operators operator support info information contacts admin
administrator administration reception front desk customer customers client clients guest
guests visitor visitors user users people person persons someone anyone everyone nobody
somebody anybody everybody something anything everything nothing somewhere anywhere
everywhere nowhere somehow anyhow whatever whenever wherever whoever whichever whomever
myself yourself himself herself itself ourselves yourselves themselves these those whilst
till above below throughout toward towards inside outside beside besides beneath
underneath onto versus yet else moreover furthermore nevertheless nonetheless otherwise
meanwhile indeed instead either neither plenty enough certainly surely probably possibly
perhaps maybe actually really truly simply often sometimes usually normally generally
typically rarely seldom never ever twice later earlier tomorrow yesterday tonight
currently recently lately finally eventually initially originally previously formerly
newly freshly quickly rapidly slowly carefully safely easily directly exactly properly
correctly successfully effectively efficiently professionally affordably reliably
honestly fairly kindly warmly proudly happily gladly willingly freely fully highly deeply
greatly strongly clearly obviously apparently seemingly likely unlikely definitely
absolutely completely totally entirely wholly partly partially mostly mainly primarily
chiefly especially particularly specifically broadly narrowly locally nationally
internationally globally regionally statewide countywide citywide nationwide widespread
far close closer closest nearest farther farthest furthest away back forward ahead
upstairs downstairs indoors outdoors
""".split())

NAME_TOKEN = r"(?:[A-Z][a-zA-Z'’-]+|(?:de|van|von|la|le|del|di|da)[A-Z][a-zA-Z'’-]+)"
NAME2 = rf"{NAME_TOKEN}(?:\s+[A-Z]\.)?\s+{NAME_TOKEN}"
NAME2_3 = rf"{NAME2}(?:\s+{NAME_TOKEN})?"
TITLE_GROUP = r"(?i:Co-?Owner|Owner|Co-?Founder|Founder|President|CEO|Principal|Proprietor|Managing Partner|Managing Member)"
EXTRA_ROLE_GROUP = r"(?i:Estimator|Operator|Manager|Director|Partner|Owner|Founder|President|CEO|Principal|Proprietor)"

TAKEOVER_RE = re.compile(
    rf"\b({NAME2})\s+(?i:is\s+taking\s+over|has\s+taken\s+over|took\s+over)\s+"
    rf"(?i:ownership|the\s+business|the\s+company)\b"
)
TITLE_BEFORE_RE = re.compile(
    rf"\b({TITLE_GROUP})"
    rf"(?:\s*(?:&|/|,|\band\b)\s*{EXTRA_ROLE_GROUP}){{0,2}}"
    rf"(?:\s+(?i:is|was))?\s*[:,]?\s+({NAME2})\b"
)
NAME_BEFORE_TITLE_RE = re.compile(
    rf"\b({NAME2})\s*(?:[-–—,|:(]\s*|\s+)({TITLE_GROUP})\b"
)
FOUNDED_BY_RE = re.compile(
    rf"\b(?i:founded|formed|established|started|owned|operated|run|launched|created)\s+"
    rf"(?i:by)\s+([^.;!?\n]{{3,90}})"
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
JUNK_EMAIL_PARTS = (
    'example.', 'domain.', 'email.com', 'yourdomain', 'sentry', 'wixpress', 'wix.com',
    'no-reply', 'noreply', 'donotreply', 'do-not-reply', 'privacy@', 'abuse@',
    'postmaster@', 'webmaster@', 'support@wix', 'u003', '@2x', 'wordpress',
)
JUNK_EMAIL_SUFFIXES = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.css', '.js')
COMMON_FIRST_NAMES = {
    'aaron', 'adam', 'alan', 'albert', 'alex', 'alexander', 'amanda', 'amy', 'andrea',
    'andrew', 'angela', 'ann', 'anna', 'anne', 'anthony', 'arthur', 'ashley', 'barbara',
    'ben', 'benjamin', 'betty', 'beverly', 'bill', 'billy', 'bob', 'bobby', 'brad',
    'bradley', 'brandon', 'brenda', 'brian', 'bruce', 'bryan', 'caleb', 'carl', 'carol',
    'caroline', 'catherine', 'charles', 'charlie', 'cheryl', 'chris', 'christopher',
    'cindy', 'claire', 'cody', 'colin', 'connie', 'craig', 'crystal', 'curtis', 'cynthia',
    'dan', 'daniel', 'danielle', 'danny', 'dave', 'david', 'dawn', 'dean', 'deborah',
    'debra', 'dennis', 'diana', 'diane', 'don', 'donald', 'donna', 'doris', 'doug',
    'douglas', 'dustin', 'dylan', 'edward', 'elizabeth', 'ellen', 'emily', 'eric', 'erica',
    'erin', 'ethan', 'eugene', 'evelyn', 'frank', 'fred', 'gary', 'george', 'gerald',
    'gloria', 'grace', 'greg', 'gregory', 'hannah', 'harold', 'heather', 'helen', 'henry',
    'holly', 'howard', 'ian', 'jack', 'jackie', 'jacob', 'jacqueline', 'james', 'jamie',
    'jane', 'janet', 'janice', 'jared', 'jason', 'jean', 'jeff', 'jeffrey', 'jenna',
    'jennifer', 'jenny', 'jeremy', 'jerry', 'jesse', 'jessica', 'jill', 'jim', 'jimmy',
    'joan', 'joann', 'joe', 'joel', 'john', 'johnny', 'jon', 'jonathan', 'jordan', 'jose',
    'joseph', 'josh', 'joshua', 'joyce', 'juan', 'judith', 'judy', 'julia', 'julie',
    'justin', 'karen', 'kate', 'katherine', 'kathleen', 'kathy', 'katie', 'keith', 'kelly',
    'ken', 'kenneth', 'kevin', 'kim', 'kimberly', 'kirk', 'kris', 'kristen', 'kyle',
    'larry', 'laura', 'lauren', 'lee', 'leo', 'linda', 'lisa', 'lori', 'louis', 'lucas',
    'luke', 'lynn', 'madison', 'margaret', 'maria', 'marie', 'marilyn', 'mark', 'martha',
    'martin', 'mary', 'matt', 'matthew', 'maureen', 'megan', 'melissa', 'michael',
    'michelle', 'mike', 'monica', 'morgan', 'nancy', 'natalie', 'nathan', 'neil',
    'nicholas', 'nick', 'nicole', 'norma', 'olivia', 'pam', 'pamela', 'pat', 'patricia',
    'patrick', 'patty', 'paul', 'paula', 'peggy', 'pete', 'peter', 'phil', 'philip',
    'rachel', 'ralph', 'randy', 'ray', 'rebecca', 'regina', 'richard', 'rick', 'ricky',
    'rob', 'robert', 'roberta', 'robin', 'rodney', 'roger', 'ronald', 'rose', 'ross',
    'roy', 'russell', 'ruth', 'ryan', 'sam', 'samantha', 'samuel', 'sandra', 'sara',
    'sarah', 'scott', 'sean', 'shane', 'shannon', 'sharon', 'shawn', 'sheila', 'shirley',
    'simon', 'stacy', 'stanley', 'stephanie', 'stephen', 'steve', 'steven', 'stuart',
    'susan', 'suzanne', 'sylvia', 'tammy', 'tanya', 'ted', 'teresa', 'terry', 'theresa',
    'thomas', 'tim', 'timothy', 'tina', 'todd', 'tom', 'tommy', 'tony', 'tracy', 'travis',
    'trevor', 'tyler', 'valerie', 'vanessa', 'veronica', 'victor', 'victoria', 'vincent',
    'virginia', 'walter', 'wanda', 'warren', 'wayne', 'wendy', 'wesley', 'william',
    'willie', 'zachary',
}


def generate_email_patterns(first_name, last_name, domain):
    """Generate likely business email addresses from owner name + domain."""
    if not first_name or not domain:
        return []
    domain = (domain or '').strip().lower().replace('www.', '')
    if not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', domain):
        return []
    if domain in COMMON_EMAIL_PROVIDERS or _is_directory_host(domain):
        return []
    fn = re.sub(r'[^a-z]', '', first_name.lower().strip())
    ln = re.sub(r'[^a-z]', '', (last_name or '').lower().strip())
    if not fn:
        return []
    patterns = [
        f"{fn}@{domain}",
        f"{fn[0]}{ln}@{domain}" if ln else None,
        f"{fn}.{ln}@{domain}" if ln else None,
        f"{fn}{ln}@{domain}" if ln else None,
        f"{fn[0]}.{ln}@{domain}" if ln else None,
        f"{fn}_{ln}@{domain}" if ln else None,
    ]
    return [p for p in patterns if p]


def _clean_person_name(raw):
    text = re.sub(r'\s+', ' ', str(raw or '')).strip()
    text = text.strip(' \t\n\r,;:.-–—|()[]"\'')
    text = re.sub(r'^(?:Mr|Mrs|Ms|Miss|Dr)\.?\s+', '', text, flags=re.I)
    return text.strip()


def looks_like_real_name(name_str, business_name="", location=""):
    """Validate that a string looks like a person's name, not a business or place."""
    if not name_str or not isinstance(name_str, str):
        return False
    cleaned = _clean_person_name(name_str)
    if not cleaned or len(cleaned) < 4 or len(cleaned) > 60:
        return False
    if any(ch.isdigit() for ch in cleaned) or '@' in cleaned or '/' in cleaned:
        return False
    parts = cleaned.split()
    if len(parts) < 2 or len(parts) > 4:
        return False
    for part in parts:
        low = part.casefold().strip(".'’-")
        if low in PERSON_NAME_STOPWORDS:
            return False
        if len(low) < 2:
            return False
        if not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ'’.-]+", part):
            return False
        if not part[0].isupper() and low not in NAME_PARTICLES:
            return False

    # Reject tokens that are simply lifted from the business name or location.
    # Common first names are exempt so "Steve's Const LLC" does not block "Steve Smith".
    blocked = set()
    for source in (business_name, location):
        for token in re.findall(r"[A-Za-z]+", (source or '').lower()):
            if len(token) >= 3 and token not in COMMON_FIRST_NAMES:
                blocked.add(token)
    if any(part.casefold().strip(".'’-") in blocked for part in parts):
        return False
    return True


def _normalize_owner_title(raw):
    text = re.sub(r'\s+', ' ', str(raw or '')).strip()
    low = text.lower()
    if 'co-owner' in low or 'coowner' in low:
        return 'Co-Owner'
    if 'owner' in low:
        return 'Owner'
    if 'co-founder' in low or 'cofounder' in low:
        return 'Co-Founder'
    if 'founder' in low:
        return 'Founder'
    if 'president' in low:
        return 'President'
    if low in ('ceo', 'chief executive officer'):
        return 'CEO'
    if 'principal' in low:
        return 'Principal'
    if 'proprietor' in low:
        return 'Proprietor'
    if 'managing partner' in low:
        return 'Managing Partner'
    if 'managing member' in low:
        return 'Managing Member'
    return text.title()


def _confidence_for_score(score):
    if score >= 85:
        return 'high'
    if score >= 60:
        return 'medium'
    return 'low'


def infer_name_from_email_local(local, business_name="", location=""):
    """Infer a possible owner name from an email local part.

    Handles kyle.davis, kyle_davis, kyle-davis, kyle1960davis, kyledavis1960
    (using a list of common first names for the concatenated form). Only
    returns a name when the result passes the same validation as explicit names.
    """
    raw = (local or '').strip().lower().split('+')[0]
    raw = re.sub(r'\d+', '', raw)
    if not raw:
        return ''
    parts = [p for p in re.split(r'[._\-]+', raw) if p]
    candidates = []
    if len(parts) >= 2:
        first, last = parts[0], parts[-1]
        if len(first) >= 2 and len(last) >= 2:
            candidates.append(f"{first.title()} {last.title()}")
    elif len(parts) == 1:
        token = parts[0]
        for first in sorted(COMMON_FIRST_NAMES, key=len, reverse=True):
            if token.startswith(first):
                rest = token[len(first):]
                if len(rest) >= 3 and rest.isalpha():
                    candidates.append(f"{first.title()} {rest.title()}")
                break
    for candidate in candidates:
        if looks_like_real_name(candidate, business_name, location):
            return candidate
    return ''


def _is_directory_host(host):
    host = (host or '').lower().strip().strip('.')
    return any(host == d or host.endswith('.' + d) for d in SOCIAL_OR_DIRECTORY_HOSTS)


def _normalize_website_url(website):
    url = (website or '').strip()
    if not url:
        return ''
    if url.startswith('//'):
        url = 'https:' + url
    elif not re.match(r'^https?://', url, re.I):
        url = 'http://' + url
    return url


def _evidence_snippet(text, start, end, radius=110):
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    snippet = re.sub(r'\s+', ' ', text[left:right]).strip()
    if left > 0:
        snippet = '…' + snippet
    if right < len(text):
        snippet = snippet + '…'
    return snippet[:320]


def _discover_owner_links(base_url, soup, limit=4):
    """Find same-site about/team/story/contact links, best matches first."""
    base_host = urlparse(base_url).netloc.lower().replace('www.', '')
    keywords = (
        'about', 'team', 'our-story', 'our_story', 'story', 'meet', 'owner', 'who-we-are',
        'who_we_are', 'our-company', 'our_company', 'leadership', 'staff', 'people', 'history',
    )
    scored = {}
    for anchor in soup.find_all('a', href=True):
        href = urljoin(base_url, anchor['href']).split('#')[0].strip()
        parsed = urlparse(href)
        if parsed.scheme not in ('http', 'https'):
            continue
        if parsed.netloc.lower().replace('www.', '') != base_host:
            continue
        haystack = ((parsed.path or '') + ' ' + re.sub(r'\s+', ' ', anchor.get_text(' ', strip=True))).lower()
        score = 0
        for idx, keyword in enumerate(keywords):
            if keyword in haystack:
                score = max(score, 100 - idx * 4)
                break
        if 'contact' in haystack:
            score = max(score, 45)
        if score and href.rstrip('/') != base_url.rstrip('/'):
            scored[href] = max(scored.get(href, 0), score)
    ordered = sorted(scored.items(), key=lambda pair: (-pair[1], pair[0]))
    return [url for url, _ in ordered[:limit]]


def _emails_from_page(text, mailtos):
    found = set()
    for email in EMAIL_RE.findall(text or ''):
        found.add(email.lower().strip('.,;:'))
    for href in mailtos:
        address = unquote(href[7:].split('?')[0]).strip().lower()
        if address:
            found.add(address)
    valid = []
    for email in sorted(found):
        if len(email) > 254 or email.count('@') != 1:
            continue
        local, domain = email.split('@', 1)
        if not local or not domain or '.' not in domain:
            continue
        if len(local) > 40 or any(email.endswith(s) for s in JUNK_EMAIL_SUFFIXES):
            continue
        if any(part in email for part in JUNK_EMAIL_PARTS):
            continue
        valid.append(email)
    return valid


def _analyze_page(html, url):
    """Extract text, emails, JSON-LD candidates and links from one page."""
    soup = BeautifulSoup(html or '', 'html.parser')
    jsonld = _jsonld_candidates(soup, url)
    mailtos = [a['href'] for a in soup.find_all('a', href=True) if str(a['href']).lower().startswith('mailto:')]
    links = _discover_owner_links(url, soup)
    for tag in soup(['script', 'style', 'noscript', 'svg', 'template']):
        tag.decompose()
    text = soup.get_text(' ')
    text = re.sub(r'[ \t\r\f\v]+', ' ', text)
    text = re.sub(r'\n\s*\n+', '\n', text).strip()
    emails = _emails_from_page(text, mailtos)
    return {'url': url, 'text': text, 'emails': emails, 'jsonld': jsonld, 'links': links}


def _jsonld_candidates(soup, url):
    out = []
    for script in soup.find_all('script', attrs={'type': True}):
        if 'ld+json' not in str(script.get('type', '')).lower():
            continue
        raw = script.string or script.get_text() or ''
        try:
            data = json.loads(raw.strip())
        except Exception:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            if '@graph' in node:
                graph = node['@graph']
                stack.extend(graph if isinstance(graph, list) else [graph])
            for key in ('founder', 'owner', 'president', 'ceo'):
                value = node.get(key)
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if isinstance(item, dict) and isinstance(item.get('name'), str):
                        name = _clean_person_name(item['name'])
                        title = {'founder': 'Founder', 'owner': 'Owner', 'president': 'President', 'ceo': 'CEO'}[key]
                        out.append({
                            'name': name,
                            'title': title,
                            'score': 80 if key == 'founder' else 90,
                            'evidence': f"Structured data lists {name} as {key}.",
                            'evidence_url': url,
                            'origin': 'jsonld',
                        })
            if node.get('@type') == 'Person' and isinstance(node.get('name'), str):
                job_title = str(node.get('jobTitle', ''))
                if re.search(r'owner|founder|president|ceo|principal|proprietor', job_title, re.I):
                    name = _clean_person_name(node['name'])
                    out.append({
                        'name': name,
                        'title': _normalize_owner_title(job_title),
                        'score': 90,
                        'evidence': f"Structured data lists {name} as {job_title}.",
                        'evidence_url': url,
                        'origin': 'jsonld',
                    })
    return out


def _names_from_clause(clause):
    """Extract names from text following 'founded by' / 'owned by'."""
    clause = (clause or '').strip()
    names = []
    pair = re.match(rf"^({NAME_TOKEN})\s+(?:and|&)\s+({NAME_TOKEN})\s+({NAME_TOKEN})", clause)
    if pair:
        first_one, first_two, last = pair.groups()
        names.extend([f"{first_one} {last}", f"{first_two} {last}"])
    else:
        for match in re.finditer(rf"\b({NAME2_3})\b", clause):
            names.append(match.group(1))
    return names


def _extract_text_candidates(text, url, business_name="", location=""):
    hits = []

    def collect(name, title, score, start, end, origin='website'):
        hits.append({
            'name': name,
            'title': title,
            'score': score,
            'start': start,
            'end': end,
            'origin': origin,
        })

    for match in TAKEOVER_RE.finditer(text):
        collect(match.group(1), 'Owner', 95, match.start(), match.end())

    for match in TITLE_BEFORE_RE.finditer(text):
        title = _normalize_owner_title(match.group(1))
        score = 92 if 'owner' in title.lower() else 88
        collect(match.group(2), title, score, match.start(), match.end())

    for match in NAME_BEFORE_TITLE_RE.finditer(text):
        title = _normalize_owner_title(match.group(2))
        score = 92 if 'owner' in title.lower() else 88
        collect(match.group(1), title, score, match.start(), match.end())

    for match in FOUNDED_BY_RE.finditer(text):
        for candidate in _names_from_clause(match.group(1)):
            collect(candidate, 'Founder', 72, match.start(), match.end())

    # Preserve the order in which names appear on the page so that a page
    # listing "Joe Blakemore ... Anne Blakemore" keeps Joe as the primary
    # contact. Ties on the same span are resolved by score first.
    hits.sort(key=lambda hit: (hit['start'], -hit['score']))

    out = []
    order = 0
    for hit in hits:
        cleaned = _clean_person_name(hit['name'])
        if not looks_like_real_name(cleaned, business_name, location):
            continue
        out.append({
            'name': cleaned,
            'title': hit['title'],
            'score': hit['score'],
            'evidence': _evidence_snippet(text, hit['start'], hit['end']),
            'evidence_url': url,
            'origin': hit['origin'],
            'order': order,
        })
        order += 1
    return out


def _dedupe_candidates(candidates):
    by_name = {}
    for idx, candidate in enumerate(candidates):
        key = candidate['name'].casefold()
        if key not in by_name:
            candidate = dict(candidate)
            candidate.setdefault('order', idx)
            by_name[key] = candidate
        elif candidate['score'] > by_name[key]['score']:
            previous_order = by_name[key].get('order', idx)
            candidate = dict(candidate)
            candidate['order'] = min(previous_order, candidate.get('order', idx))
            by_name[key] = candidate
    return sorted(by_name.values(), key=lambda item: (-item['score'], item.get('order', 0)))


def _email_matches_owner(email, owner_name):
    local = re.sub(r'[^a-z]', '', (email or '').split('@')[0].lower())
    parts = [re.sub(r'[^a-z]', '', p.lower()) for p in (owner_name or '').split()]
    parts = [p for p in parts if len(p) >= 3]
    if not local or not parts:
        return False
    return all(part in local for part in parts)


def _pick_website_email(emails, website_host):
    if not emails:
        return ''
    host = (website_host or '').lower().replace('www.', '')

    def rank(email):
        domain = email.split('@', 1)[1] if '@' in email else ''
        same_site = 0 if (host and (domain == host or domain.endswith('.' + host))) else 1
        common = 0 if domain in COMMON_EMAIL_PROVIDERS else 1
        return (same_site, common, len(email))

    return sorted(emails, key=rank)[0]


async def _fetch_page(client, url):
    try:
        response = await client.get(url)
    except httpx.TimeoutException:
        return {'ok': False, 'url': url, 'error': 'timed out'}
    except Exception as exc:
        return {'ok': False, 'url': url, 'error': f'{type(exc).__name__}: {str(exc)[:100]}'}
    final_url = str(response.url)
    if response.status_code >= 400:
        return {'ok': False, 'url': final_url, 'error': f'HTTP {response.status_code}'}
    if len(response.content) > 3_000_000:
        return {'ok': False, 'url': final_url, 'error': 'page too large'}
    return {'ok': True, 'url': final_url, 'html': response.text}


async def fetch_owner_website(client, website):
    """Fetch the homepage and up to four likely about/team/contact pages."""
    base = _normalize_website_url(website)
    if not base:
        return {'ok': False, 'skipped': True, 'error': '', 'note': 'No website on lead', 'pages': [], 'notes': []}
    host = urlparse(base).netloc.lower().replace('www.', '')
    if not host:
        return {'ok': False, 'skipped': True, 'error': '', 'note': 'Website URL is invalid', 'pages': [], 'notes': []}
    if _is_directory_host(host):
        return {'ok': False, 'skipped': True, 'error': '', 'note': f'{host} is a directory/social site', 'pages': [], 'notes': []}

    home = await _fetch_page(client, base)
    if not home['ok'] and urlparse(base).path not in ('', '/'):
        # Google Maps often records a deep link (e.g. /contact.html) that later
        # moves or disappears while the site's homepage is still live.
        parsed_base = urlparse(base)
        root_url = f"{parsed_base.scheme}://{parsed_base.netloc}/"
        root = await _fetch_page(client, root_url)
        if root['ok']:
            home = root
            base = str(root.get('url') or root_url)
    if not home['ok']:
        return {'ok': False, 'skipped': False, 'error': home['error'], 'note': '', 'pages': [], 'notes': []}

    home_analysis = _analyze_page(home['html'], home['url'])
    pages = [home_analysis]
    urls = list(home_analysis['links'])
    if len(urls) < 2:
        parsed_home = urlparse(home['url'])
        origin = f"{parsed_home.scheme}://{parsed_home.netloc}"
        for path in ('/about-us', '/about', '/team', '/our-team'):
            candidate = origin + path
            if candidate not in urls and candidate.rstrip('/') != home['url'].rstrip('/'):
                urls.append(candidate)
            if len(urls) >= 4:
                break
    urls = urls[:OWNER_MAX_PAGES - 1]

    notes = []
    if urls:
        results = await asyncio.gather(*(_fetch_page(client, url) for url in urls), return_exceptions=True)
        for url, result in zip(urls, results):
            if isinstance(result, Exception):
                notes.append(f"{url}: {type(result).__name__}")
                continue
            if not result.get('ok'):
                notes.append(f"{result.get('url', url)}: {result.get('error', 'failed')}")
                continue
            if any(page['url'] == result['url'] for page in pages):
                continue
            pages.append(_analyze_page(result['html'], result['url']))

    return {
        'ok': True,
        'skipped': False,
        'error': '',
        'note': '',
        'pages': pages,
        'notes': notes,
        'home_url': home['url'],
    }


def _is_idaho_lead(location_text):
    text = (location_text or '').lower()
    if re.search(r'\bidaho\b', text) or re.search(r',\s*id\b', text):
        return True
    cities = (
        'boise', 'coeur', 'meridian', 'nampa', 'caldwell', 'eagle', 'kuna', 'idaho falls',
        'twin falls', 'post falls', 'hayden', 'sandpoint', 'moscow', 'rexburg', 'pocatello',
    )
    return any(city in text for city in cities)


def _is_washington_lead(location_text):
    text = (location_text or '').lower()
    if re.search(r'\bwashington\b', text) or re.search(r',\s*wa\b', text):
        return True
    cities = (
        'spokane', 'seattle', 'tacoma', 'bellevue', 'everett', 'olympia', 'vancouver',
        'yakima', 'kennewick', 'pasco', 'richland', 'bellingham', 'kent', 'renton',
        'liberty lake', 'cheney', 'mead', 'deer park', 'airway heights',
    )
    return any(city in text for city in cities)


async def lookup_id_sos(client, business_name):
    """Look up an Idaho entity. Idaho publishes filing/address data, not owners."""
    clean = re.sub(r'[^\w\s]', ' ', business_name or '').strip()
    if not clean:
        return {'found': False, 'error': 'No business name'}
    payload = {
        'SEARCH_VALUE': clean,
        'STARTS_WITH_YN': False,
        'CRA_SEARCH_YN': False,
        'ACTIVE_ONLY_YN': False,
        'FILING_DATE': {'start': None, 'end': None},
    }
    try:
        response = await client.post('https://sosbiz.idaho.gov/api/Records/businesssearch', json=payload)
        if response.status_code != 200:
            return {'found': False, 'error': f'HTTP {response.status_code}'}
        rows = (response.json() or {}).get('rows') or {}
        if not rows:
            return {'found': False, 'matches': 0}
        target = re.sub(r'[^a-z0-9]', '', clean.lower())
        best = None
        best_score = -1
        for record_id, row in rows.items():
            title = row.get('TITLE')
            if isinstance(title, list):
                title = title[0] if title else ''
            title = str(title or '')
            normalized = re.sub(r'[^a-z0-9]', '', re.sub(r'\s*\(\d+\)\s*$', '', title).lower())
            if normalized == target:
                score = 3
            elif normalized.startswith(target) or target.startswith(normalized):
                score = 2
            else:
                score = 1
            if score > best_score:
                best_score = score
                best = (record_id, row, title)
        if not best:
            return {'found': False, 'matches': len(rows)}
        record_id, row, title = best
        result = {
            'found': True,
            'business_name': re.sub(r'\s*\(\d+\)\s*$', '', title).strip(),
            'record_id': record_id,
            'record_num': row.get('RECORD_NUM', ''),
            'status': row.get('STATUS', ''),
            'filing_type': row.get('TITLE', ['', ''])[1] if isinstance(row.get('TITLE'), list) and len(row.get('TITLE', [])) > 1 else '',
            'agent': row.get('AGENT', ''),
            'filing_date': row.get('FILING_DATE', ''),
            'source': 'Idaho Secretary of State',
            'source_url': 'https://sosbiz.idaho.gov/search/business',
            'owners_published': False,
        }
        try:
            detail = await client.get(f'https://sosbiz.idaho.gov/api/FilingDetail/business/{record_id}/false')
            if detail.status_code == 200:
                fields = {
                    item.get('LABEL'): item.get('VALUE')
                    for item in (detail.json() or {}).get('DRAWER_DETAIL_LIST', [])
                    if isinstance(item, dict)
                }
                result['mailing_address'] = fields.get('Mailing Address', '')
                result['principal_address'] = fields.get('Principal Address', '')
        except Exception:
            pass
        return result
    except httpx.TimeoutException:
        return {'found': False, 'error': 'timed out'}
    except Exception as exc:
        return {'found': False, 'error': f'{type(exc).__name__}: {str(exc)[:120]}'}


def _empty_owner_info():
    now = datetime.now(timezone.utc).isoformat()
    return {
        'status': 'not_found',
        'owner_name': '',
        'owner_title': '',
        'confidence': '',
        'source': '',
        'origin': '',
        'evidence': '',
        'evidence_url': '',
        'personal_email': '',
        'personal_phone': '',
        'linkedin_url': '',
        'website_email': '',
        'email_patterns': [],
        'other_owners': [],
        'sos_data': None,
        'sources_checked': [],
        'error': '',
        'lookup_ms': 0,
        'checked_at': now,
        'discovered_at': now,
    }


def _owner_error_info(message):
    info = _empty_owner_info()
    info['status'] = 'error'
    info['error'] = message[:500]
    return info


async def investigate_lead(lead, location, client):
    """Investigate one lead using fast HTTP lookups and return evidence-rich data."""
    started = time.monotonic()
    business_name = lead.get('name', '') or ''
    website = lead.get('website', '') or ''
    address = lead.get('address', '') or ''
    lead_location = f"{address} {location or ''}".strip()
    info = _empty_owner_info()
    sources = info['sources_checked']
    candidates = []
    all_emails = []
    website_ok = False
    website_error = ''
    home_url = ''

    # --- Business website (primary source) ---
    if website:
        web = await fetch_owner_website(client, website)
        if web['ok']:
            website_ok = True
            home_url = web.get('home_url', '')
            page_count = len(web['pages'])
            detail = f"{page_count} page(s) checked"
            if web['notes']:
                detail += f", {len(web['notes'])} page(s) unavailable"
            sources.append({'source': 'Business website', 'status': 'checked', 'detail': detail})
            seen_emails = set()
            for page in web['pages']:
                candidates.extend(_extract_text_candidates(page['text'], page['url'], business_name, lead_location))
                candidates.extend(page['jsonld'])
                for email in page['emails']:
                    if email not in seen_emails:
                        seen_emails.add(email)
                        all_emails.append(email)
            for candidate in candidates:
                candidate.setdefault('origin', 'website')
        elif web.get('skipped'):
            sources.append({'source': 'Business website', 'status': 'skipped', 'detail': web.get('note') or 'Not available'})
        else:
            website_error = web.get('error') or 'Website request failed'
            sources.append({'source': 'Business website', 'status': 'error', 'detail': website_error})
    else:
        sources.append({'source': 'Business website', 'status': 'skipped', 'detail': 'No website on lead'})

    # --- Registries ---
    sos_data = None
    if _is_idaho_lead(lead_location):
        sos = await lookup_id_sos(client, business_name)
        if sos.get('found'):
            sos_data = sos
            info['sos_data'] = sos
            sources.append({
                'source': 'Idaho Secretary of State',
                'status': 'checked',
                'detail': f"{sos.get('filing_type') or 'Filing'} · {sos.get('status') or 'status unknown'} · owners not published",
            })
        elif sos.get('error'):
            sources.append({'source': 'Idaho Secretary of State', 'status': 'error', 'detail': sos['error']})
        else:
            sources.append({'source': 'Idaho Secretary of State', 'status': 'checked', 'detail': 'No matching entity found'})
    elif _is_washington_lead(lead_location):
        sources.append({
            'source': 'WA Secretary of State',
            'status': 'unavailable',
            'detail': 'Requires browser verification; not queried',
        })
        sources.append({
            'source': 'WA DOR business lookup',
            'status': 'unavailable',
            'detail': 'Requires reCAPTCHA; not queried',
        })
    else:
        sources.append({'source': 'Business registries', 'status': 'skipped', 'detail': 'No supported registry for this state'})
    sources.append({'source': 'Web search', 'status': 'unavailable', 'detail': 'Search engines block automated queries'})

    # --- Email-derived name candidates (low confidence fallback) ---
    email_evidence_url = home_url or (f"https://{urlparse(_normalize_website_url(website)).netloc}" if website else '')
    for email in all_emails:
        inferred = infer_name_from_email_local(email.split('@')[0], business_name, lead_location)
        if inferred:
            candidates.append({
                'name': inferred,
                'title': 'Possible owner',
                'score': 45,
                'evidence': f"Email address {email} suggests the name {inferred}.",
                'evidence_url': email_evidence_url,
                'origin': 'email',
                'order': 1000,
            })

    ranked = _dedupe_candidates(candidates)
    best = ranked[0] if ranked else None

    info['website_email'] = _pick_website_email(all_emails, urlparse(home_url).netloc if home_url else '')
    if best:
        info['status'] = 'found'
        info['owner_name'] = best['name']
        info['owner_title'] = best['title']
        info['confidence'] = _confidence_for_score(best['score'])
        info['origin'] = best.get('origin', 'website')
        info['source'] = {
            'website': 'Business Website',
            'jsonld': 'Website structured data',
            'email': 'Website email inference',
        }.get(info['origin'], 'Business Website')
        info['evidence'] = best.get('evidence', '')
        info['evidence_url'] = best.get('evidence_url', '')
        info['other_owners'] = [
            {
                'name': item['name'],
                'title': item['title'],
                'confidence': _confidence_for_score(item['score']),
                'evidence_url': item.get('evidence_url', ''),
            }
            for item in ranked[1:]
            if item['score'] >= 85
        ][:5]
        for email in all_emails:
            if _email_matches_owner(email, best['name']):
                info['personal_email'] = email
                break
        domain = urlparse(info['evidence_url'] or home_url or _normalize_website_url(website)).netloc.replace('www.', '')
        parts = best['name'].split()
        if len(parts) >= 2 and domain:
            info['email_patterns'] = generate_email_patterns(parts[0], parts[-1], domain)
    else:
        if info['website_email'] or sos_data:
            info['status'] = 'partial'
        elif website_error and not website_ok:
            info['status'] = 'error'
            info['error'] = website_error
        else:
            info['status'] = 'not_found'

    info['lookup_ms'] = int((time.monotonic() - started) * 1000)
    return info


async def claim_owner_run(job_id, force=False):
    """Atomically claim the owner-lookup slot for a job. Returns a run id or None."""
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    stale_cutoff = (now - timedelta(seconds=OWNER_HEARTBEAT_STALE_SECONDS)).isoformat()
    result = await db.scrape_jobs.update_one(
        {
            'id': job_id,
            '$or': [
                {'owner_status': {'$ne': 'running'}},
                {'owner_heartbeat': {'$lt': stale_cutoff}},
            ],
        },
        {'$set': {
            'owner_status': 'running',
            'owner_progress': 0,
            'owner_total': 0,
            'owner_done': 0,
            'owner_found': 0,
            'owner_skipped': 0,
            'owner_errors': 0,
            'owner_started_at': now.isoformat(),
            'owner_heartbeat': now.isoformat(),
            'owner_completed_at': None,
            'owner_error': None,
            'owner_run_id': run_id,
            'owner_force': bool(force),
            'owner_cancel_requested': False,
            'owner_cancelled_at': None,
        }},
    )
    return run_id if result.modified_count == 1 else None


async def run_owner_investigation(job_id: str, lead_ids: list = None, force: bool = False, run_id: str = None):
    """Run concurrent owner lookup for a job without touching scrape job state."""
    if not run_id:
        run_id = await claim_owner_run(job_id, force=force)
        if not run_id:
            logger.info(f"Owner investigation for {job_id} already running; skipping duplicate start")
            return

    job = await db.scrape_jobs.find_one({'id': job_id}, {'_id': 0, 'location': 1, 'category': 1})
    if not job:
        logger.warning(f"Owner investigation started for missing job {job_id}")
        return
    location = job.get('location', '') or ''
    category = job.get('category', '') or ''

    query = {'job_id': job_id}
    if lead_ids:
        query['id'] = {'$in': lead_ids}
    leads = await db.leads.find(query, {'_id': 0}).to_list(None)

    override_leads = [lead for lead in leads if _owner_review_has_override(lead)]
    runnable_leads = [lead for lead in leads if not _owner_review_has_override(lead)]

    def is_found(lead):
        owner = lead.get('owner_info') or {}
        return owner.get('status') == 'found' and bool(owner.get('owner_name'))

    if force:
        # Manually reviewed owners are never overwritten, even by a force rerun.
        leads_to_run = runnable_leads
        existing_found = len(override_leads)
    else:
        leads_to_run = [lead for lead in runnable_leads if not is_found(lead)]
        existing_found = len(leads) - len(leads_to_run)

    total = len(leads_to_run)
    skipped = len(leads) - total
    now = datetime.now(timezone.utc).isoformat()
    await db.scrape_jobs.update_one(
        {'id': job_id, 'owner_run_id': run_id},
        {'$set': {
            'owner_total': total,
            'owner_done': 0,
            'owner_found': existing_found,
            'owner_skipped': skipped,
            'owner_errors': 0,
            'owner_progress': 0 if total else 100,
            'owner_heartbeat': now,
        }},
    )

    if not total:
        await db.scrape_jobs.update_one(
            {'id': job_id, 'owner_run_id': run_id},
            {'$set': {
                'owner_status': 'completed',
                'owner_progress': 100,
                'owner_completed_at': datetime.now(timezone.utc).isoformat(),
                'owner_heartbeat': datetime.now(timezone.utc).isoformat(),
                'owner_error': None,
            }},
        )
        logger.info(f"Owner investigation {job_id}: nothing to check ({skipped} already found)")
        return

    semaphore = asyncio.Semaphore(OWNER_CONCURRENCY)
    limits = httpx.Limits(max_connections=OWNER_CONCURRENCY * 2 + 4, max_keepalive_connections=OWNER_CONCURRENCY)
    timeout = httpx.Timeout(OWNER_FETCH_TIMEOUT, connect=min(4.0, OWNER_FETCH_TIMEOUT))
    state = {'done': 0, 'found': existing_found, 'errors': 0}
    state_lock = asyncio.Lock()
    cancel_state = {'requested': False}

    try:
        async with httpx.AsyncClient(
            headers=OWNER_HTTP_HEADERS,
            follow_redirects=True,
            timeout=timeout,
            limits=limits,
        ) as client:
            async def process(lead):
                lead_name = lead.get('name', '')
                if cancel_state['requested'] or await _owner_cancel_requested(job_id):
                    cancel_state['requested'] = True
                    return
                try:
                    result = await asyncio.wait_for(
                        investigate_lead(lead, location, client),
                        timeout=OWNER_LEAD_TIMEOUT,
                    )
                except asyncio.TimeoutError:
                    result = _owner_error_info(f"Lookup timed out after {int(OWNER_LEAD_TIMEOUT)}s")
                except Exception as exc:
                    logger.warning(f"Owner lookup failed for {lead_name}: {exc}")
                    result = _owner_error_info(f"{type(exc).__name__}: {str(exc)[:200]}")

                saved = False
                try:
                    # Never clobber a review override that arrives while the lookup runs.
                    update = await db.leads.update_one(
                        {
                            'id': lead['id'],
                            'job_id': job_id,
                            '$or': [
                                {'owner_review.override': {'$exists': False}},
                                {'owner_review.override': None},
                            ],
                        },
                        {'$set': {'owner_info': result}},
                    )
                    saved = bool(update.matched_count)
                except Exception as exc:
                    logger.warning(f"Could not save owner info for {lead_name}: {exc}")

                if saved and result.get('owner_name'):
                    logger.info(f"Found owner for {lead_name}: {result['owner_name']} ({result.get('confidence')})")
                async with state_lock:
                    state['done'] += 1
                    if saved and result.get('owner_name'):
                        state['found'] += 1
                    if saved and result.get('status') == 'error':
                        state['errors'] += 1
                    progress = int((state['done'] / max(total, 1)) * 100)
                    await db.scrape_jobs.update_one(
                        {'id': job_id, 'owner_run_id': run_id},
                        {'$set': {
                            'owner_done': state['done'],
                            'owner_found': state['found'],
                            'owner_errors': state['errors'],
                            'owner_progress': progress,
                            'owner_heartbeat': datetime.now(timezone.utc).isoformat(),
                        }},
                    )

            async def worker(lead):
                async with semaphore:
                    await process(lead)

            await asyncio.gather(*(worker(lead) for lead in leads_to_run))

        if not cancel_state['requested']:
            cancel_state['requested'] = await _owner_cancel_requested(job_id)
        if cancel_state['requested']:
            cancelled_now = datetime.now(timezone.utc).isoformat()
            await db.scrape_jobs.update_one(
                {'id': job_id, 'owner_run_id': run_id},
                {'$set': {
                    'owner_status': 'cancelled',
                    'owner_progress': int((state['done'] / max(total, 1)) * 100),
                    'owner_done': state['done'],
                    'owner_found': state['found'],
                    'owner_errors': state['errors'],
                    'owner_completed_at': cancelled_now,
                    'owner_cancelled_at': cancelled_now,
                    'owner_cancel_requested': False,
                    'owner_heartbeat': cancelled_now,
                    'owner_error': 'Cancelled by user',
                }},
            )
            await record_audit_event(
                'owner.investigation.cancelled',
                f'Owner investigation cancelled after {state["done"]} of {total} leads',
                job_id=job_id,
                entity_type='job',
                entity_id=job_id,
                details={'checked': state['done'], 'total': total},
            )
            logger.info(f"Owner investigation {job_id} cancelled by user after {state['done']} lead(s)")
            return

        summary_error = None
        if state['errors']:
            summary_error = f"{state['errors']} of {total} lookups could not reach the business website"
        await db.scrape_jobs.update_one(
            {'id': job_id, 'owner_run_id': run_id},
            {'$set': {
                'owner_status': 'completed',
                'owner_progress': 100,
                'owner_done': state['done'],
                'owner_found': state['found'],
                'owner_errors': state['errors'],
                'owner_completed_at': datetime.now(timezone.utc).isoformat(),
                'owner_heartbeat': datetime.now(timezone.utc).isoformat(),
                'owner_error': summary_error,
            }},
        )
        logger.info(
            f"Owner investigation {job_id} done: {state['done']} checked, "
            f"{state['found']} found, {state['errors']} errors"
        )
    except Exception as exc:
        logger.error(f"Owner investigation {job_id} failed: {exc}")
        await db.scrape_jobs.update_one(
            {'id': job_id, 'owner_run_id': run_id},
            {'$set': {
                'owner_status': 'failed',
                'owner_error': str(exc)[:500],
                'owner_completed_at': datetime.now(timezone.utc).isoformat(),
                'owner_heartbeat': datetime.now(timezone.utc).isoformat(),
            }},
        )
        try:
            await record_error(
                'owner_lookup',
                f'Owner investigation failed: {exc}',
                stage='owner_lookup',
                error=exc,
                job_id=job_id,
                category=category,
                location=location,
            )
        except Exception:
            logger.exception('Could not record owner lookup error')


# --- Main Scrape Job ---
async def run_scrape_job(job_id: str, category: str, location: str):
    stage = "initialize"
    search_url = f"https://www.google.com/maps/search/{quote(f'{category} in {location}')}"
    try:
        await _raise_if_job_cancelled(job_id)
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "scraping",
                "progress": 5,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
                "warning_message": None,
                "location_errors": [],
            }}
        )

        results = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
            context = await browser.new_context(
                user_agent=USER_AGENT,
                viewport={'width': 1920, 'height': 1080},
                locale='en-US',
            )
            page = await context.new_page()
            page.set_default_timeout(15000)

            stage = "navigate_maps"
            logger.info(f"Navigating to Google Maps: {search_url}")
            search = await load_maps_search(page, search_url)
            await _raise_if_job_cancelled(job_id)

            await db.scrape_jobs.update_one(
                {"id": job_id}, {"$set": {"progress": 10}}
            )

            if search["has_feed"]:
                stage = "collect_feed"
                scrolls_done = await scroll_feed(page, max_scrolls=12)
                await _raise_if_job_cancelled(job_id)
                logger.info(f"Completed {scrolls_done} feed scroll passes")

                await db.scrape_jobs.update_one(
                    {"id": job_id}, {"$set": {"progress": 25}}
                )

                stage = "extract_listings"
                listings = await extract_feed_listings(page)
                raw_listing_count = len(listings)
                listings = dedupe_feed_listings(listings)
                logger.info(
                    f"Found {len(listings)} unique listings in feed "
                    f"({raw_listing_count - len(listings)} duplicates skipped)"
                )

                total = len(listings)
                if total == 0:
                    raise RuntimeError(
                        "Google Maps loaded the results feed but no listings were extracted"
                    )

                # Visit each listing for full details
                stage = "load_details"
                for idx, listing in enumerate(listings):
                    await _raise_if_job_cancelled(job_id)
                    try:
                        result = await extract_listing_result(page, listing, location)
                        results.append(result)
                    except JobCancelled:
                        raise
                    except Exception as e:
                        await record_error(
                            "scrape",
                            f"Could not load details for listing {idx + 1}/{total} "
                            f"'{listing.get('name', '') or listing.get('href', '')}': {e}",
                            level="warning",
                            stage="load_place_details",
                            error=e,
                            job_id=job_id,
                            category=category,
                            location=location,
                            context={
                                "listing_index": idx + 1,
                                "listing_name": listing.get('name', ''),
                                "place_url": listing.get('href', ''),
                            },
                        )
                        results.append({
                            'name': listing.get('name', 'Unknown'),
                            'address': '', 'phone': '', 'website': '',
                            'rating': None, 'review_count': None,
                            'place_url': listing.get('href', ''),
                        })

                    progress = 25 + int((idx + 1) / max(total, 1) * 70)
                    await db.scrape_jobs.update_one(
                        {"id": job_id}, {"$set": {"progress": min(progress, 95)}}
                    )
            else:
                # A single place can open directly instead of showing a feed.
                stage = "read_single_place"
                details = await wait_for_place_details(page)
                if not details.get('name'):
                    raise RuntimeError(
                        "Google Maps opened a single place page but no place details loaded"
                    )
                details['place_url'] = page.url
                results.append(details)

            await browser.close()

        stage = "save_leads"
        await _raise_if_job_cancelled(job_id)
        results = dedupe_scrape_results(results)

        # Save leads to DB with duplicate detection
        leads = []
        for result in results:
            score, reasons = calculate_lead_score(result)
            lead = {
                "id": str(uuid.uuid4()),
                "job_id": job_id,
                "name": result['name'],
                "address": result.get('address', ''),
                "phone": result.get('phone', ''),
                "website": result.get('website', ''),
                "rating": result.get('rating'),
                "review_count": result.get('review_count'),
                "place_url": result.get('place_url', ''),
                "email": None,
                "email_status": "pending",
                "lead_score": score,
                "score_reasons": reasons,
                "review_analysis": None,
                "pipeline_status": "new",
                "pipeline_updated_at": None,
                "pipeline_notes": "",
                "is_duplicate": False,
                "duplicate_of_job": None,
                "duplicate_of_lead": None,
                **lead_identity_fields(result),
            }
            # Check for duplicates across other jobs
            dup = await find_duplicate(lead, job_id)
            if dup:
                lead["is_duplicate"] = True
                lead["duplicate_of_job"] = dup.get("job_id", "")
                lead["duplicate_of_lead"] = dup.get("id", "")
            leads.append(lead)

        if leads:
            await db.leads.insert_many(leads)

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "completed",
                "total_leads": len(leads),
                "progress": 100,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
            }}
        )
        logger.info(f"Scrape job {job_id} done: {len(leads)} leads")

    except JobCancelled:
        await _finalize_cancelled_scrape_job(job_id, f"Scrape job {job_id} cancelled by user")
        logger.info(f"Scrape job {job_id} cancelled by user")
        return
    except Exception as e:
        error_id = None
        try:
            error_entry = await record_job_error(
                job_id,
                category,
                location,
                stage,
                e,
                context={"search_url": search_url},
            )
            error_id = error_entry.get("id")
        except Exception as record_exc:
            logger.error(f"Could not record scrape failure for {job_id}: {record_exc}")

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "error",
                "error_message": str(e),
                "progress": 0,
                "failed_stage": stage,
                "error_log_id": error_id,
            }}
        )


# ========================================================
# GOOGLE PLACES API (Optional turbo mode)
# ========================================================

async def run_scrape_job_places_api(job_id: str, category: str, location: str):
    """Use Google Places API Text Search as an alternative scraper."""
    stage = "initialize"
    error_id = None
    try:
        await _raise_if_job_cancelled(job_id)
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "scraping",
                "progress": 20,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
                "warning_message": None,
                "location_errors": [],
            }}
        )

        url = "https://places.googleapis.com/v1/places:searchText"
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": GOOGLE_PLACES_KEY,
            "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.nationalPhoneNumber,places.websiteUri,places.rating,places.userRatingCount,places.id,places.reviews",
        }
        body = {
            "textQuery": f"{category} in {location}",
            "maxResultCount": 20,
        }

        all_places = []
        stage = "request_places"
        async with httpx.AsyncClient(timeout=20.0) as http:
            resp = await http.post(url, json=body, headers=headers)
            data = resp.json()
            if "error" in data:
                raise Exception(data["error"].get("message", str(data["error"])))
            all_places = data.get("places", [])

        stage = "process_places"
        leads = []
        seen_place_identities = set()
        for place in all_places:
            await _raise_if_job_cancelled(job_id)
            place_id = place.get("id", "")
            lead_data = {
                "name": place.get("displayName", {}).get("text", ""),
                "address": place.get("formattedAddress", ""),
                "phone": place.get("nationalPhoneNumber", ""),
                "website": place.get("websiteUri", ""),
                "rating": place.get("rating"),
                "review_count": place.get("userRatingCount"),
                "place_url": f"https://www.google.com/maps/place/?q=place_id:{place_id}" if place_id else "",
                "place_id": place_id,
            }
            identity = scrape_result_identity(lead_data)
            if identity and identity in seen_place_identities:
                continue
            if identity:
                seen_place_identities.add(identity)

            score, reasons = calculate_lead_score(lead_data)

            # Also analyze reviews if present
            review_analysis = None
            api_reviews = place.get("reviews", [])
            if api_reviews:
                formatted = [{"rating": r.get("rating", 5), "text": r.get("text", {}).get("text", "")} for r in api_reviews]
                insights = analyze_review_text(formatted)
                review_analysis = {
                    "status": "completed",
                    "total_reviews": len(api_reviews),
                    "negative_count": insights["negative_count"],
                    "pain_points": insights["pain_points"],
                    "service_opportunities": insights["service_opportunities"],
                }
                if insights["pain_points"]:
                    score, reasons = score_with_review_analysis(lead_data, review_analysis)

            lead = {
                "id": str(uuid.uuid4()),
                "job_id": job_id,
                **lead_data,
                "email": None,
                "email_status": "pending",
                "lead_score": score,
                "score_reasons": reasons,
                "review_analysis": review_analysis,
                "reviews": formatted if api_reviews else [],
                "reviews_source": "google_places" if api_reviews else "",
                "pipeline_status": "new",
                "pipeline_updated_at": None,
                "pipeline_notes": "",
                "is_duplicate": False,
                "duplicate_of_job": None,
                "duplicate_of_lead": None,
            }
            dup = await find_duplicate(lead, job_id)
            if dup:
                lead["is_duplicate"] = True
                lead["duplicate_of_job"] = dup.get("job_id", "")
                lead["duplicate_of_lead"] = dup.get("id", "")
            leads.append(lead)

        if leads:
            stage = "save_leads"
            await _raise_if_job_cancelled(job_id)
            await db.leads.insert_many(leads)

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "completed",
                "total_leads": len(leads),
                "progress": 100,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
            }}
        )
        logger.info(f"Places API job {job_id} done: {len(leads)} leads")

    except JobCancelled:
        await _finalize_cancelled_scrape_job(job_id, f"Scrape job {job_id} (Places API) cancelled by user")
        logger.info(f"Places API job {job_id} cancelled by user")
        return
    except Exception as e:
        logger.error(f"Places API job {job_id} failed: {e}")
        try:
            error_entry = await record_job_error(
                job_id, category, location, stage, e,
                context={"search_url": "places.googleapis.com/v1/places:searchText"},
            )
            error_id = error_entry.get("id")
        except Exception as record_exc:
            logger.error(f"Could not record Places API failure for {job_id}: {record_exc}")
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "error",
                "error_message": str(e),
                "progress": 0,
                "failed_stage": stage,
                "error_log_id": error_id,
            }}
        )


# ========================================================
# EMAIL EXTRACTION (Multi-source, Playwright-powered)
# ========================================================

EMAIL_PATTERN = re.compile(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}')
EXCLUDED_EMAIL_PARTS = [
    'example.com', 'wixpress.com', 'sentry.io', 'wordpress.com',
    'w3.org', 'schema.org', 'googleapis.com', 'google.com',
    'facebook.com', 'twitter.com', 'instagram.com', 'linkedin.com',
    'sentry-next', 'webpack', '.png', '.jpg', '.gif', '.svg', '.webp',
    'cloudflare', 'gstatic.com', 'youtube.com', 'yelp.com', 'angi.com',
]


def extract_emails_from_text(text):
    """Extract valid email addresses from text, filtering junk."""
    raw = EMAIL_PATTERN.findall(text)
    valid = set()
    for email in raw:
        el = email.lower().strip()
        if len(el) > 6 and not any(x in el for x in EXCLUDED_EMAIL_PARTS):
            valid.add(el)
    return list(valid)


async def find_email_from_website(page, url):
    """Use Playwright to visit a website and extract emails (handles JS-rendered sites)."""
    if not url:
        return None
    if not url.startswith('http'):
        url = 'http://' + url

    paths = ['', '/contact', '/contact-us', '/about', '/about-us']
    base = url.rstrip('/')

    for path in paths:
        try:
            await page.goto(base + path, wait_until='domcontentloaded', timeout=10000)
            await page.wait_for_timeout(1500)

            emails = await page.evaluate('''
                () => {
                    const results = [];
                    const pattern = /[a-zA-Z0-9._%+\\-]+@[a-zA-Z0-9.\\-]+\\.[a-zA-Z]{2,}/g;

                    // Check mailto links first (most reliable)
                    document.querySelectorAll('a[href^="mailto:"]').forEach(a => {
                        const email = a.href.replace('mailto:', '').split('?')[0].trim();
                        if (email) results.push(email);
                    });

                    // Check visible text
                    const body = document.body?.innerText || '';
                    const found = body.match(pattern) || [];
                    results.push(...found);

                    // Check meta tags
                    document.querySelectorAll('meta').forEach(m => {
                        const content = m.getAttribute('content') || '';
                        const fm = content.match(pattern) || [];
                        results.push(...fm);
                    });

                    return results;
                }
            ''')

            valid = extract_emails_from_text(' '.join(emails))
            if valid:
                return valid[0]
        except Exception:
            continue

    return None


async def find_email_from_google_search(page, name, location):
    """Search Google for a business email using common queries."""
    queries = [
        f'"{name}" {location} email contact',
        f'"{name}" {location} @',
    ]

    for query in queries:
        try:
            await page.goto(f'https://www.google.com/search?q={quote(query)}', wait_until='domcontentloaded')
            await page.wait_for_timeout(2000)

            emails = await page.evaluate('''
                () => {
                    const pattern = /[a-zA-Z0-9._%+\\-]+@[a-zA-Z0-9.\\-]+\\.[a-zA-Z]{2,}/g;
                    const text = document.body.innerText || '';
                    return text.match(pattern) || [];
                }
            ''')

            valid = extract_emails_from_text(' '.join(emails))
            if valid:
                return valid[0]
        except Exception:
            continue

    return None


async def find_email_from_yelp(page, name, location):
    """Search Yelp for a business email."""
    try:
        query = f"{name} {location}"
        await page.goto(f'https://www.yelp.com/search?find_desc={quote(query)}', wait_until='domcontentloaded')
        await page.wait_for_timeout(2000)

        # Click first result
        first_link = page.locator('a[href*="/biz/"]').first
        if await first_link.is_visible(timeout=3000):
            href = await first_link.get_attribute('href')
            if href and '/biz/' in href:
                if not href.startswith('http'):
                    href = 'https://www.yelp.com' + href
                await page.goto(href, wait_until='domcontentloaded')
                await page.wait_for_timeout(2000)

                emails = await page.evaluate('''
                    () => {
                        const pattern = /[a-zA-Z0-9._%+\\-]+@[a-zA-Z0-9.\\-]+\\.[a-zA-Z]{2,}/g;
                        const text = document.body.innerText || '';
                        return text.match(pattern) || [];
                    }
                ''')

                valid = extract_emails_from_text(' '.join(emails))
                if valid:
                    return valid[0]
    except Exception:
        pass

    return None


DERIVED_TASK_STALE_SECONDS = 7200
DERIVED_TASK_STATUS = {
    'email_extraction': 'extracting_emails',
    'enrichment': 'enriching',
    'review_analysis': 'analyzing_reviews',
}


async def claim_derived_run(job_id, task):
    """Atomically claim a derived-task run for a completed job. Returns run id or None."""
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    stale_before = (now - timedelta(seconds=DERIVED_TASK_STALE_SECONDS)).isoformat()
    result = await db.scrape_jobs.update_one(
        {
            'id': job_id,
            'status': 'completed',
            '$or': [
                {'active_task': {'$in': [None, '']}},
                {'active_started_at': {'$lt': stale_before}},
            ],
        },
        {'$set': {
            'active_task': task,
            'active_run_id': run_id,
            'active_started_at': now.isoformat(),
            'cancel_requested': False,
            'cancel_requested_at': None,
            'last_task_cancelled': False,
        }},
    )
    return run_id if result.modified_count == 1 else None


def _derived_job_filter(job_id, run_id):
    return {"id": job_id} if run_id is None else {"id": job_id, "active_run_id": run_id}


async def run_email_extraction(job_id: str, run_id: str = None):
    """Extract emails using Playwright: website crawl → Google search → Yelp."""
    task = 'email_extraction'
    if run_id is None:
        run_id = await claim_derived_run(job_id, task)
        if not run_id:
            logger.info(f"Email extraction for {job_id} skipped; job is busy or not completed")
            return
    job_filter = _derived_job_filter(job_id, run_id)
    job = None
    stage = 'extract_emails'
    try:
        job = await db.scrape_jobs.find_one(
            {"id": job_id}, {"_id": 0, "category": 1, "location": 1}
        )
        if not job:
            logger.warning(f"Email extraction requested for missing job {job_id}")
            return
        await _raise_if_job_cancelled(job_id)
        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "extracting_emails",
                "progress": 0,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
            }},
        )
        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "name": 1, "website": 1, "address": 1, "email": 1, "email_status": 1}
        ).to_list(None)

        total = len(leads)
        emails_found = 0

        location = job.get("location", "") if job else ""

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
            context = await browser.new_context(user_agent=USER_AGENT, viewport={'width': 1920, 'height': 1080}, locale='en-US')
            page = await context.new_page()
            page.set_default_timeout(12000)

            for idx, lead in enumerate(leads):
                await _raise_if_job_cancelled(job_id)
                email = None
                website = lead.get("website", "")
                name = lead.get("name", "")
                lead_location = lead.get("address") or location
                existing_email = (lead.get("email") or "").strip()

                if existing_email:
                    # Never overwrite an email that is already on the lead.
                    emails_found += 1
                else:
                    # Source 1: Crawl their website (if they have one)
                    if website:
                        email = await find_email_from_website(page, website)

                    # Source 2: Google search for their email
                    if not email and name:
                        email = await find_email_from_google_search(page, name, lead_location)

                    # Source 3: Check Yelp
                    if not email and name:
                        email = await find_email_from_yelp(page, name, lead_location)

                    if email:
                        await db.leads.update_one(
                            {"id": lead["id"], "email": {"$in": [None, ""]}},
                            {"$set": {"email": email, "email_status": "found"}}
                        )
                        emails_found += 1
                        logger.info(f"Email found for {name}: {email}")
                    else:
                        status = "no_website" if not website else "not_found"
                        await db.leads.update_one(
                            {"id": lead["id"], "email": {"$in": [None, ""]}},
                            {"$set": {"email_status": status}}
                        )

                progress = int(((idx + 1) / max(total, 1)) * 100)
                await db.scrape_jobs.update_one(
                    job_filter,
                    {"$set": {"progress": progress, "emails_found": emails_found}}
                )

            await browser.close()

        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "completed",
                "progress": 100,
                "emails_found": emails_found,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
                "active_task": None,
                "active_run_id": None,
                "active_started_at": None,
                "active_completed_at": datetime.now(timezone.utc).isoformat(),
            }}
        )
        logger.info(f"Email extraction {job_id}: {emails_found} found out of {total}")
    except JobCancelled:
        await _finalize_cancelled_derived_task(
            job_id, job_filter, task,
            f"Email extraction {job_id} cancelled by user; leads preserved",
        )
        logger.info(f"Email extraction {job_id} cancelled by user")
        return
    except Exception as e:
        logger.error(f"Email extraction {job_id} failed: {e}")
        error_id = None
        try:
            entry = await record_job_error(
                job_id, job.get("category") if job else None,
                job.get("location") if job else None, stage, e,
                source="email_extraction",
            )
            error_id = entry.get("id")
        except Exception as record_exc:
            logger.error(f"Could not record email extraction failure for {job_id}: {record_exc}")
        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "error",
                "error_message": str(e),
                "failed_stage": stage,
                "error_log_id": error_id,
                "active_task": None,
                "active_run_id": None,
                "active_started_at": None,
            }},
        )


# ========================================================
# DATA ENRICHMENT (Re-run on existing leads)
# ========================================================

async def run_data_enrichment(job_id: str, run_id: str = None):
    """Re-enrich leads that are missing website/phone/email by searching Google."""
    task = 'enrichment'
    if run_id is None:
        run_id = await claim_derived_run(job_id, task)
        if not run_id:
            logger.info(f"Enrichment for {job_id} skipped; job is busy or not completed")
            return
    job_filter = _derived_job_filter(job_id, run_id)
    job = None
    stage = 'enrich_leads'
    try:
        job = await db.scrape_jobs.find_one(
            {"id": job_id}, {"_id": 0, "category": 1, "location": 1}
        )
        if not job:
            logger.warning(f"Enrichment requested for missing job {job_id}")
            return
        await _raise_if_job_cancelled(job_id)
        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "enriching",
                "progress": 0,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
            }},
        )

        location = job.get("location", "") if job else ""

        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "name": 1, "address": 1, "phone": 1, "website": 1, "email": 1,
             "rating": 1, "review_count": 1, "lead_score": 1, "score_reasons": 1,
             "review_analysis": 1}
        ).to_list(None)

        total = len(leads)
        enriched_count = 0

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
            context = await browser.new_context(user_agent=USER_AGENT, viewport={'width': 1920, 'height': 1080}, locale='en-US')
            page = await context.new_page()
            page.set_default_timeout(12000)

            for idx, lead in enumerate(leads):
                await _raise_if_job_cancelled(job_id)
                name = lead.get("name", "")
                needs_website = not lead.get("website")
                needs_phone = not lead.get("phone")
                needs_email = not lead.get("email")

                if not (needs_website or needs_phone or needs_email):
                    # Lead already has all data
                    progress = int(((idx + 1) / max(total, 1)) * 100)
                    await db.scrape_jobs.update_one(job_filter, {"$set": {"progress": progress}})
                    continue

                try:
                    enriched = await enrich_lead_from_google_search(page, name, location)
                    updates = {}

                    if needs_website and enriched.get("website"):
                        updates["website"] = enriched["website"]
                    if needs_phone and enriched.get("phone"):
                        updates["phone"] = enriched["phone"]
                    if needs_email and enriched.get("email"):
                        updates["email"] = enriched["email"]
                        updates["email_status"] = "found"
                    if not lead.get("rating") and enriched.get("rating"):
                        updates["rating"] = enriched["rating"]
                    if not lead.get("review_count") and enriched.get("review_count"):
                        updates["review_count"] = enriched["review_count"]

                    if updates:
                        # Recalculate lead score deterministically, preserving any
                        # review-derived pain bonus already earned by this lead.
                        merged = {**lead, **updates}
                        updates.update(lead_identity_fields(merged))
                        new_score, new_reasons = score_with_review_analysis(merged)
                        updates["lead_score"] = new_score
                        updates["score_reasons"] = new_reasons

                        await db.leads.update_one({"id": lead["id"]}, {"$set": updates})
                        enriched_count += 1
                        logger.info(f"Enriched {name}: {list(updates.keys())}")

                except JobCancelled:
                    raise
                except Exception as e:
                    logger.warning(f"Enrichment failed for {name}: {e}")

                progress = int(((idx + 1) / max(total, 1)) * 100)
                await db.scrape_jobs.update_one(job_filter, {"$set": {"progress": progress}})

            await browser.close()

        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "completed",
                "progress": 100,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
                "active_task": None,
                "active_run_id": None,
                "active_started_at": None,
                "active_completed_at": datetime.now(timezone.utc).isoformat(),
            }}
        )
        logger.info(f"Enrichment {job_id} done: {enriched_count} leads updated")
    except JobCancelled:
        await _finalize_cancelled_derived_task(
            job_id, job_filter, task,
            f"Enrichment {job_id} cancelled by user; leads preserved",
        )
        logger.info(f"Enrichment {job_id} cancelled by user")
        return
    except Exception as e:
        logger.error(f"Enrichment {job_id} failed: {e}")
        error_id = None
        try:
            entry = await record_job_error(
                job_id, job.get("category") if job else None,
                job.get("location") if job else None, stage, e,
                source="enrichment",
            )
            error_id = entry.get("id")
        except Exception as record_exc:
            logger.error(f"Could not record enrichment failure for {job_id}: {record_exc}")
        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "error",
                "error_message": str(e),
                "failed_stage": stage,
                "error_log_id": error_id,
                "active_task": None,
                "active_run_id": None,
                "active_started_at": None,
            }},
        )


# ========================================================
# REVIEW ANALYSIS (Playwright-based)
# ========================================================

async def run_review_analysis(job_id: str, run_id: str = None):
    """Visit each lead's Google Maps page and extract reviews for pain point analysis."""
    task = 'review_analysis'
    if run_id is None:
        run_id = await claim_derived_run(job_id, task)
        if not run_id:
            logger.info(f"Review analysis for {job_id} skipped; job is busy or not completed")
            return
    job_filter = _derived_job_filter(job_id, run_id)
    job = None
    stage = 'analyze_reviews'
    try:
        job = await db.scrape_jobs.find_one(
            {"id": job_id}, {"_id": 0, "category": 1, "location": 1}
        )
        if not job:
            logger.warning(f"Review analysis requested for missing job {job_id}")
            return
        await _raise_if_job_cancelled(job_id)
        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "analyzing_reviews",
                "progress": 0,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
            }},
        )
        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "place_url": 1, "name": 1, "website": 1, "phone": 1,
             "rating": 1, "review_count": 1, "lead_score": 1, "score_reasons": 1,
             "review_analysis": 1}
        ).to_list(None)

        total = len(leads)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
            context = await browser.new_context(user_agent=USER_AGENT, viewport={'width': 1920, 'height': 1080}, locale='en-US')
            page = await context.new_page()
            page.set_default_timeout(12000)

            for idx, lead in enumerate(leads):
                await _raise_if_job_cancelled(job_id)
                place_url = lead.get("place_url", "")
                existing_analysis = lead.get("review_analysis") or {}
                has_completed_analysis = existing_analysis.get("status") == "completed"
                if not place_url:
                    if not has_completed_analysis:
                        await db.leads.update_one(
                            {"id": lead["id"]},
                            {"$set": {"review_analysis": {"status": "no_url", "service_opportunities": []}}}
                        )
                else:
                    try:
                        await page.goto(place_url, wait_until='domcontentloaded')
                        await page.wait_for_timeout(2500)
                        await dismiss_consent(page)

                        reviews = await extract_reviews_from_page(page)
                        formatted = [{"rating": r["rating"], "snippet": r["text"]} for r in reviews]
                        insights = analyze_review_text(formatted)

                        review_analysis = {
                            "status": "completed",
                            "total_reviews": len(reviews),
                            "negative_count": insights["negative_count"],
                            "pain_points": insights["pain_points"],
                            "service_opportunities": insights["service_opportunities"],
                        }
                        # Recompute from the base lead data so repeated runs never
                        # compound a stale pain-point bonus or duplicate reasons.
                        new_score, new_reasons = score_with_review_analysis(lead, review_analysis)
                        await db.leads.update_one(
                            {"id": lead["id"]},
                            {"$set": {
                                "review_analysis": review_analysis,
                                "lead_score": new_score,
                                "score_reasons": new_reasons,
                            }}
                        )

                    except JobCancelled:
                        raise
                    except Exception as e:
                        logger.warning(f"Review analysis lead {lead['id']}: {e}")
                        # Keep a previously completed analysis rather than replacing
                        # good data with an error stub on a transient failure.
                        if not has_completed_analysis:
                            await db.leads.update_one(
                                {"id": lead["id"]},
                                {"$set": {"review_analysis": {"status": "error", "service_opportunities": []}}}
                            )

                progress = int(((idx + 1) / max(total, 1)) * 100)
                await db.scrape_jobs.update_one(job_filter, {"$set": {"progress": progress}})

            await browser.close()

        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "completed",
                "progress": 100,
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
                "active_task": None,
                "active_run_id": None,
                "active_started_at": None,
                "active_completed_at": datetime.now(timezone.utc).isoformat(),
            }},
        )
        logger.info(f"Review analysis {job_id} done")
    except JobCancelled:
        await _finalize_cancelled_derived_task(
            job_id, job_filter, task,
            f"Review analysis {job_id} cancelled by user; leads preserved",
        )
        logger.info(f"Review analysis {job_id} cancelled by user")
        return
    except Exception as e:
        logger.error(f"Review analysis {job_id} failed: {e}")
        error_id = None
        try:
            entry = await record_job_error(
                job_id, job.get("category") if job else None,
                job.get("location") if job else None, stage, e,
                source="review_analysis",
            )
            error_id = entry.get("id")
        except Exception as record_exc:
            logger.error(f"Could not record review analysis failure for {job_id}: {record_exc}")
        await db.scrape_jobs.update_one(
            job_filter,
            {"$set": {
                "status": "error",
                "error_message": str(e),
                "failed_stage": stage,
                "error_log_id": error_id,
                "active_task": None,
                "active_run_id": None,
                "active_started_at": None,
            }},
        )


# ========================================================
# REVIEW, OPERATIONS, AND OUTREACH HELPERS
# ========================================================

ACTIVE_JOB_STATUSES = {
    "pending", "scraping", "extracting_emails", "enriching", "analyzing_reviews",
}
DERIVED_TASK_STATUSES = ("extracting_emails", "enriching", "analyzing_reviews")
TERMINAL_JOB_STATUSES = {"completed", "error", "cancelled"}
OWNER_REVIEW_DONE_STATUSES = {"approved", "overridden", "rejected"}
OWNER_REVIEW_STATUSES = ("unreviewed", "approved", "overridden", "rejected", "needs_review")
SUPPRESSION_PRIORITY = {"manual": 1, "unsubscribed": 2, "bounced": 3, "complained": 4}
CSV_EXPORT_FIELDS = [
    "name", "address", "phone", "website", "email",
    "rating", "review_count", "lead_score", "pipeline_status", "score_reasons",
    "pain_points", "service_opportunities", "sample_quotes",
    "job_id", "job_category", "job_location", "place_id",
    "owner_name", "owner_title", "owner_confidence", "owner_confidence_score",
    "owner_source", "owner_evidence", "owner_evidence_url",
    "owner_review_status", "owner_review_note",
    "email_status", "email_tracking_status", "email_opted_out",
    "reviews_source", "reviews_synced_at",
]


class JobCancelled(Exception):
    """Raised cooperatively when a user requests cancellation of running work."""


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


async def record_audit_event(
    action,
    summary,
    *,
    job_id=None,
    lead_id=None,
    entity_type="lead",
    entity_id=None,
    actor="user",
    details=None,
):
    """Persist a human-readable audit event without ever breaking the request."""
    event = {
        "id": str(uuid.uuid4()),
        "action": str(action)[:100],
        "summary": str(summary or "")[:500],
        "created_at": _now_iso(),
        "actor": str(actor or "user")[:80],
        "entity_type": entity_type,
        "entity_id": entity_id or lead_id or job_id,
        "job_id": job_id,
        "lead_id": lead_id,
        "details": details or {},
    }
    try:
        await db.audit_events.insert_one(dict(event))
    except Exception:
        logger.warning("Could not record audit event %s", action, exc_info=True)
    return event


def _default_owner_review():
    return {
        "status": "unreviewed",
        "note": "",
        "reviewer": "",
        "reviewed_at": None,
        "override": None,
    }


def _owner_review_status(lead):
    review = lead.get("owner_review") or {}
    status = review.get("status") or "unreviewed"
    return status if status in OWNER_REVIEW_STATUSES else "unreviewed"


def _owner_review_has_override(lead):
    review = lead.get("owner_review") or {}
    return _owner_review_status(lead) == "overridden" or bool(review.get("override"))


def _owner_confidence_score(owner):
    if not isinstance(owner, dict) or not owner:
        return 0
    raw_score = owner.get("confidence_score")
    if raw_score is not None and raw_score != "":
        try:
            return max(0, min(100, int(round(float(raw_score)))))
        except (TypeError, ValueError):
            pass
    label = str(owner.get("confidence") or "").strip().lower()
    if label in ("high", "medium", "low"):
        return {"high": 90, "medium": 70, "low": 45}[label]
    if owner.get("status") in ("found", "partial") and owner.get("owner_name"):
        return 60
    return 0


def _owner_evidence_snippets(owner):
    snippets = []
    seen = set()

    def add(text, source="", url=""):
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if not text or text in seen:
            return
        seen.add(text)
        snippets.append({
            "text": text[:500],
            "source": str(source or ""),
            "url": str(url or ""),
        })

    if not isinstance(owner, dict):
        return snippets
    evidence = owner.get("evidence")
    if isinstance(evidence, list):
        for item in evidence:
            if isinstance(item, dict):
                add(item.get("text"), item.get("source") or owner.get("source") or "", item.get("url") or owner.get("evidence_url") or "")
            else:
                add(item, owner.get("source") or "", owner.get("evidence_url") or "")
    else:
        add(
            evidence,
            owner.get("source") or "owner_lookup",
            owner.get("evidence_url") or "",
        )
    if owner.get("website_email"):
        add(
            f"Website email: {owner.get('website_email')}",
            "website",
            owner.get("evidence_url") or owner.get("website") or "",
        )
    return snippets[:5]


def _decorate_lead(lead):
    """Attach effective review, confidence, and evidence fields to a lead copy."""
    if not isinstance(lead, dict):
        return lead
    decorated = dict(lead)
    review = dict(decorated.get("owner_review") or {})
    defaults = _default_owner_review()
    defaults.update({key: value for key, value in review.items() if value is not None or key in ("override", "reviewed_at")})
    if defaults.get("status") not in OWNER_REVIEW_STATUSES:
        defaults["status"] = "unreviewed"
    decorated["owner_review"] = defaults

    owner = dict(decorated.get("owner_info") or {})
    score = _owner_confidence_score(owner)
    if owner:
        if owner.get("confidence_score") in (None, ""):
            owner["confidence_score"] = score
        if not owner.get("confidence") and owner.get("owner_name"):
            owner["confidence"] = _confidence_for_score(score)
    decorated["owner_info"] = owner
    decorated["confidence_score"] = score if owner else 0
    decorated["evidence_snippets"] = _owner_evidence_snippets(owner)
    return decorated


def _strip_lead_internal_fields(lead):
    """Remove secrets (unsubscribe tokens) before returning lead documents to clients."""
    if not isinstance(lead, dict):
        return lead
    cleaned = dict(lead)
    cleaned.pop("unsubscribe_token", None)
    cleaned.pop("unsubscribe_token_created_at", None)
    return cleaned


def _owner_review_queue_reasons(lead, job_owner_status=None):
    """Return the actionable review-queue reasons for a decorated lead."""
    review_status = _owner_review_status(lead)
    if review_status in OWNER_REVIEW_DONE_STATUSES:
        return []
    owner = lead.get("owner_info") or {}
    owner_status = owner.get("status")
    job_owner_status = job_owner_status or lead.get("owner_status")
    attempted = (
        bool(owner)
        or job_owner_status in ("completed", "failed", "cancelled")
        or bool(lead.get("owner_investigated_at"))
    )
    reasons = []
    if review_status == "needs_review":
        reasons.append("needs_review")
    if owner_status == "error" or (not owner and job_owner_status == "failed"):
        reasons.append("error")
    elif owner_status == "partial":
        reasons.append("partial")
    elif owner_status == "not_found":
        reasons.append("not_found")
    elif owner_status == "found" and owner.get("owner_name"):
        if _owner_confidence_score(owner) < 60:
            reasons.append("low_confidence")
    elif attempted and not reasons:
        reasons.append("not_found")
    if review_status == "unreviewed" and reasons:
        reasons.append("unreviewed")
    return reasons


def _normalize_override_confidence(value):
    raw = str(value or "").strip().lower()
    if not raw:
        return 90, "high"
    if raw in ("high", "medium", "low"):
        return {"high": 90, "medium": 70, "low": 45}[raw], raw
    try:
        numeric = float(raw)
    except (TypeError, ValueError):
        return None, None
    if numeric < 0 or numeric > 100:
        return None, None
    score = int(round(numeric))
    return score, _confidence_for_score(score)


def _effective_owner_name(lead):
    owner = lead.get("owner_info") or {}
    return str(owner.get("owner_name") or "").strip()


def _normalize_email_value(value):
    return str(value or "").strip().lower()


def _mask_email(email):
    value = str(email or "").strip()
    if "@" not in value:
        return "***"
    local, domain = value.split("@", 1)
    if not local:
        return f"***@{domain}"
    return f"{local[0]}***@{domain}"


async def add_email_suppression(
    email,
    reason,
    *,
    lead_id=None,
    job_id=None,
    source="",
    details=None,
):
    """Record an address-level suppression and keep the strongest known reason."""
    email = str(email or "").strip()
    email_lower = _normalize_email_value(email)
    reason = reason if reason in SUPPRESSION_PRIORITY else "manual"
    if not email_lower or "@" not in email_lower:
        return {
            "email_lower": email_lower,
            "reason": reason,
            "already_suppressed": False,
            "created": False,
            "previous_reason": None,
        }
    suppressions = getattr(db, "email_suppressions", None)
    if suppressions is None:
        return {
            "email_lower": email_lower,
            "reason": reason,
            "already_suppressed": False,
            "created": False,
            "previous_reason": None,
        }
    now = _now_iso()
    existing = await suppressions.find_one({"email_lower": email_lower}, {"_id": 0})
    if existing:
        previous_reason = existing.get("reason") or reason
        update = {
            "last_reason": reason,
            "last_seen_at": now,
            "updated_at": now,
        }
        if not existing.get("email"):
            update["email"] = email
        if SUPPRESSION_PRIORITY.get(reason, 0) > SUPPRESSION_PRIORITY.get(previous_reason, 0):
            update["reason"] = reason
            if source:
                update["source"] = source
            if lead_id:
                update["lead_id"] = lead_id
            if job_id:
                update["job_id"] = job_id
            if details is not None:
                update["details"] = details
        await suppressions.update_one({"email_lower": email_lower}, {"$set": update})
        return {
            "email_lower": email_lower,
            "reason": update.get("reason", previous_reason),
            "already_suppressed": True,
            "created": False,
            "previous_reason": previous_reason,
        }

    doc = {
        "id": str(uuid.uuid4()),
        "email": email,
        "email_lower": email_lower,
        "reason": reason,
        "last_reason": reason,
        "lead_id": lead_id,
        "job_id": job_id,
        "source": source,
        "details": details or {},
        "created_at": now,
        "updated_at": now,
        "last_seen_at": now,
    }
    try:
        await suppressions.insert_one(doc)
    except Exception:
        # A concurrent writer may have inserted the same address first.
        existing = await suppressions.find_one({"email_lower": email_lower}, {"_id": 0})
        if not existing:
            raise
        previous_reason = existing.get("reason") or reason
        update = {"last_reason": reason, "last_seen_at": now, "updated_at": now}
        if SUPPRESSION_PRIORITY.get(reason, 0) > SUPPRESSION_PRIORITY.get(previous_reason, 0):
            update.update({"reason": reason, "source": source or existing.get("source", ""), "details": details or existing.get("details", {})})
        await suppressions.update_one({"email_lower": email_lower}, {"$set": update})
        return {
            "email_lower": email_lower,
            "reason": update.get("reason", previous_reason),
            "already_suppressed": True,
            "created": False,
            "previous_reason": previous_reason,
        }
    return {
        "email_lower": email_lower,
        "reason": reason,
        "already_suppressed": False,
        "created": True,
        "previous_reason": None,
    }


async def check_outreach_suppression(lead, recipient):
    """Return a human-readable block reason, or None when the send is allowed."""
    recipient_lower = _normalize_email_value(recipient)
    if not recipient_lower or "@" not in recipient_lower:
        return "A valid recipient email address is required"
    suppressions = getattr(db, "email_suppressions", None)
    suppression = None
    if suppressions is not None:
        suppression = await suppressions.find_one(
            {"email_lower": recipient_lower}, {"_id": 0}
        )
    if suppression:
        reason = suppression.get("reason") or "suppressed"
        return f"This recipient is suppressed ({reason}) and cannot be emailed."
    if lead.get("email_opt_out"):
        return "This lead has opted out of email outreach."
    lead_email = _normalize_email_value(lead.get("email"))
    tracking = lead.get("email_tracking") or {}
    tracking_recipient = _normalize_email_value(tracking.get("recipient"))
    if lead_email and recipient_lower == lead_email and lead.get("email_suppressed"):
        return f"This lead's email is marked {lead.get('email_suppressed_reason') or 'suppressed'}."
    if tracking_recipient and recipient_lower == tracking_recipient:
        if tracking.get("status") in TERMINAL_TRACKING_STATUSES:
            return f"Previous email to this recipient is marked {tracking.get('status')}."
        if lead.get("email_suppressed"):
            return f"This recipient is marked {lead.get('email_suppressed_reason') or 'suppressed'}."
    return None


async def update_lead_tracking_status(lead_id, status, timestamp_field, event_name):
    """CAS-update an existing lead's tracking status without touching missing tracking."""
    now = _now_iso()
    for _ in range(6):
        lead = await db.leads.find_one({"id": lead_id}, {"_id": 0, "email_tracking": 1})
        if not lead:
            return None
        existing = lead.get("email_tracking")
        if not isinstance(existing, dict):
            return lead
        if existing.get("status") == status and existing.get(timestamp_field):
            return lead
        tracking = dict(existing)
        tracking["status"] = status
        tracking[timestamp_field] = tracking.get(timestamp_field) or now
        tracking["last_event"] = event_name
        tracking["last_event_at"] = now
        tracking["_rev"] = int(tracking.get("_rev") or 0) + 1
        query = {"id": lead_id}
        if "_rev" in existing:
            query["email_tracking._rev"] = existing.get("_rev")
        else:
            query["email_tracking"] = existing
        result = await db.leads.update_one(query, {"$set": {"email_tracking": tracking}})
        if result.matched_count:
            return lead
    logger.warning("Could not update tracking status for lead %s", lead_id)
    return None


async def mark_lead_opt_out(lead_id, reason="unsubscribe", note=None):
    """Flags a lead as opted out and stops its existing email tracking sequence."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        return None
    now = _now_iso()
    suppression_reason = {
        "unsubscribe": "unsubscribed",
        "manual": "manual",
        "complaint": "complained",
    }.get(reason, reason)
    was_opted_out = bool(lead.get("email_opt_out"))
    await update_lead_tracking_status(lead_id, "unsubscribed", "unsubscribed_at", "unsubscribe")

    note_text = note if note is not None else {
        "unsubscribe": f"Unsubscribed from email outreach on {now[:10]}",
        "manual": f"Manually marked as email opt-out on {now[:10]}",
        "complaint": f"Email complaint recorded on {now[:10]}",
    }.get(reason, f"Email opt-out recorded on {now[:10]}")
    set_fields = {
        "email_opt_out": True,
        "email_opt_out_at": lead.get("email_opt_out_at") or now,
        "email_opt_out_reason": reason,
        "email_suppressed": True,
        "email_suppressed_at": lead.get("email_suppressed_at") or now,
        "email_suppressed_reason": suppression_reason,
        "updated_at": now,
    }
    existing_notes = lead.get("pipeline_notes") or ""
    if note_text and note_text not in existing_notes:
        set_fields["pipeline_notes"] = append_pipeline_note(existing_notes, note_text)
        set_fields["pipeline_updated_at"] = now
    await db.leads.update_one({"id": lead_id}, {"$set": set_fields})
    return {"lead_id": lead_id, "was_opted_out": was_opted_out, "email": lead.get("email")}


async def mark_lead_suppressed_flags(
    lead_id,
    suppression_reason,
    *,
    opt_out=False,
    opt_out_reason="",
    note=None,
):
    """Apply bounce/complaint markers to a lead without replacing existing tracking."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        return None
    now = _now_iso()
    set_fields = {
        "email_suppressed": True,
        "email_suppressed_at": lead.get("email_suppressed_at") or now,
        "email_suppressed_reason": suppression_reason,
        "updated_at": now,
    }
    if opt_out:
        set_fields.update({
            "email_opt_out": True,
            "email_opt_out_at": lead.get("email_opt_out_at") or now,
            "email_opt_out_reason": opt_out_reason or "suppression",
        })
    existing_notes = lead.get("pipeline_notes") or ""
    if note and note not in existing_notes:
        set_fields["pipeline_notes"] = append_pipeline_note(existing_notes, note)
        set_fields["pipeline_updated_at"] = now
    await db.leads.update_one({"id": lead_id}, {"$set": set_fields})
    return {"lead_id": lead_id, "email": lead.get("email")}


async def create_unsubscribe_token(lead, recipient):
    """Return a valid token for this lead/recipient, creating one when needed."""
    lower = _normalize_email_value(recipient)
    existing_token = str(lead.get("unsubscribe_token") or "").strip()
    tokens = getattr(db, "unsubscribe_tokens", None)
    if existing_token and tokens is not None:
        existing = await tokens.find_one({"token": existing_token}, {"_id": 0})
        if (
            existing
            and existing.get("lead_id") == lead.get("id")
            and existing.get("email_lower") == lower
            and not existing.get("used_at")
        ):
            return existing_token
    token = secrets.token_urlsafe(32)
    now = _now_iso()
    if tokens is None:
        return token
    await tokens.insert_one({
        "token": token,
        "email": recipient,
        "email_lower": lower,
        "lead_id": lead.get("id"),
        "job_id": lead.get("job_id"),
        "created_at": now,
        "used_at": None,
        "last_used_at": None,
        "source": "outreach",
    })
    return token


async def resolve_unsubscribe_token(token):
    token = str(token or "").strip()
    if not token or len(token) > 256:
        return None
    tokens = getattr(db, "unsubscribe_tokens", None)
    doc = await tokens.find_one({"token": token}, {"_id": 0}) if tokens is not None else None
    if doc:
        return doc
    # Fallback for legacy leads that stored a token before the collection existed.
    lead = await db.leads.find_one(
        {"unsubscribe_token": token},
        {"_id": 0, "id": 1, "email": 1, "job_id": 1},
    )
    if not lead:
        return None
    return {
        "token": token,
        "email": lead.get("email") or "",
        "email_lower": _normalize_email_value(lead.get("email")),
        "lead_id": lead.get("id"),
        "job_id": lead.get("job_id"),
        "created_at": None,
        "used_at": None,
        "last_used_at": None,
        "source": "lead",
    }


async def perform_unsubscribe(token_doc, source="link"):
    """Record an unsubscribe idempotently; works even if the lead was deleted."""
    if not token_doc:
        return None
    token = token_doc.get("token") or ""
    lead_id = token_doc.get("lead_id")
    email = str(token_doc.get("email") or "").strip()
    lead_before = await db.leads.find_one({"id": lead_id}, {"_id": 0}) if lead_id else None
    if not email and lead_before:
        email = lead_before.get("email") or ""
    email_lower = _normalize_email_value(email)
    if not email_lower or "@" not in email_lower:
        return None
    now = _now_iso()
    suppression = await add_email_suppression(
        email,
        "unsubscribed",
        lead_id=lead_id if lead_before else None,
        job_id=(token_doc.get("job_id") or (lead_before or {}).get("job_id")),
        source=source,
        details={"channel": "email", "source": source},
    )
    was_opted_out = bool(lead_before and lead_before.get("email_opt_out"))
    if lead_before:
        await mark_lead_opt_out(lead_before["id"], "unsubscribe")

    tokens = getattr(db, "unsubscribe_tokens", None)
    existing_token = (
        await tokens.find_one({"token": token}, {"_id": 0}) if tokens is not None else None
    )
    if existing_token:
        token_update = {"last_used_at": now}
        if not existing_token.get("used_at"):
            token_update["used_at"] = now
            token_update["used_source"] = source
        await tokens.update_one({"token": token}, {"$set": token_update})
    elif token and tokens is not None:
        await tokens.insert_one({
            "token": token,
            "email": email,
            "email_lower": email_lower,
            "lead_id": lead_id,
            "job_id": token_doc.get("job_id"),
            "created_at": now,
            "used_at": now,
            "last_used_at": now,
            "used_source": source,
            "source": token_doc.get("source") or "lead",
        })

    already = (not suppression.get("created")) and (not lead_before or was_opted_out)
    if not already:
        await record_audit_event(
            "email.unsubscribed",
            f"Unsubscribed {_mask_email(email)} from outreach emails",
            job_id=token_doc.get("job_id") or (lead_before or {}).get("job_id"),
            lead_id=lead_before.get("id") if lead_before else None,
            entity_type="lead",
            entity_id=lead_before.get("id") if lead_before else _mask_email(email),
            details={
                "email_masked": _mask_email(email),
                "reason": "unsubscribed",
                "source": source,
                "previous_suppression_reason": suppression.get("previous_reason"),
            },
        )
    return {
        "status": "unsubscribed",
        "unsubscribed": True,
        "already_unsubscribed": bool(already),
        "email": email,
        "masked_email": _mask_email(email),
        "lead_id": lead_before.get("id") if lead_before else None,
        "suppression_reason": suppression.get("reason") or "unsubscribed",
        "_token": token,
        "_job_id": token_doc.get("job_id") or (lead_before or {}).get("job_id"),
    }


def _review_provider_mode():
    if REVIEW_PROVIDER_URL:
        return "custom"
    if GOOGLE_PLACES_KEY:
        return "google_places"
    return "none"


def _review_provider_name():
    mode = _review_provider_mode()
    if mode == "custom":
        return REVIEW_PROVIDER_NAME or "Custom review provider"
    if mode == "google_places":
        return REVIEW_PROVIDER_NAME or "Google Places"
    return REVIEW_PROVIDER_NAME or ""


def _extract_place_id(lead):
    candidates = [lead.get("place_id")]
    place_url = str(lead.get("place_url") or "")
    for pattern in (
        r"[?&]query_place_id=([^&#]+)",
        r"[?&]place_id=([^&#]+)",
        r"place_id:([^/?#&]+)",
    ):
        match = re.search(pattern, place_url)
        if match:
            candidates.append(unquote(match.group(1)))
    for value in candidates:
        value = str(value or "").strip()
        if value.startswith("places/"):
            value = value[len("places/"):]
        if value:
            return value[:300]
    return ""


class ReviewProviderError(Exception):
    def __init__(self, message, status_code=502):
        super().__init__(message)
        self.status_code = status_code


def _first_value(mappings, keys):
    for mapping in mappings:
        if not isinstance(mapping, dict):
            continue
        for key in keys:
            value = mapping.get(key)
            if value is not None and value != "":
                return value
    return None


def _coerce_rating(value):
    if isinstance(value, dict):
        value = _first_value([value], ("rating", "value", "stars"))
    try:
        rating = float(value)
    except (TypeError, ValueError):
        return None
    if rating < 1 or rating > 5:
        return None
    return round(rating, 2)


def _coerce_count(value):
    try:
        count = int(float(value))
    except (TypeError, ValueError):
        return None
    return max(0, count)


def _provider_text(value):
    if isinstance(value, dict):
        for key in ("text", "value", "content", "snippet"):
            if value.get(key):
                return str(value[key])
        return ""
    return str(value or "")


def _normalize_provider_payload(payload, provider_name, lead=None):
    """Normalize custom-provider and Google Places payloads into a stable shape."""
    if isinstance(payload, list):
        root = {"reviews": payload}
    elif isinstance(payload, dict):
        root = payload
    else:
        raise ReviewProviderError(f"{provider_name} returned an invalid response", 502)

    data = root.get("data")
    result = root.get("result")
    nested = [data] if isinstance(data, dict) else []
    if isinstance(result, dict):
        nested.append(result)

    raw_reviews = root.get("reviews")
    if raw_reviews is None:
        for mapping in nested:
            if mapping.get("reviews") is not None:
                raw_reviews = mapping.get("reviews")
                break
    if raw_reviews is None and isinstance(data, list):
        raw_reviews = data
    if raw_reviews is None:
        raw_reviews = []
    if not isinstance(raw_reviews, list):
        raise ReviewProviderError(f"{provider_name} returned an invalid reviews payload", 502)

    mappings = [root] + nested
    reviews = []
    for item in raw_reviews[:50]:
        if not isinstance(item, dict):
            continue
        text = ""
        for key in ("text", "snippet", "comment", "content", "review", "review_text"):
            if item.get(key) is not None:
                text = _provider_text(item.get(key)).strip()
                if text:
                    break
        rating = _coerce_rating(item.get("rating", item.get("stars")))
        if rating is None:
            rating = _coerce_rating(item.get("score"))
        # Skip entries that cannot be tied to a valid 1-5 star rating or have no text.
        if rating is None or not text:
            continue
        author_raw = _first_value(
            [item],
            (
                "author", "author_name", "authorName", "authorAttribution",
                "reviewer", "reviewer_name", "user",
            ),
        )
        if isinstance(author_raw, dict):
            author_raw = _first_value(
                [author_raw], ("displayName", "name", "display_name", "author_name")
            )
        published = _first_value(
            [item],
            ("published_at", "publishTime", "publishedAt", "time", "date", "created_at"),
        )
        if isinstance(published, dict):
            published = _first_value([published], ("text", "value", "date"))
        reviews.append({
            "rating": rating,
            "text": text[:5000],
            "author": str(author_raw or "")[:200],
            "published_at": str(published or "")[:80],
            "source": provider_name,
        })

    rating = _coerce_rating(_first_value(mappings, ("rating", "average_rating", "averageRating", "google_rating")))
    review_count = _coerce_count(_first_value(mappings, ("review_count", "userRatingCount", "user_rating_count", "total_reviews", "totalRatings", "rating_count")))
    source_url = _first_value(mappings, ("source_url", "url", "googleMapsUri", "provider_url"))
    if not isinstance(source_url, str) or not re.match(r"^https?://", source_url, re.I):
        source_url = (lead or {}).get("place_url") or ""
    return {
        "reviews": reviews,
        "rating": rating,
        "review_count": review_count,
        "provider": provider_name,
        "source_url": source_url,
    }


async def fetch_lead_reviews_from_provider(lead):
    """Fetch reviews for one lead from the configured custom or Google provider."""
    mode = _review_provider_mode()
    provider_name = _review_provider_name()
    if mode == "none":
        raise ReviewProviderError("Review provider is not configured", 503)

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            if mode == "custom":
                headers = {"Content-Type": "application/json", "Accept": "application/json"}
                if REVIEW_PROVIDER_API_KEY:
                    headers["Authorization"] = f"Bearer {REVIEW_PROVIDER_API_KEY}"
                body = {
                    "name": lead.get("name") or "",
                    "address": lead.get("address") or "",
                    "phone": lead.get("phone") or "",
                    "website": lead.get("website") or "",
                    "place_id": _extract_place_id(lead),
                    "place_url": lead.get("place_url") or "",
                }
                response = await client.post(REVIEW_PROVIDER_URL, json=body, headers=headers)
            else:
                place_id = _extract_place_id(lead)
                if not place_id:
                    raise ReviewProviderError(
                        "This lead has no Google place ID or Maps URL; set REVIEW_PROVIDER_URL for a custom provider",
                        400,
                    )
                headers = {
                    "X-Goog-Api-Key": GOOGLE_PLACES_KEY,
                    "X-Goog-FieldMask": "id,displayName,rating,userRatingCount,reviews,googleMapsUri",
                }
                response = await client.get(
                    f"https://places.googleapis.com/v1/places/{quote(place_id, safe='')}",
                    headers=headers,
                )
    except ReviewProviderError:
        raise
    except httpx.TimeoutException as exc:
        logger.warning("Review provider %s timed out", provider_name)
        raise ReviewProviderError(f"{provider_name} timed out", 504) from exc
    except Exception as exc:
        logger.warning("Review provider %s request failed: %s", provider_name, type(exc).__name__)
        raise ReviewProviderError(f"Could not reach {provider_name}", 502) from exc

    if response.status_code >= 400:
        logger.warning("Review provider %s returned HTTP %s", provider_name, response.status_code)
        raise ReviewProviderError(
            f"{provider_name} returned HTTP {response.status_code}",
            502,
        )
    try:
        payload = response.json()
    except Exception as exc:
        raise ReviewProviderError(f"{provider_name} returned invalid JSON", 502) from exc
    return _normalize_provider_payload(payload, provider_name, lead=lead)


def _apply_merged_fields(primary, duplicate):
    """Fill gaps on a primary lead from a duplicate; returns the fields changed."""
    changed = []

    def is_missing(value):
        return value is None or value == "" or value == [] or value == {}

    scalar_fields = [
        "name", "address", "phone", "website", "source_url", "place_url", "place_id",
        "email", "email_status", "category", "location",
    ]
    for field in scalar_fields:
        if is_missing(primary.get(field)) and not is_missing(duplicate.get(field)):
            primary[field] = duplicate.get(field)
            changed.append(field)

    for field in ("rating", "review_count"):
        if is_missing(primary.get(field)) and not is_missing(duplicate.get(field)):
            primary[field] = duplicate.get(field)
            changed.append(field)

    review_fields = [
        "review_analysis", "reviews", "reviews_source", "reviews_synced_at",
        "reviews_synced_count", "reviews_provider",
    ]
    if is_missing(primary.get("review_analysis")) and not is_missing(duplicate.get("review_analysis")):
        for field in review_fields:
            if duplicate.get(field) is not None and primary.get(field) is None:
                primary[field] = duplicate.get(field)
        changed.append("review_analysis")

    if not _effective_owner_name(primary) and _effective_owner_name(duplicate):
        for field in ("owner_info", "owner_review", "auto_owner_info"):
            primary[field] = duplicate.get(field)
        changed.append("owner_info")

    tracking_rank = dict(TRACKING_RANK)
    tracking_rank.update({"bounced": 10, "complained": 10, "unsubscribed": 10})
    primary_tracking = primary.get("email_tracking") or {}
    duplicate_tracking = duplicate.get("email_tracking") or {}
    if duplicate_tracking and (
        not primary_tracking
        or tracking_rank.get(duplicate_tracking.get("status"), -1)
        > tracking_rank.get(primary_tracking.get("status"), -1)
    ):
        primary["email_tracking"] = duplicate_tracking
        primary["outreach_email_id"] = duplicate.get("outreach_email_id") or primary.get("outreach_email_id")
        changed.append("email_tracking")
    elif not primary.get("outreach_email_id") and duplicate.get("outreach_email_id"):
        primary["outreach_email_id"] = duplicate.get("outreach_email_id")
        changed.append("outreach_email_id")

    primary_history = list(primary.get("outreach_history") or [])
    duplicate_history = list(duplicate.get("outreach_history") or [])
    if duplicate_history:
        merged_history = {}
        for entry in primary_history + duplicate_history:
            if not isinstance(entry, dict):
                continue
            key = entry.get("email_id") or entry.get("content_hash") or json.dumps(entry, sort_keys=True, default=str)
            merged_history[key] = entry
        combined = sorted(
            merged_history.values(),
            key=lambda e: str(e.get("sent_at") or ""),
        )[-100:]
        if combined != primary_history:
            primary["outreach_history"] = combined
            changed.append("outreach_history")

    primary_status = primary.get("pipeline_status") or "new"
    duplicate_status = duplicate.get("pipeline_status") or "new"
    if primary_status == "new" and duplicate_status != "new":
        primary["pipeline_status"] = duplicate_status
        primary["pipeline_updated_at"] = duplicate.get("pipeline_updated_at")
        primary["pipeline_notes"] = duplicate.get("pipeline_notes")
        changed.append("pipeline_status")
    elif duplicate.get("pipeline_notes"):
        existing_notes = primary.get("pipeline_notes") or ""
        dup_notes = duplicate.get("pipeline_notes") or ""
        if dup_notes not in existing_notes:
            primary["pipeline_notes"] = append_pipeline_note(existing_notes, dup_notes)
            changed.append("pipeline_notes")

    for field in (
        "email_opt_out", "email_opt_out_at", "email_opt_out_reason",
        "email_suppressed", "email_suppressed_at", "email_suppressed_reason",
        "unsubscribe_token", "unsubscribe_token_created_at",
    ):
        if is_missing(primary.get(field)) and not is_missing(duplicate.get(field)):
            primary[field] = duplicate.get(field)
            changed.append(field)

    primary_merged = list(primary.get("merged_from") or [])
    for duplicate_id in ([duplicate.get("id")] + list(duplicate.get("merged_from") or [])):
        if duplicate_id and duplicate_id not in primary_merged:
            primary_merged.append(duplicate_id)
    if primary_merged != list(primary.get("merged_from") or []):
        primary["merged_from"] = primary_merged
        changed.append("merged_from")
    return changed


def _duplicate_recommended_primary(leads):
    def rank(lead):
        score = 0
        if lead.get("name"):
            score += 2
        if lead.get("address"):
            score += 2
        if lead.get("phone"):
            score += 2
        if lead.get("website"):
            score += 2
        if lead.get("email"):
            score += 3
        if lead.get("owner_info") and lead["owner_info"].get("owner_name"):
            score += 2
        if _owner_review_status(lead) in ("approved", "overridden"):
            score += 2
        if (lead.get("pipeline_status") or "new") != "new":
            score += 2
        if lead.get("email_tracking") or lead.get("outreach_history"):
            score += 3
        return (-score, str(lead.get("created_at") or "9999-12-31"), str(lead.get("id") or ""))

    return sorted(leads, key=rank)[0]


def _lead_matches_export_filters(lead, request):
    pipeline_status = lead.get("pipeline_status") or "new"
    if request.status_filter != "all" and pipeline_status != request.status_filter:
        return False
    if request.email_filter == "found" and not str(lead.get("email") or "").strip():
        return False
    if request.email_filter == "missing" and str(lead.get("email") or "").strip():
        return False
    if request.site_filter == "has" and not str(lead.get("website") or "").strip():
        return False
    if request.site_filter == "none" and str(lead.get("website") or "").strip():
        return False
    score = lead.get("lead_score")
    try:
        score = int(round(float(score)))
    except (TypeError, ValueError):
        score = 0
    if request.score_filter == "hot" and score < 70:
        return False
    if request.score_filter == "warm" and not (40 <= score < 70):
        return False
    if request.score_filter == "cold" and score >= 40:
        return False
    search = (request.search or "").strip().lower()
    if search:
        haystack = " ".join(
            str(lead.get(field) or "")
            for field in ("name", "address", "phone", "email", "website")
        ).lower()
        if search not in haystack:
            return False
    return True


def _sort_export_leads(leads, sort_field, sort_dir):
    numeric_fields = {"lead_score", "rating", "review_count"}

    def is_null(lead):
        value = lead.get(sort_field)
        return value is None or value == ""

    def key(lead):
        value = lead.get(sort_field)
        if sort_field == "name":
            return str(value or "").casefold()
        if sort_field in numeric_fields:
            try:
                return float(value or 0)
            except (TypeError, ValueError):
                return 0.0
        return str(value or "")

    non_null = [lead for lead in leads if not is_null(lead)]
    nulls = [lead for lead in leads if is_null(lead)]
    non_null.sort(key=key, reverse=(sort_dir == "desc"))
    nulls.sort(key=lambda lead: str(lead.get("id") or ""))
    return non_null + nulls


def _build_export_csv(leads, job_lookup=None):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=CSV_EXPORT_FIELDS)
    writer.writeheader()
    for raw_lead in leads:
        lead = _decorate_lead(raw_lead)
        review = lead.get("review_analysis") or {}
        opportunities = review.get("service_opportunities", []) or []
        owner = lead.get("owner_info") or {}
        review_state = lead.get("owner_review") or {}
        tracking = lead.get("email_tracking") or {}
        job = (job_lookup or {}).get(lead.get("job_id")) or {}
        writer.writerow({
            "name": _csv_safe(lead.get("name", "")),
            "address": _csv_safe(lead.get("address", "")),
            "phone": _csv_safe(lead.get("phone", "")),
            "website": _csv_safe(lead.get("website", "")),
            "email": _csv_safe(lead.get("email", "")),
            "rating": _csv_safe(lead.get("rating", "")),
            "review_count": _csv_safe(lead.get("review_count", "")),
            "lead_score": _csv_safe(lead.get("lead_score", "")),
            "pipeline_status": _csv_safe(lead.get("pipeline_status", "new")),
            "score_reasons": _csv_safe("; ".join(lead.get("score_reasons", []))),
            "pain_points": _csv_safe("; ".join(review.get("pain_points", []))),
            "service_opportunities": _csv_safe("; ".join([o.get("service", "") for o in opportunities])),
            "sample_quotes": _csv_safe(" | ".join([q for o in opportunities for q in o.get("quotes", [])])),
            "job_id": _csv_safe(lead.get("job_id", "")),
            "job_category": _csv_safe(job.get("category") or lead.get("category") or ""),
            "job_location": _csv_safe(job.get("location") or lead.get("location") or ""),
            "place_id": _csv_safe(_extract_place_id(lead)),
            "owner_name": _csv_safe(owner.get("owner_name", "")),
            "owner_title": _csv_safe(owner.get("owner_title", "")),
            "owner_confidence": _csv_safe(owner.get("confidence", "")),
            "owner_confidence_score": _csv_safe(lead.get("confidence_score", "")),
            "owner_source": _csv_safe(owner.get("source", "")),
            "owner_evidence": _csv_safe(owner.get("evidence", "")),
            "owner_evidence_url": _csv_safe(owner.get("evidence_url", "")),
            "owner_review_status": _csv_safe(review_state.get("status", "unreviewed")),
            "owner_review_note": _csv_safe(review_state.get("note", "")),
            "email_status": _csv_safe(lead.get("email_status", "")),
            "email_tracking_status": _csv_safe(tracking.get("status", "")),
            "email_opted_out": _csv_safe("yes" if lead.get("email_opt_out") else "no"),
            "reviews_source": _csv_safe(lead.get("reviews_source", "")),
            "reviews_synced_at": _csv_safe(lead.get("reviews_synced_at", "")),
        })
    return output.getvalue()


def _sanitize_filename_part(value, fallback="leads"):
    raw = re.sub(r"[\r\n]+", " ", str(value or "")).strip()
    ascii_name = raw.encode("ascii", "ignore").decode("ascii")
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_name).strip("._-")[:100]
    return raw or fallback, ascii_name or fallback


def _content_disposition(raw_name, ascii_name, extension=".csv"):
    encoded_name = quote(raw_name, safe="") + extension
    return f"attachment; filename=\"{ascii_name}{extension}\"; filename*=UTF-8''{encoded_name}"


async def _job_cancel_requested(job_id):
    job = await db.scrape_jobs.find_one(
        {"id": job_id}, {"_id": 0, "cancel_requested": 1, "owner_cancel_requested": 1}
    )
    if not job:
        return False
    return bool(job.get("cancel_requested"))


async def _raise_if_job_cancelled(job_id):
    if await _job_cancel_requested(job_id):
        raise JobCancelled(f"Job {job_id} was cancelled by the user")


async def _owner_cancel_requested(job_id):
    job = await db.scrape_jobs.find_one(
        {"id": job_id}, {"_id": 0, "owner_cancel_requested": 1}
    )
    return bool(job and job.get("owner_cancel_requested"))


async def _finalize_cancelled_scrape_job(job_id, message):
    """Mark a scrape job as cancelled after its runner observed the request."""
    now = _now_iso()
    await db.scrape_jobs.update_one(
        {"id": job_id},
        {"$set": {
            "status": "cancelled",
            "cancelled_at": now,
            "cancel_requested": False,
            "cancel_requested_at": None,
            "error_message": "Cancelled by user",
            "failed_stage": None,
            "error_log_id": None,
            "progress": 0,
        }},
    )
    await record_audit_event(
        "job.cancelled",
        message,
        job_id=job_id,
        entity_type="job",
        entity_id=job_id,
        details={"status": "cancelled"},
    )


async def _finalize_cancelled_derived_task(job_id, job_filter, task, message):
    """Stop a derived task while preserving the completed job's lead data."""
    now = _now_iso()
    await db.scrape_jobs.update_one(
        job_filter,
        {"$set": {
            "status": "completed",
            "progress": 100,
            "active_task": None,
            "active_run_id": None,
            "active_started_at": None,
            "active_completed_at": now,
            "cancel_requested": False,
            "cancel_requested_at": None,
            "last_task_cancelled": True,
            "task_cancelled_at": now,
            "warning_message": "Task cancelled by user; leads preserved",
            "error_message": None,
            "failed_stage": None,
            "error_log_id": None,
        }},
    )
    await record_audit_event(
        "task.cancelled",
        message,
        job_id=job_id,
        entity_type="job",
        entity_id=job_id,
        details={"task": task},
    )


# ========================================================
# API ROUTES
# ========================================================

@api_router.get("/")
async def root():
    return {"message": "LeadHunter API"}


@api_router.get("/config")
async def get_config():
    review_mode = _review_provider_mode()
    return {
        "scraper_ready": True,
        "google_places_configured": bool(GOOGLE_PLACES_KEY),
        "resend_configured": bool(RESEND_API_KEY),
        "resend_webhook_configured": bool(RESEND_WEBHOOK_SECRET),
        "review_provider_configured": review_mode != "none",
        "review_provider_name": _review_provider_name() if review_mode != "none" else "",
        "review_provider_mode": review_mode,
        "public_base_url_configured": bool(PUBLIC_BASE_URL),
        "reply_to_configured": bool(OUTREACH_REPLY_TO),
    }


@api_router.get("/errors")
async def get_error_log(limit: int = 50):
    """Return the most recent application errors for the in-app log viewer."""
    limit = max(1, min(limit, 200))
    errors = (
        await db.error_logs.find({}, {"_id": 0})
        .sort("timestamp", -1)
        .limit(limit)
        .to_list(limit)
    )
    total = await db.error_logs.count_documents({})
    return {
        "errors": errors,
        "total": total,
        "log_file": Path(ERROR_LOG_FILE).name,
    }


@api_router.post("/errors/client")
async def report_client_error(req: ClientErrorRequest):
    """Record an uncaught frontend error in the same persistent error log."""
    await record_error(
        "frontend",
        req.message,
        stage=req.source or "ui",
        error_type="ClientError",
        traceback_text=req.stack,
        context=req.context,
    )
    return {"status": "logged"}


async def backfill_job_errors():
    """Make failed jobs created before error logging existed visible in the log."""
    failed_jobs = await db.scrape_jobs.find(
        {"status": "error", "error_message": {"$nin": [None, ""]}}, {"_id": 0}
    ).sort("created_at", 1).to_list(200)
    added = 0
    for job in failed_jobs:
        exists = await db.error_logs.find_one({
            "job_id": job.get("id"),
            "source": {"$in": ["scrape", "batch_scrape"]},
        })
        if exists:
            continue
        await db.error_logs.insert_one({
            "id": str(uuid.uuid4()),
            "timestamp": job.get("created_at") or datetime.now(timezone.utc).isoformat(),
            "level": "error",
            "source": "batch_scrape" if job.get("batch") else "scrape",
            "stage": "unknown",
            "message": _truncate_log_text(job.get("error_message", ""), 4000),
            "error_type": "",
            "traceback": None,
            "job_id": job.get("id"),
            "category": job.get("category", ""),
            "location": job.get("location", ""),
            "context": {"backfilled_from_job": True},
        })
        added += 1
    if added:
        logger.warning(f"Backfilled {added} pre-existing failed scrape job(s) into the error log")
    return added


@api_router.post("/scrape")
async def start_scrape(req: ScrapeRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())
    job = {
        "id": job_id,
        "category": req.category,
        "location": req.location,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "total_leads": 0,
        "emails_found": 0,
        "progress": 0,
        "error_message": None,
        "cancel_requested": False,
        "cancel_requested_at": None,
        "owner_cancel_requested": False,
        "owner_cancel_requested_at": None,
    }
    await db.scrape_jobs.insert_one(job)
    job.pop("_id", None)
    await record_audit_event(
        "job.created",
        f"Scrape job created for {req.category} in {req.location}",
        job_id=job_id,
        entity_type="job",
        entity_id=job_id,
        details={
            "category": req.category,
            "location": req.location,
            "source": "places_api" if GOOGLE_PLACES_KEY else "scraper",
        },
    )

    # Use Google Places API if key is available, otherwise Playwright
    if GOOGLE_PLACES_KEY:
        background_tasks.add_task(run_scrape_job_places_api, job_id, req.category, req.location)
    else:
        background_tasks.add_task(run_scrape_job, job_id, req.category, req.location)

    return job


@api_router.get("/scrape/jobs")
async def get_jobs():
    return await db.scrape_jobs.find({}, {"_id": 0}).sort([("created_at", -1), ("id", 1)]).to_list(None)


@api_router.get("/scrape/jobs/{job_id}")
async def get_job(job_id: str):
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    leads = await db.leads.find({"job_id": job_id}, {"_id": 0}).to_list(None)
    job["leads"] = [
        _decorate_lead(_strip_lead_internal_fields(lead)) for lead in leads
    ]
    return job


@api_router.delete("/scrape/jobs/{job_id}")
async def delete_job(job_id: str):
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    active_statuses = {
        "pending", "scraping", "extracting_emails", "enriching", "analyzing_reviews",
    }
    if (
        job.get("status") in active_statuses
        or job.get("owner_status") == "running"
        or job.get("active_task")
    ):
        raise HTTPException(
            status_code=409,
            detail="Job is currently running a task; wait for it to finish before deleting",
        )

    try:
        lead_ids = [
            lead["id"]
            async for lead in db.leads.find(
                {"job_id": job_id}, {"_id": 0, "id": 1}
            )
        ]
        if lead_ids:
            await db.email_events.delete_many({"lead_id": {"$in": lead_ids}})
            await db.email_tracking.delete_many({"lead_id": {"$in": lead_ids}})
        await db.leads.delete_many({"job_id": job_id})
        result = await db.scrape_jobs.delete_one({"id": job_id})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Job not found")
    except HTTPException:
        raise
    except Exception as e:
        await record_error(
            "delete_job",
            f"Failed to delete job {job_id}: {e}",
            stage="delete_job",
            error=e,
            job_id=job_id,
            category=job.get("category"),
            location=job.get("location"),
        )
        raise HTTPException(status_code=500, detail="Could not fully delete the job. Please retry.")
    await record_audit_event(
        "job.deleted",
        f"Deleted job {job_id} and {len(lead_ids)} lead(s)",
        job_id=job_id,
        entity_type="job",
        entity_id=job_id,
        details={
            "job_id": job_id,
            "category": job.get("category"),
            "location": job.get("location"),
            "leads_deleted": len(lead_ids),
        },
    )
    return {"status": "deleted"}


async def _start_derived_task(job_id, task, runner, background_tasks):
    """Validate and atomically start an email/enrichment/review task."""
    job = await db.scrape_jobs.find_one(
        {"id": job_id}, {"_id": 0, "id": 1, "status": 1, "active_task": 1}
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("status") != "completed":
        raise HTTPException(
            status_code=409,
            detail="Job must be completed before starting this task",
        )
    lead_count = await db.leads.count_documents({"job_id": job_id})
    if lead_count == 0:
        raise HTTPException(status_code=400, detail="Job has no leads to process")
    run_id = await claim_derived_run(job_id, task)
    if not run_id:
        raise HTTPException(
            status_code=409,
            detail="Another task is already running for this job",
        )
    background_tasks.add_task(runner, job_id, run_id)
    await record_audit_event(
        "task.started",
        f"Started {task} task for job {job_id}",
        job_id=job_id,
        entity_type="job",
        entity_id=job_id,
        details={"task": task, "run_id": run_id},
    )
    return {"status": "started", "run_id": run_id}


@api_router.post("/scrape/jobs/{job_id}/extract-emails")
async def start_email_extraction(job_id: str, background_tasks: BackgroundTasks):
    return await _start_derived_task(
        job_id, "email_extraction", run_email_extraction, background_tasks
    )


@api_router.post("/scrape/jobs/{job_id}/analyze-reviews")
async def start_review_analysis(job_id: str, background_tasks: BackgroundTasks):
    return await _start_derived_task(
        job_id, "review_analysis", run_review_analysis, background_tasks
    )


@api_router.post("/scrape/jobs/{job_id}/enrich")
async def start_enrichment(job_id: str, background_tasks: BackgroundTasks):
    """Re-enrich leads missing website/phone/email by Googling each business."""
    return await _start_derived_task(
        job_id, "enrichment", run_data_enrichment, background_tasks
    )


@api_router.post("/scrape/jobs/{job_id}/investigate")
async def start_investigation(job_id: str, background_tasks: BackgroundTasks, force: bool = False):
    """Run owner investigation on all leads in a job."""
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0, "id": 1})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    run_id = await claim_owner_run(job_id, force=force)
    if not run_id:
        raise HTTPException(status_code=409, detail="Owner lookup is already running for this job")
    background_tasks.add_task(run_owner_investigation, job_id, None, force, run_id)
    return {"status": "started", "run_id": run_id}


@api_router.post("/leads/investigate-bulk")
async def investigate_bulk(req: InvestigateRequest, background_tasks: BackgroundTasks):
    """Investigate specific leads by ID."""
    if not req.lead_ids or not isinstance(req.lead_ids, list):
        raise HTTPException(status_code=400, detail="No lead IDs provided")
    if len(req.lead_ids) > 200:
        raise HTTPException(status_code=400, detail="Maximum 200 leads per owner lookup request")
    lead_ids = []
    for lead_id in req.lead_ids:
        if not isinstance(lead_id, str) or not lead_id.strip():
            raise HTTPException(status_code=400, detail="Every lead ID must be a non-empty string")
        if lead_id not in lead_ids:
            lead_ids.append(lead_id)
    leads = await db.leads.find({"id": {"$in": lead_ids}}, {"_id": 0, "id": 1, "job_id": 1}).to_list(None)
    if len(leads) != len(lead_ids):
        raise HTTPException(status_code=404, detail="One or more leads were not found")
    job_ids = {lead.get("job_id") for lead in leads if lead.get("job_id")}
    if len(job_ids) != 1:
        raise HTTPException(status_code=400, detail="All selected leads must belong to the same job")
    job_id = next(iter(job_ids))
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0, "id": 1})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    run_id = await claim_owner_run(job_id, force=True)
    if not run_id:
        raise HTTPException(status_code=409, detail="Owner lookup is already running for this job")
    # Explicitly selected leads are always re-checked, even if a prior owner
    # name exists, so a single lead can be retried after a site update.
    background_tasks.add_task(run_owner_investigation, job_id, lead_ids, True, run_id)
    return {"status": "started", "count": len(lead_ids), "run_id": run_id}


@api_router.post("/scrape/batch")
async def start_batch_scrape(req: BatchScrapeRequest, background_tasks: BackgroundTasks):
    """Start a scrape for one category across multiple locations."""
    if not req.locations or len(req.locations) == 0:
        raise HTTPException(status_code=400, detail="At least one location required")
    if len(req.locations) > 10:
        raise HTTPException(status_code=400, detail="Maximum 10 locations per batch")

    job_id = str(uuid.uuid4())
    job = {
        "id": job_id,
        "category": req.category,
        "location": " + ".join(req.locations),
        "locations": req.locations,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "total_leads": 0,
        "emails_found": 0,
        "progress": 0,
        "error_message": None,
        "current_location": None,
        "batch": True,
        "cancel_requested": False,
        "cancel_requested_at": None,
        "owner_cancel_requested": False,
        "owner_cancel_requested_at": None,
    }
    await db.scrape_jobs.insert_one(job)
    job.pop("_id", None)
    await record_audit_event(
        "job.created",
        f"Batch scrape job created for {req.category} in {len(req.locations)} location(s)",
        job_id=job_id,
        entity_type="job",
        entity_id=job_id,
        details={
            "category": req.category,
            "locations": list(req.locations),
            "source": "batch",
        },
    )

    background_tasks.add_task(run_batch_scrape, job_id, req.category, req.locations)
    return job


@api_router.patch("/leads/{lead_id}/status")
async def update_lead_status(lead_id: str, body: LeadStatusUpdate):
    """Update a lead's pipeline status."""
    valid = ["new", "contacted", "interested", "closed_won", "closed_lost"]
    if body.status not in valid:
        raise HTTPException(status_code=400, detail=f"Status must be one of: {', '.join(valid)}")
    lead = await db.leads.find_one(
        {"id": lead_id}, {"_id": 0, "id": 1, "job_id": 1, "pipeline_status": 1}
    )
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    previous_status = lead.get("pipeline_status") or "new"
    result = await db.leads.update_one(
        {"id": lead_id},
        {"$set": {
            "pipeline_status": body.status,
            "pipeline_updated_at": datetime.now(timezone.utc).isoformat(),
        }}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")
    if previous_status != body.status:
        await record_audit_event(
            "lead.status.changed",
            f"Pipeline status changed from {previous_status} to {body.status}",
            job_id=lead.get("job_id"),
            lead_id=lead_id,
            entity_type="lead",
            entity_id=lead_id,
            details={
                "field": "pipeline_status",
                "before": previous_status,
                "after": body.status,
            },
        )
    return {"status": "updated", "pipeline_status": body.status}


@api_router.patch("/leads/{lead_id}/notes")
async def update_lead_notes(lead_id: str, body: LeadNotesUpdate):
    """Update a lead's pipeline notes (manual tracking for calls, meetings, etc.)."""
    lead = await db.leads.find_one(
        {"id": lead_id}, {"_id": 0, "id": 1, "job_id": 1, "pipeline_notes": 1}
    )
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    previous_notes = lead.get("pipeline_notes") or ""
    result = await db.leads.update_one(
        {"id": lead_id},
        {"$set": {"pipeline_notes": body.notes, "pipeline_updated_at": datetime.now(timezone.utc).isoformat()}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")
    if previous_notes != body.notes:
        await record_audit_event(
            "lead.notes.updated",
            "Pipeline notes updated",
            job_id=lead.get("job_id"),
            lead_id=lead_id,
            entity_type="lead",
            entity_id=lead_id,
            details={
                "field": "pipeline_notes",
                "before_length": len(previous_notes),
                "after_length": len(body.notes or ""),
                "before_preview": previous_notes[:160],
                "after_preview": (body.notes or "")[:160],
            },
        )
    return {"status": "updated"}


@api_router.get("/leads/{lead_id}/generate-email")
async def generate_email_for_lead(lead_id: str):
    """Auto-generate a personalized outreach email for a lead based on their pain points."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    subject, body = generate_outreach_email(lead)
    return {
        "subject": subject,
        "body_html": body,
        "recipient_email": lead.get("email") or "",
        "lead_name": lead.get("name", ""),
    }


def _outreach_base_url(request=None):
    """Resolve the public origin that serves /api/unsubscribe pages."""
    base = str(PUBLIC_BASE_URL or "").strip().rstrip("/")
    if not base and request is not None:
        try:
            base = str(request.base_url).rstrip("/")
        except Exception:
            base = ""
    if not base:
        base = "http://localhost:3000"
    if base.endswith("/api"):
        base = base[:-4]
    return base


def _outreach_unsubscribe_url(base_url, token):
    return f"{base_url}/api/unsubscribe/{quote(token, safe='')}"


def _append_unsubscribe_footer(body_html, unsub_url):
    """Append a visible unsubscribe link to outbound HTML."""
    safe_url = html.escape(unsub_url, quote=True)
    footer = (
        '<div data-leadhunter-unsubscribe="1" style="margin-top:24px;padding-top:12px;'
        'border-top:1px solid #e5e7eb;font-size:12px;color:#6b7280;line-height:1.5;">'
        'You are receiving this email because your business may benefit from our services. '
        f'<a href="{safe_url}" style="color:#6b7280;text-decoration:underline;">Unsubscribe</a>'
        ' to stop receiving emails from us.</div>'
    )
    body = body_html or ""
    match = re.search(r"</body\s*>", body, flags=re.IGNORECASE)
    if match:
        return body[:match.start()] + footer + body[match.start():]
    return body + footer


def _plain_text_from_html(body_html, unsub_url):
    """Build a readable text/plain alternative including the unsubscribe link."""
    text = body_html or ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|h[1-6]|li|tr|section|article|table|ul|ol)\s*>", "\n\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "- ", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return f"{text}\n\nUnsubscribe: {unsub_url}\n"


@api_router.post("/leads/{lead_id}/send-email")
async def send_outreach_email(
    lead_id: str, req: OutreachEmailRequest, request: Request = None
):
    """Send an outreach email via Resend without clobbering manual CRM state."""
    if req.lead_id != lead_id:
        raise HTTPException(status_code=400, detail="lead_id in body must match the URL")
    if not RESEND_API_KEY:
        raise HTTPException(status_code=400, detail="Resend API key not configured")

    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    block_reason = await check_outreach_suppression(lead, req.recipient_email)
    if block_reason:
        raise HTTPException(status_code=409, detail=block_reason)

    content_hash = hashlib.sha256(
        f"{req.recipient_email}\n{req.subject}\n{req.body_html}".encode('utf-8')
    ).hexdigest()
    history = lead.get("outreach_history") or []
    if any(isinstance(entry, dict) and entry.get("content_hash") == content_hash for entry in history):
        raise HTTPException(
            status_code=409,
            detail="This exact email was already sent to this lead. Edit the message before resending.",
        )

    unsub_token = await create_unsubscribe_token(lead, req.recipient_email)
    base_url = _outreach_base_url(request)
    unsub_url = _outreach_unsubscribe_url(base_url, unsub_token)
    html_body = _append_unsubscribe_footer(req.body_html, unsub_url)
    text_body = _plain_text_from_html(req.body_html, unsub_url)

    params = {
        "from": SENDER_EMAIL,
        "to": [req.recipient_email],
        "subject": req.subject,
        "html": html_body,
        "text": text_body,
        "headers": {
            "List-Unsubscribe": f"<{unsub_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    }
    if OUTREACH_REPLY_TO:
        params["reply_to"] = OUTREACH_REPLY_TO
    try:
        email_result = await asyncio.to_thread(resend.Emails.send, params)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Email send failed for lead {lead_id}: {e}")
        await record_error(
            "email",
            f"Email provider failed for lead {lead_id}: {e}",
            stage="send_email",
            error=e,
            job_id=lead.get("job_id"),
            category=lead.get("category"),
            context={"lead_id": lead_id, "recipient": req.recipient_email},
        )
        raise HTTPException(
            status_code=502,
            detail="The email provider could not send this message. Nothing was marked as sent.",
        )

    email_id = email_result.get("id") if isinstance(email_result, dict) else None
    if not email_id or not isinstance(email_id, str):
        logger.error(f"Email provider returned an invalid result for lead {lead_id}: {email_result!r}")
        await record_error(
            "email",
            f"Email provider returned no message id for lead {lead_id}",
            stage="send_email",
            job_id=lead.get("job_id"),
            context={"lead_id": lead_id, "recipient": req.recipient_email},
        )
        raise HTTPException(
            status_code=502,
            detail="The email provider did not confirm the message. Nothing was marked as sent.",
        )

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    existing_status = lead.get("pipeline_status")
    promote_status = existing_status in (None, "", "new")
    note = f"Email sent to {req.recipient_email} on {now.strftime('%Y-%m-%d %H:%M')}"
    notes = append_pipeline_note(lead.get("pipeline_notes"), note)

    set_fields = {
        "outreach_email_id": email_id,
        "unsubscribe_token": unsub_token,
        "unsubscribe_token_created_at": lead.get("unsubscribe_token_created_at") or now_iso,
        "email_tracking": {
            "status": "sent",
            "sent_at": now_iso,
            "delivered_at": None,
            "opened_at": None,
            "clicked_at": None,
            "bounced": False,
            "bounced_at": None,
            "complained": False,
            "complained_at": None,
            "unsubscribed": False,
            "unsubscribed_at": None,
            "open_count": 0,
            "click_count": 0,
            "recipient": req.recipient_email,
            "_rev": 0,
        },
        "pipeline_notes": notes,
        "pipeline_updated_at": now_iso,
    }
    if promote_status:
        set_fields["pipeline_status"] = "contacted"

    history_entry = {
        "content_hash": content_hash,
        "email_id": email_id,
        "recipient": req.recipient_email,
        "subject": req.subject,
        "sent_at": now_iso,
    }
    await db.leads.update_one(
        {"id": lead_id},
        {
            "$set": set_fields,
            "$push": {"outreach_history": {"$each": [history_entry], "$slice": -100}},
        },
    )

    await db.email_tracking.insert_one({
        "email_id": email_id,
        "lead_id": lead_id,
        "job_id": lead.get("job_id"),
        "recipient": req.recipient_email,
        "sent_at": now_iso,
    })

    await record_audit_event(
        "email.sent",
        f"Outreach email sent to {_mask_email(req.recipient_email)}",
        job_id=lead.get("job_id"),
        lead_id=lead_id,
        entity_type="lead",
        entity_id=lead_id,
        details={
            "email_id": email_id,
            "recipient_masked": _mask_email(req.recipient_email),
            "subject": req.subject[:300],
        },
    )

    return {
        "status": "sent",
        "email_id": email_id,
        "message": f"Email sent to {req.recipient_email}",
        "pipeline_status": set_fields.get("pipeline_status", existing_status or "new"),
    }


# ========================================================
# RESEND WEBHOOK - Email Open/Click/Bounce Tracking
# ========================================================

TRACKING_RANK = {
    "sent": 0,
    "delivered": 1,
    "opened": 2,
    "clicked": 3,
}
TERMINAL_TRACKING_STATUSES = {"bounced", "complained", "unsubscribed"}


def append_pipeline_note(existing, note):
    """Append a system note without replacing manual notes."""
    existing = existing or ""
    if not existing:
        return note
    separator = "" if existing.endswith("\n") else "\n"
    return f"{existing}{separator}{note}"


def apply_tracking_event(existing, event_type, now, metadata=None):
    """Compute the next tracking state, ignoring regressions and late events."""
    tracking = dict(existing or {})
    status = tracking.get("status") or "sent"
    terminal = status in TERMINAL_TRACKING_STATUSES

    tracking.setdefault("sent_at", None)
    tracking.setdefault("delivered_at", None)
    tracking.setdefault("opened_at", None)
    tracking.setdefault("clicked_at", None)
    tracking.setdefault("bounced", False)
    tracking.setdefault("bounced_at", None)
    tracking.setdefault("complained", False)
    tracking.setdefault("complained_at", None)
    tracking.setdefault("unsubscribed", False)
    tracking.setdefault("unsubscribed_at", None)
    tracking.setdefault("open_count", 0)
    tracking.setdefault("click_count", 0)

    if event_type == "email.delivered":
        if not tracking.get("delivered_at"):
            tracking["delivered_at"] = now
        if not terminal and TRACKING_RANK.get(status, 0) < TRACKING_RANK["delivered"]:
            status = "delivered"
    elif event_type == "email.opened":
        tracking["open_count"] = int(tracking.get("open_count") or 0) + 1
        if not tracking.get("opened_at"):
            tracking["opened_at"] = now
        if not terminal and TRACKING_RANK.get(status, 0) < TRACKING_RANK["opened"]:
            status = "opened"
    elif event_type == "email.clicked":
        tracking["click_count"] = int(tracking.get("click_count") or 0) + 1
        if not tracking.get("clicked_at"):
            tracking["clicked_at"] = now
        if not terminal and TRACKING_RANK.get(status, 0) < TRACKING_RANK["clicked"]:
            status = "clicked"
    elif event_type == "email.bounced":
        tracking["bounced"] = True
        tracking["bounced_at"] = tracking.get("bounced_at") or now
        bounce = {}
        if isinstance(metadata, dict):
            raw_bounce = metadata.get("bounce")
            if isinstance(raw_bounce, dict):
                bounce.update(raw_bounce)
            for key in ("bounce_type", "bounce_subtype", "bounce_message"):
                if metadata.get(key) not in (None, ""):
                    bounce[key] = metadata.get(key)
        bounce_type = str(bounce.get("bounce_type") or bounce.get("type") or "").strip().lower()
        if bounce_type not in ("hard", "soft", "undetermined", "unknown"):
            bounce_type = "unknown"
        tracking["bounce_type"] = bounce_type
        if bounce.get("bounce_subtype") or bounce.get("subtype"):
            tracking["bounce_subtype"] = str(bounce.get("bounce_subtype") or bounce.get("subtype"))[:80]
        if bounce.get("bounce_message") or bounce.get("message"):
            tracking["bounce_message"] = str(bounce.get("bounce_message") or bounce.get("message"))[:300]
        if not terminal or status == "unsubscribed":
            status = "bounced"
    elif event_type == "email.complained":
        tracking["complained"] = True
        tracking["complained_at"] = tracking.get("complained_at") or now
        status = "complained"
    elif event_type in ("email.unsubscribed", "email.unsubscribe"):
        tracking["unsubscribed"] = True
        tracking["unsubscribed_at"] = tracking.get("unsubscribed_at") or now
        if not terminal or status in ("sent", "delivered", "opened", "clicked"):
            status = "unsubscribed"
    elif event_type == "email.sent":
        if not tracking.get("status"):
            status = "sent"

    tracking["status"] = status
    tracking["last_event"] = event_type or "unknown"
    tracking["last_event_at"] = now
    tracking["_rev"] = int(tracking.get("_rev") or 0) + 1
    return tracking


@api_router.post("/webhooks/resend")
async def resend_webhook(request: Request):
    """
    Handle Resend webhook events for email tracking.
    Events: email.sent, email.delivered, email.opened, email.clicked,
            email.bounced, email.complained
    Configure webhook URL in Resend dashboard:
    https://<your-domain>/api/webhooks/resend
    """
    raw_body = await request.body()
    headers = dict(request.headers)

    # Webhooks must fail closed: never trust unsigned payloads.
    if not RESEND_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Webhook secret is not configured")

    try:
        Webhook(RESEND_WEBHOOK_SECRET).verify(raw_body, headers)
    except Exception as e:
        logger.warning(f"Webhook signature verification failed: {e}")
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    try:
        request_data = json.loads(raw_body)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Webhook body must be valid JSON")
    if not isinstance(request_data, dict):
        raise HTTPException(status_code=400, detail="Webhook body must be a JSON object")

    event_type = request_data.get("type")
    if not isinstance(event_type, str) or not event_type.strip():
        raise HTTPException(status_code=400, detail="Webhook event type is required")
    data = request_data.get("data")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Webhook data must be a JSON object")
    email_id = data.get("email_id")

    if not isinstance(email_id, str) or not email_id.strip():
        return {"status": "ignored", "reason": "no email_id"}
    email_id = email_id.strip()

    logger.info(f"Resend webhook: {event_type} for {email_id}")

    # Find the lead associated with this email
    tracking = await db.email_tracking.find_one({"email_id": email_id}, {"_id": 0})
    if not tracking:
        return {"status": "ignored", "reason": "email_id not found"}

    lead_id = tracking["lead_id"]
    now = datetime.now(timezone.utc).isoformat()

    # Svix retries reuse the same message ID. Fall back to hashing the raw body
    # so identical retries are still deduplicated when the header is absent.
    provider_event_id = request.headers.get("svix-id") or hashlib.sha256(raw_body).hexdigest()
    event_insert = await db.email_events.update_one(
        {"provider_event_id": provider_event_id},
        {"$setOnInsert": {
            "id": str(uuid.uuid4()),
            "provider_event_id": provider_event_id,
            "email_id": email_id,
            "lead_id": lead_id,
            "event_type": event_type,
            "data": data,
            "received_at": now,
        }},
        upsert=True,
    )
    if event_insert.upserted_id is None:
        logger.info(f"Duplicate Resend webhook ignored: {event_type} for {email_id}")
        return {"status": "ignored", "reason": "duplicate event"}

    lead = await db.leads.find_one(
        {"id": lead_id},
        {"_id": 0, "email_tracking": 1, "pipeline_status": 1, "pipeline_notes": 1},
    )
    if not lead:
        return {"status": "ignored", "reason": "lead not found"}

    # Optimistic concurrency: retry if another event updated tracking meanwhile.
    updated = False
    latest_tracking = None
    for _ in range(6):
        lead = await db.leads.find_one({"id": lead_id}, {"_id": 0, "email_tracking": 1})
        if not lead:
            return {"status": "ignored", "reason": "lead not found"}
        existing = lead.get("email_tracking")
        latest_tracking = apply_tracking_event(existing, event_type, now, metadata=data)
        cas_filter = {"id": lead_id}
        if existing is None:
            cas_filter["email_tracking"] = {"$exists": False}
        elif "_rev" in existing:
            cas_filter["email_tracking._rev"] = existing["_rev"]
        else:
            cas_filter["email_tracking"] = existing
        result = await db.leads.update_one(
            cas_filter, {"$set": {"email_tracking": latest_tracking}}
        )
        if result.matched_count == 1:
            updated = True
            break
    if not updated:
        raise HTTPException(status_code=503, detail="Tracking update conflicted; retry the webhook")

    # Deliverability and compliance side effects for terminal recipient events.
    if event_type in ("email.bounced", "email.complained", "email.unsubscribed", "email.unsubscribe"):
        compliance_lead = await db.leads.find_one(
            {"id": lead_id},
            {"_id": 0, "id": 1, "job_id": 1, "email": 1},
        )
        recipient = (
            tracking.get("recipient")
            or (compliance_lead or {}).get("email")
            or ""
        )
        masked = _mask_email(recipient) if recipient else "***"
        compliance_job = (compliance_lead or {}).get("job_id") or tracking.get("job_id")
        suppression_result = None
        if event_type == "email.bounced":
            bounce = data.get("bounce") if isinstance(data.get("bounce"), dict) else {}
            bounce_type = str(bounce.get("type") or data.get("bounce_type") or "unknown")[:40]
            suppression_result = await add_email_suppression(
                recipient,
                "bounced",
                lead_id=lead_id,
                job_id=compliance_job,
                source="resend_webhook",
                details={"bounce_type": bounce_type, "email_id": email_id},
            )
            await mark_lead_suppressed_flags(
                lead_id,
                "bounced",
                note=f"Email bounced ({bounce_type}) on {now[:10]}",
            )
            await record_audit_event(
                "email.bounced",
                f"Email to {masked} bounced ({bounce_type})",
                job_id=compliance_job,
                lead_id=lead_id,
                entity_type="lead",
                entity_id=lead_id,
                actor="system",
                details={
                    "email_id": email_id,
                    "email_masked": masked,
                    "bounce_type": bounce_type,
                    "suppression_created": bool(suppression_result.get("created")),
                },
            )
        elif event_type == "email.complained":
            suppression_result = await add_email_suppression(
                recipient,
                "complained",
                lead_id=lead_id,
                job_id=compliance_job,
                source="resend_webhook",
                details={"email_id": email_id},
            )
            await mark_lead_suppressed_flags(
                lead_id,
                "complained",
                opt_out=True,
                opt_out_reason="complaint",
                note=f"Email complaint recorded on {now[:10]}",
            )
            await record_audit_event(
                "email.complained",
                f"Spam complaint recorded for {masked}",
                job_id=compliance_job,
                lead_id=lead_id,
                entity_type="lead",
                entity_id=lead_id,
                actor="system",
                details={
                    "email_id": email_id,
                    "email_masked": masked,
                    "suppression_created": bool(suppression_result.get("created")),
                },
            )
        else:
            suppression_result = await add_email_suppression(
                recipient,
                "unsubscribed",
                lead_id=lead_id,
                job_id=compliance_job,
                source="resend_webhook",
                details={"email_id": email_id},
            )
            await mark_lead_opt_out(lead_id, "unsubscribe")
            await record_audit_event(
                "email.unsubscribed",
                f"Unsubscribed {masked} from outreach emails",
                job_id=compliance_job,
                lead_id=lead_id,
                entity_type="lead",
                entity_id=lead_id,
                actor="system",
                details={
                    "email_id": email_id,
                    "email_masked": masked,
                    "source": "resend_webhook",
                    "suppression_created": bool(suppression_result.get("created")),
                },
            )
        if suppression_result and suppression_result.get("created"):
            await record_audit_event(
                "email.suppressed",
                f"Added {suppression_result.get('reason')} suppression for {masked}",
                job_id=compliance_job,
                lead_id=lead_id,
                entity_type="lead",
                entity_id=lead_id,
                actor="system",
                details={
                    "email_masked": masked,
                    "reason": suppression_result.get("reason"),
                    "source": "resend_webhook",
                },
            )

    # Auto-mark interested only for real clicks on a live lead and a deliverable email.
    if event_type == "email.clicked" and latest_tracking.get("status") not in TERMINAL_TRACKING_STATUSES:
        fresh = await db.leads.find_one(
            {"id": lead_id}, {"_id": 0, "pipeline_status": 1, "pipeline_notes": 1}
        )
        if fresh and fresh.get("pipeline_status") in (None, "", "new", "contacted"):
            note = f"Auto-marked interested: clicked email link on {now[:10]}"
            result = await db.leads.update_one(
                {
                    "id": lead_id,
                    "$or": [
                        {"pipeline_status": {"$in": ["new", "contacted"]}},
                        {"pipeline_status": {"$exists": False}},
                        {"pipeline_status": None},
                    ],
                },
                {"$set": {
                    "pipeline_status": "interested",
                    "pipeline_updated_at": now,
                    "pipeline_notes": append_pipeline_note(fresh.get("pipeline_notes"), note),
                }},
            )
            if result.modified_count:
                logger.info(f"Lead {lead_id} auto-marked as interested (email click)")

    return {"status": "processed", "event": event_type, "lead_id": lead_id}


@api_router.get("/leads/{lead_id}/tracking")
async def get_lead_tracking(lead_id: str):
    """Get email tracking events for a lead."""
    lead = await db.leads.find_one(
        {"id": lead_id},
        {
            "_id": 0, "id": 1, "email": 1, "email_tracking": 1,
            "outreach_email_id": 1, "outreach_history": 1,
            "email_opt_out": 1, "email_opt_out_at": 1, "email_opt_out_reason": 1,
            "email_suppressed": 1, "email_suppressed_at": 1, "email_suppressed_reason": 1,
        },
    )
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    events = await db.email_events.find(
        {"lead_id": lead_id}, {"_id": 0}
    ).sort("received_at", -1).to_list(50)

    tracking = lead.get("email_tracking") or {}
    candidate_emails = {
        _normalize_email_value(lead.get("email")),
        _normalize_email_value(tracking.get("recipient")),
    }
    candidate_emails = [value for value in candidate_emails if value and "@" in value]
    address_suppression = None
    suppressions = getattr(db, "email_suppressions", None)
    if candidate_emails and suppressions is not None:
        address_suppression = await suppressions.find_one(
            {"email_lower": {"$in": candidate_emails}}, {"_id": 0}
        )
    suppression = {
        "email_opt_out": bool(lead.get("email_opt_out")),
        "email_opt_out_at": lead.get("email_opt_out_at"),
        "email_opt_out_reason": lead.get("email_opt_out_reason"),
        "email_suppressed": bool(lead.get("email_suppressed")),
        "email_suppressed_reason": lead.get("email_suppressed_reason"),
        "email_suppressed_at": lead.get("email_suppressed_at"),
        "address_suppressed": bool(address_suppression),
        "address_suppression_reason": (address_suppression or {}).get("reason"),
        "address_suppressed_at": (address_suppression or {}).get("created_at"),
    }

    return {
        "lead_id": lead.get("id"),
        "tracking": lead.get("email_tracking"),
        "outreach_email_id": lead.get("outreach_email_id"),
        "outreach_history": lead.get("outreach_history") or [],
        "events": events,
        "suppression": suppression,
    }


@api_router.get("/scrape/jobs/{job_id}/csv")
async def download_csv(job_id: str):
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    leads = await db.leads.find({"job_id": job_id}, {"_id": 0}).sort(
        [("lead_score", -1), ("id", 1)]
    ).to_list(None)
    if not leads:
        raise HTTPException(status_code=404, detail="No leads found")

    output = io.StringIO()
    fieldnames = [
        "name", "address", "phone", "website", "email",
        "rating", "review_count", "lead_score", "pipeline_status", "score_reasons",
        "pain_points", "service_opportunities", "sample_quotes"
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()

    for lead in leads:
        review = lead.get("review_analysis") or {}
        opportunities = review.get("service_opportunities", [])
        writer.writerow({
            "name": _csv_safe(lead.get("name", "")),
            "address": _csv_safe(lead.get("address", "")),
            "phone": _csv_safe(lead.get("phone", "")),
            "website": _csv_safe(lead.get("website", "")),
            "email": _csv_safe(lead.get("email", "")),
            "rating": _csv_safe(lead.get("rating", "")),
            "review_count": _csv_safe(lead.get("review_count", "")),
            "lead_score": _csv_safe(lead.get("lead_score", "")),
            "pipeline_status": _csv_safe(lead.get("pipeline_status", "new")),
            "score_reasons": _csv_safe("; ".join(lead.get("score_reasons", []))),
            "pain_points": _csv_safe("; ".join(review.get("pain_points", []))),
            "service_opportunities": _csv_safe("; ".join([o["service"] for o in opportunities])),
            "sample_quotes": _csv_safe(" | ".join([q for o in opportunities for q in o.get("quotes", [])])),
        })

    output.seek(0)
    raw_name = f"{job.get('category') or 'leads'}_{job.get('location') or 'export'}"
    raw_name = re.sub(r'[\r\n]+', ' ', raw_name).strip() or "leads_export"
    ascii_name = raw_name.encode('ascii', 'ignore').decode('ascii')
    ascii_name = re.sub(r'[^A-Za-z0-9._-]+', '_', ascii_name).strip('._-')[:120]
    if not ascii_name:
        ascii_name = "leads_export"
    encoded_name = quote(raw_name, safe='') + ".csv"
    disposition = f"attachment; filename=\"{ascii_name}.csv\"; filename*=UTF-8''{encoded_name}"

    return StreamingResponse(
        io.BytesIO(output.getvalue().encode('utf-8')),
        media_type="text/csv",
        headers={"Content-Disposition": disposition},
    )


@api_router.get("/scrape/stats")
async def get_stats():
    total_jobs = await db.scrape_jobs.count_documents({})
    total_leads = await db.leads.count_documents({})
    total_emails = await db.leads.count_documents({"email_status": "found"})
    total_phones = await db.leads.count_documents({"phone": {"$nin": ["", None]}})

    pipeline = [{"$group": {"_id": None, "avg": {"$avg": "$lead_score"}}}]
    result = await db.leads.aggregate(pipeline).to_list(1)
    avg_score = 0
    if result and result[0].get("avg") is not None:
        avg_score = round(result[0]["avg"], 1)

    return {
        "total_jobs": total_jobs,
        "total_leads": total_leads,
        "total_emails": total_emails,
        "total_phones": total_phones,
        "avg_lead_score": avg_score,
    }


@api_router.get("/leads/all")
async def get_all_leads(filter_type: str = "all", page: int = 1, per_page: int = 50):
    """Get all leads across all jobs, optionally filtered. Returns source job info."""
    if filter_type not in ("all", "emails", "phones"):
        raise HTTPException(status_code=400, detail="filter_type must be all, emails, or phones")
    if page < 1:
        raise HTTPException(status_code=400, detail="page must be 1 or greater")
    if per_page < 1 or per_page > 200:
        raise HTTPException(status_code=400, detail="per_page must be between 1 and 200")
    query = {}
    if filter_type == "emails":
        query["email_status"] = "found"
    elif filter_type == "phones":
        query["phone"] = {"$nin": ["", None]}

    total = await db.leads.count_documents(query)
    skip = (page - 1) * per_page

    leads = await db.leads.find(query, {"_id": 0}).sort(
        [("lead_score", -1), ("id", 1)]
    ).skip(skip).limit(per_page).to_list(per_page)

    # Enrich with job info (category, location, date)
    job_ids = list(set(l.get("job_id", "") for l in leads))
    jobs_map = {}
    if job_ids:
        jobs = await db.scrape_jobs.find({"id": {"$in": job_ids}}, {"_id": 0, "id": 1, "category": 1, "location": 1, "created_at": 1}).to_list(None)
        jobs_map = {j["id"]: j for j in jobs}

    for lead in leads:
        job_info = jobs_map.get(lead.get("job_id", ""), {})
        lead["source_job"] = {
            "category": job_info.get("category", ""),
            "location": job_info.get("location", ""),
            "created_at": job_info.get("created_at", ""),
        }
    leads = [
        _decorate_lead(_strip_lead_internal_fields(lead)) for lead in leads
    ]

    return {
        "leads": leads,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": max(1, (total + per_page - 1) // per_page),
    }


# ========================================================
# BATCH MULTI-LOCATION SCRAPING
# ========================================================

async def run_batch_scrape(job_id: str, category: str, locations: list):
    """Run scrape for same category across multiple locations sequentially."""
    stage = "initialize"
    current_location = ""
    try:
        total_locations = len(locations)
        all_leads = []
        seen_batch_identities = set()
        location_errors = []

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "error_message": None,
                "failed_stage": None,
                "error_log_id": None,
                "warning_message": None,
                "location_errors": [],
            }},
        )
        await _raise_if_job_cancelled(job_id)

        for loc_idx, location in enumerate(locations):
            await _raise_if_job_cancelled(job_id)
            current_location = location
            stage = "start_location"
            loc_label = f"[{loc_idx + 1}/{total_locations}] {location}"
            await db.scrape_jobs.update_one(
                {"id": job_id},
                {"$set": {
                    "status": "scraping",
                    "progress": int(loc_idx / total_locations * 100),
                    "current_location": location,
                }}
            )
            logger.info(f"Batch scrape {job_id}: {loc_label}")

            query = f"{category} in {location}"
            search_url = f"https://www.google.com/maps/search/{quote(query)}"
            results = []

            try:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
                    context = await browser.new_context(user_agent=USER_AGENT, viewport={'width': 1920, 'height': 1080}, locale='en-US')
                    page = await context.new_page()
                    page.set_default_timeout(15000)

                    stage = "navigate_maps"
                    search = await load_maps_search(page, search_url)

                    if search["has_feed"]:
                        stage = "collect_feed"
                        scrolls_done = await scroll_feed(page, max_scrolls=12)
                        logger.info(f"Completed {scrolls_done} feed scroll passes for {location}")
                        listings = dedupe_feed_listings(await extract_feed_listings(page))
                        if not listings:
                            raise RuntimeError(
                                "Google Maps loaded the results feed but no listings were extracted"
                            )

                        stage = "load_details"
                        for idx, listing in enumerate(listings):
                            await _raise_if_job_cancelled(job_id)
                            try:
                                result = await extract_listing_result(page, listing, location)
                                results.append(result)
                            except JobCancelled:
                                raise
                            except Exception as e:
                                await record_error(
                                    "batch_scrape",
                                    f"Could not load details for listing {idx + 1}/{len(listings)} "
                                    f"'{listing.get('name', '') or listing.get('href', '')}' "
                                    f"in {location}: {e}",
                                    level="warning",
                                    stage="load_place_details",
                                    error=e,
                                    job_id=job_id,
                                    category=category,
                                    location=location,
                                    context={
                                        "listing_index": idx + 1,
                                        "listing_name": listing.get('name', ''),
                                        "place_url": listing.get('href', ''),
                                        "location_index": loc_idx + 1,
                                        "total_locations": total_locations,
                                    },
                                )
                                results.append({
                                    'name': listing.get('name', 'Unknown'),
                                    'address': '', 'phone': '', 'website': '',
                                    'rating': None, 'review_count': None,
                                    'place_url': listing.get('href', ''),
                                })

                            sub_progress = int((loc_idx + (idx + 1) / max(len(listings), 1)) / total_locations * 100)
                            await db.scrape_jobs.update_one(
                                {"id": job_id}, {"$set": {"progress": min(sub_progress, 95)}}
                            )
                    else:
                        stage = "read_single_place"
                        details = await wait_for_place_details(page)
                        if not details.get('name'):
                            raise RuntimeError(
                                "Google Maps opened a single place page but no place details loaded"
                            )
                        details['place_url'] = page.url
                        results.append(details)

                    await browser.close()

            except JobCancelled:
                raise
            except Exception as e:
                error_entry = await record_job_error(
                    job_id,
                    category,
                    location,
                    stage,
                    e,
                    source="batch_scrape",
                    level="warning",
                    context={
                        "search_url": search_url,
                        "location_index": loc_idx + 1,
                        "total_locations": total_locations,
                    },
                )
                location_errors.append({
                    "location": location,
                    "error": str(e),
                    "stage": stage,
                    "error_log_id": (error_entry or {}).get("id"),
                })

            results = dedupe_scrape_results(results)

            # Save leads for this location
            stage = "save_leads"
            await _raise_if_job_cancelled(job_id)
            for result in results:
                identity = scrape_result_identity(result)
                if identity and identity in seen_batch_identities:
                    continue
                if identity:
                    seen_batch_identities.add(identity)
                score, reasons = calculate_lead_score(result)
                lead = {
                    "id": str(uuid.uuid4()),
                    "job_id": job_id,
                    "name": result['name'],
                    "address": result.get('address', ''),
                    "phone": result.get('phone', ''),
                    "website": result.get('website', ''),
                    "rating": result.get('rating'),
                    "review_count": result.get('review_count'),
                    "place_url": result.get('place_url', ''),
                    "email": None,
                    "email_status": "pending",
                    "lead_score": score,
                    "score_reasons": reasons,
                    "review_analysis": None,
                    "pipeline_status": "new",
                    "pipeline_updated_at": None,
                    "pipeline_notes": "",
                    "source_location": location,
                    "is_duplicate": False,
                    "duplicate_of_job": None,
                    "duplicate_of_lead": None,
                    **lead_identity_fields(result),
                }
                dup = await find_duplicate(lead, job_id)
                if dup:
                    lead["is_duplicate"] = True
                    lead["duplicate_of_job"] = dup.get("job_id", "")
                    lead["duplicate_of_lead"] = dup.get("id", "")
                all_leads.append(lead)

        if all_leads:
            await _raise_if_job_cancelled(job_id)
            await db.leads.insert_many(all_leads)

        if location_errors and len(location_errors) >= total_locations:
            summary = "; ".join(
                f"{item['location']}: {item['error']}" for item in location_errors
            )
            await db.scrape_jobs.update_one(
                {"id": job_id},
                {"$set": {
                    "status": "error",
                    "error_message": (
                        f"All {total_locations} locations failed: {summary[:1800]}"
                    ),
                    "progress": 0,
                    "total_leads": len(all_leads),
                    "current_location": None,
                    "failed_stage": location_errors[0].get("stage") or stage,
                    "error_log_id": location_errors[0].get("error_log_id"),
                    "location_errors": location_errors,
                }},
            )
            logger.error(
                f"Batch scrape {job_id} failed for all {total_locations} locations"
            )
        else:
            warning_message = None
            if location_errors:
                warning_message = (
                    f"{len(location_errors)} of {total_locations} locations failed: "
                    + "; ".join(
                        f"{item['location']}: {item['error']}" for item in location_errors
                    )[:1800]
                )
            await db.scrape_jobs.update_one(
                {"id": job_id},
                {"$set": {
                    "status": "completed",
                    "total_leads": len(all_leads),
                    "progress": 100,
                    "current_location": None,
                    "error_message": None,
                    "failed_stage": None,
                    "error_log_id": None,
                    "warning_message": warning_message,
                    "location_errors": location_errors,
                }},
            )
            logger.info(
                f"Batch scrape {job_id} done: {len(all_leads)} leads across "
                f"{total_locations} locations ({len(location_errors)} failed)"
            )

    except JobCancelled:
        await _finalize_cancelled_scrape_job(
            job_id, f"Batch scrape {job_id} cancelled by user"
        )
        logger.info(f"Batch scrape {job_id} cancelled by user")
        return
    except Exception as e:
        error_id = None
        try:
            error_entry = await record_job_error(
                job_id,
                category,
                current_location,
                stage,
                e,
                source="batch_scrape",
                context={"total_locations": len(locations)},
            )
            error_id = error_entry.get("id")
        except Exception as record_exc:
            logger.error(f"Could not record batch scrape failure for {job_id}: {record_exc}")

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "error",
                "error_message": str(e),
                "progress": 0,
                "failed_stage": stage,
                "error_log_id": error_id,
            }}
        )


# ========================================================
# SCHEDULED JOBS
# ========================================================

def calculate_next_run(frequency: str, from_time=None):
    base = from_time or datetime.now(timezone.utc)
    if frequency == "weekly":
        return (base + timedelta(weeks=1)).isoformat()
    elif frequency == "monthly":
        return (base + timedelta(days=30)).isoformat()
    return (base + timedelta(days=1)).isoformat()


@api_router.post("/schedules")
async def create_schedule(req: ScheduleRequest):
    if req.frequency not in ("daily", "weekly", "monthly"):
        raise HTTPException(status_code=400, detail="Frequency must be daily, weekly, or monthly")
    schedule = {
        "id": str(uuid.uuid4()),
        "category": req.category,
        "location": req.location,
        "frequency": req.frequency,
        "enabled": True,
        "next_run": calculate_next_run(req.frequency),
        "last_run": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.scheduled_jobs.insert_one(schedule)
    schedule.pop("_id", None)
    return schedule


@api_router.get("/schedules")
async def get_schedules():
    return await db.scheduled_jobs.find({}, {"_id": 0}).sort(
        [("created_at", -1), ("id", 1)]
    ).to_list(None)


@api_router.put("/schedules/{schedule_id}")
async def update_schedule(schedule_id: str, body: ScheduleToggle):
    schedule = await db.scheduled_jobs.find_one({"id": schedule_id}, {"_id": 0})
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")
    now = datetime.now(timezone.utc)
    updates = {"enabled": bool(body.enabled)}
    if body.enabled:
        next_run = schedule.get("next_run")
        recompute = not schedule.get("enabled") or not next_run
        if not recompute:
            try:
                recompute = datetime.fromisoformat(next_run) <= now
            except (TypeError, ValueError):
                recompute = True
        if recompute:
            updates["next_run"] = calculate_next_run(schedule.get("frequency", "daily"), now)
    result = await db.scheduled_jobs.update_one({"id": schedule_id}, {"$set": updates})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {
        "status": "updated",
        "enabled": updates["enabled"],
        "next_run": updates.get("next_run", schedule.get("next_run")),
    }


@api_router.delete("/schedules/{schedule_id}")
async def delete_schedule(schedule_id: str):
    result = await db.scheduled_jobs.delete_one({"id": schedule_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {"status": "deleted"}


async def scheduler_loop():
    """Background loop that checks for due scheduled jobs every 60 seconds."""
    while True:
        await asyncio.sleep(60)
        try:
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            due = await db.scheduled_jobs.find(
                {"enabled": True, "next_run": {"$lte": now}}, {"_id": 0}
            ).to_list(None)

            for schedule in due:
                next_run = calculate_next_run(schedule["frequency"], now_dt)
                claim = await db.scheduled_jobs.update_one(
                    {"id": schedule["id"], "enabled": True, "next_run": {"$lte": now}},
                    {"$set": {"next_run": next_run, "last_run": now}},
                )
                if claim.modified_count != 1:
                    continue
                job_id = str(uuid.uuid4())
                job = {
                    "id": job_id,
                    "category": schedule["category"],
                    "location": schedule["location"],
                    "status": "pending",
                    "created_at": now,
                    "total_leads": 0,
                    "emails_found": 0,
                    "progress": 0,
                    "error_message": None,
                    "schedule_id": schedule["id"],
                    "cancel_requested": False,
                    "cancel_requested_at": None,
                    "owner_cancel_requested": False,
                    "owner_cancel_requested_at": None,
                }
                await db.scrape_jobs.insert_one(job)
                await record_audit_event(
                    "job.created",
                    f"Scheduled scrape job created for {schedule['category']} in {schedule['location']}",
                    job_id=job_id,
                    entity_type="job",
                    entity_id=job_id,
                    details={
                        "category": schedule["category"],
                        "location": schedule["location"],
                        "schedule_id": schedule["id"],
                        "source": "schedule",
                    },
                )

                if GOOGLE_PLACES_KEY:
                    asyncio.create_task(run_scrape_job_places_api(job_id, schedule["category"], schedule["location"]))
                else:
                    asyncio.create_task(run_scrape_job(job_id, schedule["category"], schedule["location"]))

                logger.info(f"Scheduled job triggered: {schedule['category']} in {schedule['location']}")
        except Exception as e:
            logger.error(f"Scheduler error: {e}")


async def recover_interrupted_tasks():
    """Unstick tasks whose in-process background runner died on restart."""
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    recovered = 0

    derived_statuses = set(DERIVED_TASK_STATUS.values())
    stuck = await db.scrape_jobs.find(
        {
            "$or": [
                {"active_task": {"$exists": True, "$nin": [None, ""]}},
                {"status": {"$in": list(derived_statuses)}},
            ]
        },
        {"_id": 0},
    ).to_list(None)
    handled = set()
    for job in stuck:
        handled.add(job.get("id"))
        previous = job.get("status")
        if job.get("cancel_requested"):
            task_name = job.get("active_task") or previous
            if previous in derived_statuses or job.get("active_task"):
                await _finalize_cancelled_derived_task(
                    job["id"],
                    {"id": job["id"]},
                    task_name,
                    f"{task_name} task for job {job['id']} was cancelled by user before restart",
                )
            else:
                await _finalize_cancelled_scrape_job(
                    job["id"],
                    f"Scrape job {job['id']} was cancelled by user before restart",
                )
            recovered += 1
            continue
        message = (
            f"The previous {job.get('active_task') or previous} task was interrupted "
            "by a server restart. Re-run it if needed."
        )
        await db.scrape_jobs.update_one(
            {"id": job["id"]},
            {"$set": {
                "status": "completed",
                "active_task": None,
                "active_run_id": None,
                "active_started_at": None,
                "warning_message": message,
                "cancel_requested": False,
                "cancel_requested_at": None,
            }},
        )
        await record_error(
            "recovery",
            f"Recovered interrupted task for job {job['id']}: {message}",
            stage="startup_recovery",
            level="warning",
            job_id=job["id"],
            category=job.get("category"),
            location=job.get("location"),
            context={"previous_status": previous, "active_task": job.get("active_task")},
        )
        recovered += 1

    # Active scrape jobs that were cancelled by the user shortly before a restart.
    cancelled_jobs = await db.scrape_jobs.find(
        {
            "cancel_requested": True,
            "status": {"$in": ["pending", "scraping"]},
        },
        {"_id": 0},
    ).to_list(None)
    for job in cancelled_jobs:
        if job.get("id") in handled:
            continue
        await _finalize_cancelled_scrape_job(
            job["id"],
            f"Scrape job {job['id']} was cancelled by user before restart",
        )
        recovered += 1

    stale_cutoff = (now_dt - timedelta(seconds=OWNER_HEARTBEAT_STALE_SECONDS)).isoformat()
    owner_stuck = await db.scrape_jobs.find(
        {
            "owner_status": "running",
            "$or": [
                {"owner_heartbeat": {"$lt": stale_cutoff}},
                {"owner_heartbeat": {"$exists": False}},
                {"owner_heartbeat": None},
            ],
        },
        {"_id": 0},
    ).to_list(None)
    for job in owner_stuck:
        if job.get("owner_cancel_requested"):
            await db.scrape_jobs.update_one(
                {"id": job["id"]},
                {"$set": {
                    "owner_status": "cancelled",
                    "owner_error": "Cancelled by user",
                    "owner_completed_at": now,
                    "owner_cancel_requested": False,
                    "owner_cancel_requested_at": None,
                }},
            )
            await record_audit_event(
                "owner.investigation.cancelled",
                f"Owner lookup for job {job['id']} was cancelled by user before restart",
                job_id=job["id"],
                entity_type="job",
                entity_id=job["id"],
                details={"source": "startup_recovery"},
            )
            recovered += 1
            continue
        message = "Owner lookup was interrupted by a server restart. Run it again to finish."
        await db.scrape_jobs.update_one(
            {"id": job["id"]},
            {"$set": {
                "owner_status": "error",
                "owner_error": message,
                "owner_completed_at": now,
                "owner_cancel_requested": False,
                "owner_cancel_requested_at": None,
            }},
        )
        await record_error(
            "recovery",
            f"Recovered stale owner lookup for job {job['id']}: {message}",
            stage="startup_recovery",
            level="warning",
            job_id=job["id"],
            category=job.get("category"),
            location=job.get("location"),
        )
        recovered += 1

    return recovered


async def backfill_lead_identities():
    """Populate normalized duplicate-detection fields for legacy leads."""
    missing = await db.leads.find(
        {
            "$or": [
                {"phone_normalized": {"$exists": False}},
                {"name_normalized": {"$exists": False}},
                {"address_normalized": {"$exists": False}},
            ]
        },
        {"_id": 0, "id": 1, "phone": 1, "name": 1, "address": 1},
    ).to_list(None)
    updated = 0
    for lead in missing:
        if not lead.get("id"):
            continue
        await db.leads.update_one(
            {"id": lead["id"]}, {"$set": lead_identity_fields(lead)}
        )
        updated += 1
    return updated


# ========================================================
# REVIEW WORKFLOW, LEAD OPERATIONS, AND OUTREACH COMPLIANCE
# ========================================================

REVIEW_QUEUE_REASONS = (
    "error",
    "not_found",
    "needs_review",
    "low_confidence",
    "partial",
    "unreviewed",
)
REVIEW_QUEUE_SEVERITY = {
    "error": 0,
    "not_found": 1,
    "needs_review": 2,
    "low_confidence": 3,
    "partial": 4,
    "unreviewed": 5,
    "approved": 8,
    "overridden": 9,
    "rejected": 10,
}


async def _update_many_safe(collection, query, update):
    """Update many documents, falling back to per-document updates for stubs."""
    if collection is None:
        return 0
    updater = getattr(collection, "update_many", None)
    if updater is not None:
        result = await updater(query, update)
        return int(getattr(result, "modified_count", 0) or 0)
    modified = 0
    cursor = collection.find(query)
    docs = await cursor.to_list(None)
    for doc in docs:
        result = await collection.update_one({"_id": doc["_id"]}, update)
        modified += int(getattr(result, "modified_count", 0) or 0)
    return modified


def _duplicate_components(leads):
    """Build duplicate components from shared phone or name + address keys."""
    by_id = {}
    for lead in leads or []:
        if isinstance(lead, dict) and lead.get("id"):
            by_id[lead["id"]] = lead
    parent = {lead_id: lead_id for lead_id in by_id}

    def find(lead_id):
        while parent[lead_id] != lead_id:
            parent[lead_id] = parent[parent[lead_id]]
            lead_id = parent[lead_id]
        return lead_id

    def union(left, right):
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    phone_groups = {}
    address_groups = {}
    for lead_id, lead in by_id.items():
        identity = lead_identity_fields(lead)
        phone = identity.get("phone_normalized") or ""
        name = identity.get("name_normalized") or ""
        address = identity.get("address_normalized") or ""
        if len(phone) >= 7:
            phone_groups.setdefault(phone, []).append(lead_id)
        if name and len(address) > 10:
            address_groups.setdefault((name, address), []).append(lead_id)

    for ids in phone_groups.values():
        for other in ids[1:]:
            union(ids[0], other)
    for ids in address_groups.values():
        for other in ids[1:]:
            union(ids[0], other)

    components = {}
    for lead_id in by_id:
        components.setdefault(find(lead_id), []).append(lead_id)

    result = []
    for root, lead_ids in components.items():
        shared_phones = []
        shared_name_addresses = []
        for phone, ids in phone_groups.items():
            if len(ids) > 1 and find(ids[0]) == root:
                raw_phone = str(by_id[ids[0]].get("phone") or "").strip()
                if raw_phone and raw_phone not in shared_phones:
                    shared_phones.append(raw_phone)
        for key, ids in address_groups.items():
            if len(ids) > 1 and find(ids[0]) == root:
                first = by_id[ids[0]]
                label = (
                    f"{str(first.get('name') or '').strip()} | "
                    f"{str(first.get('address') or '').strip()}"
                )
                if label not in shared_name_addresses:
                    shared_name_addresses.append(label)
        match_reasons = []
        if shared_phones:
            match_reasons.append("shared phone")
        if shared_name_addresses:
            match_reasons.append("shared name + address")
        ordered_leads = [by_id[lead_id] for lead_id in sorted(lead_ids)]
        result.append({
            "lead_ids": sorted(lead_ids),
            "leads": ordered_leads,
            "shared_phones": shared_phones,
            "shared_name_addresses": shared_name_addresses,
            "match_reasons": match_reasons,
        })
    return result


async def _job_lookup_map():
    jobs = await db.scrape_jobs.find(
        {}, {"_id": 0, "id": 1, "category": 1, "location": 1, "owner_status": 1}
    ).to_list(None)
    return {job["id"]: job for job in jobs if job.get("id")}


@api_router.patch("/leads/{lead_id}/owner-review")
async def review_lead_owner(lead_id: str, body: OwnerReviewRequest):
    """Record a human review decision or a manual owner override."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    now = _now_iso()
    reviewer = (body.reviewer or "").strip() or "Manual reviewer"
    action = body.action
    existing_review = dict(lead.get("owner_review") or {})
    existing_override = existing_review.get("override")
    note = body.note or ""
    updates = {}
    unsets = {}
    details = {"action": action, "reviewer": reviewer}
    lead_name = lead.get("name") or lead_id

    if action == "approve":
        if not _effective_owner_name(lead):
            raise HTTPException(
                status_code=400,
                detail="Cannot approve a lead without an owner name",
            )
        owner = lead.get("owner_info") or {}
        is_override = _owner_review_has_override(lead) or owner.get("origin") == "manual_override"
        status = "overridden" if is_override else "approved"
        review = {
            "status": status,
            "note": note,
            "reviewer": reviewer,
            "reviewed_at": now,
            "override": existing_override if is_override else None,
        }
        updates = {"owner_review": review, "owner_reviewed_at": now}
        event_action = "owner.review.approved"
        summary = f"Owner approved for {lead_name}: {_effective_owner_name(lead)}"
        details.update({
            "status": status,
            "owner_name": _effective_owner_name(lead),
            "confidence_score": _owner_confidence_score(owner),
        })
    elif action == "reject":
        review = {
            "status": "rejected",
            "note": note,
            "reviewer": reviewer,
            "reviewed_at": now,
            "override": None,
        }
        updates = {"owner_review": review, "owner_reviewed_at": now}
        auto_owner = lead.get("auto_owner_info")
        if isinstance(auto_owner, dict) and auto_owner:
            updates["owner_info"] = dict(auto_owner)
        elif existing_override or (lead.get("owner_info") or {}).get("origin") == "manual_override":
            updates["owner_info"] = {}
        event_action = "owner.review.rejected"
        summary = f"Owner rejected for {lead_name}"
        details.update({"status": "rejected"})
    elif action == "needs_review":
        review = {
            "status": "needs_review",
            "note": note,
            "reviewer": reviewer,
            "reviewed_at": now,
            "override": existing_override,
        }
        updates = {"owner_review": review, "owner_reviewed_at": now}
        event_action = "owner.review.needs_review"
        summary = f"Owner flagged for more review: {lead_name}"
        details.update({"status": "needs_review"})
    elif action == "reset":
        review = {
            "status": "unreviewed",
            "note": "",
            "reviewer": "",
            "reviewed_at": None,
            "override": None,
        }
        updates = {"owner_review": review, "owner_reviewed_at": None}
        unsets["auto_owner_info"] = ""
        if "auto_owner_info" in lead:
            updates["owner_info"] = dict(lead.get("auto_owner_info") or {})
        elif existing_override or (lead.get("owner_info") or {}).get("origin") == "manual_override":
            updates["owner_info"] = {}
        event_action = "owner.review.reset"
        summary = f"Owner review reset for {lead_name}"
        details.update({"status": "unreviewed"})
    else:
        # action == "override"
        if not body.owner_name:
            raise HTTPException(
                status_code=400,
                detail="owner_name is required for a manual override",
            )
        score, label = _normalize_override_confidence(body.confidence)
        if score is None:
            raise HTTPException(
                status_code=400,
                detail="confidence must be high, medium, low, or a number from 0 to 100",
            )
        auto_owner = lead.get("auto_owner_info")
        if isinstance(auto_owner, dict) and "auto_owner_info" in lead:
            snapshot = dict(auto_owner)
        else:
            snapshot = dict(lead.get("owner_info") or {})
        owner = dict(snapshot)
        owner.update({
            "owner_name": body.owner_name,
            "owner_title": body.owner_title or "",
            "personal_email": body.email or "",
            "personal_phone": body.phone or "",
            "linkedin_url": body.linkedin_url or "",
            "evidence": body.evidence or "",
            "evidence_url": body.evidence_url or "",
            "confidence": label,
            "confidence_score": score,
            "status": "found",
            "origin": "manual_override",
            "source": "Manual review",
            "error": "",
            "checked_at": now,
            "discovered_at": now,
            "overridden_at": now,
        })
        override_payload = {
            "owner_name": body.owner_name,
            "owner_title": body.owner_title or "",
            "email": body.email or "",
            "phone": body.phone or "",
            "linkedin_url": body.linkedin_url or "",
            "evidence": body.evidence or "",
            "evidence_url": body.evidence_url or "",
            "confidence": label,
            "confidence_score": score,
        }
        review = {
            "status": "overridden",
            "note": note,
            "reviewer": reviewer,
            "reviewed_at": now,
            "override": override_payload,
        }
        updates = {
            "owner_info": owner,
            "owner_review": review,
            "auto_owner_info": snapshot,
            "owner_investigated_at": lead.get("owner_investigated_at") or now,
            "owner_reviewed_at": now,
        }
        event_action = "owner.review.overridden"
        summary = f"Owner manually overridden for {lead_name}: {body.owner_name}"
        details.update({
            "status": "overridden",
            "owner_name": body.owner_name,
            "owner_title": body.owner_title or "",
            "confidence": label,
            "confidence_score": score,
            "email_masked": _mask_email(body.email) if body.email else "",
            "has_evidence": bool(body.evidence),
        })

    update_doc = {"$set": updates}
    if unsets:
        update_doc["$unset"] = unsets
    result = await db.leads.update_one({"id": lead_id}, update_doc)
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")

    await record_audit_event(
        event_action,
        summary,
        job_id=lead.get("job_id"),
        lead_id=lead_id,
        entity_type="lead",
        entity_id=lead_id,
        details=details,
    )

    fresh = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not fresh:
        fresh = dict(lead)
        fresh.update(updates)
        for key in unsets:
            fresh.pop(key, None)
    decorated = _decorate_lead(_strip_lead_internal_fields(fresh))
    return {
        "status": "updated",
        "lead_id": lead_id,
        "lead": decorated,
        "owner_review": decorated["owner_review"],
        "owner_info": decorated["owner_info"],
        "confidence_score": decorated["confidence_score"],
        "evidence_snippets": decorated["evidence_snippets"],
    }


@api_router.get("/review/queue")
async def get_review_queue(
    job_id: Optional[str] = None,
    reason: str = "all",
    status: Optional[str] = None,
    page: int = 1,
    per_page: int = 50,
    include_reviewed: bool = False,
):
    """Return leads that need a human owner-review decision, worst first."""
    if page < 1:
        raise HTTPException(status_code=400, detail="page must be 1 or greater")
    if per_page < 1 or per_page > 200:
        raise HTTPException(status_code=400, detail="per_page must be between 1 and 200")

    job_id = (job_id or "").strip() or None
    reason_filter = (reason or "all").strip().lower()
    allowed_reasons = {"all", *REVIEW_QUEUE_REASONS, *OWNER_REVIEW_STATUSES}
    if reason_filter not in allowed_reasons:
        raise HTTPException(status_code=400, detail="Invalid review queue reason")
    status_filter = (status or "").strip().lower()
    if status_filter in ("", "all"):
        status_filter = None
    elif status_filter not in OWNER_REVIEW_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid owner review status")

    if job_id:
        job_doc = await db.scrape_jobs.find_one(
            {"id": job_id},
            {"_id": 0, "id": 1, "category": 1, "location": 1, "owner_status": 1},
        )
        if not job_doc:
            raise HTTPException(status_code=404, detail="Job not found")
        jobs_map = {job_id: job_doc}
        lead_query = {"job_id": job_id}
    else:
        jobs_map = await _job_lookup_map()
        lead_query = {}

    raw_leads = await db.leads.find(lead_query, {"_id": 0}).to_list(None)
    scoped = []
    by_status = {key: 0 for key in OWNER_REVIEW_STATUSES}
    by_status["all"] = len(raw_leads)
    by_reason = {"all": 0}
    by_reason.update({key: 0 for key in REVIEW_QUEUE_REASONS})

    for raw in raw_leads:
        lead = _decorate_lead(_strip_lead_internal_fields(raw))
        job_info = jobs_map.get(lead.get("job_id")) or {}
        lead["job"] = {
            "id": job_info.get("id") or lead.get("job_id"),
            "category": job_info.get("category") or lead.get("category") or "",
            "location": job_info.get("location") or lead.get("location") or "",
            "owner_status": job_info.get("owner_status"),
        }
        lead["queue_reasons"] = _owner_review_queue_reasons(
            lead, job_info.get("owner_status")
        )
        lead["owner_review_status"] = _owner_review_status(lead)
        by_status[lead["owner_review_status"]] = by_status.get(lead["owner_review_status"], 0) + 1
        if lead["queue_reasons"]:
            by_reason["all"] += 1
            for queue_reason in set(lead["queue_reasons"]):
                if queue_reason in by_reason:
                    by_reason[queue_reason] += 1
        scoped.append(lead)

    include_done = (
        bool(include_reviewed)
        or status_filter in OWNER_REVIEW_DONE_STATUSES
        or reason_filter in OWNER_REVIEW_DONE_STATUSES
    )
    pool = list(scoped) if include_done else [
        lead for lead in scoped if lead["queue_reasons"]
    ]
    if reason_filter != "all":
        if reason_filter in OWNER_REVIEW_DONE_STATUSES:
            pool = [
                lead for lead in pool
                if lead["owner_review_status"] == reason_filter
            ]
        else:
            pool = [
                lead for lead in pool if reason_filter in lead["queue_reasons"]
            ]
    if status_filter:
        pool = [
            lead for lead in pool if lead["owner_review_status"] == status_filter
        ]

    def queue_sort_key(lead):
        reasons = lead.get("queue_reasons") or []
        if reasons:
            severity = min(REVIEW_QUEUE_SEVERITY.get(item, 99) for item in reasons)
        else:
            severity = REVIEW_QUEUE_SEVERITY.get(lead.get("owner_review_status"), 99)
        try:
            score = float(lead.get("lead_score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        return (
            severity,
            -score,
            str(lead.get("name") or "").casefold(),
            str(lead.get("id") or ""),
        )

    pool.sort(key=queue_sort_key)
    total = len(pool)
    total_pages = (total + per_page - 1) // per_page if total else 0
    start = (page - 1) * per_page
    items = pool[start:start + per_page]
    counts = {
        "total": len(scoped),
        "all": len(scoped),
        "actionable": by_reason["all"],
        "by_status": by_status,
        "by_reason": by_reason,
    }
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
        "counts": counts,
        "by_status": by_status,
        "by_reason": by_reason,
        "by_review_status": by_status,
        "job_id": job_id,
        "reason": reason_filter,
        "status": status_filter,
        "include_reviewed": include_done,
    }


@api_router.get("/duplicates")
async def list_duplicate_groups(job_id: Optional[str] = None, limit: int = 100):
    """List cross-job duplicate lead groups detected by identity keys."""
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    job_id = (job_id or "").strip() or None
    all_leads = await db.leads.find({}, {"_id": 0}).to_list(None)
    jobs_map = await _job_lookup_map()
    components = _duplicate_components(all_leads)

    groups = []
    for component in components:
        lead_ids = component["lead_ids"]
        if len(lead_ids) < 2:
            continue
        component_leads = component["leads"]
        job_ids = {
            lead.get("job_id") for lead in component_leads if lead.get("job_id")
        }
        if len(job_ids) < 2:
            continue
        if job_id and job_id not in job_ids:
            continue
        recommended = _duplicate_recommended_primary(component_leads)
        ordered = [recommended] + sorted(
            [lead for lead in component_leads if lead.get("id") != recommended.get("id")],
            key=lambda lead: str(lead.get("id") or ""),
        )
        group_id = hashlib.sha1(",".join(lead_ids).encode("utf-8")).hexdigest()[:12]
        groups.append({
            "id": group_id,
            "lead_ids": [lead.get("id") for lead in ordered],
            "leads": [
                _decorate_lead(_strip_lead_internal_fields(lead)) for lead in ordered
            ],
            "recommended_primary_id": recommended.get("id"),
            "recommended_primary_name": recommended.get("name") or "",
            "match_reasons": component["match_reasons"],
            "shared_phones": component["shared_phones"],
            "shared_name_addresses": component["shared_name_addresses"],
            "jobs": [
                jobs_map[jid] for jid in sorted(job_ids) if jid in jobs_map
            ],
        })

    groups.sort(
        key=lambda group: (
            -len(group["lead_ids"]),
            str(group["lead_ids"][0] if group["lead_ids"] else ""),
        )
    )
    total_groups = len(groups)
    total_duplicate_leads = sum(len(group["lead_ids"]) for group in groups)
    paged_groups = groups[:limit]
    return {
        "groups": paged_groups,
        "total_groups": total_groups,
        "total_duplicate_leads": total_duplicate_leads,
        "scanned_leads": len(all_leads),
        "limit": limit,
        "job_id": job_id,
        "jobs": jobs_map,
    }


@api_router.post("/duplicates/resolve")
async def resolve_duplicate_groups(body: DuplicateResolveRequest):
    """Preview (dry run) or merge duplicate leads into the chosen primaries."""
    seen_ids = set()
    for group in body.groups:
        if group.primary_lead_id in group.duplicate_lead_ids:
            raise HTTPException(
                status_code=400,
                detail="A lead cannot be both the primary and a duplicate in the same group",
            )
        ids = [group.primary_lead_id, *group.duplicate_lead_ids]
        for lead_id in ids:
            if lead_id in seen_ids:
                raise HTTPException(
                    status_code=400,
                    detail="Each lead may appear only once across duplicate groups",
                )
            seen_ids.add(lead_id)

    requested_ids = list(seen_ids)
    referenced = await db.leads.find(
        {"id": {"$in": requested_ids}}, {"_id": 0}
    ).to_list(None)
    leads_by_id = {lead["id"]: lead for lead in referenced if lead.get("id")}
    missing = [lead_id for lead_id in requested_ids if lead_id not in leads_by_id]
    if missing:
        raise HTTPException(
            status_code=404,
            detail=f"Lead not found: {', '.join(sorted(missing))}",
        )

    all_leads = await db.leads.find({}, {"_id": 0}).to_list(None)
    components = _duplicate_components(all_leads)
    component_by_id = {}
    for index, component in enumerate(components):
        for lead_id in component["lead_ids"]:
            component_by_id[lead_id] = index
    for group in body.groups:
        primary_component = component_by_id.get(group.primary_lead_id)
        for duplicate_id in group.duplicate_lead_ids:
            if component_by_id.get(duplicate_id) != primary_component:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Leads {group.primary_lead_id} and {duplicate_id} "
                        "are not detected as duplicates"
                    ),
                )

    now = _now_iso()
    previews = []
    merged_primaries = []
    merged_count = 0

    for group in body.groups:
        primary = dict(leads_by_id[group.primary_lead_id])
        primary.pop("_id", None)
        changed_fields = []
        for duplicate_id in group.duplicate_lead_ids:
            duplicate = leads_by_id[duplicate_id]
            for field in _apply_merged_fields(primary, duplicate):
                if field not in changed_fields:
                    changed_fields.append(field)
        primary.update(lead_identity_fields(primary))
        new_score, new_reasons = score_with_review_analysis(primary)
        primary["lead_score"] = new_score
        primary["score_reasons"] = new_reasons
        primary["updated_at"] = now
        primary.pop("_id", None)
        decorated = _decorate_lead(_strip_lead_internal_fields(primary))
        previews.append({
            "primary_lead_id": group.primary_lead_id,
            "duplicate_lead_ids": list(group.duplicate_lead_ids),
            "fields_changed": changed_fields,
            "preview": decorated,
        })
        merged_primaries.append((group, primary, changed_fields, decorated))
        merged_count += len(group.duplicate_lead_ids)

    if body.dry_run:
        return {
            "status": "preview",
            "dry_run": True,
            "merged_count": 0,
            "would_merge_count": merged_count,
            "groups": previews,
            "primary": previews[0]["preview"] if previews else None,
        }

    tracking_collection = getattr(db, "email_tracking", None)
    events_collection = getattr(db, "email_events", None)
    tokens_collection = getattr(db, "unsubscribe_tokens", None)
    for group, primary, changed_fields, decorated in merged_primaries:
        primary_id = group.primary_lead_id
        duplicate_ids = list(group.duplicate_lead_ids)
        update_values = {
            key: value for key, value in primary.items() if key != "_id"
        }
        result = await db.leads.update_one(
            {"id": primary_id}, {"$set": update_values}
        )
        if result.matched_count == 0:
            raise HTTPException(
                status_code=404, detail=f"Lead not found: {primary_id}"
            )
        for collection in (tracking_collection, events_collection, tokens_collection):
            await _update_many_safe(
                collection,
                {"lead_id": {"$in": duplicate_ids}},
                {"$set": {"lead_id": primary_id}},
            )
        await db.leads.delete_many({"id": {"$in": duplicate_ids}})
        for duplicate_id in duplicate_ids:
            duplicate = leads_by_id.get(duplicate_id) or {}
            await record_audit_event(
                "lead.merged",
                f"Merged duplicate lead {duplicate_id} into {primary_id}",
                job_id=primary.get("job_id"),
                lead_id=primary_id,
                entity_type="lead",
                entity_id=primary_id,
                details={
                    "primary_lead_id": primary_id,
                    "duplicate_lead_id": duplicate_id,
                    "duplicate_job_id": duplicate.get("job_id"),
                    "fields_changed": changed_fields,
                },
            )
        await record_audit_event(
            "duplicates.resolved",
            f"Merged {len(duplicate_ids)} duplicate lead(s) into {primary_id}",
            job_id=primary.get("job_id"),
            lead_id=primary_id,
            entity_type="lead",
            entity_id=primary_id,
            details={
                "primary_lead_id": primary_id,
                "duplicate_lead_ids": duplicate_ids,
                "fields_changed": changed_fields,
                "duplicate_count": len(duplicate_ids),
            },
        )

    return {
        "status": "merged",
        "dry_run": False,
        "merged_count": merged_count,
        "groups": previews,
        "primary": previews[0]["preview"] if previews else None,
    }


# ---------------------------------------------------------------------------
# Cross-check / lookup tool
# ---------------------------------------------------------------------------
# Paste a list of leads or send structured rows and correlate them against the
# stored lead database. The tool is read-only: it never edits leads or jobs.
_XC_FIELD_ORDER = (
    "name",
    "address",
    "phone",
    "email",
    "website",
    "owner_name",
    "owner_phone",
    "owner_email",
)
_XC_FIELD_LIMITS = {
    "name": 300,
    "address": 300,
    "phone": 60,
    "email": 320,
    "website": 1000,
    "owner_name": 200,
    "owner_phone": 60,
    "owner_email": 320,
}
_XC_SIGNAL_ORDER = (
    "email",
    "owner_email",
    "phone",
    "owner_phone",
    "website",
    "name+address",
    "name_fuzzy+address",
    "owner_name",
    "name",
    "owner_name_fuzzy",
    "name_fuzzy",
    "address",
)
_XC_LEGAL_SUFFIXES = {
    "llc",
    "inc",
    "incorporated",
    "co",
    "company",
    "corp",
    "corporation",
    "ltd",
    "limited",
    "pllc",
    "lp",
    "llp",
}
_XC_STREET_SUFFIXES = {
    "st",
    "street",
    "rd",
    "road",
    "ave",
    "avenue",
    "av",
    "blvd",
    "boulevard",
    "dr",
    "drive",
    "ln",
    "lane",
    "ct",
    "court",
    "pl",
    "place",
    "pkwy",
    "parkway",
    "hwy",
    "highway",
    "cir",
    "circle",
    "ter",
    "terrace",
    "sq",
    "square",
    "way",
    "trail",
    "trl",
}
_XC_STREET_SUFFIX_MAP = {
    "st": "street",
    "rd": "road",
    "ave": "avenue",
    "av": "avenue",
    "blvd": "boulevard",
    "dr": "drive",
    "ln": "lane",
    "ct": "court",
    "pl": "place",
    "pkwy": "parkway",
    "hwy": "highway",
    "cir": "circle",
    "ter": "terrace",
    "sq": "square",
    "trl": "trail",
}
_XC_ADDRESS_STOP_TOKENS = {
    "suite",
    "ste",
    "unit",
    "apt",
    "apartment",
    "bldg",
    "building",
    "floor",
    "rm",
    "room",
    "lot",
    "space",
    "spc",
}
_XC_US_STATES = {
    "al", "ak", "az", "ar", "ca", "co", "ct", "de", "fl", "ga", "hi", "id",
    "il", "in", "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn", "ms",
    "mo", "mt", "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok",
    "or", "pa", "ri", "sc", "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv",
    "wi", "wy", "dc",
}
_XC_HEADER_ALIASES = {
    "name": "name",
    "business": "name",
    "business name": "name",
    "company": "name",
    "company name": "name",
    "lead": "name",
    "lead name": "name",
    "organization": "name",
    "org": "name",
    "address": "address",
    "address line 1": "address",
    "street": "address",
    "street address": "address",
    "location": "address",
    "addr": "address",
    "full address": "address",
    "phone": "phone",
    "phone number": "phone",
    "business phone": "phone",
    "tel": "phone",
    "telephone": "phone",
    "main phone": "phone",
    "company phone": "phone",
    "email": "email",
    "e mail": "email",
    "business email": "email",
    "email address": "email",
    "company email": "email",
    "website": "website",
    "web": "website",
    "site": "website",
    "url": "website",
    "website url": "website",
    "web site": "website",
    "domain": "website",
    "owner": "owner_name",
    "owner name": "owner_name",
    "contact": "owner_name",
    "contact name": "owner_name",
    "principal": "owner_name",
    "proprietor": "owner_name",
    "owner contact": "owner_name",
    "owner phone": "owner_phone",
    "owner mobile": "owner_phone",
    "owner cell": "owner_phone",
    "personal phone": "owner_phone",
    "contact phone": "owner_phone",
    "owner phone number": "owner_phone",
    "owner email": "owner_email",
    "personal email": "owner_email",
    "contact email": "owner_email",
    "owner e mail": "owner_email",
    "owner email address": "owner_email",
}
_XC_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_XC_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)"
)
_XC_URL_RE = re.compile(r"(?:https?://|www\.)[^\s,;|]+", re.I)
_XC_BARE_DOMAIN_RE = re.compile(
    r"(?<![\w@.\-])((?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?:/[^\s,;|]*)?)(?=$|[\s,;|])"
)
_XC_OWNER_EMAIL_PREFIX_RE = re.compile(
    r"(?:\bowner|\bpersonal|\bcontact|\bprincipal)\s*e-?mail\s*[:=]\s*([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})",
    re.I,
)
_XC_OWNER_PHONE_PREFIX_RE = re.compile(
    r"(?:\bowner|\bpersonal|\bcontact|\bprincipal)\s*(?:phone|mobile|cell|tel)\s*[:=]\s*((?:\+?1[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]?\d{3}[\s.\-]?\d{4})",
    re.I,
)
_XC_OWNER_NAME_PREFIX_RE = re.compile(
    r"(?:\bowner\s*name|\bowner|\bprincipal|\bproprietor|\bcontact\s*name|\bcontact)\s*[:=]\s*([^,;|\t\n]+)",
    re.I,
)


def _xc_clean(value, limit=300):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _xc_confidence(score):
    if score >= 90:
        return "high"
    if score >= 60:
        return "medium"
    return "low"


def _xc_header_key(value):
    text = str(value or "").strip().lower().replace("\ufeff", "")
    text = re.sub(r"['\u2019]s\b", "", text)
    text = text.replace("'", "").replace("\u2019", "")
    text = re.sub(r"[_\-./]", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _xc_norm_email(value):
    text = str(value or "").strip().lower()
    if not text or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text):
        return ""
    return text


def _xc_norm_domain(value):
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        host = urlparse(text).hostname or ""
    except Exception:
        return ""
    host = host.strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if "." not in host or len(host) < 4:
        return ""
    return host


def _xc_norm_phone(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def _xc_phone_score(a, b, full=100, partial=85):
    na, nb = _xc_norm_phone(a), _xc_norm_phone(b)
    if not na or not nb:
        return 0
    if na == nb:
        return full if len(na) == 10 else partial
    if len(na) >= 7 and len(nb) >= 7 and na[-7:] == nb[-7:]:
        return partial
    return 0


def _xc_norm_name(value):
    text = str(value or "").lower().replace("&", " and ")
    text = text.replace("'", "").replace("\u2019", "")
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    tokens = text.split()
    while len(tokens) > 1 and tokens[-1] in _XC_LEGAL_SUFFIXES:
        tokens.pop()
    while len(tokens) > 1 and tokens[-1] == "and":
        tokens.pop()
    return " ".join(tokens)


def _xc_norm_person(value):
    text = str(value or "").lower().replace("'", "").replace("\u2019", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _xc_owner_keys(value):
    norm = _xc_norm_person(value)
    if not norm:
        return set()
    keys = {norm}
    tokens = norm.split()
    if len(tokens) >= 2:
        keys.add(" ".join(sorted(tokens)))
    return keys


def _xc_norm_address(value):
    text = str(value or "").lower().replace("#", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    tokens = text.split()
    result = []
    for token in tokens:
        if token in _XC_ADDRESS_STOP_TOKENS:
            break
        result.append(_XC_STREET_SUFFIX_MAP.get(token, token))
    return " ".join(result)


def _xc_address_matches(a, b):
    a, b = _xc_norm_address(a), _xc_norm_address(b)
    if not a or not b:
        return False
    if a == b:
        return True
    short, longer = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 12 and longer.startswith(short + " ")


def _xc_looks_like_address(text):
    value = _xc_clean(text, 300)
    if not value:
        return False
    if re.match(r"^(?:p\.?\s*o\.?\s*box)\b", value, re.I):
        return True
    if re.match(r"^\d+\s+\S", value):
        tokens = re.findall(r"[a-z0-9]+", value.lower())
        if any(token in _XC_STREET_SUFFIXES for token in tokens[1:]):
            return True
    tokens = re.findall(r"[a-z0-9]+", value.lower())
    if any(token in _XC_STREET_SUFFIXES for token in tokens[1:]):
        return True
    if any(token in _XC_ADDRESS_STOP_TOKENS for token in tokens):
        return True
    return False


def _xc_looks_like_location(text):
    value = _xc_clean(text, 300)
    if not value:
        return False
    if re.search(r"\b\d{5}(?:-\d{4})?\b", value):
        return True
    tokens = re.findall(r"[A-Za-z]+", value)
    if len(tokens) >= 2 and tokens[-1].lower() in _XC_US_STATES:
        return True
    return False


def _xc_person_fuzzy(a_raw, b_raw):
    a, b = _xc_norm_person(a_raw), _xc_norm_person(b_raw)
    if not a or not b or len(a) < 5 or len(b) < 5:
        return False
    if a == b:
        return True
    at, bt = a.split(), b.split()
    if at[0] != bt[0] and at[-1] != bt[-1]:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


def _xc_detect_delimiter(line):
    for delimiter in ("\t", "|", ";", ","):
        if delimiter in line:
            return delimiter
    return None


def _xc_split_line(line, delimiter):
    if not delimiter:
        return [line]
    try:
        return next(
            csv.reader([line], delimiter=delimiter, quotechar='"', skipinitialspace=True)
        )
    except Exception:
        return line.split(delimiter)


def _xc_looks_like_identifier(text):
    text = str(text or "").strip()
    if not text:
        return False
    if re.search(r"@|https?://|www\.", text, re.I):
        return True
    if re.fullmatch(r"[+\d\s().\-]+", text):
        digits = re.sub(r"\D", "", text)
        if len(digits) >= 10:
            return True
    if " " not in text and re.search(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)+\.[a-z]{2,}\b", text, re.I):
        return True
    return False


def _xc_header_map(cells, line):
    mapping = {}
    used_fields = set()
    for index, cell in enumerate(cells):
        field = _XC_HEADER_ALIASES.get(_xc_header_key(cell))
        if field and field not in used_fields:
            mapping[index] = field
            used_fields.add(field)
    if len(mapping) >= 2:
        return mapping
    if len(mapping) == 1 and len(cells) == 1 and not _xc_looks_like_identifier(line):
        return mapping
    return None


def _xc_parse_freeform(text):
    fields = {key: "" for key in _XC_FIELD_ORDER}
    cleaned = re.sub(r"[^\S\t]+", " ", str(text or "")).strip()
    if not cleaned:
        return fields
    work = cleaned

    def take_prefix(pattern, field):
        nonlocal work
        match = pattern.search(work)
        if match:
            fields[field] = _xc_clean(match.group(1), _XC_FIELD_LIMITS[field])
            work = work[: match.start()] + " " + work[match.end():]

    take_prefix(_XC_OWNER_EMAIL_PREFIX_RE, "owner_email")
    take_prefix(_XC_OWNER_PHONE_PREFIX_RE, "owner_phone")

    general_emails = []
    for match in _XC_EMAIL_RE.finditer(work):
        value = match.group(0).strip().lower()
        if value not in general_emails:
            general_emails.append(value)
    if general_emails:
        if not fields["email"]:
            fields["email"] = general_emails[0]
        for value in general_emails[1:]:
            if value != fields["email"] and not fields["owner_email"]:
                fields["owner_email"] = value
                break
    work = _XC_EMAIL_RE.sub(" ", work)

    general_phones = []
    for match in _XC_PHONE_RE.finditer(work):
        raw = _xc_clean(match.group(0), _XC_FIELD_LIMITS["phone"])
        norm = _xc_norm_phone(raw)
        if norm and all(norm != _xc_norm_phone(existing) for existing in general_phones):
            general_phones.append(raw)
    if general_phones:
        if not fields["phone"]:
            fields["phone"] = general_phones[0]
        for raw in general_phones[1:]:
            if not fields["owner_phone"]:
                fields["owner_phone"] = raw
                break
    work = _XC_PHONE_RE.sub(" ", work)

    match = _XC_OWNER_NAME_PREFIX_RE.search(work)
    if match:
        owner_value = _xc_clean(match.group(1), _XC_FIELD_LIMITS["owner_name"])
        if owner_value:
            fields["owner_name"] = owner_value
        work = work[: match.start()] + " " + work[match.end():]

    # Remove generic field labels so they do not become part of a name/address.
    work = re.sub(
        r"\b(?:business\s+|company\s+|lead\s+)?(?:phone|tel|telephone|mobile)\s*[:=]\s*",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(
        r"\b(?:business\s+|company\s+|lead\s+)?e-?mail(?:\s+address)?\s*[:=]\s*",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(
        r"\b(?:website|web\s+site|web|url|site|domain)\s*[:=]\s*",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(
        r"\b(?:full\s+)?(?:address|addr)\s*[:=]\s*",
        " ",
        work,
        flags=re.I,
    )
    work = re.sub(
        r"\b(?:business\s+name|company\s+name|lead\s+name|name)\s*[:=]\s*",
        " ",
        work,
        flags=re.I,
    )

    website = ""
    match = _XC_URL_RE.search(work)
    if match:
        website = match.group(0).rstrip(").,;|")
        work = work[: match.start()] + " " + work[match.end():]
    if not website:
        match = _XC_BARE_DOMAIN_RE.search(work)
        if match:
            website = match.group(1).rstrip(").,;|")
            work = work[: match.start()] + " " + work[match.end():]
    if website:
        fields["website"] = _xc_clean(website, _XC_FIELD_LIMITS["website"])

    remainder = re.sub(r"[^\S\t]+", " ", work).strip(" \t\r\n,;|")
    parts = [part.strip(" \t\r\n,;|-") for part in re.split(r"[,;|\t]", remainder)]
    parts = [part for part in parts if part]

    for part in parts:
        part = _xc_clean(part, 300).strip(" -")
        if not part:
            continue
        if not fields["name"] and not fields["address"]:
            if re.match(r"^\d", part) and (
                _xc_looks_like_address(part) or _xc_looks_like_location(part)
            ):
                fields["address"] = part
            elif re.search(r"\s+\d", part):
                head, tail = re.split(r"\s+(?=\d)", part, maxsplit=1)
                fields["name"] = _xc_clean(head, _XC_FIELD_LIMITS["name"])
                fields["address"] = _xc_clean(tail, _XC_FIELD_LIMITS["address"])
            elif _xc_looks_like_address(part) or _xc_looks_like_location(part):
                fields["address"] = _xc_clean(part, _XC_FIELD_LIMITS["address"])
            else:
                fields["name"] = _xc_clean(part, _XC_FIELD_LIMITS["name"])
        elif not fields["name"]:
            if (
                _xc_looks_like_location(part)
                or _xc_looks_like_address(part)
                or len(part.split()) == 1
            ):
                fields["address"] = _xc_clean(
                    (fields["address"] + ", " + part).strip(", "),
                    _XC_FIELD_LIMITS["address"],
                )
            else:
                fields["name"] = _xc_clean(part, _XC_FIELD_LIMITS["name"])
        else:
            fields["address"] = _xc_clean(
                (fields["address"] + ", " + part).strip(", "),
                _XC_FIELD_LIMITS["address"],
            )

    for key in _XC_FIELD_ORDER:
        fields[key] = _xc_clean(fields[key], _XC_FIELD_LIMITS[key])
    fields["email"] = fields["email"].lower()
    fields["owner_email"] = fields["owner_email"].lower()
    return fields


def _xc_normalize_fields(raw_fields, source):
    fields = {}
    for key in _XC_FIELD_ORDER:
        fields[key] = _xc_clean(raw_fields.get(key), _XC_FIELD_LIMITS[key])
    fields["email"] = fields["email"].lower()
    fields["owner_email"] = fields["owner_email"].lower()
    if not any(fields.values()):
        return None
    return {"fields": fields, "source": source, "raw": raw_fields.get("_raw", "")}


def _xc_parse_text(text):
    raw_text = str(text or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in raw_text.split("\n")]
    lines = [line for line in lines if line]
    if not lines:
        return []
    header_map = None
    first_delimiter = _xc_detect_delimiter(lines[0])
    first_cells = _xc_split_line(lines[0], first_delimiter)
    header_map = _xc_header_map(first_cells, lines[0])
    data_lines = lines[1:] if header_map else lines
    results = []
    for line in data_lines:
        delimiter = _xc_detect_delimiter(line)
        cells = _xc_split_line(line, delimiter)
        if header_map:
            raw_fields = {}
            for index, field in header_map.items():
                if index < len(cells):
                    raw_fields[field] = cells[index]
            raw_fields["_raw"] = line[:500]
            entry = _xc_normalize_fields(raw_fields, "text")
        else:
            if len(cells) == 1:
                raw_fields = _xc_parse_freeform(line)
                raw_fields = {key: raw_fields.get(key, "") for key in _XC_FIELD_ORDER}
            else:
                masked = [cell.replace(",", "\x1f") for cell in cells]
                parsed = _xc_parse_freeform("\t".join(masked))
                raw_fields = {
                    key: str(parsed.get(key, "")).replace("\x1f", ",")
                    for key in _XC_FIELD_ORDER
                }
            raw_fields["_raw"] = line[:500]
            entry = _xc_normalize_fields(raw_fields, "text")
        if entry:
            results.append(entry)
    return results


def _xc_rows_to_inputs(rows):
    results = []
    for row in rows or []:
        data = row.model_dump() if hasattr(row, "model_dump") else dict(row)
        data["_raw"] = ""
        entry = _xc_normalize_fields(data, "rows")
        if entry:
            results.append(entry)
    return results


def _xc_job_summary(lead, jobs_map):
    job_id = str(lead.get("job_id") or "")
    if not job_id:
        return None, ""
    job = jobs_map.get(job_id) or {}
    return {
        "id": job.get("id") or job_id,
        "category": job.get("category") or "",
        "location": job.get("location") or "",
    }, job_id


def _xc_number(value, kind):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if kind is int:
        return int(round(number))
    return number


def _xc_owner_summary(lead):
    owner_info = lead.get("owner_info") if isinstance(lead.get("owner_info"), dict) else {}
    name = _xc_clean(owner_info.get("owner_name") or lead.get("owner_name"), 200)
    title = _xc_clean(owner_info.get("owner_title") or lead.get("owner_title"), 200)
    email = _xc_clean(
        owner_info.get("personal_email") or owner_info.get("email") or lead.get("owner_email"),
        320,
    )
    phone = _xc_clean(
        owner_info.get("personal_phone") or owner_info.get("phone") or lead.get("owner_phone"),
        60,
    )
    score = _owner_confidence_score(owner_info) if owner_info else 0
    label = str(owner_info.get("confidence") or "").strip().lower()
    if label not in ("high", "medium", "low"):
        label = _confidence_for_score(score) if score else ""
    return {
        "name": name,
        "title": title,
        "email": email,
        "phone": phone,
        "confidence": label,
        "confidence_score": score,
        "review_status": _owner_review_status(lead),
        "origin": _xc_clean(owner_info.get("origin"), 80),
    }


def _xc_lead_summary(lead, jobs_map, score, signals, evidence):
    job, job_id = _xc_job_summary(lead, jobs_map)
    return {
        "lead_id": str(lead.get("id") or ""),
        "name": _xc_clean(lead.get("name"), 300),
        "address": _xc_clean(lead.get("address"), 300),
        "phone": _xc_clean(lead.get("phone"), 60),
        "email": _xc_clean(lead.get("email"), 320),
        "website": _xc_clean(lead.get("website"), 1000),
        "rating": _xc_number(lead.get("rating"), float),
        "review_count": _xc_number(lead.get("review_count"), int),
        "lead_score": _xc_number(lead.get("lead_score"), int),
        "pipeline_status": str(lead.get("pipeline_status") or "new"),
        "job_id": job_id,
        "job": job,
        "owner": _xc_owner_summary(lead),
        "matched_on": list(signals),
        "match_score": int(score),
        "confidence": _xc_confidence(int(score)),
        "evidence": list(evidence),
    }


def _xc_build_profile(lead):
    if not isinstance(lead, dict):
        return None
    lead_id = str(lead.get("id") or "").strip()
    if not lead_id:
        return None
    owner_info = lead.get("owner_info") if isinstance(lead.get("owner_info"), dict) else {}

    emails = set()
    for value in (lead.get("email"), owner_info.get("website_email")):
        norm = _xc_norm_email(value)
        if norm:
            emails.add(norm)
    owner_emails = set()
    for value in (
        owner_info.get("personal_email"),
        owner_info.get("email"),
        lead.get("owner_email"),
    ):
        norm = _xc_norm_email(value)
        if norm:
            owner_emails.add(norm)

    phones = []
    for value in (lead.get("phone"),):
        cleaned = _xc_clean(value, _XC_FIELD_LIMITS["phone"])
        if cleaned:
            phones.append(cleaned)
    owner_phones = []
    for value in (
        owner_info.get("personal_phone"),
        owner_info.get("phone"),
        lead.get("owner_phone"),
    ):
        cleaned = _xc_clean(value, _XC_FIELD_LIMITS["phone"])
        if cleaned:
            owner_phones.append(cleaned)
    phone_norms = {norm for norm in (_xc_norm_phone(value) for value in phones) if norm}
    owner_phone_norms = {
        norm for norm in (_xc_norm_phone(value) for value in owner_phones) if norm
    }

    owner_entries = []
    seen_owner_keys = set()

    def add_owner(name, title="", email="", phone="", score=0, label="", origin=""):
        raw_name = _xc_clean(name, _XC_FIELD_LIMITS["owner_name"])
        keys = _xc_owner_keys(raw_name)
        if not keys or (keys & seen_owner_keys):
            return
        seen_owner_keys.update(keys)
        owner_entries.append(
            {
                "name": raw_name,
                "title": _xc_clean(title, 200),
                "email": _xc_clean(email, 320),
                "phone": _xc_clean(phone, 60),
                "keys": keys,
                "score": int(score),
                "label": label,
                "origin": _xc_clean(origin, 80),
            }
        )

    add_owner(
        owner_info.get("owner_name"),
        owner_info.get("owner_title"),
        owner_info.get("personal_email") or owner_info.get("email"),
        owner_info.get("personal_phone") or owner_info.get("phone"),
        _owner_confidence_score(owner_info) if owner_info else 0,
        owner_info.get("confidence") or "",
        owner_info.get("origin") or "",
    )
    others = owner_info.get("other_owners")
    if isinstance(others, list):
        for other in others:
            if isinstance(other, dict):
                add_owner(
                    other.get("name") or other.get("owner_name"),
                    other.get("title"),
                    other.get("email") or other.get("personal_email"),
                    other.get("phone") or other.get("personal_phone"),
                    _owner_confidence_score(other),
                    other.get("confidence") or "",
                    other.get("origin") or "",
                )
    add_owner(
        lead.get("owner_name"),
        lead.get("owner_title"),
        lead.get("owner_email"),
        lead.get("owner_phone"),
    )

    owner_keys = set()
    for entry in owner_entries:
        owner_keys.update(entry["keys"])

    return {
        "lead_id": lead_id,
        "emails": emails,
        "owner_emails": owner_emails,
        "phones": phones,
        "owner_phones": owner_phones,
        "phone_norms": phone_norms,
        "owner_phone_norms": owner_phone_norms,
        "domain": _xc_norm_domain(lead.get("website")),
        "name_norm": _xc_norm_name(lead.get("name")),
        "address_norm": _xc_norm_address(lead.get("address")),
        "owner_entries": owner_entries,
        "owner_keys": owner_keys,
    }


def _xc_build_indexes(profiles):
    indexes = {
        "email": {},
        "owner_email": {},
        "phone_full": {},
        "phone7": {},
        "owner_phone_full": {},
        "owner_phone7": {},
        "domain": {},
        "name_first": {},
        "address_first": {},
        "owner_key": {},
        "owner_token": {},
    }

    def add(bucket, key, lead_id):
        if not key:
            return
        indexes[bucket].setdefault(key, set()).add(lead_id)

    for lead_id, profile in profiles.items():
        for email in profile["emails"]:
            add("email", email, lead_id)
        for email in profile["owner_emails"]:
            add("owner_email", email, lead_id)
        for norm in profile["phone_norms"]:
            add("phone_full", norm, lead_id)
            if len(norm) >= 7:
                add("phone7", norm[-7:], lead_id)
        for norm in profile["owner_phone_norms"]:
            add("owner_phone_full", norm, lead_id)
            if len(norm) >= 7:
                add("owner_phone7", norm[-7:], lead_id)
        if profile["domain"]:
            add("domain", profile["domain"], lead_id)
        if profile["name_norm"]:
            add("name_first", profile["name_norm"].split()[0], lead_id)
        if profile["address_norm"]:
            add("address_first", profile["address_norm"].split()[0], lead_id)
        for key in profile["owner_keys"]:
            add("owner_key", key, lead_id)
        for entry in profile["owner_entries"]:
            for token in _xc_norm_person(entry["name"]).split():
                add("owner_token", token, lead_id)
    return indexes


def _xc_candidate_ids(fields, indexes):
    candidates = set()

    def gather(bucket, key):
        if key:
            candidates.update(indexes[bucket].get(key, ()))

    in_email = _xc_norm_email(fields.get("email"))
    in_owner_email = _xc_norm_email(fields.get("owner_email"))
    for email in (in_email, in_owner_email):
        gather("email", email)
        gather("owner_email", email)
    for raw_phone in (fields.get("phone"), fields.get("owner_phone")):
        norm = _xc_norm_phone(raw_phone)
        if norm:
            gather("phone_full", norm)
            gather("owner_phone_full", norm)
            if len(norm) >= 7:
                gather("phone7", norm[-7:])
                gather("owner_phone7", norm[-7:])
    gather("domain", _xc_norm_domain(fields.get("website")))
    in_name = _xc_norm_name(fields.get("name"))
    if in_name:
        tokens = in_name.split()
        gather("name_first", tokens[0])
        for key in _xc_owner_keys(fields.get("name")):
            gather("owner_key", key)
        for token in tokens:
            gather("owner_token", token)
    in_owner = fields.get("owner_name")
    in_owner_norm = _xc_norm_person(in_owner)
    if in_owner_norm:
        for key in _xc_owner_keys(in_owner):
            gather("owner_key", key)
        for token in in_owner_norm.split():
            gather("owner_token", token)
    in_address = _xc_norm_address(fields.get("address"))
    if in_address:
        gather("address_first", in_address.split()[0])
    return candidates


def _xc_match_profile(fields, profile):
    found = {}

    def add(code, weight, evidence):
        if code not in found or weight > found[code][0]:
            found[code] = (weight, evidence)

    in_email = _xc_norm_email(fields.get("email"))
    in_owner_email = _xc_norm_email(fields.get("owner_email"))
    in_name_raw = _xc_clean(fields.get("name"), _XC_FIELD_LIMITS["name"])
    in_name = _xc_norm_name(in_name_raw)
    in_address_raw = _xc_clean(fields.get("address"), _XC_FIELD_LIMITS["address"])
    in_address = _xc_norm_address(in_address_raw)
    in_owner_raw = _xc_clean(fields.get("owner_name"), _XC_FIELD_LIMITS["owner_name"])
    in_owner_keys = _xc_owner_keys(in_owner_raw)

    if in_email:
        if in_email in profile["emails"]:
            add("email", 100, f"Email {in_email} matches lead email")
        if in_email in profile["owner_emails"]:
            add("owner_email", 90, f"Email {in_email} matches lead owner email")
    if in_owner_email:
        if in_owner_email in profile["emails"]:
            add("email", 90, f"Owner email {in_owner_email} matches lead email")
        if in_owner_email in profile["owner_emails"]:
            add("owner_email", 90, f"Owner email {in_owner_email} matches lead owner email")

    if fields.get("phone"):
        for raw in profile["phones"]:
            score = _xc_phone_score(fields.get("phone"), raw, 100, 85)
            if score:
                add("phone", score, f"Phone {_xc_norm_phone(fields.get('phone'))} matches lead phone {_xc_norm_phone(raw)}")
        for raw in profile["owner_phones"]:
            score = _xc_phone_score(fields.get("phone"), raw, 90, 80)
            if score:
                add("owner_phone", score, f"Phone {_xc_norm_phone(fields.get('phone'))} matches lead owner phone {_xc_norm_phone(raw)}")
    if fields.get("owner_phone"):
        for raw in profile["phones"]:
            score = _xc_phone_score(fields.get("owner_phone"), raw, 90, 85)
            if score:
                add("phone", score, f"Owner phone {_xc_norm_phone(fields.get('owner_phone'))} matches lead phone {_xc_norm_phone(raw)}")
        for raw in profile["owner_phones"]:
            score = _xc_phone_score(fields.get("owner_phone"), raw, 100, 85)
            if score:
                add("owner_phone", score, f"Owner phone {_xc_norm_phone(fields.get('owner_phone'))} matches lead owner phone {_xc_norm_phone(raw)}")

    in_domain = _xc_norm_domain(fields.get("website"))
    if in_domain and profile["domain"] and in_domain == profile["domain"]:
        add("website", 90, f"Website {in_domain} matches lead website {profile['domain']}")

    exact_name = bool(in_name and profile["name_norm"] and in_name == profile["name_norm"])
    fuzzy_name = False
    if in_name and profile["name_norm"] and not exact_name:
        if (
            len(in_name) >= 6
            and len(profile["name_norm"]) >= 6
            and in_name.split()[0] == profile["name_norm"].split()[0]
        ):
            ratio = difflib.SequenceMatcher(None, in_name, profile["name_norm"]).ratio()
            fuzzy_name = ratio >= 0.9
    address_match = bool(
        in_address and profile["address_norm"] and _xc_address_matches(in_address, profile["address_norm"])
    )
    if exact_name and address_match:
        add(
            "name+address",
            90,
            f"Business name '{in_name_raw}' and address '{in_address_raw}' match lead",
        )
    if fuzzy_name and address_match:
        add(
            "name_fuzzy+address",
            85,
            f"Business name '{in_name_raw}' closely matches lead name and address matches",
        )
    if exact_name:
        add("name", 55, f"Business name '{in_name_raw}' matches lead name")
    if fuzzy_name:
        add("name_fuzzy", 50, f"Business name '{in_name_raw}' closely matches lead name")

    if in_owner_raw:
        for entry in profile["owner_entries"]:
            if in_owner_keys & entry["keys"]:
                add(
                    "owner_name",
                    80,
                    f"Owner name '{in_owner_raw}' matches lead owner '{entry['name']}'",
                )
            elif _xc_person_fuzzy(in_owner_raw, entry["name"]):
                add(
                    "owner_name_fuzzy",
                    55,
                    f"Owner name '{in_owner_raw}' closely matches lead owner '{entry['name']}'",
                )
    if in_name_raw and not exact_name and not fuzzy_name:
        name_keys = _xc_owner_keys(in_name_raw)
        for entry in profile["owner_entries"]:
            if name_keys & entry["keys"]:
                add(
                    "owner_name",
                    80,
                    f"Business name '{in_name_raw}' matches lead owner '{entry['name']}'",
                )
            elif _xc_person_fuzzy(in_name_raw, entry["name"]):
                add(
                    "owner_name_fuzzy",
                    50,
                    f"Business name '{in_name_raw}' closely matches lead owner '{entry['name']}'",
                )

    if in_address and not in_name_raw and address_match:
        add("address", 50, f"Address '{in_address_raw}' matches lead address")

    total = min(100, sum(weight for weight, _ in found.values()))
    if total < 50:
        return 0, [], []
    ordered_codes = [code for code in _XC_SIGNAL_ORDER if code in found]
    return total, ordered_codes, [found[code][1] for code in ordered_codes]


def _xc_cluster_owners(lead_ids, lead_docs, profiles, jobs_map):
    groups = {}
    for lead_id in lead_ids:
        lead = lead_docs[lead_id]
        owner_info = lead.get("owner_info") if isinstance(lead.get("owner_info"), dict) else {}
        status = _owner_review_status(lead)
        job, job_id = _xc_job_summary(lead, jobs_map)
        candidates = []
        main_name = _xc_clean(owner_info.get("owner_name") or lead.get("owner_name"), 200)
        main_title = _xc_clean(owner_info.get("owner_title") or lead.get("owner_title"), 200)
        main_email = _xc_clean(
            owner_info.get("personal_email") or owner_info.get("email") or lead.get("owner_email"),
            320,
        )
        main_phone = _xc_clean(
            owner_info.get("personal_phone") or owner_info.get("phone") or lead.get("owner_phone"),
            60,
        )
        main_score = _owner_confidence_score(owner_info) if owner_info else 0
        if main_name or main_email or main_phone:
            candidates.append(
                {
                    "name": main_name,
                    "title": main_title,
                    "email": main_email,
                    "phone": main_phone,
                    "score": main_score,
                    "label": str(owner_info.get("confidence") or "").strip().lower(),
                    "origin": _xc_clean(owner_info.get("origin"), 80),
                }
            )
        others = owner_info.get("other_owners")
        if isinstance(others, list):
            for other in others:
                if not isinstance(other, dict):
                    continue
                other_name = _xc_clean(other.get("name") or other.get("owner_name"), 200)
                other_email = _xc_clean(
                    other.get("email") or other.get("personal_email"), 320
                )
                other_phone = _xc_clean(
                    other.get("phone") or other.get("personal_phone"), 60
                )
                if not (other_name or other_email or other_phone):
                    continue
                candidates.append(
                    {
                        "name": other_name,
                        "title": _xc_clean(other.get("title"), 200),
                        "email": other_email,
                        "phone": other_phone,
                        "score": _owner_confidence_score(other),
                        "label": str(other.get("confidence") or "").strip().lower(),
                        "origin": _xc_clean(other.get("origin"), 80),
                    }
                )

        per_lead = {}
        for candidate in candidates:
            norm_name = _xc_norm_person(candidate["name"])
            if norm_name:
                key = "name:" + " ".join(sorted(norm_name.split()))
            elif _xc_norm_email(candidate["email"]):
                key = "email:" + _xc_norm_email(candidate["email"])
            elif _xc_norm_phone(candidate["phone"]):
                key = "phone:" + _xc_norm_phone(candidate["phone"])
            else:
                continue
            existing = per_lead.get(key)
            if existing is None:
                per_lead[key] = dict(candidate)
                continue
            for field in ("name", "title", "email", "phone", "origin"):
                if not existing[field] and candidate[field]:
                    existing[field] = candidate[field]
            if candidate["score"] > existing["score"]:
                existing["score"] = candidate["score"]
                existing["label"] = candidate["label"]

        for key, candidate in per_lead.items():
            record = groups.get(key)
            if record is None:
                record = {
                    "owner_name": "",
                    "owner_title": "",
                    "owner_email": "",
                    "owner_phone": "",
                    "lead_ids": set(),
                    "jobs": {},
                    "confidence_score": 0,
                    "confidence": "",
                    "review_statuses": set(),
                    "overridden": False,
                }
                groups[key] = record
            for field in ("owner_name", "owner_title", "owner_email", "owner_phone"):
                source_field = field.replace("owner_", "")
                if not record[field] and candidate[source_field]:
                    record[field] = candidate[source_field]
            record["lead_ids"].add(lead_id)
            if job_id and job:
                record["jobs"][job_id] = job
            if candidate["score"] > record["confidence_score"]:
                record["confidence_score"] = candidate["score"]
                label = candidate["label"]
                if label not in ("high", "medium", "low"):
                    label = _confidence_for_score(candidate["score"]) if candidate["score"] else ""
                record["confidence"] = label
            record["review_statuses"].add(status)
            if status == "overridden" or candidate["origin"] == "manual_override":
                record["overridden"] = True

    owners = []
    for record in groups.values():
        jobs = sorted(
            record["jobs"].values(),
            key=lambda job: (
                str(job.get("category") or "").casefold(),
                str(job.get("location") or "").casefold(),
                str(job.get("id") or ""),
            ),
        )
        owners.append(
            {
                "owner_name": record["owner_name"],
                "owner_title": record["owner_title"],
                "owner_email": record["owner_email"],
                "owner_phone": record["owner_phone"],
                "lead_ids": sorted(record["lead_ids"]),
                "lead_count": len(record["lead_ids"]),
                "jobs": jobs,
                "confidence": record["confidence"],
                "confidence_score": int(record["confidence_score"]),
                "review_statuses": sorted(record["review_statuses"]),
                "overridden": bool(record["overridden"]),
            }
        )
    owners.sort(
        key=lambda owner: (
            -owner["lead_count"],
            owner["owner_name"].casefold(),
            owner["owner_email"].casefold(),
        )
    )
    return owners


def _xc_cluster_label(lead_summaries, input_indexes, inputs):
    counts = {}
    for summary in lead_summaries:
        name = (summary.get("name") or "").strip()
        if not name:
            continue
        entry = counts.get(name)
        if entry is None:
            counts[name] = {
                "name": name,
                "count": 1,
                "score": summary.get("match_score") or 0,
                "lead_id": summary.get("lead_id") or "",
            }
        else:
            entry["count"] += 1
            score = summary.get("match_score") or 0
            lead_id = summary.get("lead_id") or ""
            if score > entry["score"] or (score == entry["score"] and lead_id < entry["lead_id"]):
                entry["score"] = score
                entry["lead_id"] = lead_id
    if counts:
        ranked = sorted(
            counts.values(), key=lambda entry: (-entry["count"], -entry["score"], entry["lead_id"])
        )
        return ranked[0]["name"]
    for index in input_indexes:
        fields = inputs[index]["fields"]
        for key in ("name", "email", "phone", "address", "owner_name"):
            if fields.get(key):
                return fields[key]
    return "Lead cluster"


class CrossCheckRow(BaseModel):
    name: Optional[str] = ""
    address: Optional[str] = ""
    phone: Optional[str] = ""
    email: Optional[str] = ""
    website: Optional[str] = ""
    owner_name: Optional[str] = ""
    owner_phone: Optional[str] = ""
    owner_email: Optional[str] = ""

    @field_validator(*_XC_FIELD_ORDER, mode="before")
    @classmethod
    def _clean_row_field(cls, value, info):
        return _xc_clean(value, _XC_FIELD_LIMITS.get(info.field_name, 300))


class CrossCheckRequest(BaseModel):
    text: Optional[str] = ""
    rows: Optional[list[CrossCheckRow]] = None
    job_id: Optional[str] = ""
    all_jobs: bool = False
    max_results: int = 50


@api_router.post("/lookup/cross-check")
async def cross_check_lookup(body: CrossCheckRequest):
    """Cross-check pasted or structured leads against stored leads and jobs."""
    raw_text = body.text or ""
    if len(raw_text) > 50000:
        raise HTTPException(status_code=400, detail="text must be 50,000 characters or fewer")
    if body.max_results < 1 or body.max_results > 200:
        raise HTTPException(
            status_code=400, detail="max_results must be between 1 and 200"
        )

    normalized_text = (
        raw_text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    )
    text_lines = [line.strip() for line in normalized_text.split("\n") if line.strip()]
    row_models = body.rows or []
    if len(row_models) > 500 or len(text_lines) > 500:
        raise HTTPException(
            status_code=400, detail="At most 500 rows can be cross-checked at a time"
        )
    has_text = bool(normalized_text.strip())
    if not has_text and not row_models:
        raise HTTPException(
            status_code=400,
            detail="Provide a pasted list of leads or structured rows to cross-check",
        )

    text_inputs = _xc_parse_text(normalized_text) if has_text else []
    row_inputs = _xc_rows_to_inputs(row_models)
    inputs = text_inputs + row_inputs
    if len(inputs) > 500:
        raise HTTPException(
            status_code=400, detail="At most 500 rows can be cross-checked at a time"
        )
    if not inputs:
        if has_text:
            raise HTTPException(
                status_code=400, detail="No valid lead rows were found in the pasted text"
            )
        raise HTTPException(
            status_code=400,
            detail="Provide a pasted list of leads or structured rows to cross-check",
        )

    scoped_job_id = None
    job_summary = None
    if body.job_id and not body.all_jobs:
        scrape_jobs = getattr(db, "scrape_jobs", None)
        job_doc = None
        if scrape_jobs is not None:
            job_doc = await scrape_jobs.find_one({"id": body.job_id}, {"_id": 0})
        if not job_doc:
            raise HTTPException(status_code=404, detail="Job not found")
        scoped_job_id = body.job_id
        job_summary = {
            "id": job_doc.get("id"),
            "category": job_doc.get("category") or "",
            "location": job_doc.get("location") or "",
        }
    all_jobs = scoped_job_id is None

    leads_collection = getattr(db, "leads", None)
    leads = []
    if leads_collection is not None:
        query = {} if all_jobs else {"job_id": scoped_job_id}
        leads = await leads_collection.find(query, {"_id": 0}).to_list(None)
    scanned_leads = len(leads)
    try:
        jobs_map = await _job_lookup_map()
    except Exception:
        jobs_map = {}

    profiles = {}
    lead_docs = {}
    for lead in leads:
        profile = _xc_build_profile(lead)
        if profile is None or profile["lead_id"] in profiles:
            continue
        profiles[profile["lead_id"]] = profile
        lead_docs[profile["lead_id"]] = lead
    indexes = _xc_build_indexes(profiles)

    input_details = []
    inputs_out = []
    matched_lead_ids = set()
    for index, entry in enumerate(inputs):
        candidates = _xc_candidate_ids(entry["fields"], indexes)
        scored = []
        for lead_id in candidates:
            profile = profiles.get(lead_id)
            if profile is None:
                continue
            score, signals, evidence = _xc_match_profile(entry["fields"], profile)
            if score >= 50:
                scored.append((score, lead_id, signals, evidence))
        scored.sort(key=lambda item: (-item[0], item[1]))
        match_count = len(scored)
        capped = scored[: body.max_results]
        matched_lead_ids.update(item[1] for item in capped)
        input_details.append({item[1]: item for item in capped})
        matches = []
        for score, lead_id, signals, evidence in capped:
            lead = lead_docs[lead_id]
            matches.append(_xc_lead_summary(lead, jobs_map, score, signals, evidence))
        inputs_out.append(
            {
                "input_index": index,
                "source": entry["source"],
                "raw": entry["raw"],
                "fields": dict(entry["fields"]),
                "matched": bool(matches),
                "match_count": match_count,
                "matches_truncated": match_count > len(capped),
                "matches": matches,
                "cluster_ids": [],
            }
        )

    parent = {}

    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a, b):
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    for index, detail in enumerate(input_details):
        for lead_id in detail:
            union(f"in:{index}", f"lead:{lead_id}")

    shared_keys = {}
    for lead_id in sorted(matched_lead_ids):
        profile = profiles[lead_id]
        keys = set()
        for email in profile["emails"]:
            keys.add("email:" + email)
        for email in profile["owner_emails"]:
            keys.add("owner_email:" + email)
        for norm in profile["phone_norms"]:
            keys.add("phone:" + norm)
        for norm in profile["owner_phone_norms"]:
            keys.add("owner_phone:" + norm)
        if profile["domain"]:
            keys.add("domain:" + profile["domain"])
        if profile["name_norm"] and profile["address_norm"]:
            keys.add("name_address:" + profile["name_norm"] + "|" + profile["address_norm"])
        for owner_key in profile["owner_keys"]:
            keys.add("owner_name:" + owner_key)
        for key in keys:
            if key in shared_keys:
                union(shared_keys[key], f"lead:{lead_id}")
            else:
                shared_keys[key] = f"lead:{lead_id}"

    components = {}
    for lead_id in sorted(matched_lead_ids):
        root = find(f"lead:{lead_id}")
        components.setdefault(root, {"lead_ids": [], "input_indexes": []})["lead_ids"].append(
            lead_id
        )
    for index, detail in enumerate(input_details):
        if not detail:
            continue
        root = find(f"in:{index}")
        if root in components:
            components[root]["input_indexes"].append(index)

    clusters = []
    for root in components:
        component = components[root]
        cluster_lead_ids = sorted(component["lead_ids"])
        cluster_input_indexes = sorted(component["input_indexes"])
        aggregate = {}
        for index in cluster_input_indexes:
            for lead_id, (score, _lead_id, signals, evidence) in input_details[index].items():
                if lead_id not in cluster_lead_ids:
                    continue
                record = aggregate.setdefault(lead_id, {"score": -1, "signals": {}})
                if score > record["score"]:
                    record["score"] = score
                for code, text in zip(signals, evidence):
                    if code not in record["signals"]:
                        record["signals"][code] = text
        lead_summaries = []
        for lead_id in cluster_lead_ids:
            record = aggregate.get(lead_id) or {"score": 0, "signals": {}}
            ordered_codes = [code for code in _XC_SIGNAL_ORDER if code in record["signals"]]
            evidence = [record["signals"][code] for code in ordered_codes]
            lead_summaries.append(
                _xc_lead_summary(
                    lead_docs[lead_id], jobs_map, record["score"], ordered_codes, evidence
                )
            )
        match_score_max = max(
            (summary["match_score"] for summary in lead_summaries), default=0
        )
        signal_codes = {
            code for summary in lead_summaries for code in summary.get("matched_on", [])
        }
        jobs_by_id = {}
        for summary in lead_summaries:
            job = summary.get("job")
            if job and job.get("id"):
                jobs_by_id[job["id"]] = job
        jobs_out = sorted(
            jobs_by_id.values(),
            key=lambda job: (
                str(job.get("category") or "").casefold(),
                str(job.get("location") or "").casefold(),
                str(job.get("id") or ""),
            ),
        )
        job_ids = {summary["job_id"] for summary in lead_summaries if summary.get("job_id")}
        shared = {
            "emails": set(),
            "phones": set(),
            "domains": set(),
            "addresses": set(),
            "owner_names": set(),
            "owner_emails": set(),
            "owner_phones": set(),
        }
        for lead_id in cluster_lead_ids:
            profile = profiles[lead_id]
            shared["emails"].update(profile["emails"])
            shared["owner_emails"].update(profile["owner_emails"])
            shared["phones"].update(profile["phone_norms"])
            shared["owner_phones"].update(profile["owner_phone_norms"])
            if profile["domain"]:
                shared["domains"].add(profile["domain"])
            address = _xc_clean(lead_docs[lead_id].get("address"), 300)
            if address:
                shared["addresses"].add(address)
            for entry in profile["owner_entries"]:
                if entry["name"]:
                    shared["owner_names"].add(entry["name"])
        shared_out = {key: sorted(value) for key, value in shared.items()}
        label = _xc_cluster_label(lead_summaries, cluster_input_indexes, inputs)
        clusters.append(
            {
                "cluster_id": "",
                "label": label,
                "confidence": _xc_confidence(match_score_max),
                "match_score_max": match_score_max,
                "cross_job": len(job_ids) > 1,
                "signals": [code for code in _XC_SIGNAL_ORDER if code in signal_codes],
                "input_indexes": cluster_input_indexes,
                "input_count": len(cluster_input_indexes),
                "lead_count": len(cluster_lead_ids),
                "lead_ids": cluster_lead_ids,
                "jobs": jobs_out,
                "leads": lead_summaries,
                "owners": _xc_cluster_owners(cluster_lead_ids, lead_docs, profiles, jobs_map),
                "shared": shared_out,
                "_label_sort": label.casefold(),
                "_first_lead_id": cluster_lead_ids[0],
            }
        )
    clusters.sort(
        key=lambda cluster: (
            -cluster["lead_count"],
            -cluster["input_count"],
            cluster["_label_sort"],
            cluster["_first_lead_id"],
        )
    )
    for position, cluster in enumerate(clusters, start=1):
        cluster_id = f"cluster-{position}"
        cluster["cluster_id"] = cluster_id
        cluster.pop("_label_sort", None)
        cluster.pop("_first_lead_id", None)
        for index in cluster["input_indexes"]:
            inputs_out[index]["cluster_ids"].append(cluster_id)

    unmatched = [
        {
            "input_index": item["input_index"],
            "source": item["source"],
            "raw": item["raw"],
            "fields": dict(item["fields"]),
        }
        for item in inputs_out
        if not item["matched"]
    ]
    matched_inputs = sum(1 for item in inputs_out if item["matched"])
    summary = {
        "inputs": len(inputs_out),
        "matched_inputs": matched_inputs,
        "unmatched_inputs": len(inputs_out) - matched_inputs,
        "matched_leads": len(matched_lead_ids),
        "clusters": len(clusters),
        "cross_job_clusters": sum(1 for cluster in clusters if cluster["cross_job"]),
        "scanned_leads": scanned_leads,
        "truncated_inputs": sum(1 for item in inputs_out if item["matches_truncated"]),
    }

    response = {
        "generated_at": _now_iso(),
        "scope": {
            "all_jobs": all_jobs,
            "job_id": scoped_job_id,
            "job": job_summary,
            "scanned_leads": scanned_leads,
        },
        "summary": summary,
        "inputs": inputs_out,
        "clusters": clusters,
        "unmatched": unmatched,
    }

    await record_audit_event(
        "lookup.cross_checked",
        (
            f"Cross-checked {summary['inputs']} input(s) against {scanned_leads} lead(s): "
            f"{summary['matched_inputs']} matched input(s), {summary['matched_leads']} matched lead(s) "
            f"in {summary['clusters']} cluster(s)"
        ),
        job_id=scoped_job_id,
        entity_type="lookup",
        details={
            "inputs": summary["inputs"],
            "matched_inputs": summary["matched_inputs"],
            "unmatched_inputs": summary["unmatched_inputs"],
            "matched_leads": summary["matched_leads"],
            "clusters": summary["clusters"],
            "cross_job_clusters": summary["cross_job_clusters"],
            "truncated_inputs": summary["truncated_inputs"],
            "scope": "all_jobs" if all_jobs else "job",
            "scanned_leads": scanned_leads,
            "max_results": body.max_results,
        },
    )
    return response
@api_router.post("/leads/export")
async def export_leads(body: LeadExportRequest):
    """Export selected or filtered leads as a formula-safe UTF-8 CSV."""
    jobs_map = await _job_lookup_map()
    selected = body.lead_ids is not None
    scope = "all_jobs"

    if selected:
        requested_ids = list(body.lead_ids or [])
        found = await db.leads.find(
            {"id": {"$in": requested_ids}}, {"_id": 0}
        ).to_list(None)
        by_id = {lead["id"]: lead for lead in found if lead.get("id")}
        leads = []
        for lead_id in requested_ids:
            lead = by_id.get(lead_id)
            if not lead:
                continue
            if body.job_id and not body.all_jobs and lead.get("job_id") != body.job_id:
                continue
            leads.append(lead)
        scope = "selected" if (body.all_jobs or not body.job_id) else "selected_job"
    else:
        if body.all_jobs or not body.job_id:
            query = {}
            scope = "all_jobs"
        else:
            query = {"job_id": body.job_id}
            scope = "job"
        candidates = await db.leads.find(query, {"_id": 0}).to_list(None)
        leads = [
            lead for lead in candidates
            if _lead_matches_export_filters(lead, body)
        ]
        leads = _sort_export_leads(leads, body.sort_field, body.sort_dir)

    if not leads:
        raise HTTPException(status_code=404, detail="No leads found for export")

    csv_text = _build_export_csv(leads, jobs_map)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    prefix = (body.filename_prefix or "").strip()
    if not prefix or prefix == "leadhunter":
        if selected:
            prefix = f"leads-selected-{len(leads)}"
        elif scope == "job":
            job = jobs_map.get(body.job_id) or {}
            if job:
                prefix = f"{job.get('category') or 'leads'}_{job.get('location') or 'export'}"
            else:
                prefix = "leads-job"
        else:
            prefix = "leads-all-jobs"
    raw_name, ascii_name = _sanitize_filename_part(f"{prefix}-{timestamp}", "leads")
    disposition = _content_disposition(raw_name, ascii_name, ".csv")

    await record_audit_event(
        "leads.exported",
        f"Exported {len(leads)} lead(s) as CSV",
        job_id=body.job_id if scope in ("job", "selected_job") else None,
        entity_type="export",
        entity_id=ascii_name,
        details={
            "count": len(leads),
            "scope": scope,
            "selected_count": len(leads) if selected else None,
            "all_jobs": bool(body.all_jobs),
            "filters": {
                "search": body.search or "",
                "score_filter": body.score_filter,
                "email_filter": body.email_filter,
                "site_filter": body.site_filter,
                "status_filter": body.status_filter,
            },
            "sort": {
                "field": body.sort_field,
                "dir": body.sort_dir,
            },
            "filename": f"{ascii_name}.csv",
        },
    )

    return StreamingResponse(
        io.BytesIO(csv_text.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": disposition,
            "X-Export-Count": str(len(leads)),
        },
    )


@api_router.post("/scrape/jobs/{job_id}/cancel")
async def cancel_scrape_job(job_id: str):
    """Cancel a pending job immediately or request cooperative cancellation."""
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    owner_running = job.get("owner_status") == "running"
    active_task = job.get("active_task")
    has_active_task = bool(active_task)
    status = job.get("status")
    if (
        status in TERMINAL_JOB_STATUSES
        and not owner_running
        and not has_active_task
    ):
        raise HTTPException(status_code=409, detail="Job is not running")

    now = _now_iso()
    if status == "pending" and not has_active_task and not owner_running:
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {
                "status": "cancelled",
                "cancelled_at": now,
                "cancel_requested": False,
                "cancel_requested_at": None,
                "owner_cancel_requested": False,
                "owner_cancel_requested_at": None,
                "error_message": "Cancelled by user",
                "failed_stage": None,
                "error_log_id": None,
                "progress": 0,
            }},
        )
        await record_audit_event(
            "job.cancelled",
            f"Pending scrape job cancelled: {job.get('category', '')} in {job.get('location', '')}",
            job_id=job_id,
            entity_type="job",
            entity_id=job_id,
            details={
                "mode": "pending",
                "category": job.get("category"),
                "location": job.get("location"),
            },
        )
        return {
            "status": "cancelled",
            "job_id": job_id,
            "cancel_requested": True,
            "owner_cancel_requested": False,
            "mode": "pending",
        }

    if owner_running:
        mode = "owner"
    elif has_active_task or status in DERIVED_TASK_STATUSES:
        mode = "derived"
    else:
        mode = "scrape"
    updates = {
        "cancel_requested": True,
        "cancel_requested_at": now,
    }
    if owner_running:
        updates["owner_cancel_requested"] = True
        updates["owner_cancel_requested_at"] = now
    await db.scrape_jobs.update_one({"id": job_id}, {"$set": updates})
    await record_audit_event(
        "job.cancel_requested",
        f"Cancellation requested for scrape job ({mode})",
        job_id=job_id,
        entity_type="job",
        entity_id=job_id,
        details={
            "mode": mode,
            "active_task": active_task,
            "category": job.get("category"),
            "location": job.get("location"),
        },
    )
    return {
        "status": "cancelling",
        "job_id": job_id,
        "cancel_requested": True,
        "owner_cancel_requested": bool(owner_running or job.get("owner_cancel_requested")),
        "mode": mode,
    }


@api_router.post("/scrape/jobs/{job_id}/retry")
async def retry_scrape_job(job_id: str, background_tasks: BackgroundTasks):
    """Start a fresh job with the same parameters after a failure or cancellation."""
    original = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not original:
        raise HTTPException(status_code=404, detail="Job not found")
    if original.get("status") not in ("error", "cancelled"):
        raise HTTPException(
            status_code=409,
            detail="Only failed or cancelled jobs can be retried",
        )
    if original.get("active_task") or original.get("owner_status") == "running":
        raise HTTPException(status_code=409, detail="Job is still running")

    new_job_id = str(uuid.uuid4())
    now = _now_iso()
    category = original.get("category", "")
    location = original.get("location", "")
    locations = list(original.get("locations") or [])
    is_batch = bool(original.get("batch") or locations)
    new_job = {
        "id": new_job_id,
        "category": category,
        "location": location,
        "status": "pending",
        "created_at": now,
        "total_leads": 0,
        "emails_found": 0,
        "progress": 0,
        "error_message": None,
        "cancel_requested": False,
        "cancel_requested_at": None,
        "owner_cancel_requested": False,
        "owner_cancel_requested_at": None,
        "retried_from_job_id": job_id,
    }
    if locations:
        new_job["locations"] = locations
    if is_batch:
        new_job["batch"] = True
    if original.get("schedule_id"):
        new_job["schedule_id"] = original["schedule_id"]
    await db.scrape_jobs.insert_one(new_job)
    new_job.pop("_id", None)

    if is_batch:
        batch_locations = locations or [location]
        background_tasks.add_task(
            run_batch_scrape, new_job_id, category, batch_locations
        )
    elif GOOGLE_PLACES_KEY:
        background_tasks.add_task(
            run_scrape_job_places_api, new_job_id, category, location
        )
    else:
        background_tasks.add_task(
            run_scrape_job, new_job_id, category, location
        )

    await db.scrape_jobs.update_one(
        {"id": job_id},
        {"$set": {"retried_as_job_id": new_job_id, "last_retried_at": now}},
    )
    await record_audit_event(
        "job.retried",
        f"Retried job as a new scrape: {category} in {location}",
        job_id=new_job_id,
        entity_type="job",
        entity_id=new_job_id,
        details={
            "original_job_id": job_id,
            "new_job_id": new_job_id,
            "category": category,
            "location": location,
            "batch": is_batch,
        },
    )
    return new_job


@api_router.post("/leads/{lead_id}/reviews/sync")
async def sync_lead_reviews(lead_id: str):
    """Fetch the latest reviews from the configured provider and rescore the lead."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    if _review_provider_mode() == "none":
        raise HTTPException(
            status_code=503, detail="Review provider is not configured"
        )
    try:
        fetched = await fetch_lead_reviews_from_provider(lead)
    except ReviewProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    except Exception as exc:
        await record_error(
            "review_sync",
            f"Review provider sync failed for lead {lead_id}: {exc}",
            stage="reviews_sync",
            error=exc,
            job_id=lead.get("job_id"),
            category=lead.get("category"),
            context={"lead_id": lead_id},
        )
        raise HTTPException(
            status_code=502,
            detail="Review provider could not sync reviews. Check the Error Log for details.",
        )

    provider = fetched.get("provider") or _review_provider_name()
    raw_reviews = fetched.get("reviews") or []
    reviews_to_save = []
    for item in raw_reviews:
        if not isinstance(item, dict):
            continue
        reviews_to_save.append({
            "rating": item.get("rating"),
            "text": item.get("text") or "",
            "author": item.get("author") or "",
            "published_at": item.get("published_at") or "",
            "source": item.get("source") or provider,
        })
    reviews_to_save = reviews_to_save[:50]
    formatted = [
        {"rating": item.get("rating"), "text": item.get("text") or ""}
        for item in reviews_to_save
    ]
    insights = analyze_review_text(formatted)
    synced_at = _now_iso()
    fetched_count = fetched.get("review_count")
    if isinstance(fetched_count, int) and not isinstance(fetched_count, bool):
        review_count = max(0, fetched_count)
    else:
        review_count = len(reviews_to_save)
    rating = fetched.get("rating")
    if rating is None:
        rating = lead.get("rating")
    review_analysis = {
        "status": "completed",
        "total_reviews": review_count,
        "negative_count": insights["negative_count"],
        "pain_points": insights["pain_points"],
        "service_opportunities": insights["service_opportunities"],
        "reviews_analyzed": len(formatted),
        "source": provider,
        "synced_at": synced_at,
    }
    updates = {
        "reviews": reviews_to_save,
        "reviews_source": provider,
        "reviews_synced_at": synced_at,
        "reviews_synced_count": len(reviews_to_save),
        "reviews_provider": provider,
        "review_analysis": review_analysis,
        "rating": rating,
        "review_count": review_count,
        "updated_at": synced_at,
    }
    new_score, new_reasons = score_with_review_analysis(
        {**lead, **updates}, review_analysis
    )
    updates["lead_score"] = new_score
    updates["score_reasons"] = new_reasons
    await db.leads.update_one({"id": lead_id}, {"$set": updates})

    await record_audit_event(
        "reviews.synced",
        f"Synced {len(reviews_to_save)} review(s) from {provider}",
        job_id=lead.get("job_id"),
        lead_id=lead_id,
        entity_type="lead",
        entity_id=lead_id,
        details={
            "provider": provider,
            "reviews_synced": len(reviews_to_save),
            "review_count": review_count,
        },
    )
    return {
        "status": "synced",
        "provider": provider,
        "reviews_synced": len(reviews_to_save),
        "review_count": review_count,
        "rating": rating,
        "review_analysis": review_analysis,
        "lead_score": new_score,
        "score_reasons": new_reasons,
        "synced_at": synced_at,
    }


@api_router.post("/leads/{lead_id}/opt-out")
async def opt_out_lead(lead_id: str, body: LeadOptOutRequest):
    """Suppress a lead's recipient email and stop all outreach to it."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    tracking = lead.get("email_tracking") or {}
    recipient = str(lead.get("email") or tracking.get("recipient") or "").strip()
    if not recipient or "@" not in recipient:
        raise HTTPException(
            status_code=400,
            detail="This lead has no email address to opt out",
        )

    suppression_reason = "manual" if body.reason == "manual" else "unsubscribed"
    lead_reason = "manual" if body.reason == "manual" else "unsubscribe"
    note = body.note or None
    suppression = await add_email_suppression(
        recipient,
        suppression_reason,
        lead_id=lead_id,
        job_id=lead.get("job_id"),
        source="manual_opt_out",
        details={"note": note} if note else None,
    )
    await mark_lead_opt_out(lead_id, lead_reason, note=note)
    await record_audit_event(
        "email.opted_out",
        f"{_mask_email(recipient)} opted out of outreach emails ({suppression.get('reason') or suppression_reason})",
        job_id=lead.get("job_id"),
        lead_id=lead_id,
        entity_type="lead",
        entity_id=lead_id,
        details={
            "email_masked": _mask_email(recipient),
            "reason": suppression.get("reason") or suppression_reason,
            "requested_reason": body.reason,
            "source": "manual_opt_out",
            "note": note or "",
            "already_suppressed": bool(suppression.get("already_suppressed")),
        },
    )
    return {
        "status": "opted_out",
        "lead_id": lead_id,
        "reason": suppression.get("reason") or suppression_reason,
        "requested_reason": body.reason,
        "email_opt_out": True,
        "already_suppressed": bool(suppression.get("already_suppressed")),
        "suppression": {
            "reason": suppression.get("reason") or suppression_reason,
            "created": bool(suppression.get("created")),
            "already_suppressed": bool(suppression.get("already_suppressed")),
            "email_masked": _mask_email(recipient),
        },
    }


@api_router.get("/outreach/suppressions")
async def list_outreach_suppressions(limit: int = 100):
    """List address-level email suppressions without exposing raw addresses."""
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    suppressions = getattr(db, "email_suppressions", None)
    if suppressions is None:
        return {"items": [], "total": 0, "limit": limit}
    total = await suppressions.count_documents({})
    docs = await suppressions.find({}, {"_id": 0}).sort(
        [("created_at", -1), ("id", -1)]
    ).limit(limit).to_list(limit)
    items = []
    for doc in docs:
        email_value = doc.get("email") or doc.get("email_lower") or ""
        items.append({
            "email_masked": _mask_email(email_value),
            "reason": doc.get("reason") or "manual",
            "last_reason": doc.get("last_reason") or doc.get("reason") or "manual",
            "source": doc.get("source") or "",
            "lead_id": doc.get("lead_id"),
            "job_id": doc.get("job_id"),
            "created_at": doc.get("created_at"),
            "updated_at": doc.get("updated_at"),
            "last_seen_at": doc.get("last_seen_at"),
        })
    return {"items": items, "total": total, "limit": limit}


def _wants_html_response(request):
    if request is None:
        return False
    try:
        accept = str(request.headers.get("accept") or "").lower()
    except Exception:
        return False
    return "text/html" in accept and "application/json" not in accept


def _unsubscribe_html_page(title, body_html, status_code=200):
    safe_title = html.escape(str(title or "Unsubscribe"))
    page = (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{safe_title}</title>"
        "<style>body{margin:0;font-family:system-ui,-apple-system,Segoe UI,sans-serif;"
        "background:#f8fafc;color:#0f172a;line-height:1.6}"
        ".card{max-width:520px;margin:48px auto;padding:32px;background:#fff;"
        "border:1px solid #e2e8f0;border-radius:12px;box-shadow:0 4px 16px rgba(15,23,42,.06)}"
        "h1{font-size:22px;margin:0 0 12px}p{color:#475569;margin:0 0 16px}"
        "button{background:#0f172a;color:#fff;border:0;border-radius:8px;"
        "padding:10px 18px;font-size:15px;cursor:pointer}"
        ".muted{color:#64748b;font-size:13px}</style></head><body>"
        f"<main class=\"card\"><h1>{safe_title}</h1>{body_html}</main></body></html>"
    )
    return HTMLResponse(content=page, status_code=status_code)


def _unsubscribe_invalid_response(request, message="Invalid or expired unsubscribe link"):
    if _wants_html_response(request):
        return _unsubscribe_html_page(
            "Invalid unsubscribe link",
            f"<p>{html.escape(message)}</p>"
            "<p class=\"muted\">The link may be incomplete or no longer valid. "
            "If you continue to receive emails you no longer want, reply to one "
            "of them and we will remove you.</p>",
            status_code=404,
        )
    raise HTTPException(status_code=404, detail=message)


def _public_unsubscribe_result(result):
    """Return only safe fields from an unsubscribe result."""
    if not result:
        return None
    already = bool(result.get("already_unsubscribed"))
    return {
        "valid": True,
        "status": result.get("status") or "unsubscribed",
        "unsubscribed": bool(result.get("unsubscribed", True)),
        "already_unsubscribed": already,
        "masked_email": result.get("masked_email", ""),
        "lead_id": result.get("lead_id"),
        "suppression_reason": result.get("suppression_reason") or "unsubscribed",
    }


def _unsubscribed_page(result):
    masked = html.escape(str(result.get("masked_email") or "your address"))
    already = bool(result.get("already_unsubscribed"))
    heading = "You are already unsubscribed" if already else "You are unsubscribed"
    return _unsubscribe_html_page(
        heading,
        f"<p><strong>{masked}</strong> will no longer receive marketing or "
        "outreach emails from us.</p>"
        "<p>The change is effective immediately. You can close this tab.</p>",
    )


@api_router.get("/unsubscribe/{token}")
async def unsubscribe_landing(token: str, request: Request, confirm: str = ""):
    """Render confirmation HTML or confirm unsubscription; also supports GET confirm."""
    token_doc = await resolve_unsubscribe_token(token)
    if not token_doc:
        return _unsubscribe_invalid_response(request)

    wants_html = _wants_html_response(request)
    already = bool(token_doc.get("used_at"))
    masked_email = _mask_email(token_doc.get("email") or "")
    lead_id = token_doc.get("lead_id")
    if confirm.strip().lower() in ("1", "true", "yes", "confirm", "y"):
        result = await perform_unsubscribe(token_doc, source="link")
        if not result:
            return _unsubscribe_invalid_response(request)
        public = _public_unsubscribe_result(result)
        if wants_html:
            return _unsubscribed_page(public)
        return public

    if already:
        public = {
            "valid": True,
            "status": "unsubscribed",
            "unsubscribed": True,
            "already_unsubscribed": True,
            "masked_email": masked_email,
            "lead_id": lead_id,
            "suppression_reason": "unsubscribed",
        }
        if wants_html:
            return _unsubscribed_page(public)
        return public

    if wants_html:
        safe_action = html.escape(
            f"/api/unsubscribe/{quote(token, safe='')}", quote=True
        )
        body = (
            f"<p>Confirm that <strong>{html.escape(masked_email)}</strong> should "
            "stop receiving outreach emails from us.</p>"
            f"<form method=\"post\" action=\"{safe_action}\">"
            "<button type=\"submit\">Unsubscribe</button></form>"
            "<p class=\"muted\" style=\"margin-top:16px\">You will not need to log in.</p>"
        )
        return _unsubscribe_html_page("Unsubscribe from emails", body)
    return {
        "valid": True,
        "unsubscribed": False,
        "already_unsubscribed": False,
        "masked_email": masked_email,
        "lead_id": lead_id,
        "suppression_reason": None,
        "message": "Confirm unsubscription to stop receiving outreach emails.",
    }


@api_router.post("/unsubscribe/{token}")
async def unsubscribe_one_click(token: str, request: Request):
    """One-click unsubscribe endpoint compatible with RFC 8058 POST requests."""
    token_doc = await resolve_unsubscribe_token(token)
    if not token_doc:
        return _unsubscribe_invalid_response(request)
    result = await perform_unsubscribe(token_doc, source="one_click")
    if not result:
        return _unsubscribe_invalid_response(request)
    public = _public_unsubscribe_result(result)
    if _wants_html_response(request):
        return _unsubscribed_page(public)
    return public


@api_router.get("/audit")
async def list_audit_events(
    job_id: Optional[str] = None,
    lead_id: Optional[str] = None,
    entity_type: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = 100,
    skip: int = 0,
):
    """List audit events with optional filters, newest first."""
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    if skip < 0:
        raise HTTPException(status_code=400, detail="skip must be 0 or greater")
    events_collection = getattr(db, "audit_events", None)
    if events_collection is None:
        return {"events": [], "total": 0, "limit": limit, "skip": skip}
    query = {}
    if job_id and job_id.strip():
        query["job_id"] = job_id.strip()
    if lead_id and lead_id.strip():
        query["lead_id"] = lead_id.strip()
    if entity_type and entity_type.strip():
        query["entity_type"] = entity_type.strip()
    if action and action.strip():
        query["action"] = action.strip()
    total = await events_collection.count_documents(query)
    events = await events_collection.find(query, {"_id": 0}).sort(
        [("created_at", -1), ("id", -1)]
    ).skip(skip).limit(limit).to_list(limit)
    return {"events": events, "total": total, "limit": limit, "skip": skip}


@api_router.get("/leads/{lead_id}/history")
async def get_lead_history(lead_id: str, limit: int = 100):
    """Return audit history for one lead, newest first."""
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 200")
    lead = await db.leads.find_one(
        {"id": lead_id}, {"_id": 0, "id": 1, "job_id": 1}
    )
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    events_collection = getattr(db, "audit_events", None)
    if events_collection is None:
        return {"lead_id": lead_id, "events": [], "total": 0}
    query = {"lead_id": lead_id}
    total = await events_collection.count_documents(query)
    events = await events_collection.find(query, {"_id": 0}).sort(
        [("created_at", -1), ("id", -1)]
    ).limit(limit).to_list(limit)
    return {"lead_id": lead_id, "events": events, "total": total}


# ---------------------------------------------------------------------------
# Owner & Business Lookup (imported owner records + LeadHunter cross-match)
# ---------------------------------------------------------------------------

_OWNER_DATASET_PUBLIC_KEYS = (
    "id",
    "name",
    "filename",
    "format",
    "record_count",
    "fields",
    "source_columns",
    "ignored_columns",
    "created_at",
)


def _owner_dataset_payload(dataset):
    return {
        key: dataset.get(key)
        for key in _OWNER_DATASET_PUBLIC_KEYS
        if key in dataset
    }


BUSINESS_REGISTRY_PAGE_SIZE = 50_000
BUSINESS_LOOKUP_KEY_BATCH = 500
_BUSINESS_MATCH_MODES = (
    "all",
    "matched",
    "corroborated",
    "unmatched",
    "unchecked",
)


class OwnerBusinessLookupRequest(BaseModel):
    dataset_id: Optional[str] = ""


class BusinessRegistryPerson(BaseModel):
    index: Optional[int] = None
    name: Optional[str] = ""
    business_name: Optional[str] = ""
    phone: Optional[str] = ""
    email: Optional[str] = ""
    address: Optional[str] = ""
    city: Optional[str] = ""
    state: Optional[str] = ""
    zip: Optional[str] = ""


class BusinessRegistryLookupRequest(BaseModel):
    people: list[BusinessRegistryPerson]


def _business_registry_default_sync():
    return {
        "status": "not_synced",
        "phase": "",
        "message": "",
        "generation": "",
        "rows_fetched": 0,
        "rows_total": 0,
        "datasets": {
            "general": {"rows_fetched": 0, "rows_total": 0},
            "principals": {"rows_fetched": 0, "rows_total": 0},
        },
        "error": "",
        "started_at": "",
        "finished_at": "",
    }


def _business_registry_new_sync(generation, now):
    sync = _business_registry_default_sync()
    sync.update(
        {
            "status": "running",
            "phase": "starting",
            "message": "Starting the Washington L&I registry sync",
            "generation": generation,
            "started_at": now,
        }
    )
    return sync


def _business_registry_public_status(state):
    data = state if isinstance(state, dict) else {}
    sync = data.get("sync") if isinstance(data.get("sync"), dict) else {}
    status = str(sync.get("status") or "not_synced")
    if status not in ("not_synced", "running", "synced", "error"):
        status = "error"
    active_generation = str(data.get("active_generation") or "")
    # The previous active generation stays usable after a failed refresh, but
    # never while another sync is actively rebuilding the index.
    ready = bool(active_generation) and status != "running"
    datasets = sync.get("datasets") if isinstance(sync.get("datasets"), dict) else {}

    def _progress(dataset_name):
        item = datasets.get(dataset_name)
        item = item if isinstance(item, dict) else {}
        return {
            "rows_fetched": int(item.get("rows_fetched") or 0),
            "rows_total": int(item.get("rows_total") or 0),
        }

    return {
        "id": business_registry.REGISTRY_ID,
        "ready": ready,
        "active_generation": active_generation,
        "last_synced_at": str(data.get("last_synced_at") or ""),
        "source_updated_at": str(data.get("source_updated_at") or ""),
        "counts": dict(data.get("counts") or {}),
        "source": business_registry.public_registry_source(),
        "sync": {
            "status": status,
            "phase": str(sync.get("phase") or ""),
            "message": str(sync.get("message") or ""),
            "generation": str(sync.get("generation") or ""),
            "rows_fetched": int(sync.get("rows_fetched") or 0),
            "rows_total": int(sync.get("rows_total") or 0),
            "datasets": {
                "general": _progress("general"),
                "principals": _progress("principals"),
            },
            "error": str(sync.get("error") or ""),
            "started_at": str(sync.get("started_at") or ""),
            "finished_at": str(sync.get("finished_at") or ""),
        },
    }


async def _read_business_registry_state():
    collection = getattr(db, "business_registry_state", None)
    if collection is None:
        return None
    try:
        return await collection.find_one(
            {"id": business_registry.REGISTRY_ID}, {"_id": 0}
        )
    except Exception as exc:
        logger.warning("Could not read business registry state: %s", exc)
        return None


async def _business_registry_status_payload():
    return _business_registry_public_status(await _read_business_registry_state())


def _business_registry_availability_error(state):
    """Return a user-safe 409 message when the local index cannot be queried."""
    data = state if isinstance(state, dict) else {}
    sync = data.get("sync") if isinstance(data.get("sync"), dict) else {}
    status = str(sync.get("status") or "not_synced")
    active_generation = str(data.get("active_generation") or "")
    if status == "running":
        if active_generation:
            return (
                "The business registry is refreshing. Try again when the sync finishes."
            )
        return "The business registry is syncing for the first time. Try again when it finishes."
    if not active_generation:
        if status == "error":
            return (
                "The business registry has not been synced successfully. "
                "Retry the registry sync in Owner & Business Lookup."
            )
        return (
            "The business registry has not been synced yet. "
            "Sync the registry in Owner & Business Lookup first."
        )
    return None


def _business_registry_fetch_json(url):
    return business_registry.fetch_json(
        url, app_token=WA_OPEN_DATA_APP_TOKEN
    )


async def _business_registry_fetch_count(dataset_id):
    return await asyncio.to_thread(
        business_registry.fetch_socrata_count,
        dataset_id,
        _business_registry_fetch_json,
    )


async def _business_registry_fetch_page(dataset_id, select_fields, offset, page_size):
    url = business_registry.build_page_url(
        dataset_id, select_fields, limit=page_size, offset=offset
    )
    rows = await asyncio.to_thread(_business_registry_fetch_json, url)
    if not isinstance(rows, list):
        raise business_registry.BusinessRegistryError(
            "Washington open data returned an unexpected row payload."
        )
    return rows


async def _business_registry_fetch_source_updated_at():
    stamps = []
    for dataset_id in (
        business_registry.GENERAL_DATASET_ID,
        business_registry.PRINCIPAL_DATASET_ID,
    ):
        try:
            metadata = await asyncio.to_thread(
                business_registry.fetch_dataset_metadata,
                dataset_id,
                _business_registry_fetch_json,
            )
            stamp = business_registry.metadata_updated_at(metadata)
            if stamp:
                stamps.append(stamp)
        except Exception as exc:
            logger.warning(
                "Could not read source metadata for open-data dataset %s: %s",
                dataset_id,
                exc,
            )
    return max(stamps) if stamps else ""


async def _business_registry_set_progress(
    generation,
    *,
    phase,
    message,
    general_fetched,
    general_total,
    principal_fetched,
    principal_total,
):
    collection = getattr(db, "business_registry_state", None)
    if collection is None:
        return
    await collection.update_one(
        {"id": business_registry.REGISTRY_ID, "sync.generation": generation},
        {
            "$set": {
                "sync.phase": phase,
                "sync.message": message,
                "sync.rows_fetched": int(general_fetched) + int(principal_fetched),
                "sync.rows_total": int(general_total) + int(principal_total),
                "sync.datasets.general.rows_fetched": int(general_fetched),
                "sync.datasets.general.rows_total": int(general_total),
                "sync.datasets.principals.rows_fetched": int(principal_fetched),
                "sync.datasets.principals.rows_total": int(principal_total),
            }
        },
    )


async def _insert_business_registry_affiliations(documents):
    if not documents:
        return
    collection = getattr(db, "business_registry_affiliations", None)
    if collection is None:
        raise business_registry.BusinessRegistryError(
            "Business registry storage is unavailable."
        )
    insert_many = getattr(collection, "insert_many", None)
    if insert_many is not None:
        for start in range(0, len(documents), 1000):
            await insert_many(documents[start : start + 1000], ordered=False)
        return
    for document in documents:
        await collection.insert_one(document)


async def _claim_business_registry_sync():
    """Atomically mark a new sync as running, preserving the active index."""
    state_collection = getattr(db, "business_registry_state", None)
    affiliations_collection = getattr(db, "business_registry_affiliations", None)
    if state_collection is None or affiliations_collection is None:
        raise HTTPException(
            status_code=500, detail="Business registry storage is unavailable"
        )
    generation = uuid.uuid4().hex
    now = _now_iso()
    sync = _business_registry_new_sync(generation, now)
    # Update an existing state document atomically. Only create a state document
    # when none exists; the unique id index resolves a simultaneous first start.
    result = await state_collection.update_one(
        {
            "id": business_registry.REGISTRY_ID,
            "sync.status": {"$ne": "running"},
        },
        {"$set": {"id": business_registry.REGISTRY_ID, "sync": sync}},
    )
    if int(getattr(result, "matched_count", 0) or 0):
        return generation
    existing = await state_collection.find_one(
        {"id": business_registry.REGISTRY_ID}, {"_id": 0, "id": 1}
    )
    if existing:
        return None
    try:
        await state_collection.insert_one(
            {
                "id": business_registry.REGISTRY_ID,
                "active_generation": None,
                "last_synced_at": "",
                "counts": {},
                "source_updated_at": "",
                "sync": sync,
            }
        )
    except Exception as exc:
        if exc.__class__.__name__ == "DuplicateKeyError":
            return None
        raise
    return generation


async def _run_business_registry_sync(generation):
    """Fetch both official datasets, build a new index, then swap it in."""
    state_collection = getattr(db, "business_registry_state", None)
    affiliations_collection = getattr(db, "business_registry_affiliations", None)
    page_size = max(1, int(BUSINESS_REGISTRY_PAGE_SIZE))
    general_total = 0
    principal_total = 0
    general_fetched = 0
    principal_fetched = 0
    affiliations_written = 0
    active_written = 0
    started = _now_iso()
    fetched_at = started
    try:
        if state_collection is None or affiliations_collection is None:
            raise business_registry.BusinessRegistryError(
                "Business registry storage is unavailable."
            )
        general_total = await _business_registry_fetch_count(
            business_registry.GENERAL_DATASET_ID
        )
        principal_total = await _business_registry_fetch_count(
            business_registry.PRINCIPAL_DATASET_ID
        )
        await _business_registry_set_progress(
            generation,
            phase="general",
            message="Fetching L&I contractor license data",
            general_fetched=0,
            general_total=general_total,
            principal_fetched=0,
            principal_total=principal_total,
        )

        general_rows = []
        offset = 0
        while True:
            chunk = await _business_registry_fetch_page(
                business_registry.GENERAL_DATASET_ID,
                business_registry.GENERAL_SELECT,
                offset,
                page_size,
            )
            general_rows.extend(chunk)
            general_fetched = len(general_rows)
            await _business_registry_set_progress(
                generation,
                phase="general",
                message="Fetching L&I contractor license data",
                general_fetched=general_fetched,
                general_total=general_total,
                principal_fetched=0,
                principal_total=principal_total,
            )
            if len(chunk) < page_size:
                break
            offset += len(chunk)

        general_docs = business_registry.general_affiliation_docs(
            general_rows, generation, fetched_at
        )
        general_maps = business_registry.general_lookup_maps(general_rows)
        await _insert_business_registry_affiliations(general_docs)
        affiliations_written += len(general_docs)
        active_written += sum(1 for doc in general_docs if doc.get("active"))
        del general_docs
        del general_rows

        await _business_registry_set_progress(
            generation,
            phase="principals",
            message="Fetching L&I contractor principal data and joining license details",
            general_fetched=general_fetched,
            general_total=general_total,
            principal_fetched=0,
            principal_total=principal_total,
        )
        offset = 0
        while True:
            chunk = await _business_registry_fetch_page(
                business_registry.PRINCIPAL_DATASET_ID,
                business_registry.PRINCIPAL_SELECT,
                offset,
                page_size,
            )
            principal_fetched += len(chunk)
            principal_docs = business_registry.principal_affiliation_docs(
                chunk, general_maps, generation, fetched_at
            )
            await _insert_business_registry_affiliations(principal_docs)
            affiliations_written += len(principal_docs)
            active_written += sum(1 for doc in principal_docs if doc.get("active"))
            del principal_docs
            if len(chunk) < page_size:
                break
            offset += len(chunk)
            await _business_registry_set_progress(
                generation,
                phase="principals",
                message="Fetching L&I contractor principal data and joining license details",
                general_fetched=general_fetched,
                general_total=general_total,
                principal_fetched=principal_fetched,
                principal_total=principal_total,
            )

        source_updated_at = await _business_registry_fetch_source_updated_at()
        await _business_registry_set_progress(
            generation,
            phase="activating",
            message="Activating the new registry index",
            general_fetched=general_fetched,
            general_total=general_total,
            principal_fetched=principal_fetched,
            principal_total=principal_total,
        )
        finished = _now_iso()
        counts = {
            "general_rows": general_fetched,
            "principal_rows": principal_fetched,
            "source_rows": general_fetched + principal_fetched,
            "affiliations": affiliations_written,
            "active_affiliations": active_written,
        }
        activation = await state_collection.update_one(
            {
                "id": business_registry.REGISTRY_ID,
                "sync.generation": generation,
            },
            {
                "$set": {
                    "active_generation": generation,
                    "last_synced_at": finished,
                    "source_updated_at": source_updated_at,
                    "counts": counts,
                    "sync.status": "synced",
                    "sync.phase": "complete",
                    "sync.message": "The business registry index is ready",
                    "sync.error": "",
                    "sync.finished_at": finished,
                    "sync.rows_fetched": general_fetched + principal_fetched,
                    "sync.rows_total": general_total + principal_total,
                    "sync.datasets.general.rows_fetched": general_fetched,
                    "sync.datasets.general.rows_total": general_total,
                    "sync.datasets.principals.rows_fetched": principal_fetched,
                    "sync.datasets.principals.rows_total": principal_total,
                }
            },
        )
        if not int(getattr(activation, "matched_count", 0) or 0):
            raise business_registry.BusinessRegistryError(
                "The registry sync state changed before the new index could be activated."
            )
    except Exception as exc:
        safe_message = (
            str(exc)
            if isinstance(exc, business_registry.BusinessRegistryError)
            else "Business registry sync failed. Check the backend logs and retry."
        )
        if isinstance(exc, business_registry.BusinessRegistryError):
            logger.warning("Business registry sync failed: %s", safe_message)
        else:
            logger.exception("Business registry sync failed")
        try:
            await affiliations_collection.delete_many({"generation": generation})
        except Exception:
            logger.warning(
                "Could not clean up the failed business registry generation",
                exc_info=True,
            )
        try:
            await state_collection.update_one(
                {
                    "id": business_registry.REGISTRY_ID,
                    "sync.generation": generation,
                },
                {
                    "$set": {
                        "sync.status": "error",
                        "sync.phase": "failed",
                        "sync.message": "The registry sync failed",
                        "sync.error": safe_message[:400],
                        "sync.finished_at": _now_iso(),
                    }
                },
            )
        except Exception:
            logger.warning(
                "Could not mark the interrupted business registry sync as failed",
                exc_info=True,
            )
        return

    # The new generation is active. Old-generation cleanup is best-effort: an
    # orphaned old generation is harmless because every lookup filters by the
    # active generation.
    try:
        await affiliations_collection.delete_many(
            {"generation": {"$ne": generation}}
        )
    except Exception:
        logger.warning(
            "Could not delete old business registry generations after activation",
            exc_info=True,
        )
    await record_audit_event(
        "business_registry.synced",
        (
            f"Synced the Washington L&I business registry index "
            f"({affiliations_written} affiliations from "
            f"{general_fetched + principal_fetched} source rows)"
        ),
        entity_type="business_registry",
        entity_id=business_registry.REGISTRY_ID,
        details={
            "generation": generation,
            "counts": counts,
            "source_updated_at": source_updated_at,
        },
    )


async def _recover_interrupted_business_registry_sync():
    """Clear a stale running marker left by a backend restart."""
    state_collection = getattr(db, "business_registry_state", None)
    if state_collection is None:
        return 0
    state = await state_collection.find_one(
        {"id": business_registry.REGISTRY_ID}, {"_id": 0}
    )
    if not state:
        return 0
    sync = state.get("sync") if isinstance(state.get("sync"), dict) else {}
    if sync.get("status") != "running":
        return 0
    generation = str(sync.get("generation") or "")
    active_generation = str(state.get("active_generation") or "")
    affiliations_collection = getattr(
        db, "business_registry_affiliations", None
    )
    if (
        affiliations_collection is not None
        and generation
        and generation != active_generation
    ):
        try:
            await affiliations_collection.delete_many({"generation": generation})
        except Exception:
            logger.warning(
                "Could not remove the interrupted registry generation",
                exc_info=True,
            )
    await state_collection.update_one(
        {"id": business_registry.REGISTRY_ID, "sync.generation": generation},
        {
            "$set": {
                "sync.status": "error",
                "sync.phase": "interrupted",
                "sync.message": "The registry sync was interrupted by a restart",
                "sync.error": (
                    "The last registry sync was interrupted by a backend restart. "
                    "The previously active index remains available if one was completed."
                ),
                "sync.finished_at": _now_iso(),
            }
        },
    )
    return 1


@api_router.get("/business-registry/status")
async def get_business_registry_status():
    """Return registry provenance, readiness, counts, and sync progress."""
    return await _business_registry_status_payload()


@api_router.post("/business-registry/sync", status_code=202)
async def sync_business_registry():
    """Start a background rebuild of the local WA L&I affiliation index."""
    global _business_registry_sync_task
    generation = await _claim_business_registry_sync()
    if not generation:
        raise HTTPException(
            status_code=409, detail="A business registry sync is already running"
        )
    task = asyncio.create_task(_run_business_registry_sync(generation))

    def _clear_task(done):
        global _business_registry_sync_task
        if _business_registry_sync_task is done:
            _business_registry_sync_task = None
        try:
            done.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Business registry sync task ended unexpectedly")

    _business_registry_sync_task = task
    task.add_done_callback(_clear_task)
    return {
        "started": True,
        "generation": generation,
        "status": await _business_registry_status_payload(),
    }


def _business_registry_chunks(values, size=BUSINESS_LOOKUP_KEY_BATCH):
    values = list(values)
    size = max(1, int(size))
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _person_from_registry_record(record):
    return {
        "name": record.get("name") or "",
        "business_name": record.get("business_name") or "",
        "phone": record.get("phone") or record.get("phone_norm") or "",
        "email": record.get("email") or record.get("email_norm") or "",
        "address": record.get("address") or record.get("address_norm") or "",
        "city": record.get("city") or "",
        "state": record.get("state") or "",
        "zip": record.get("zip") or "",
    }


async def _match_people_against_registry(people, generation):
    """Collect name-key candidates once, then score each person in memory."""
    affiliations_collection = getattr(
        db, "business_registry_affiliations", None
    )
    if affiliations_collection is None:
        raise HTTPException(
            status_code=500, detail="Business registry storage is unavailable"
        )
    people_keys = []
    wanted_keys = set()
    for person in people or []:
        keys = owner_name_keys((person or {}).get("name"))
        people_keys.append(keys)
        wanted_keys.update(keys)

    key_index = {}
    for chunk in _business_registry_chunks(sorted(wanted_keys)):
        chunk_set = set(chunk)
        documents = await affiliations_collection.find(
            {
                "generation": generation,
                "name_keys": {"$in": chunk},
            },
            {"_id": 0},
        ).to_list(None)
        for document in documents or []:
            for key in document.get("name_keys") or []:
                if key in chunk_set:
                    key_index.setdefault(key, []).append(document)

    results = []
    for person, keys in zip(people or [], people_keys):
        candidates = {}
        for key in keys:
            for document in key_index.get(key, []) or []:
                identity = document.get("id") or id(document)
                candidates[identity] = document
        results.append(
            business_registry.match_person(person, list(candidates.values()))
        )
    return results


async def _upsert_owner_business_affiliations(documents):
    if not documents:
        return
    collection = getattr(db, "owner_business_affiliations", None)
    if collection is None:
        raise HTTPException(
            status_code=500, detail="Owner business lookup storage is unavailable"
        )
    bulk_write = getattr(collection, "bulk_write", None)
    if bulk_write is not None:
        from pymongo import UpdateOne

        for start in range(0, len(documents), 1000):
            chunk = documents[start : start + 1000]
            operations = [
                UpdateOne(
                    {"record_id": document["record_id"]},
                    {"$set": document},
                    upsert=True,
                )
                for document in chunk
            ]
            await bulk_write(operations, ordered=False)
        return
    for document in documents:
        await collection.update_one(
            {"record_id": document["record_id"]},
            {"$set": document},
            upsert=True,
        )


def _business_summary(records, matches_by_record):
    checked = matched = corroborated = name_only = 0
    for record in records or []:
        entry = (matches_by_record or {}).get(record.get("id"))
        if not entry or not entry.get("checked", True):
            continue
        checked += 1
        total = int(entry.get("total") or 0)
        corroborated_count = int(entry.get("corroborated_count") or 0)
        if total > 0:
            matched += 1
            if corroborated_count > 0:
                corroborated += 1
            else:
                name_only += 1
    return {
        "business_checked": checked,
        "business_matched": matched,
        "business_corroborated": corroborated,
        "business_name_only": name_only,
        "business_unmatched": checked - matched,
        "business_unchecked": len(records or []) - checked,
    }


@api_router.get("/owner-data/datasets")
async def list_owner_datasets():
    """List imported owner datasets (newest first). Raw files are never stored."""
    collection = getattr(db, "owner_datasets", None)
    datasets = []
    if collection is not None:
        datasets = await collection.find({}, {"_id": 0}).to_list(None)
    datasets.sort(
        key=lambda item: (item.get("created_at") or "", item.get("id") or ""),
        reverse=True,
    )
    return {"datasets": [_owner_dataset_payload(item) for item in datasets]}


@api_router.post("/owner-data/import")
async def import_owner_data(
    request: Request,
    filename: str = "",
    name: Optional[str] = "",
):
    """Import an .xlsx (first visible worksheet) or .csv of owner/contact records."""
    filename = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename:
        raise HTTPException(status_code=400, detail="Choose an .xlsx or .csv file to import")
    ext = Path(filename).suffix.lower()
    if ext not in (".xlsx", ".csv"):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload an .xlsx workbook or a .csv file.",
        )
    chunks = []
    total_bytes = 0
    try:
        async for chunk in request.stream():
            total_bytes += len(chunk)
            if total_bytes > MAX_IMPORT_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=(
                        "File is too large. Imports are limited to "
                        f"{MAX_IMPORT_BYTES // (1024 * 1024)} MB."
                    ),
                )
            if chunk:
                chunks.append(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail="Could not read the uploaded file"
        ) from exc
    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    try:
        parsed = parse_owner_spreadsheet(raw, filename)
    except OwnerDataError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    datasets_collection = getattr(db, "owner_datasets", None)
    records_collection = getattr(db, "owner_records", None)
    if datasets_collection is None or records_collection is None:
        raise HTTPException(status_code=500, detail="Owner data storage is unavailable")

    dataset_id = str(uuid.uuid4())
    default_name = Path(filename).stem.replace("_", " ").strip() or "Owner dataset"
    dataset_name = (str(name or "").strip() or default_name)[:120]
    dataset = {
        "id": dataset_id,
        "name": dataset_name,
        "filename": filename,
        "format": parsed.get("format") or ext.lstrip("."),
        "record_count": len(parsed["records"]),
        "fields": parsed["fields"],
        "source_columns": parsed["source_columns"],
        "ignored_columns": parsed["ignored_columns"],
        "created_at": _now_iso(),
        "skipped_rows": parsed.get("skipped_rows", 0),
    }
    record_docs = []
    for index, record in enumerate(parsed["records"], start=1):
        document = dict(record)
        document["id"] = f"{dataset_id}-{index}"
        document["dataset_id"] = dataset_id
        document["seq"] = index
        record_docs.append(document)

    try:
        await datasets_collection.insert_one(dict(dataset))
        insert_many = getattr(records_collection, "insert_many", None)
        if insert_many is not None:
            for start in range(0, len(record_docs), 1000):
                await insert_many(record_docs[start : start + 1000], ordered=False)
        else:
            for document in record_docs:
                await records_collection.insert_one(document)
    except Exception:
        try:
            await records_collection.delete_many({"dataset_id": dataset_id})
        except Exception:
            pass
        try:
            await datasets_collection.delete_one({"id": dataset_id})
        except Exception:
            pass
        logger.exception("Could not store imported owner dataset")
        raise HTTPException(
            status_code=500, detail="Could not save the imported owner records"
        )

    await record_audit_event(
        "owner_data.imported",
        f"Imported {len(record_docs)} owner records into {dataset_name}",
        entity_type="owner_dataset",
        entity_id=dataset_id,
        details={
            "record_count": len(record_docs),
            "format": dataset["format"],
            "ignored_column_count": len(dataset["ignored_columns"]),
        },
    )
    return {
        "dataset": _owner_dataset_payload(dataset),
        "imported": len(record_docs),
        "skipped_rows": dataset["skipped_rows"],
    }


@api_router.delete("/owner-data/datasets/{dataset_id}")
async def delete_owner_dataset(dataset_id: str):
    """Delete an imported owner dataset and all of its records."""
    dataset_id = (dataset_id or "").strip()
    datasets_collection = getattr(db, "owner_datasets", None)
    existing = None
    if datasets_collection is not None:
        existing = await datasets_collection.find_one(
            {"id": dataset_id}, {"_id": 0, "id": 1, "name": 1}
        )
    if not existing:
        raise HTTPException(status_code=404, detail="Dataset not found")
    deleted_records = 0
    records_collection = getattr(db, "owner_records", None)
    if records_collection is not None:
        try:
            result = await records_collection.delete_many({"dataset_id": dataset_id})
            deleted_records = int(getattr(result, "deleted_count", 0) or 0)
        except Exception:
            logger.exception("Could not delete owner records for dataset %s", dataset_id)
            raise HTTPException(
                status_code=500, detail="Could not delete the owner dataset"
            )
    deleted_business_affiliations = 0
    business_collection = getattr(db, "owner_business_affiliations", None)
    if business_collection is not None:
        try:
            result = await business_collection.delete_many(
                {"dataset_id": dataset_id}
            )
            deleted_business_affiliations = int(
                getattr(result, "deleted_count", 0) or 0
            )
        except Exception:
            logger.exception(
                "Could not delete business affiliations for dataset %s", dataset_id
            )
            raise HTTPException(
                status_code=500, detail="Could not delete the owner dataset"
            )
    try:
        await datasets_collection.delete_one({"id": dataset_id})
    except Exception:
        logger.exception("Could not delete owner dataset metadata %s", dataset_id)
        raise HTTPException(status_code=500, detail="Could not delete the owner dataset")
    await record_audit_event(
        "owner_data.deleted",
        f"Deleted owner dataset {existing.get('name') or dataset_id}",
        entity_type="owner_dataset",
        entity_id=dataset_id,
        details={
            "records_deleted": deleted_records,
            "business_affiliations_deleted": deleted_business_affiliations,
        },
    )
    return {
        "deleted": True,
        "id": dataset_id,
        "records_deleted": deleted_records,
        "business_affiliations_deleted": deleted_business_affiliations,
    }


@api_router.get("/owner-data/records")
async def list_owner_records(
    dataset_id: Optional[str] = "",
    q: Optional[str] = "",
    name: Optional[str] = "",
    phone: Optional[str] = "",
    email: Optional[str] = "",
    business: Optional[str] = "",
    registration: Optional[str] = "",
    address: Optional[str] = "",
    city: Optional[str] = "",
    state: Optional[str] = "",
    zip: Optional[str] = "",
    county: Optional[str] = "",
    match: str = "all",
    business_match: str = "all",
    sort: str = "source",
    page: int = 1,
    per_page: int = 50,
):
    """Search imported owner records, with optional LeadHunter cross-matches."""
    dataset_id = (dataset_id or "").strip()
    match_mode = (match or "all").strip().lower()
    business_match_mode = (business_match or "all").strip().lower()
    sort_mode = (sort or "source").strip().lower()
    if page < 1:
        raise HTTPException(status_code=400, detail="page must be 1 or greater")
    if per_page < 1 or per_page > 200:
        raise HTTPException(status_code=400, detail="per_page must be between 1 and 200")
    if match_mode not in ("all", "matched", "unmatched"):
        raise HTTPException(
            status_code=400, detail="match must be all, matched, or unmatched"
        )
    if business_match_mode not in _BUSINESS_MATCH_MODES:
        raise HTTPException(
            status_code=400,
            detail=(
                "business_match must be all, matched, corroborated, unmatched, "
                "or unchecked"
            ),
        )
    if sort_mode not in ("source", "name", "city", "zip"):
        raise HTTPException(
            status_code=400, detail="sort must be source, name, city, or zip"
        )
    text_filters = {
        "q": q or "",
        "name": name or "",
        "phone": phone or "",
        "email": email or "",
        "business": business or "",
        "registration": registration or "",
        "address": address or "",
        "city": city or "",
        "state": state or "",
        "zip": zip or "",
        "county": county or "",
    }
    for field_name, value in text_filters.items():
        if len(str(value)) > 300:
            raise HTTPException(
                status_code=400,
                detail=f"{field_name} filter must be 300 characters or fewer",
            )

    dataset = None
    if dataset_id:
        datasets_collection = getattr(db, "owner_datasets", None)
        if datasets_collection is not None:
            dataset = await datasets_collection.find_one(
                {"id": dataset_id}, {"_id": 0}
            )
        if not dataset:
            raise HTTPException(status_code=404, detail="Dataset not found")

    records_collection = getattr(db, "owner_records", None)
    records = []
    if records_collection is not None:
        query = {"dataset_id": dataset_id} if dataset_id else {}
        records = await records_collection.find(query, {"_id": 0}).to_list(None)

    registry_state = await _read_business_registry_state()
    registry_status = _business_registry_public_status(registry_state)
    active_generation = registry_status["active_generation"]
    business_by_record = {}
    business_collection = getattr(db, "owner_business_affiliations", None)
    if business_collection is not None:
        business_query = {"dataset_id": dataset_id} if dataset_id else {}
        business_docs = await business_collection.find(
            business_query, {"_id": 0}
        ).to_list(None)
        for business_doc in business_docs or []:
            record_id = business_doc.get("record_id")
            if record_id:
                business_by_record[record_id] = business_doc

    leads_collection = getattr(db, "leads", None)
    leads = []
    if leads_collection is not None:
        leads = await leads_collection.find(
            {},
            {
                "_id": 0,
                "id": 1,
                "job_id": 1,
                "name": 1,
                "address": 1,
                "phone": 1,
                "email": 1,
                "owner_name": 1,
                "owner_email": 1,
                "owner_phone": 1,
                "owner_info": 1,
            },
        ).to_list(None)
    jobs_collection = getattr(db, "scrape_jobs", None)
    jobs = []
    if jobs_collection is not None:
        jobs = await jobs_collection.find(
            {}, {"_id": 0, "id": 1, "category": 1, "location": 1}
        ).to_list(None)
    jobs_by_id = {job.get("id"): job for job in jobs if job.get("id")}
    match_results = match_owner_records(records, leads, jobs_by_id)
    matched_count = sum(
        1 for entry in match_results.values() if entry.get("count")
    )

    filtered = filter_owner_records(
        records,
        q=text_filters["q"],
        name=text_filters["name"],
        phone=text_filters["phone"],
        email=text_filters["email"],
        business=text_filters["business"],
        registration=text_filters["registration"],
        address=text_filters["address"],
        city=text_filters["city"],
        state=text_filters["state"],
        zip=text_filters["zip"],
        county=text_filters["county"],
        match=match_mode,
        matches_by_id=match_results,
    )
    filtered = business_registry.filter_records_by_business_mode(
        filtered, business_by_record, business_match_mode
    )
    filtered_matched = sum(
        1
        for record in filtered
        if (match_results.get(record.get("id")) or {}).get("count")
    )
    filtered = sort_owner_records(filtered, sort_mode)
    total = len(filtered)
    total_pages = max(1, (total + per_page - 1) // per_page)
    effective_page = min(page, total_pages)
    start = (effective_page - 1) * per_page
    page_records = filtered[start : start + per_page]

    if dataset is not None:
        fields = [
            field
            for field in (dataset.get("fields") or [])
            if field in OWNER_FIELD_ORDER
        ]
    else:
        fields = [
            field
            for field in OWNER_FIELD_ORDER
            if any(record.get(field) for record in records)
        ]
    items = []
    for record in page_records:
        item = public_owner_record(record, fields)
        match_entry = match_results.get(record.get("id")) or {
            "count": 0,
            "matches": [],
        }
        item["match_count"] = match_entry["count"]
        item["matches"] = match_entry["matches"]
        business_entry = business_by_record.get(record.get("id")) or {}
        business_checked = bool(business_entry.get("checked"))
        item["business_checked"] = business_checked
        item["business_checked_at"] = str(
            business_entry.get("checked_at") or ""
        )
        item["business_registry_generation"] = str(
            business_entry.get("registry_generation") or ""
        )
        item["business_stale"] = bool(
            business_checked
            and active_generation
            and business_entry.get("registry_generation") != active_generation
        )
        item["business_match_count"] = int(
            business_entry.get("total") or 0
        ) if business_checked else 0
        item["business_corroborated_count"] = int(
            business_entry.get("corroborated_count") or 0
        ) if business_checked else 0
        item["business_name_only_count"] = int(
            business_entry.get("name_only_count") or 0
        ) if business_checked else 0
        item["business_matches_truncated"] = bool(
            business_checked and business_entry.get("affiliations_truncated")
        )
        item["business_affiliations"] = (
            list(business_entry.get("affiliations") or [])
            if business_checked
            else []
        )
        items.append(item)

    summary = {
        "records": len(records),
        "matched": matched_count,
        "unmatched": len(records) - matched_count,
        "filtered": total,
        "filtered_matched": filtered_matched,
        "filtered_unmatched": total - filtered_matched,
        "business_checked": 0,
        "business_matched": 0,
        "business_corroborated": 0,
        "business_name_only": 0,
        "business_unmatched": 0,
        "business_unchecked": len(records),
    }
    summary.update(_business_summary(records, business_by_record))
    return {
        "items": items,
        "total": total,
        "page": effective_page,
        "per_page": per_page,
        "total_pages": total_pages,
        "dataset": _owner_dataset_payload(dataset) if dataset is not None else None,
        "summary": summary,
        "business_registry": registry_status,
    }


@api_router.post("/owner-data/business-lookup")
async def lookup_owner_businesses(body: OwnerBusinessLookupRequest):
    """Check an imported owner dataset against the active L&I index."""
    dataset_id = (body.dataset_id or "").strip()
    if not dataset_id:
        raise HTTPException(status_code=400, detail="dataset_id is required")
    datasets_collection = getattr(db, "owner_datasets", None)
    dataset = None
    if datasets_collection is not None:
        dataset = await datasets_collection.find_one(
            {"id": dataset_id}, {"_id": 0, "id": 1}
        )
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    state = await _read_business_registry_state()
    availability_error = _business_registry_availability_error(state)
    if availability_error:
        raise HTTPException(status_code=409, detail=availability_error)
    registry_status = _business_registry_public_status(state)
    generation = registry_status["active_generation"]
    affiliations_collection = getattr(
        db, "owner_business_affiliations", None
    )
    if affiliations_collection is None:
        raise HTTPException(
            status_code=500, detail="Owner business lookup storage is unavailable"
        )
    records_collection = getattr(db, "owner_records", None)
    records = []
    if records_collection is not None:
        records = await records_collection.find(
            {"dataset_id": dataset_id}, {"_id": 0}
        ).to_list(None)
    if len(records) > MAX_IMPORT_ROWS:
        raise HTTPException(
            status_code=400,
            detail=f"At most {MAX_IMPORT_ROWS:,} owner records can be checked at a time",
        )
    named_records = [
        record for record in records if owner_name_keys(record.get("name"))
    ]
    skipped_no_name = len(records) - len(named_records)
    people = [_person_from_registry_record(record) for record in named_records]
    matches = await _match_people_against_registry(people, generation)
    checked_at = _now_iso()
    documents = []
    matches_by_record = {}
    for record, match in zip(named_records, matches):
        document = {
            "record_id": record.get("id"),
            "dataset_id": dataset_id,
            "registry_generation": generation,
            "checked_at": checked_at,
        }
        document.update(match)
        document["checked"] = True
        documents.append(document)
        matches_by_record[record.get("id")] = document
    await _upsert_owner_business_affiliations(documents)
    if skipped_no_name:
        await affiliations_collection.delete_many(
            {
                "dataset_id": dataset_id,
                "record_id": {
                    "$nin": [record.get("id") for record in named_records]
                },
            }
        )
    summary = _business_summary(records, matches_by_record)
    await record_audit_event(
        "owner_data.business_lookup",
        (
            f"Checked {len(named_records)} owner records for Washington "
            f"contractor affiliations ({summary['business_matched']} with matches)"
        ),
        entity_type="owner_dataset",
        entity_id=dataset_id,
        details={
            "registry_generation": generation,
            "summary": summary,
        },
    )
    return {
        "dataset_id": dataset_id,
        "registry_generation": generation,
        "checked_at": checked_at,
        "summary": summary,
    }


def _validate_business_lookup_people(people):
    people = list(people or [])
    if not people:
        raise HTTPException(
            status_code=400, detail="At least one person is required"
        )
    if len(people) > business_registry.MAX_LOOKUP_PEOPLE:
        raise HTTPException(
            status_code=400,
            detail=(
                f"At most {business_registry.MAX_LOOKUP_PEOPLE} people can be "
                "looked up at a time"
            ),
        )
    cleaned_people = []
    for position, model in enumerate(people):
        data = model.model_dump() if hasattr(model, "model_dump") else dict(model)
        index = data.get("index")
        index = position if index is None else index
        if not isinstance(index, int) or index < 0 or index >= business_registry.MAX_LOOKUP_PEOPLE:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Each person index must be between 0 and "
                    f"{business_registry.MAX_LOOKUP_PEOPLE - 1}"
                ),
            )
        cleaned = {"index": index}
        for field_name in (
            "name",
            "business_name",
            "phone",
            "email",
            "address",
            "city",
            "state",
            "zip",
        ):
            value = data.get(field_name) or ""
            if not isinstance(value, str):
                value = str(value)
            value = value.strip()
            limit = OWNER_FIELD_LIMITS[field_name]
            if len(value) > limit:
                raise HTTPException(
                    status_code=400,
                    detail=f"{field_name} must be {limit} characters or fewer",
                )
            cleaned[field_name] = value
        cleaned_people.append(cleaned)
    return cleaned_people


@api_router.post("/business-registry/lookup")
async def lookup_business_affiliations(body: BusinessRegistryLookupRequest):
    """Look up registered contractor affiliations for up to 500 people."""
    people = _validate_business_lookup_people(body.people)
    state = await _read_business_registry_state()
    availability_error = _business_registry_availability_error(state)
    if availability_error:
        raise HTTPException(status_code=409, detail=availability_error)
    registry_status = _business_registry_public_status(state)
    generation = registry_status["active_generation"]
    matches = await _match_people_against_registry(people, generation)
    generated_at = _now_iso()
    results = []
    for person, match in zip(people, matches):
        result = {
            "index": person["index"],
            "name": person["name"],
        }
        result.update(match)
        if not result.get("checked"):
            result["reason"] = (
                "missing_name" if not person["name"] else "name_not_matchable"
            )
        results.append(result)
    checked = sum(1 for result in results if result["checked"])
    matched = sum(
        1 for result in results if result["checked"] and result["matched"]
    )
    corroborated = sum(
        1 for result in results if result["checked"] and result["corroborated"]
    )
    name_only = sum(
        1
        for result in results
        if result["checked"]
        and result["matched"]
        and not result["corroborated"]
    )
    summary = {
        "people": len(results),
        "checked": checked,
        "matched": matched,
        "corroborated": corroborated,
        "name_only": name_only,
        "unmatched": checked - matched,
        "skipped_no_name": len(results) - checked,
        "affiliations": sum(int(result["total"]) for result in results),
    }
    await record_audit_event(
        "lookup.business_affiliations",
        (
            f"Checked {len(results)} people for Washington contractor "
            f"affiliations ({matched} with matches)"
        ),
        entity_type="lookup",
        details={
            "registry_generation": generation,
            "summary": summary,
        },
    )
    return {
        "generated_at": generated_at,
        "registry_generation": generation,
        "last_synced_at": registry_status["last_synced_at"],
        "source": registry_status["source"],
        "results": results,
        "summary": summary,
    }


app.include_router(api_router)

CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('CORS_ORIGINS', '*').split(',')
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
    # The CSV export UI reads these headers to show the server filename/count.
    expose_headers=["Content-Disposition", "X-Export-Count"],
)


@app.exception_handler(Exception)
async def handle_unhandled_exception(request: Request, exc: Exception):
    """Log unexpected API failures instead of only returning a generic 500."""
    entry = await record_error(
        "api",
        f"Unhandled API error on {request.method} {request.url.path}: {exc}",
        stage="api_request",
        error=exc,
        context={
            "method": request.method,
            "path": request.url.path,
        },
    )
    logger.error(f"Unhandled API error logged as {entry.get('id')}")
    headers = {}
    origin = request.headers.get("origin")
    if origin and ('*' in CORS_ORIGINS or origin in CORS_ORIGINS):
        headers = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error. Open the Error Log for details.",
            "error_id": entry.get("id"),
        },
        headers=headers,
    )


@app.on_event("startup")
async def start_scheduler():
    browser_temp = configure_playwright_temp_dir()
    logger.info(f"Playwright temp directory: {browser_temp}")
    try:
        await backfill_job_errors()
    except Exception as e:
        logger.warning(f"Could not backfill job errors: {e}")
    try:
        recovered = await recover_interrupted_tasks()
        if recovered:
            logger.warning(f"Recovered {recovered} interrupted task(s) on startup")
    except Exception as e:
        logger.warning(f"Could not recover interrupted tasks: {e}")
    try:
        updated = await backfill_lead_identities()
        if updated:
            logger.info(f"Backfilled identity fields for {updated} lead(s)")
    except Exception as e:
        logger.warning(f"Could not backfill lead identity fields: {e}")
    try:
        recovered_registry = await _recover_interrupted_business_registry_sync()
        if recovered_registry:
            logger.warning(
                "Marked %d interrupted business registry sync(s) as failed on startup",
                recovered_registry,
            )
    except Exception as e:
        logger.warning(f"Could not recover interrupted business registry sync: {e}")
    try:
        await db.leads.create_index("phone_normalized")
        await db.leads.create_index("name_normalized")
        await db.leads.create_index("job_id")
    except Exception as e:
        logger.warning(f"Could not create lead indexes: {e}")
    for collection_name, index_specs in (
        ("audit_events", (("job_id", False), ("lead_id", False), ("created_at", False))),
        ("email_suppressions", (("email_lower", True),)),
        ("unsubscribe_tokens", (("token", True), ("lead_id", False))),
        ("owner_records", (("dataset_id", False), ("id", True))),
        ("owner_datasets", (("id", True),)),
        ("owner_business_affiliations", (("record_id", True), ("dataset_id", False))),
        ("business_registry_state", (("id", True),)),
        ("business_registry_affiliations", (("generation", False),)),
    ):
        collection = getattr(db, collection_name, None)
        if collection is None:
            continue
        for field, unique in index_specs:
            try:
                await collection.create_index(field, unique=unique)
            except Exception as e:
                logger.warning(
                    "Could not create index %s.%s: %s", collection_name, field, e
                )
    business_affiliations = getattr(db, "business_registry_affiliations", None)
    if business_affiliations is not None:
        for fields in (
            [("generation", 1), ("name_keys", 1)],
            [("generation", 1), ("ubi", 1)],
        ):
            try:
                await business_affiliations.create_index(fields)
            except Exception as e:
                logger.warning(
                    "Could not create compound business registry index %s: %s",
                    fields,
                    e,
                )
    asyncio.create_task(scheduler_loop())
    logger.info("Scheduler started")


@app.on_event("shutdown")
async def shutdown_db_client():
    motor_client.close()
