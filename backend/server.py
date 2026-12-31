from fastapi import FastAPI, APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import StreamingResponse, JSONResponse
from motor.motor_asyncio import AsyncIOMotorClient
from starlette.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from pathlib import Path
from bs4 import BeautifulSoup
from urllib.parse import quote, urlparse
from playwright.async_api import async_playwright
import os
import uuid
import logging
from logging.handlers import RotatingFileHandler
import re
import io
import csv
import tempfile
import time
import traceback
import httpx
import asyncio
import json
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


class ScheduleRequest(BaseModel):
    category: str
    location: str
    frequency: str  # daily, weekly, monthly


class ScheduleToggle(BaseModel):
    enabled: bool


class BatchScrapeRequest(BaseModel):
    category: str
    locations: list  # ["Spokane, WA", "Seattle, WA", "Portland, OR"]


class LeadStatusUpdate(BaseModel):
    status: str  # new, contacted, interested, closed_won, closed_lost


class LeadNotesUpdate(BaseModel):
    notes: str


class OutreachEmailRequest(BaseModel):
    lead_id: str
    recipient_email: str
    subject: str
    body_html: str


class InvestigateRequest(BaseModel):
    lead_ids: list  # list of lead IDs to investigate


class ClientErrorRequest(BaseModel):
    message: str
    stack: Optional[str] = None
    source: Optional[str] = None
    context: Optional[dict] = None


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
async def find_duplicate(lead_data, current_job_id):
    """Check if a lead already exists in another job. Match by phone or name+address."""
    name = (lead_data.get("name") or "").strip().lower()
    phone = (lead_data.get("phone") or "").strip()
    address = (lead_data.get("address") or "").strip().lower()

    if phone and len(phone) > 5:
        existing = await db.leads.find_one(
            {"phone": phone, "job_id": {"$ne": current_job_id}},
            {"_id": 0, "id": 1, "job_id": 1, "name": 1}
        )
        if existing:
            return existing

    if name and address and len(address) > 10:
        existing = await db.leads.find_one(
            {"job_id": {"$ne": current_job_id}},
            {"_id": 0, "id": 1, "job_id": 1, "name": 1, "address": 1}
        )
        # Fuzzy match: check if name starts the same way
        if existing:
            existing_name = (existing.get("name") or "").strip().lower()
            existing_addr = (existing.get("address") or "").strip().lower()
            if existing_name == name and address[:20] == existing_addr[:20]:
                return existing

    return None


# --- Outreach Email Generation ---
def generate_outreach_email(lead):
    """Generate a personalized cold outreach email based on lead's pain points."""
    name = lead.get("name", "Business Owner")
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
    opening = f"<p>Hi there,</p><p>I was researching <strong>{name}</strong> and noticed a few things that caught my attention:</p>"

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
        findings += f"<li><strong>{pp['label']}</strong>: {pp['pitch']}</li>"

    findings += "</ul>"

    if findings == "<ul></ul>":
        findings = "<p>I help local businesses like yours grow their online presence and get more customers through the door.</p>"

    closing = "<p>I'd love to have a quick 10-minute chat about how I can help. Would this week work?</p><p>Best regards</p>"

    body = opening + findings + closing
    return subject, body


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

COMMON_EMAIL_PROVIDERS = ['gmail.com', 'yahoo.com', 'hotmail.com', 'outlook.com', 'aol.com', 'icloud.com', 'me.com']


def generate_email_patterns(first_name, last_name, domain):
    """Generate likely email addresses from owner name + business domain."""
    if not first_name or not domain:
        return []
    fn = first_name.lower().strip()
    ln = (last_name or "").lower().strip()
    patterns = [
        f"{fn}@{domain}",
        f"{fn[0]}{ln}@{domain}" if ln else None,
        f"{fn}.{ln}@{domain}" if ln else None,
        f"{fn}{ln}@{domain}" if ln else None,
        f"{fn[0]}.{ln}@{domain}" if ln else None,
        f"{fn}_{ln}@{domain}" if ln else None,
    ]
    return [p for p in patterns if p]


