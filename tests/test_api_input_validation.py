import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.errors import PyMongoError

MONGO_URL = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
TEST_DB = "leadhunter_test_input_validation"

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
    for collection in ("scrape_jobs", "leads", "scheduled_jobs"):
        db[collection].delete_many({})
    yield db
    for collection in ("scrape_jobs", "leads", "scheduled_jobs"):
        db[collection].delete_many({})
    mongo.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"category": "", "location": "Spokane, WA"},
        {"category": "Dentists", "location": "   "},
    ],
)
def test_blank_scrape_requests_are_rejected(client, clean_db, payload):
    response = client.post("/api/scrape", json=payload)

    assert response.status_code == 422
    assert clean_db.scrape_jobs.count_documents({}) == 0


def test_scrape_inputs_are_trimmed(client, clean_db, monkeypatch):
    calls = []

    async def fake_scrape(job_id, category, location):
        calls.append((job_id, category, location))

    monkeypatch.setattr(server, "run_scrape_job", fake_scrape)
    response = client.post(
        "/api/scrape",
        json={"category": "  Dentists  ", "location": "  Spokane, WA  "},
    )

    assert response.status_code == 200
    assert calls == [(response.json()["id"], "Dentists", "Spokane, WA")]
    job = clean_db.scrape_jobs.find_one({"id": response.json()["id"]}, {"_id": 0})
    assert job["category"] == "Dentists"
    assert job["location"] == "Spokane, WA"


@pytest.mark.parametrize(
    "locations",
    [[], [""], ["Spokane, WA", "   "], [f"City {i}" for i in range(11)]],
)
def test_blank_and_oversized_batch_locations_are_rejected(client, clean_db, locations):
    response = client.post(
        "/api/scrape/batch",
        json={"category": "Dentists", "locations": locations},
    )

    assert response.status_code == 422
    assert clean_db.scrape_jobs.count_documents({}) == 0


def test_blank_schedule_inputs_are_rejected(client, clean_db):
    response = client.post(
        "/api/schedules",
        json={"category": " ", "location": "Spokane, WA", "frequency": "weekly"},
    )

    assert response.status_code == 422
    assert clean_db.scheduled_jobs.count_documents({}) == 0


@pytest.mark.parametrize(
    "query",
    ["page=0&per_page=5", "page=-1&per_page=5", "page=1&per_page=0", "page=1&per_page=101"],
)
def test_invalid_pagination_is_rejected(client, query):
    response = client.get(f"/api/leads/all?filter_type=all&{query}")

    assert response.status_code == 422


def test_phone_filter_excludes_missing_and_null_values(client, clean_db):
    clean_db.scrape_jobs.insert_one({
        "id": "job-filter", "category": "Dentists", "location": "Spokane, WA",
        "status": "completed", "created_at": "2026-01-01T00:00:00+00:00",
    })
    clean_db.leads.insert_many([
        {"id": "with-phone", "job_id": "job-filter", "name": "With Phone", "phone": "5095550100", "lead_score": 50, "pipeline_status": "new"},
        {"id": "blank-phone", "job_id": "job-filter", "name": "Blank Phone", "phone": "", "lead_score": 40, "pipeline_status": "new"},
        {"id": "missing-phone", "job_id": "job-filter", "name": "Missing Phone", "lead_score": 30, "pipeline_status": "new"},
        {"id": "null-phone", "job_id": "job-filter", "name": "Null Phone", "phone": None, "lead_score": 20, "pipeline_status": "new"},
    ])

    response = client.get("/api/leads/all?filter_type=phones&page=1&per_page=50")

    assert response.status_code == 200
    assert [lead["name"] for lead in response.json()["leads"]] == ["With Phone"]
    assert response.json()["total"] == 1


def test_valid_pagination_returns_requested_page(client, clean_db):
    clean_db.scrape_jobs.insert_one({
        "id": "job-page", "category": "Dentists", "location": "Spokane, WA",
        "status": "completed", "created_at": "2026-01-01T00:00:00+00:00",
    })
    clean_db.leads.insert_many([
        {"id": f"lead-{i}", "job_id": "job-page", "name": f"Lead {i}", "lead_score": i * 10, "pipeline_status": "new"}
        for i in range(3)
    ])

    response = client.get("/api/leads/all?filter_type=all&page=2&per_page=2")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert body["page"] == 2
    assert body["total_pages"] == 2
    assert [lead["name"] for lead in body["leads"]] == ["Lead 0"]
