from fastapi import FastAPI, APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import StreamingResponse, JSONResponse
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
import hashlib
import html
import tempfile
import time
import traceback
import httpx
import asyncio
import json
import hashlib
import resend
from svix.webhooks import Webhook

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

app = FastAPI()
api_router = APIRouter(prefix="/api")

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

    def is_found(lead):
        owner = lead.get('owner_info') or {}
        return owner.get('status') == 'found' and bool(owner.get('owner_name'))

    if force:
        leads_to_run = leads
        existing_found = 0
    else:
        leads_to_run = [lead for lead in leads if not is_found(lead)]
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

    try:
        async with httpx.AsyncClient(
            headers=OWNER_HTTP_HEADERS,
            follow_redirects=True,
            timeout=timeout,
            limits=limits,
        ) as client:
            async def process(lead):
                lead_name = lead.get('name', '')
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

                try:
                    await db.leads.update_one(
                        {'id': lead['id'], 'job_id': job_id},
                        {'$set': {'owner_info': result}},
                    )
                except Exception as exc:
                    logger.warning(f"Could not save owner info for {lead_name}: {exc}")

                if result.get('owner_name'):
                    logger.info(f"Found owner for {lead_name}: {result['owner_name']} ({result.get('confidence')})")
                async with state_lock:
                    state['done'] += 1
                    if result.get('owner_name'):
                        state['found'] += 1
                    if result.get('status') == 'error':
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

            await db.scrape_jobs.update_one(
                {"id": job_id}, {"$set": {"progress": 10}}
            )

            if search["has_feed"]:
                stage = "collect_feed"
                scrolls_done = await scroll_feed(page, max_scrolls=12)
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
                    try:
                        result = await extract_listing_result(page, listing, location)
                        results.append(result)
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
            place_id = place.get("id", "")
            lead_data = {
                "name": place.get("displayName", {}).get("text", ""),
                "address": place.get("formattedAddress", ""),
                "phone": place.get("nationalPhoneNumber", ""),
                "website": place.get("websiteUri", ""),
                "rating": place.get("rating"),
                "review_count": place.get("userRatingCount"),
                "place_url": f"https://www.google.com/maps/place/?q=place_id:{place_id}" if place_id else "",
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
# API ROUTES
# ========================================================

@api_router.get("/")
async def root():
    return {"message": "LeadHunter API"}


@api_router.get("/config")
async def get_config():
    return {
        "scraper_ready": True,
        "google_places_configured": bool(GOOGLE_PLACES_KEY),
        "resend_configured": bool(RESEND_API_KEY),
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
    }
    await db.scrape_jobs.insert_one(job)
    job.pop("_id", None)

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
    job["leads"] = leads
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
    }
    await db.scrape_jobs.insert_one(job)
    job.pop("_id", None)

    background_tasks.add_task(run_batch_scrape, job_id, req.category, req.locations)
    return job


@api_router.patch("/leads/{lead_id}/status")
async def update_lead_status(lead_id: str, body: LeadStatusUpdate):
    """Update a lead's pipeline status."""
    valid = ["new", "contacted", "interested", "closed_won", "closed_lost"]
    if body.status not in valid:
        raise HTTPException(status_code=400, detail=f"Status must be one of: {', '.join(valid)}")
    result = await db.leads.update_one(
        {"id": lead_id},
        {"$set": {
            "pipeline_status": body.status,
            "pipeline_updated_at": datetime.now(timezone.utc).isoformat(),
        }}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"status": "updated", "pipeline_status": body.status}


@api_router.patch("/leads/{lead_id}/notes")
async def update_lead_notes(lead_id: str, body: LeadNotesUpdate):
    """Update a lead's pipeline notes (manual tracking for calls, meetings, etc.)."""
    result = await db.leads.update_one(
        {"id": lead_id},
        {"$set": {"pipeline_notes": body.notes, "pipeline_updated_at": datetime.now(timezone.utc).isoformat()}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")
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


@api_router.post("/leads/{lead_id}/send-email")
async def send_outreach_email(lead_id: str, req: OutreachEmailRequest):
    """Send an outreach email via Resend without clobbering manual CRM state."""
    if req.lead_id != lead_id:
        raise HTTPException(status_code=400, detail="lead_id in body must match the URL")
    if not RESEND_API_KEY:
        raise HTTPException(status_code=400, detail="Resend API key not configured")

    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    content_hash = hashlib.sha256(
        f"{req.recipient_email}\n{req.subject}\n{req.body_html}".encode('utf-8')
    ).hexdigest()
    history = lead.get("outreach_history") or []
    if any(isinstance(entry, dict) and entry.get("content_hash") == content_hash for entry in history):
        raise HTTPException(
            status_code=409,
            detail="This exact email was already sent to this lead. Edit the message before resending.",
        )

    params = {
        "from": SENDER_EMAIL,
        "to": [req.recipient_email],
        "subject": req.subject,
        "html": req.body_html,
    }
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
        "email_tracking": {
            "status": "sent",
            "sent_at": now_iso,
            "delivered_at": None,
            "opened_at": None,
            "clicked_at": None,
            "bounced": False,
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
        "recipient": req.recipient_email,
        "sent_at": now_iso,
    })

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
TERMINAL_TRACKING_STATUSES = {"bounced", "complained"}


def append_pipeline_note(existing, note):
    """Append a system note without replacing manual notes."""
    existing = existing or ""
    if not existing:
        return note
    separator = "" if existing.endswith("\n") else "\n"
    return f"{existing}{separator}{note}"


def apply_tracking_event(existing, event_type, now):
    """Compute the next tracking state, ignoring regressions and late events."""
    tracking = dict(existing or {})
    status = tracking.get("status") or "sent"
    terminal = status in TERMINAL_TRACKING_STATUSES

    tracking.setdefault("sent_at", None)
    tracking.setdefault("delivered_at", None)
    tracking.setdefault("opened_at", None)
    tracking.setdefault("clicked_at", None)
    tracking.setdefault("bounced", False)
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
        status = "bounced"
        tracking["bounced"] = True
    elif event_type == "email.complained":
        status = "complained"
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
        latest_tracking = apply_tracking_event(existing, event_type, now)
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
        {"_id": 0, "id": 1, "email_tracking": 1, "outreach_email_id": 1, "outreach_history": 1},
    )
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    events = await db.email_events.find(
        {"lead_id": lead_id}, {"_id": 0}
    ).sort("received_at", -1).to_list(50)

    return {
        "lead_id": lead.get("id"),
        "tracking": lead.get("email_tracking"),
        "outreach_email_id": lead.get("outreach_email_id"),
        "outreach_history": lead.get("outreach_history") or [],
        "events": events,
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

        for loc_idx, location in enumerate(locations):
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
                            try:
                                result = await extract_listing_result(page, listing, location)
                                results.append(result)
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
                }
                await db.scrape_jobs.insert_one(job)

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
    for job in stuck:
        previous = job.get("status")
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
        message = "Owner lookup was interrupted by a server restart. Run it again to finish."
        await db.scrape_jobs.update_one(
            {"id": job["id"]},
            {"$set": {
                "owner_status": "error",
                "owner_error": message,
                "owner_completed_at": now,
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
        await db.leads.create_index("phone_normalized")
        await db.leads.create_index("name_normalized")
        await db.leads.create_index("job_id")
    except Exception as e:
        logger.warning(f"Could not create lead indexes: {e}")
    asyncio.create_task(scheduler_loop())
    logger.info("Scheduler started")


@app.on_event("shutdown")
async def shutdown_db_client():
    motor_client.close()