async def lookup_wa_sos(business_name, page=None):
    """Search Washington State Secretary of State for business owner/registered agent via Playwright."""
    if not page:
        return None
    try:
        clean_name = re.sub(r'[^\w\s]', '', business_name).strip()
        await page.goto(f"https://ccfs.sos.wa.gov/#/", wait_until='domcontentloaded')
        await page.wait_for_timeout(2000)

        # Type in search box
        search_input = page.locator('input[placeholder*="Search"], input[type="text"]').first
        if await search_input.is_visible(timeout=5000):
            await search_input.fill(clean_name)
            await page.wait_for_timeout(500)
            await page.keyboard.press('Enter')
            await page.wait_for_timeout(3000)

            # Click first result
            first_link = page.locator('table a, .search-results a, a[href*="Detail"]').first
            if await first_link.is_visible(timeout=5000):
                await first_link.click()
                await page.wait_for_timeout(2500)

                # Extract info from detail page
                info = await page.evaluate('''
                    () => {
                        const text = document.body.innerText || '';
                        const r = { owner_name: '', owner_title: '', agent_name: '', business_name: '', status: '' };

                        // Look for Governor/Member/Manager patterns
                        const govMatch = text.match(/(?:Governor|Member|Manager|Organizer|President|CEO)[:\\s]+([A-Z][A-Za-z]+\\s[A-Z][A-Za-z]+)/);
                        if (govMatch) { r.owner_name = govMatch[1]; r.owner_title = govMatch[0].split(':')[0].trim(); }

                        // Registered Agent
                        const agentMatch = text.match(/Registered Agent[:\\s]+([^\\n]+)/i);
                        if (agentMatch) r.agent_name = agentMatch[1].trim();

                        if (!r.owner_name) r.owner_name = r.agent_name;

                        // Business name and status
                        const h1 = document.querySelector('h1, h2, .entity-name');
                        if (h1) r.business_name = h1.textContent.trim();

                        const statusMatch = text.match(/(?:Status|State)[:\\s]+(Active|Inactive|Expired|Dissolved)/i);
                        if (statusMatch) r.status = statusMatch[1];

                        return r;
                    }
                ''')

                if info.get('owner_name'):
                    return {
                        "owner_name": info["owner_name"],
                        "owner_title": info.get("owner_title", "Registered Agent"),
                        "agent_name": info.get("agent_name", ""),
                        "business_legal_name": info.get("business_name", ""),
                        "status": info.get("status", ""),
                        "source": "WA Secretary of State",
                    }
    except Exception as e:
        logger.warning(f"WA SOS lookup failed for {business_name}: {e}")
    return None


async def lookup_id_sos(page, business_name):
    """Search Idaho Secretary of State for business owner via Playwright."""
    try:
        clean_name = re.sub(r'[^\w\s]', '', business_name).strip()
        await page.goto("https://sosbiz.idaho.gov/search/business", wait_until='domcontentloaded')
        await page.wait_for_timeout(2000)

        # Type business name in search
        search_input = page.locator('input[type="text"]').first
        await search_input.fill(clean_name)
        await page.wait_for_timeout(500)

        # Click search
        search_btn = page.locator('button[type="submit"], button:has-text("Search")').first
        await search_btn.click()
        await page.wait_for_timeout(3000)

        # Click first result
        first_result = page.locator('a:has-text("Form Info"), table a').first
        if await first_result.is_visible(timeout=3000):
            await first_result.click()
            await page.wait_for_timeout(2000)

            # Extract owner/agent info from the detail page
            info = await page.evaluate('''
                () => {
                    const text = document.body.innerText || '';
                    const result = { owner_name: '', agent_name: '', business_name: '' };

                    // Look for registered agent
                    const agentMatch = text.match(/Registered Agent[:\\s]+([^\\n]+)/i);
                    if (agentMatch) result.agent_name = agentMatch[1].trim();

                    // Look for member/manager/organizer
                    const memberMatch = text.match(/(?:Member|Manager|Organizer|Principal)[:\\s]+([^\\n]+)/i);
                    if (memberMatch) result.owner_name = memberMatch[1].trim();

                    if (!result.owner_name) result.owner_name = result.agent_name;

                    return result;
                }
            ''')
            return {
                "owner_name": info.get("owner_name", ""),
                "owner_title": "Registered Agent",
                "agent_name": info.get("agent_name", ""),
                "source": "ID Secretary of State",
            }
    except Exception as e:
        logger.warning(f"ID SOS lookup failed for {business_name}: {e}")
    return None


NOT_NAMES = {'the', 'this', 'our', 'and', 'for', 'with', 'from', 'that', 'have', 'been', 'were', 'will',
              'about', 'started', 'founded', 'created', 'built', 'established', 'site', 'page', 'team',
              'company', 'business', 'services', 'landscape', 'landscaping', 'dental', 'plumbing', 'hvac'}


def looks_like_real_name(name_str):
    """Validate that a string looks like a real person name."""
    if not name_str or len(name_str) < 4:
        return False
    parts = name_str.split()
    if len(parts) < 2 or len(parts) > 4:
        return False
    for part in parts:
        if part.lower() in NOT_NAMES:
            return False
        if not part[0].isupper():
            return False
        if len(part) < 2:
            return False
    return True


