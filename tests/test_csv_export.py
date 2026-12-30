import csv
import io
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.errors import PyMongoError

MONGO_URL = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
TEST_DB = "leadhunter_test_csv"

os.environ["MONGO_URL"] = MONGO_URL
os.environ["DB_NAME"] = TEST_DB
os.environ["GOOGLE_PLACES_KEY"] = ""
os.environ["RESEND_API_KEY"] = ""
os.environ["RESEND_WEBHOOK_SECRET"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

try:
    _probe = MongoClient(MONGO_URL, serverSelectionTimeoutMS=2000)
    _probe.admin.command("ping")
except PyMongoError as exc:  # pragma: no cover - depends on local environment
    pytest.skip(f"MongoDB unavailable at {MONGO_URL}: {exc}", allow_module_level=True)
finally:
    _probe.close()

import server  # noqa: E402


async def _noop_scheduler():
    return None


@pytest.fixture(scope="module")
def client():
    original_scheduler = server.scheduler_loop
    server.scheduler_loop = _noop_scheduler
    with TestClient(server.app) as test_client:
        yield test_client
    server.scheduler_loop = original_scheduler
    server.motor_client.close()


@pytest.fixture(autouse=True)
def clean_db():
    mongo = MongoClient(MONGO_URL)
    db = mongo[TEST_DB]
    db.scrape_jobs.delete_many({})
    db.leads.delete_many({})
    yield db
    db.scrape_jobs.delete_many({})
    db.leads.delete_many({})
    mongo.close()


def _seed_job(db, lead_count=1, category="Dentists", location="Spokane, WA"):
    job_id = "job-csv"
    db.scrape_jobs.insert_one({
        "id": job_id,
        "category": category,
        "location": location,
        "status": "completed",
        "created_at": "2026-01-01T00:00:00+00:00",
        "total_leads": lead_count,
    })
    leads = [
        {
            "id": f"lead-{i}",
            "job_id": job_id,
            "name": f"Lead {i}",
            "address": f"{i} Main St, Spokane, WA",
            "phone": "5095550100",
            "website": "https://example.com",
            "email": None,
            "email_status": "pending",
            "lead_score": 50,
            "score_reasons": [],
            "pipeline_status": "new",
            "pipeline_notes": "",
        }
        for i in range(lead_count)
    ]
    leads[0].update({
        "name": "=SUM(1,1)",
        "address": "@SUM(1,1)",
        "phone": "+1 509-555-0100",
        "website": "-2+3",
        "email": " =HYPERLINK(\"http://evil.example\")",
    })
    db.leads.insert_many(leads)
    return job_id


def test_job_detail_returns_more_than_500_leads(client, clean_db):
    job_id = _seed_job(clean_db, lead_count=501)

    response = client.get(f"/api/scrape/jobs/{job_id}")

    assert response.status_code == 200
    assert len(response.json()["leads"]) == 501


def test_csv_exports_all_leads_and_neutralizes_formula_cells(client, clean_db):
    job_id = _seed_job(clean_db, lead_count=501)

    response = client.get(f"/api/scrape/jobs/{job_id}/csv")

    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 501
    first = rows[0]
    assert first["name"] == "'=SUM(1,1)"
    assert first["address"] == "'@SUM(1,1)"
    assert first["phone"] == "'+1 509-555-0100"
    assert first["website"] == "'-2+3"
    assert first["email"] == "' =HYPERLINK(\"http://evil.example\")"
    assert rows[1]["name"] == "Lead 1"
    assert rows[1]["phone"] == "5095550100"


def test_csv_filename_is_sanitized(client, clean_db):
    job_id = _seed_job(clean_db, category='Dent"al/Ortho', location="Spokane, WA")

    response = client.get(f"/api/scrape/jobs/{job_id}/csv")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == (
        'attachment; filename="Dent_al_Ortho_Spokane_WA.csv"'
    )
