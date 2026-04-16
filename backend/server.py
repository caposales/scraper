from fastapi import FastAPI, APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
from motor.motor_asyncio import AsyncIOMotorClient
from starlette.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone
from dotenv import load_dotenv
from pathlib import Path
from bs4 import BeautifulSoup
import os
import uuid
import logging
import re
import io
import csv
import httpx
import asyncio

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

mongo_url = os.environ['MONGO_URL']
motor_client = AsyncIOMotorClient(mongo_url)
db = motor_client[os.environ['DB_NAME']]

SERPAPI_KEY = os.environ.get('SERPAPI_KEY', '')

app = FastAPI()
api_router = APIRouter(prefix="/api")

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


# --- Models ---
class ScrapeRequest(BaseModel):
    category: str
    location: str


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

    for review in reviews_list:
        rating = review.get("rating", 5)
        text = (review.get("snippet") or review.get("description") or review.get("text") or "").lower()

        if not text or rating > 3:
            continue

        negative_count += 1

        for category, data in PAIN_POINT_CATEGORIES.items():
            for pattern in data["patterns"]:
                if pattern in text:
                    if category not in pain_points:
                        pain_points[category] = {
                            "label": data["label"],
                            "service": data["service"],
                            "pitch_angle": data["pitch_angle"],
                            "count": 0,
                        }
                        sample_quotes[category] = []
                    pain_points[category]["count"] += 1
                    if len(sample_quotes[category]) < 2:
                        snippet = text[:250] + "..." if len(text) > 250 else text
                        sample_quotes[category].append(snippet)
                    break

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


# --- SerpAPI: Scrape Google Maps ---
async def run_scrape_job(job_id: str, category: str, location: str):
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "scraping", "progress": 10}}
        )

        query = f"{category} in {location}"
        all_results = []

        async with httpx.AsyncClient(timeout=30.0) as http:
            for page in range(3):
                params = {
                    "engine": "google_maps",
                    "q": query,
                    "api_key": SERPAPI_KEY,
                    "type": "search",
                }
                if page > 0:
                    params["start"] = page * 20

                resp = await http.get("https://serpapi.com/search.json", params=params)
                data = resp.json()

                if "error" in data:
                    if page == 0:
                        raise Exception(data["error"])
                    break

                results = data.get("local_results", [])
                if not results:
                    break
                all_results.extend(results)

                await db.scrape_jobs.update_one(
                    {"id": job_id},
                    {"$set": {"progress": min(30 + page * 20, 80)}}
                )
                await asyncio.sleep(1)

        leads = []
        for result in all_results:
            lead_data = {
                "name": result.get("title", "Unknown"),
                "address": result.get("address", ""),
                "phone": result.get("phone", ""),
                "website": result.get("website", ""),
                "rating": result.get("rating"),
                "review_count": result.get("reviews"),
                "place_id": result.get("place_id", ""),
                "data_id": result.get("data_id", ""),
            }

            score, reasons = calculate_lead_score(lead_data)

            leads.append({
                "id": str(uuid.uuid4()),
                "job_id": job_id,
                **lead_data,
                "email": None,
                "email_status": "pending",
                "lead_score": score,
                "score_reasons": reasons,
                "review_analysis": None,
            })

        if leads:
            await db.leads.insert_many(leads)

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "completed", "total_leads": len(leads), "progress": 100}}
        )
        logger.info(f"Job {job_id} done: {len(leads)} leads")

    except Exception as e:
        logger.error(f"Scrape job {job_id} failed: {e}")
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "error", "error_message": str(e), "progress": 0}}
        )


# --- Email Extraction ---
EMAIL_PATTERN = re.compile(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}')
EXCLUDED_DOMAINS = [
    'example.com', 'wixpress.com', 'sentry.io', 'wordpress.com',
    'w3.org', 'schema.org', 'googleapis.com', 'google.com',
    'facebook.com', 'twitter.com', 'instagram.com',
]