async def find_owner_from_google(page, business_name, location):
    """Google search for the business owner's name."""
    try:
        queries = [
            f'"{business_name}" {location} owner',
            f'"{business_name}" {location} founded by',
        ]
        for query in queries:
            await page.goto(f"https://www.google.com/search?q={quote(query)}", wait_until='domcontentloaded')
            await page.wait_for_timeout(2000)

            result = await page.evaluate('''
                () => {
                    const text = document.body.innerText || '';
                    const patterns = [
                        /(?:owned by|founded by|owner[:\\s]+|operated by|proprietor[:\\s]+)([A-Z][a-z]+ [A-Z][a-z]+(?:\\s[A-Z][a-z]+)?)/i,
                        /([A-Z][a-z]+ [A-Z][a-z]+)(?:\\s*,\\s*(?:owner|founder|president|ceo|operator))/i,
                    ];
                    for (const p of patterns) {
                        const m = text.match(p);
                        if (m) return m[1].trim();
                    }
                    return '';
                }
            ''')
            if result and looks_like_real_name(result):
                return result
    except Exception:
        pass
    return ""


async def find_owner_from_website(page, website):
    """Crawl the business website /about /team page for owner info."""
    if not website:
        return ""
    base = website.rstrip('/')
    paths = ['/about', '/about-us', '/our-team', '/team', '/our-story']

    for path in paths:
        try:
            await page.goto(base + path, wait_until='domcontentloaded', timeout=8000)
            await page.wait_for_timeout(1500)

            result = await page.evaluate('''
                () => {
                    const text = document.body.innerText || '';
                    const patterns = [
                        /(?:owner|founder|president|ceo|principal)[,:\\s]+([A-Z][a-z]+ [A-Z][a-z]+)/i,
                        /([A-Z][a-z]+ [A-Z][a-z]+)[,\\s]+(?:owner|founder|president|ceo|principal)/i,
                    ];
                    for (const p of patterns) {
                        const m = text.match(p);
                        if (m) return m[1].trim();
                    }
                    return '';
                }
            ''')
            if result and looks_like_real_name(result):
                return result
        except Exception:
            continue
    return ""


async def find_personal_email_from_google(page, owner_name, business_name, location):
    """Search Google for the owner's personal email."""
    try:
        query = f'"{owner_name}" {business_name} {location} email'
        await page.goto(f"https://www.google.com/search?q={quote(query)}", wait_until='domcontentloaded')
        await page.wait_for_timeout(2000)

        emails = await page.evaluate('''
            () => {
                const text = document.body.innerText || '';
                const pattern = /[a-zA-Z0-9._%+\\-]+@[a-zA-Z0-9.\\-]+\\.[a-zA-Z]{2,}/g;
                return text.match(pattern) || [];
            }
        ''')
        valid = extract_emails_from_text(' '.join(emails))
        return valid[0] if valid else ""
    except Exception:
        return ""


async def find_linkedin_from_google(page, owner_name, business_name):
    """Search Google for the owner's LinkedIn profile."""
    try:
        query = f'site:linkedin.com/in "{owner_name}" "{business_name}"'
        await page.goto(f"https://www.google.com/search?q={quote(query)}", wait_until='domcontentloaded')
        await page.wait_for_timeout(2000)

        linkedin = await page.evaluate('''
            () => {
                const links = document.querySelectorAll('a[href*="linkedin.com/in/"]');
                for (const l of links) {
                    const href = l.href || '';
                    if (href.includes('linkedin.com/in/')) return href;
                }
                return '';
            }
        ''')
        return linkedin
    except Exception:
        return ""


