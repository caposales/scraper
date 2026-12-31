import asyncio
import os
import sys
from pathlib import Path

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient
from pymongo.errors import PyMongoError

MONGO_URL = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
TEST_DB = "leadhunter_test_duplicate"

os.environ.setdefault("MONGO_URL", MONGO_URL)
os.environ.setdefault("DB_NAME", TEST_DB)
os.environ.setdefault("GOOGLE_PLACES_KEY", "")
os.environ.setdefault("RESEND_API_KEY", "")
os.environ.setdefault("RESEND_WEBHOOK_SECRET", "")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

try:
    _probe = MongoClient(MONGO_URL, serverSelectionTimeoutMS=2000)
    _probe.admin.command("ping")
except PyMongoError as exc:  # pragma: no cover - depends on local environment
    pytest.skip(f"MongoDB unavailable at {MONGO_URL}: {exc}", allow_module_level=True)
finally:
    _probe.close()

import server  # noqa: E402


@pytest.fixture(scope="module")
def loop():
    event_loop = asyncio.new_event_loop()
    yield event_loop
    event_loop.close()
    server.motor_client.close()
    # Other test modules share the imported server module; leave it with a fresh
    # client so they are not bound to this closed event loop.
    server.motor_client = AsyncIOMotorClient(MONGO_URL)
    server.db = server.motor_client[TEST_DB]


@pytest.fixture(autouse=True)
def clean_db():
    mongo = MongoClient(MONGO_URL)
    mongo[TEST_DB].leads.delete_many({})
    mongo[TEST_DB].scrape_jobs.delete_many({})
    yield
    mongo[TEST_DB].leads.delete_many({})
    mongo[TEST_DB].scrape_jobs.delete_many({})
    mongo.close()


def _insert_lead(mongo, lead_id, job_id, name, address, phone=""):
    mongo[TEST_DB].leads.insert_one({
        "id": lead_id,
        "job_id": job_id,
        "name": name,
        "address": address,
        "phone": phone,
    })


def _find(loop, candidate, job_id):
    return loop.run_until_complete(server.find_duplicate(candidate, job_id))


def test_matches_name_and_address_when_unrelated_lead_is_first(loop):
    mongo = MongoClient(MONGO_URL)
    _insert_lead(mongo, "other-lead", "job-other", "Other Plumbing", "9 Other St")
    _insert_lead(mongo, "existing-lead", "job-existing", "Acme Dental", "123 Main St, Spokane, WA")

    result = _find(
        loop,
        {"name": "Acme Dental", "address": "123 Main St, Spokane, WA", "phone": ""},
        "job-current",
    )

    mongo.close()
    assert result is not None
    assert result["id"] == "existing-lead"


def test_does_not_match_a_lead_in_the_current_job(loop):
    mongo = MongoClient(MONGO_URL)
    _insert_lead(mongo, "same-job-lead", "job-current", "Acme Dental", "123 Main St, Spokane, WA")

    result = _find(
        loop,
        {"name": "Acme Dental", "address": "123 Main St, Spokane, WA", "phone": ""},
        "job-current",
    )

    mongo.close()
    assert result is None


def test_matches_case_and_whitespace_variants(loop):
    mongo = MongoClient(MONGO_URL)
    _insert_lead(mongo, "existing-lead", "job-existing", "Acme Dental", "123 Main St, Spokane, WA")

    result = _find(
        loop,
        {"name": "  acme   dental ", "address": "123   Main St, Spokane, WA", "phone": ""},
        "job-current",
    )

    mongo.close()
    assert result is not None
    assert result["id"] == "existing-lead"


def test_rejects_same_name_at_a_different_address(loop):
    mongo = MongoClient(MONGO_URL)
    _insert_lead(mongo, "existing-lead", "job-existing", "Acme Dental", "123 Main St, Spokane, WA")

    result = _find(
        loop,
        {"name": "Acme Dental", "address": "999 River Rd, Spokane, WA", "phone": ""},
        "job-current",
    )

    mongo.close()
    assert result is None


def test_phone_match_still_works_across_jobs(loop):
    mongo = MongoClient(MONGO_URL)
    _insert_lead(mongo, "existing-lead", "job-existing", "Acme Dental", "123 Main St, Spokane, WA", phone="5095550100")

    result = _find(
        loop,
        {"name": "Completely Different Name", "address": "1 Elsewhere", "phone": "5095550100"},
        "job-current",
    )

    mongo.close()
    assert result is not None
    assert result["id"] == "existing-lead"