async def crawl_website_for_email(url: str) -> Optional[str]:
    if not url:
        return None
    if not url.startswith('http'):
        url = 'http://' + url

    pages = [
        url,
        url.rstrip('/') + '/contact',
        url.rstrip('/') + '/contact-us',
        url.rstrip('/') + '/about',
        url.rstrip('/') + '/about-us',
    ]

    found_emails = set()

    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, verify=False) as http:
        for page_url in pages:
            try:
                resp = await http.get(page_url, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                })
                if resp.status_code != 200:
                    continue

                soup = BeautifulSoup(resp.text, 'html.parser')
                for tag in soup(["script", "style", "noscript"]):
                    tag.decompose()

                text = soup.get_text(separator=' ')
                emails = EMAIL_PATTERN.findall(text)

                for link in soup.find_all('a', href=True):
                    if link['href'].startswith('mailto:'):
                        email = link['href'].replace('mailto:', '').split('?')[0].strip()
                        if EMAIL_PATTERN.match(email):
                            emails.append(email)

                for email in emails:
                    el = email.lower()
                    if not any(d in el for d in EXCLUDED_DOMAINS) and not el.endswith(('.png', '.jpg', '.gif', '.svg')):
                        found_emails.add(el)

                if found_emails:
                    break
            except Exception:
                continue
            await asyncio.sleep(0.3)

    return list(found_emails)[0] if found_emails else None


async def run_email_extraction(job_id: str):
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "extracting_emails", "progress": 0}}
        )

        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "website": 1}
        ).to_list(None)

        total = len(leads)
        emails_found = 0

        for idx, lead in enumerate(leads):
            website = lead.get("website")
            if not website:
                await db.leads.update_one(
                    {"id": lead["id"]},
                    {"$set": {"email_status": "no_website"}}
                )
            else:
                try:
                    email = await crawl_website_for_email(website)
                    if email:
                        await db.leads.update_one(
                            {"id": lead["id"]},
                            {"$set": {"email": email, "email_status": "found"}}
                        )
                        emails_found += 1
                    else:
                        await db.leads.update_one(
                            {"id": lead["id"]},
                            {"$set": {"email_status": "not_found"}}
                        )
                except Exception:
                    await db.leads.update_one(
                        {"id": lead["id"]},
                        {"$set": {"email_status": "error"}}
                    )

            progress = int(((idx + 1) / max(total, 1)) * 100)
            await db.scrape_jobs.update_one(
                {"id": job_id},
                {"$set": {"progress": progress, "emails_found": emails_found}}
            )

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "completed", "progress": 100, "emails_found": emails_found}}
        )
        logger.info(f"Email extraction for {job_id}: {emails_found} found")

    except Exception as e:
        logger.error(f"Email extraction {job_id} failed: {e}")
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "error", "error_message": str(e)}}
        )


# --- Review Analysis ---
async def fetch_reviews_from_serpapi(place_id: str, data_id: str):
    """Fetch reviews from SerpAPI Google Maps Reviews endpoint."""
    reviews = []

    async with httpx.AsyncClient(timeout=15.0) as http:
        # Try google_maps_reviews engine with data_id
        if data_id:
            try:
                params = {
                    "engine": "google_maps_reviews",
                    "data_id": data_id,
                    "api_key": SERPAPI_KEY,
                }
                resp = await http.get("https://serpapi.com/search.json", params=params)
                data = resp.json()
                if "error" not in data:
                    reviews = data.get("reviews", [])
                    if reviews:
                        return reviews
            except Exception:
                pass

        # Fallback: place details
        if place_id:
            try:
                params = {
                    "engine": "google_maps",
                    "place_id": place_id,
                    "type": "place",
                    "api_key": SERPAPI_KEY,
                }
                resp = await http.get("https://serpapi.com/search.json", params=params)
                data = resp.json()
                if "error" not in data:
                    place = data.get("place_results", {})
                    user_reviews = place.get("user_reviews", {})
                    reviews = user_reviews.get("most_relevant", [])
            except Exception:
                pass

    return reviews