async def investigate_lead(lead, location, page):
    """Full owner investigation for a single lead."""
    name = lead.get("name", "")
    website = lead.get("website", "")
    address = lead.get("address", "")
    lead_location = address or location

    owner_info = {
        "status": "completed",
        "owner_name": "",
        "owner_title": "",
        "personal_email": "",
        "personal_phone": "",
        "linkedin_url": "",
        "email_patterns": [],
        "sos_data": None,
        "source": "",
        "discovered_at": datetime.now(timezone.utc).isoformat(),
    }

    # Step 1: Secretary of State lookup
    is_wa = any(x in lead_location.lower() for x in ["wa", "washington", "spokane", "seattle", "tacoma"])
    is_id = any(x in lead_location.lower() for x in ["id", "idaho", "boise", "coeur"])

    if is_wa:
        sos = await lookup_wa_sos(name, page)
        if sos and sos.get("owner_name") and looks_like_real_name(sos["owner_name"]):
            owner_info["owner_name"] = sos["owner_name"]
            owner_info["owner_title"] = sos["owner_title"]
            owner_info["sos_data"] = sos
            owner_info["source"] = "WA Secretary of State"

    if not owner_info["owner_name"] and is_id:
        sos = await lookup_id_sos(page, name)
        if sos and sos.get("owner_name") and looks_like_real_name(sos["owner_name"]):
            owner_info["owner_name"] = sos["owner_name"]
            owner_info["owner_title"] = sos["owner_title"]
            owner_info["sos_data"] = sos
            owner_info["source"] = "ID Secretary of State"

    # Step 2: Google search for owner
    if not owner_info["owner_name"]:
        google_owner = await find_owner_from_google(page, name, lead_location)
        if google_owner and looks_like_real_name(google_owner):
            owner_info["owner_name"] = google_owner
            owner_info["source"] = "Google Search"

    # Step 3: Website /about /team page
    if not owner_info["owner_name"] and website:
        web_owner = await find_owner_from_website(page, website)
        if web_owner and looks_like_real_name(web_owner):
            owner_info["owner_name"] = web_owner
            owner_info["source"] = "Business Website"

    # If we found an owner name, find their personal details
    if owner_info["owner_name"]:
        name_parts = owner_info["owner_name"].split()
        first = name_parts[0] if name_parts else ""
        last = name_parts[-1] if len(name_parts) > 1 else ""

        # Step 4: Generate email patterns
        if website:
            from urllib.parse import urlparse
            try:
                domain = urlparse(website).netloc.replace("www.", "")
            except Exception:
                domain = ""
            if domain:
                owner_info["email_patterns"] = generate_email_patterns(first, last, domain)

        # Step 5: Search for personal email
        personal_email = await find_personal_email_from_google(page, owner_info["owner_name"], name, lead_location)
        if personal_email:
            owner_info["personal_email"] = personal_email

        # Step 6: Find LinkedIn
        linkedin = await find_linkedin_from_google(page, owner_info["owner_name"], name)
        if linkedin:
            owner_info["linkedin_url"] = linkedin

    return owner_info


async def run_owner_investigation(job_id: str, lead_ids: list = None):
    """Run owner investigation on leads in a job."""
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"status": "investigating", "progress": 0}}
        )

        job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0, "location": 1})
        location = job.get("location", "") if job else ""

        query = {"job_id": job_id}
        if lead_ids:
            query["id"] = {"$in": lead_ids}

        leads = await db.leads.find(query, {"_id": 0}).to_list(None)
        total = len(leads)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
            context = await browser.new_context(user_agent=USER_AGENT, viewport={'width': 1920, 'height': 1080}, locale='en-US')
            page = await context.new_page()
            page.set_default_timeout(12000)

            for idx, lead in enumerate(leads):
                try:
                    result = await investigate_lead(lead, location, page)
                    await db.leads.update_one(
                        {"id": lead["id"]},
                        {"$set": {"owner_info": result}}
                    )
                    if result.get("owner_name"):
                        logger.info(f"Found owner for {lead['name']}: {result['owner_name']}")
                except Exception as e:
                    logger.warning(f"Investigation failed for {lead.get('name','')}: {e}")
                    await db.leads.update_one(
                        {"id": lead["id"]},
                        {"$set": {"owner_info": {"status": "error", "owner_name": ""}}}
                    )

                progress = int(((idx + 1) / max(total, 1)) * 100)
                await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"progress": progress}})

            await browser.close()

        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"status": "completed", "progress": 100}}
        )
        logger.info(f"Investigation {job_id} done for {total} leads")
    except Exception as e:
        logger.error(f"Investigation {job_id} failed: {e}")
        # Always set status to completed so UI doesn't get stuck
        await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"status": "completed", "progress": 100, "error_message": str(e)}})


# --- Main Scrape Job ---
async def run_scrape_job(job_id: str, category: str, location: str):
    stage = "initialize"
    search_url = f"https://www.google.com/maps/search/{quote(f'{category} in {location}')}"
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "scraping", "progress": 5}}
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
            {"$set": {"status": "completed", "total_leads": len(leads), "progress": 100}}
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
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "scraping", "progress": 20}}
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
        async with httpx.AsyncClient(timeout=20.0) as http:
            resp = await http.post(url, json=body, headers=headers)
            data = resp.json()
            if "error" in data:
                raise Exception(data["error"].get("message", str(data["error"])))
            all_places = data.get("places", [])

        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"progress": 70}}
        )

        leads = []
        for place in all_places:
            lead_data = {
                "name": place.get("displayName", {}).get("text", ""),
                "address": place.get("formattedAddress", ""),
                "phone": place.get("nationalPhoneNumber", ""),
                "website": place.get("websiteUri", ""),
                "rating": place.get("rating"),
                "review_count": place.get("userRatingCount"),
            }
            score, reasons = calculate_lead_score(lead_data)

            # Also analyze reviews if present
            review_analysis = None
            api_reviews = place.get("reviews", [])
            if api_reviews:
                formatted = [{"rating": r.get("rating", 5), "text": r.get("text", {}).get("text", "")} for r in api_reviews]
                insights = analyze_review_text(formatted)
                if insights["pain_points"]:
                    pain_bonus = min(len(insights["pain_points"]) * 5, 25)
                    score = min(score + pain_bonus, 100)
                    reasons.append(f"{len(insights['pain_points'])} review pain points")
                review_analysis = {
                    "status": "completed",
                    "total_reviews": len(api_reviews),
                    "negative_count": insights["negative_count"],
                    "pain_points": insights["pain_points"],
                    "service_opportunities": insights["service_opportunities"],
                }

            leads.append({
                "id": str(uuid.uuid4()),
                "job_id": job_id,
                **lead_data,
                "place_url": "",
                "email": None,
                "email_status": "pending",
                "lead_score": score,
                "score_reasons": reasons,
                "review_analysis": review_analysis,
                "pipeline_status": "new",
                "pipeline_updated_at": None,
                "pipeline_notes": "",
            })

        if leads:
            await db.leads.insert_many(leads)

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "completed", "total_leads": len(leads), "progress": 100}}
        )
        logger.info(f"Places API job {job_id} done: {len(leads)} leads")

    except Exception as e:
        logger.error(f"Places API job {job_id} failed: {e}")
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "error", "error_message": str(e), "progress": 0}}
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


async def run_email_extraction(job_id: str):
    """Extract emails using Playwright: website crawl → Google search → Yelp."""
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"status": "extracting_emails", "progress": 0}}
        )
        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "name": 1, "website": 1, "address": 1}
        ).to_list(None)

        total = len(leads)
        emails_found = 0

        # Get the job's location for search context
        job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0, "location": 1})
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
                        {"id": lead["id"]},
                        {"$set": {"email": email, "email_status": "found"}}
                    )
                    emails_found += 1
                    logger.info(f"Email found for {name}: {email}")
                else:
                    status = "no_website" if not website else "not_found"
                    await db.leads.update_one(
                        {"id": lead["id"]},
                        {"$set": {"email_status": status}}
                    )

                progress = int(((idx + 1) / max(total, 1)) * 100)
                await db.scrape_jobs.update_one(
                    {"id": job_id},
                    {"$set": {"progress": progress, "emails_found": emails_found}}
                )

            await browser.close()

        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"status": "completed", "progress": 100, "emails_found": emails_found}}
        )
        logger.info(f"Email extraction {job_id}: {emails_found} found out of {total}")
    except Exception as e:
        logger.error(f"Email extraction {job_id} failed: {e}")
        await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"status": "error", "error_message": str(e)}})


# ========================================================
# DATA ENRICHMENT (Re-run on existing leads)
# ========================================================

async def run_data_enrichment(job_id: str):
    """Re-enrich leads that are missing website/phone/email by searching Google."""
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"status": "enriching", "progress": 0}}
        )

        job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0, "location": 1})
        location = job.get("location", "") if job else ""

        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "name": 1, "phone": 1, "website": 1, "email": 1,
             "rating": 1, "review_count": 1, "lead_score": 1, "score_reasons": 1}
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
                    await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"progress": progress}})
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
                        # Recalculate lead score with new data
                        merged = {**lead, **updates}
                        new_score, new_reasons = calculate_lead_score(merged)
                        updates["lead_score"] = new_score
                        updates["score_reasons"] = new_reasons

                        await db.leads.update_one({"id": lead["id"]}, {"$set": updates})
                        enriched_count += 1
                        logger.info(f"Enriched {name}: {list(updates.keys())}")

                except Exception as e:
                    logger.warning(f"Enrichment failed for {name}: {e}")

                progress = int(((idx + 1) / max(total, 1)) * 100)
                await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"progress": progress}})

            await browser.close()

        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"status": "completed", "progress": 100}}
        )
        logger.info(f"Enrichment {job_id} done: {enriched_count} leads updated")
    except Exception as e:
        logger.error(f"Enrichment {job_id} failed: {e}")
        await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"status": "error", "error_message": str(e)}})


# ========================================================
# REVIEW ANALYSIS (Playwright-based)
# ========================================================