async def run_review_analysis(job_id: str):
    """Analyze reviews for all leads in a job to find pain points."""
    try:
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "analyzing_reviews", "progress": 0}}
        )

        leads = await db.leads.find(
            {"job_id": job_id},
            {"_id": 0, "id": 1, "place_id": 1, "data_id": 1, "lead_score": 1, "score_reasons": 1}
        ).to_list(None)

        total = len(leads)

        for idx, lead in enumerate(leads):
            place_id = lead.get("place_id", "")
            data_id = lead.get("data_id", "")

            if not place_id and not data_id:
                await db.leads.update_one(
                    {"id": lead["id"]},
                    {"$set": {"review_analysis": {"status": "no_id", "service_opportunities": []}}}
                )
            else:
                try:
                    reviews = await fetch_reviews_from_serpapi(place_id, data_id)
                    insights = analyze_review_text(reviews)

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

                    # Boost lead score based on pain points found
                    pain_bonus = min(len(insights["pain_points"]) * 5, 25)
                    if pain_bonus > 0:
                        current_score = lead.get("lead_score", 0)
                        current_reasons = lead.get("score_reasons", [])
                        new_score = min(current_score + pain_bonus, 100)
                        new_reasons = current_reasons + [f"{len(insights['pain_points'])} review pain points"]
                        await db.leads.update_one(
                            {"id": lead["id"]},
                            {"$set": {"lead_score": new_score, "score_reasons": new_reasons}}
                        )

                except Exception as e:
                    logger.warning(f"Review analysis for lead {lead['id']}: {e}")
                    await db.leads.update_one(
                        {"id": lead["id"]},
                        {"$set": {"review_analysis": {"status": "error", "service_opportunities": []}}}
                    )

            progress = int(((idx + 1) / max(total, 1)) * 100)
            await db.scrape_jobs.update_one(
                {"id": job_id},
                {"$set": {"progress": progress}}
            )
            await asyncio.sleep(1.5)

        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "completed", "progress": 100}}
        )
        logger.info(f"Review analysis for {job_id} done")

    except Exception as e:
        logger.error(f"Review analysis {job_id} failed: {e}")
        await db.scrape_jobs.update_one(
            {"id": job_id},
            {"$set": {"status": "error", "error_message": str(e)}}
        )


# ===== API ROUTES =====

@api_router.get("/")
async def root():
    return {"message": "LeadHunter API"}


@api_router.get("/config")
async def get_config():
    return {"serpapi_configured": bool(SERPAPI_KEY)}


@api_router.post("/scrape")
async def start_scrape(req: ScrapeRequest, background_tasks: BackgroundTasks):
    if not SERPAPI_KEY:
        raise HTTPException(status_code=400, detail="SerpAPI key not configured. Add SERPAPI_KEY to backend .env file.")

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

    background_tasks.add_task(run_scrape_job, job_id, req.category, req.location)
    return job


@api_router.get("/scrape/jobs")
async def get_jobs():
    jobs = await db.scrape_jobs.find({}, {"_id": 0}).sort("created_at", -1).to_list(100)
    return jobs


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
    if not SERPAPI_KEY:
        raise HTTPException(status_code=400, detail="SerpAPI key required for review analysis")
    job = await db.scrape_jobs.find_one({"id": job_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    background_tasks.add_task(run_review_analysis, job_id)
    return {"status": "started"}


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
        "rating", "review_count", "lead_score", "score_reasons",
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

    pipeline = [{"$group": {"_id": None, "avg": {"$avg": "$lead_score"}}}]
    result = await db.leads.aggregate(pipeline).to_list(1)
    avg_score = round(result[0]["avg"], 1) if result else 0

    return {
        "total_jobs": total_jobs,
        "total_leads": total_leads,
        "total_emails": total_emails,
        "avg_lead_score": avg_score,
    }


app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("shutdown")
async def shutdown_db_client():
    motor_client.close()