async def run_review_analysis(job_id: str):
    """Visit each lead's Google Maps page and extract reviews for pain point analysis."""
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id}, {"$set": {"status": "analyzing_reviews", "progress": 0}}
        )
        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "place_url": 1, "name": 1, "lead_score": 1, "score_reasons": 1}
        ).to_list(None)

        total = len(leads)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=BROWSER_ARGS)
            context = await browser.new_context(user_agent=USER_AGENT, viewport={'width': 1920, 'height': 1080}, locale='en-US')
            page = await context.new_page()
            page.set_default_timeout(12000)

            for idx, lead in enumerate(leads):
                place_url = lead.get("place_url", "")
                if not place_url:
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

                        await db.leads.update_one(
                            {"id": lead["id"]},
                            {"$set": {"review_analysis": {
                                "status": "completed",
                                "total_reviews": len(reviews),
                                "negative_count": insights["negative_count"],
                                "pain_points": insights["pain_points"],
                                "service_opportunities": insights["service_opportunities"],
                            }}}
                        )

                        # Boost lead score
                        pain_bonus = min(len(insights["pain_points"]) * 5, 25)
                        if pain_bonus > 0:
                            new_score = min(lead.get("lead_score", 0) + pain_bonus, 100)
                            new_reasons = lead.get("score_reasons", []) + [f"{len(insights['pain_points'])} review pain points"]
                            await db.leads.update_one(
                                {"id": lead["id"]},
                                {"$set": {"lead_score": new_score, "score_reasons": new_reasons}}
                            )

                    except Exception as e:
                        logger.warning(f"Review analysis lead {lead['id']}: {e}")
                        await db.leads.update_one(
                            {"id": lead["id"]},
                            {"$set": {"review_analysis": {"status": "error", "service_opportunities": []}}}
                        )

                progress = int(((idx + 1) / max(total, 1)) * 100)
                await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"progress": progress}})

            await browser.close()

        await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"status": "completed", "progress": 100}})
        logger.info(f"Review analysis {job_id} done")
    except Exception as e:
        logger.error(f"Review analysis {job_id} failed: {e}")
        await db.scrape_jobs.update_one({"id": job_id}, {"$set": {"status": "error", "error_message": str(e)}})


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
        "log_file": str(ERROR_LOG_FILE),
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
    return await db.scrape_jobs.find({}, {"_id": 0}).sort("created_at", -1).to_list(100)


@api_router.get("/scrape/jobs/{job_id}")
async def get_job(job_id: str):
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    leads = await db.leads.find({"job_id": job_id}, {"_id": 0}).to_list(500)
    job["leads"] = leads
    return job


@api_router.delete("/scrape/jobs/{job_id}")
async def delete_job(job_id: str):
    result = await db.scrape_jobs.delete_one({"id": job_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Job not found")
    await db.leads.delete_many({"job_id": job_id})
    return {"status": "deleted"}


@api_router.post("/scrape/jobs/{job_id}/extract-emails")
async def start_email_extraction(job_id: str, background_tasks: BackgroundTasks):
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    background_tasks.add_task(run_email_extraction, job_id)
    return {"status": "started"}


@api_router.post("/scrape/jobs/{job_id}/analyze-reviews")
async def start_review_analysis(job_id: str, background_tasks: BackgroundTasks):
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    background_tasks.add_task(run_review_analysis, job_id)
    return {"status": "started"}


@api_router.post("/scrape/jobs/{job_id}/enrich")
async def start_enrichment(job_id: str, background_tasks: BackgroundTasks):
    """Re-enrich leads missing website/phone/email by Googling each business."""
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    background_tasks.add_task(run_data_enrichment, job_id)
    return {"status": "started"}


@api_router.post("/scrape/jobs/{job_id}/investigate")
async def start_investigation(job_id: str, background_tasks: BackgroundTasks):
    """Run owner investigation on all leads in a job."""
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    background_tasks.add_task(run_owner_investigation, job_id)
    return {"status": "started"}


@api_router.post("/leads/investigate-bulk")
async def investigate_bulk(req: InvestigateRequest, background_tasks: BackgroundTasks):
    """Investigate specific leads by ID."""
    if not req.lead_ids:
        raise HTTPException(status_code=400, detail="No lead IDs provided")
    # Find the job_id from the first lead
    lead = await db.leads.find_one({"id": req.lead_ids[0]}, {"_id": 0, "job_id": 1})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    background_tasks.add_task(run_owner_investigation, lead["job_id"], req.lead_ids)
    return {"status": "started", "count": len(req.lead_ids)}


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
        "recipient_email": lead.get("email", ""),
        "lead_name": lead.get("name", ""),
    }


@api_router.post("/leads/{lead_id}/send-email")
async def send_outreach_email(lead_id: str, req: OutreachEmailRequest):
    """Send an outreach email via Resend and auto-mark lead as contacted."""
    if not RESEND_API_KEY:
        raise HTTPException(status_code=400, detail="Resend API key not configured")

    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    try:
        params = {
            "from": SENDER_EMAIL,
            "to": [req.recipient_email],
            "subject": req.subject,
            "html": req.body_html,
        }
        email_result = await asyncio.to_thread(resend.Emails.send, params)

        email_id = email_result.get("id", "")

        # Auto-mark as contacted + store tracking info
        await db.leads.update_one(
            {"id": lead_id},
            {"$set": {
                "pipeline_status": "contacted",
                "pipeline_updated_at": datetime.now(timezone.utc).isoformat(),
                "pipeline_notes": f"Email sent to {req.recipient_email} on {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}",
                "outreach_email_id": email_id,
                "email_tracking": {
                    "status": "sent",
                    "sent_at": datetime.now(timezone.utc).isoformat(),
                    "delivered_at": None,
                    "opened_at": None,
                    "clicked_at": None,
                    "bounced": False,
                    "open_count": 0,
                    "click_count": 0,
                    "recipient": req.recipient_email,
                },
            }}
        )

        # Store email-to-lead mapping for webhook lookups
        await db.email_tracking.insert_one({
            "email_id": email_id,
            "lead_id": lead_id,
            "recipient": req.recipient_email,
            "sent_at": datetime.now(timezone.utc).isoformat(),
        })

        return {
            "status": "sent",
            "email_id": email_id,
            "message": f"Email sent to {req.recipient_email}",
        }
    except Exception as e:
        logger.error(f"Email send failed for lead {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to send email: {str(e)}")


# ========================================================
# RESEND WEBHOOK - Email Open/Click/Bounce Tracking
# ========================================================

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

    # Verify webhook signature if secret is configured
    if RESEND_WEBHOOK_SECRET:
        try:
            wh = Webhook(RESEND_WEBHOOK_SECRET)
            request_data = wh.verify(raw_body, headers)
        except Exception as e:
            logger.warning(f"Webhook signature verification failed: {e}")
            raise HTTPException(status_code=401, detail="Invalid webhook signature")
    else:
        import json as _json
        request_data = _json.loads(raw_body)

    event_type = request_data.get("type", "")
    data = request_data.get("data", {})
    email_id = data.get("email_id", "")

    if not email_id:
        return {"status": "ignored", "reason": "no email_id"}

    logger.info(f"Resend webhook: {event_type} for {email_id}")

    # Find the lead associated with this email
    tracking = await db.email_tracking.find_one({"email_id": email_id}, {"_id": 0})
    if not tracking:
        return {"status": "ignored", "reason": "email_id not found"}

    lead_id = tracking["lead_id"]
    now = datetime.now(timezone.utc).isoformat()

    # Store the raw event
    await db.email_events.insert_one({
        "id": str(uuid.uuid4()),
        "email_id": email_id,
        "lead_id": lead_id,
        "event_type": event_type,
        "data": data,
        "received_at": now,
    })

    # Update lead tracking based on event type
    if event_type == "email.delivered":
        await db.leads.update_one(
            {"id": lead_id},
            {"$set": {"email_tracking.status": "delivered", "email_tracking.delivered_at": now}}
        )

    elif event_type == "email.opened":
        await db.leads.update_one(
            {"id": lead_id},
            {"$set": {"email_tracking.status": "opened", "email_tracking.opened_at": now},
             "$inc": {"email_tracking.open_count": 1}}
        )

    elif event_type == "email.clicked":
        await db.leads.update_one(
            {"id": lead_id},
            {"$set": {
                "email_tracking.status": "clicked",
                "email_tracking.clicked_at": now,
            },
             "$inc": {"email_tracking.click_count": 1}}
        )
        # Auto-mark as interested when they click a link
        await db.leads.update_one(
            {"id": lead_id, "pipeline_status": {"$in": ["new", "contacted"]}},
            {"$set": {
                "pipeline_status": "interested",
                "pipeline_updated_at": now,
                "pipeline_notes": f"Auto-marked interested: clicked email link on {now[:10]}",
            }}
        )
        logger.info(f"Lead {lead_id} auto-marked as interested (email click)")

    elif event_type == "email.bounced":
        await db.leads.update_one(
            {"id": lead_id},
            {"$set": {"email_tracking.status": "bounced", "email_tracking.bounced": True}}
        )

    elif event_type == "email.complained":
        await db.leads.update_one(
            {"id": lead_id},
            {"$set": {"email_tracking.status": "complained"}}
        )

    return {"status": "processed", "event": event_type, "lead_id": lead_id}


@api_router.get("/leads/{lead_id}/tracking")
async def get_lead_tracking(lead_id: str):
    """Get email tracking events for a lead."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0, "email_tracking": 1, "outreach_email_id": 1})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    events = await db.email_events.find(
        {"lead_id": lead_id}, {"_id": 0}
    ).sort("received_at", -1).to_list(50)

    return {
        "tracking": lead.get("email_tracking"),
        "events": events,
    }


@api_router.get("/scrape/jobs/{job_id}/csv")
async def download_csv(job_id: str):
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    leads = await db.leads.find({"job_id": job_id}, {"_id": 0}).to_list(500)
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
            "name": lead.get("name", ""),
            "address": lead.get("address", ""),
            "phone": lead.get("phone", ""),
            "website": lead.get("website", ""),
            "email": lead.get("email", ""),
            "rating": lead.get("rating", ""),
            "review_count": lead.get("review_count", ""),
            "lead_score": lead.get("lead_score", ""),
            "pipeline_status": lead.get("pipeline_status", "new"),
            "score_reasons": "; ".join(lead.get("score_reasons", [])),
            "pain_points": "; ".join(review.get("pain_points", [])),
            "service_opportunities": "; ".join([o["service"] for o in opportunities]),
            "sample_quotes": " | ".join([q for o in opportunities for q in o.get("quotes", [])]),
        })

    output.seek(0)
    fn = f"{job.get('category', 'leads')}_{job.get('location', 'export')}.csv".replace(' ', '_').replace(',', '')

    return StreamingResponse(
        io.BytesIO(output.getvalue().encode('utf-8')),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fn}"'}
    )


@api_router.get("/scrape/stats")
async def get_stats():
    total_jobs = await db.scrape_jobs.count_documents({})
    total_leads = await db.leads.count_documents({})
    total_emails = await db.leads.count_documents({"email_status": "found"})
    total_phones = await db.leads.count_documents({"phone": {"$nin": ["", None]}})

    pipeline = [{"$group": {"_id": None, "avg": {"$avg": "$lead_score"}}}]
    result = await db.leads.aggregate(pipeline).to_list(1)
    avg_score = round(result[0]["avg"], 1) if result else 0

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
    query = {}
    if filter_type == "emails":
        query["email_status"] = "found"
    elif filter_type == "phones":
        query["phone"] = {"$ne": ""}

    total = await db.leads.count_documents(query)
    skip = (page - 1) * per_page

    leads = await db.leads.find(query, {"_id": 0}).sort("lead_score", -1).skip(skip).limit(per_page).to_list(per_page)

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
        "total_pages": max(1, -(-total // per_page)),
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
                await record_job_error(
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
                }
                dup = await find_duplicate(lead, job_id)
                if dup:
                    lead["is_duplicate"] = True
                    lead["duplicate_of_job"] = dup.get("job_id", "")
                    lead["duplicate_of_lead"] = dup.get("id", "")
                all_leads.append(lead)

        if all_leads:
            await db.leads.insert_many(all_leads)

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "completed", "total_leads": len(all_leads), "progress": 100, "current_location": None}}
        )
        logger.info(f"Batch scrape {job_id} done: {len(all_leads)} leads across {total_locations} locations")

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
    return await db.scheduled_jobs.find({}, {"_id": 0}).sort("created_at", -1).to_list(100)


@api_router.put("/schedules/{schedule_id}")
async def update_schedule(schedule_id: str, body: ScheduleToggle):
    result = await db.scheduled_jobs.update_one(
        {"id": schedule_id},
        {"$set": {"enabled": body.enabled}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {"status": "updated"}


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
            now = datetime.now(timezone.utc).isoformat()
            due = await db.scheduled_jobs.find(
                {"enabled": True, "next_run": {"$lte": now}}, {"_id": 0}
            ).to_list(None)

            for schedule in due:
                job_id = str(uuid.uuid4())
                job = {
                    "id": job_id,
                    "category": schedule["category"],
                    "location": schedule["location"],
                    "status": "pending",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "total_leads": 0,
                    "emails_found": 0,
                    "progress": 0,
                    "error_message": None,
                }
                await db.scrape_jobs.insert_one(job)

                if GOOGLE_PLACES_KEY:
                    asyncio.create_task(run_scrape_job_places_api(job_id, schedule["category"], schedule["location"]))
                else:
                    asyncio.create_task(run_scrape_job(job_id, schedule["category"], schedule["location"]))

                next_run = calculate_next_run(schedule["frequency"])
                await db.scheduled_jobs.update_one(
                    {"id": schedule["id"]},
                    {"$set": {"next_run": next_run, "last_run": now}}
                )
                logger.info(f"Scheduled job triggered: {schedule['category']} in {schedule['location']}")
        except Exception as e:
            logger.error(f"Scheduler error: {e}")


app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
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
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error. Open the Error Log for details.",
            "error_id": entry.get("id"),
        },
    )


@app.on_event("startup")
async def start_scheduler():
    browser_temp = configure_playwright_temp_dir()
    logger.info(f"Playwright temp directory: {browser_temp}")
    try:
        await backfill_job_errors()
    except Exception as e:
        logger.warning(f"Could not backfill job errors: {e}")
    asyncio.create_task(scheduler_loop())
    logger.info("Scheduler started")


@app.on_event("shutdown")
async def shutdown_db_client():
    motor_client.close()
