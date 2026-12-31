import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.errors import PyMongoError

MONGO_URL = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
TEST_DB = "leadhunter_test_email_tracking"

# Webhook tests use a stubbed Svix verifier and a mocked Resend API.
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
    # Other test modules share the imported server module and may determine
    # which test database it uses, so seed into the database the app uses.
    db = mongo[server.db.name]
    collections = (
        "scrape_jobs",
        "leads",
        "email_tracking",
        "email_events",
        "email_suppressions",
        "unsubscribe_tokens",
        "audit_events",
    )
    for collection in collections:
        db[collection].delete_many({})
    yield db
    for collection in collections:
        db[collection].delete_many({})
    mongo.close()


@pytest.fixture(autouse=True)
def webhook_secret(monkeypatch):
    """Webhooks fail closed without a secret; tests supply a signed request."""
    monkeypatch.setattr(server, "RESEND_WEBHOOK_SECRET", "whsec_test")

    class _TestWebhook:
        def __init__(self, secret):
            self.secret = secret

        def verify(self, raw_body, headers):
            if headers.get("svix-signature") != "v1,test":
                raise ValueError("bad test signature")
            return json.loads(raw_body)

    monkeypatch.setattr(server, "Webhook", _TestWebhook)


def _seed_lead(db, **overrides):
    lead = {
        "id": "lead-1",
        "job_id": "job-1",
        "name": "Acme Dental",
        "address": "123 Main St, Spokane, WA",
        "phone": "5095550100",
        "email": "owner@example.com",
        "email_status": "found",
        "pipeline_status": "contacted",
        "pipeline_notes": "Manual note: decision Friday",
        "email_tracking": {
            "status": "sent",
            "sent_at": "2026-01-01T00:00:00+00:00",
            "delivered_at": None,
            "opened_at": None,
            "clicked_at": None,
            "bounced": False,
            "open_count": 0,
            "click_count": 0,
            "recipient": "owner@example.com",
        },
    }
    lead.update(overrides)
    db.scrape_jobs.insert_one({
        "id": "job-1", "category": "Dentists", "location": "Spokane, WA",
        "status": "completed", "created_at": "2026-01-01T00:00:00+00:00",
    })
    db.leads.insert_one(lead)
    db.email_tracking.insert_one({
        "email_id": "email-1", "lead_id": "lead-1",
        "recipient": "owner@example.com", "sent_at": "2026-01-01T00:00:00+00:00",
    })


def _post_webhook(client, event_type, email_id="email-1", svix_id=None):
    headers = {"svix-signature": "v1,test"}
    if svix_id:
        headers["svix-id"] = svix_id
    return client.post(
        "/api/webhooks/resend",
        json={"type": event_type, "data": {"email_id": email_id}},
        headers=headers,
    )


def test_sending_outreach_keeps_manual_notes_and_advances_new_lead(client, clean_db, monkeypatch):
    _seed_lead(clean_db, pipeline_status="new", pipeline_notes="Decision maker prefers Tuesdays")
    sent = []

    def fake_send(params):
        sent.append(params)
        return {"id": "email-test-1"}

    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test_key")
    monkeypatch.setattr(server.resend.Emails, "send", fake_send)

    response = client.post(
        "/api/leads/lead-1/send-email",
        json={
            "lead_id": "lead-1",
            "recipient_email": "owner@example.com",
            "subject": "Hello",
            "body_html": "<p>Hello</p>",
        },
    )

    assert response.status_code == 200
    assert len(sent) == 1
    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["pipeline_status"] == "contacted"
    assert lead["pipeline_notes"].startswith("Decision maker prefers Tuesdays\n")
    assert "Email sent to owner@example.com on" in lead["pipeline_notes"]
    assert lead["email_tracking"]["status"] == "sent"


def test_sending_outreach_does_not_regress_interested_lead(client, clean_db, monkeypatch):
    _seed_lead(clean_db, pipeline_status="interested", pipeline_notes="Wants a demo")

    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test_key")
    monkeypatch.setattr(server.resend.Emails, "send", lambda params: {"id": "email-test-2"})

    response = client.post(
        "/api/leads/lead-1/send-email",
        json={
            "lead_id": "lead-1",
            "recipient_email": "owner@example.com",
            "subject": "Follow up",
            "body_html": "<p>Following up</p>",
        },
    )

    assert response.status_code == 200
    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["pipeline_status"] == "interested"
    assert lead["pipeline_notes"].startswith("Wants a demo\n")
    assert "Email sent to owner@example.com on" in lead["pipeline_notes"]


def test_click_keeps_manual_notes_when_auto_marking_interested(client, clean_db):
    _seed_lead(clean_db)

    response = _post_webhook(client, "email.clicked", svix_id="evt-click-1")

    assert response.status_code == 200
    assert response.json()["status"] == "processed"
    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["pipeline_status"] == "interested"
    assert lead["pipeline_notes"].startswith("Manual note: decision Friday\n")
    assert "Auto-marked interested: clicked email link on" in lead["pipeline_notes"]
    assert lead["email_tracking"]["status"] == "clicked"
    assert lead["email_tracking"]["click_count"] == 1


def test_late_delivered_event_does_not_regress_clicked_status(client, clean_db):
    tracking = {
        "status": "clicked",
        "sent_at": "2026-01-01T00:00:00+00:00",
        "delivered_at": None,
        "opened_at": "2026-01-01T01:00:00+00:00",
        "clicked_at": "2026-01-01T02:00:00+00:00",
        "bounced": False,
        "open_count": 1,
        "click_count": 1,
        "recipient": "owner@example.com",
    }
    _seed_lead(clean_db, email_tracking=tracking)

    response = _post_webhook(client, "email.delivered", svix_id="evt-delivered-late")

    assert response.status_code == 200
    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["email_tracking"]["status"] == "clicked"
    assert lead["email_tracking"]["delivered_at"] is not None


def test_opened_event_after_click_does_not_regress_status(client, clean_db):
    tracking = {
        "status": "clicked",
        "sent_at": "2026-01-01T00:00:00+00:00",
        "delivered_at": "2026-01-01T00:10:00+00:00",
        "opened_at": None,
        "clicked_at": "2026-01-01T02:00:00+00:00",
        "bounced": False,
        "open_count": 0,
        "click_count": 1,
        "recipient": "owner@example.com",
    }
    _seed_lead(clean_db, email_tracking=tracking)

    response = _post_webhook(client, "email.opened", svix_id="evt-open-late")

    assert response.status_code == 200
    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["email_tracking"]["status"] == "clicked"
    assert lead["email_tracking"]["open_count"] == 1
    assert lead["email_tracking"]["opened_at"] is not None


def test_duplicate_svix_retry_is_ignored_without_double_counting(client, clean_db):
    _seed_lead(clean_db)

    first = _post_webhook(client, "email.opened", svix_id="evt-open-1")
    retry = _post_webhook(client, "email.opened", svix_id="evt-open-1")
    second = _post_webhook(client, "email.opened", svix_id="evt-open-2")

    assert first.json()["status"] == "processed"
    assert retry.json()["status"] == "ignored"
    assert retry.json()["reason"] == "duplicate event"
    assert second.json()["status"] == "processed"
    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["email_tracking"]["open_count"] == 2
    assert clean_db.email_events.count_documents({"lead_id": "lead-1"}) == 2


def test_identical_retry_without_svix_header_is_deduplicated(client, clean_db):
    _seed_lead(clean_db)

    first = _post_webhook(client, "email.opened")
    retry = _post_webhook(client, "email.opened")

    assert first.json()["status"] == "processed"
    assert retry.json()["status"] == "ignored"
    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["email_tracking"]["open_count"] == 1


def test_bounce_stays_terminal_after_later_delivery_event(client, clean_db):
    _seed_lead(clean_db)

    _post_webhook(client, "email.bounced", svix_id="evt-bounce-1")
    _post_webhook(client, "email.delivered", svix_id="evt-deliver-after-bounce")

    lead = clean_db.leads.find_one({"id": "lead-1"}, {"_id": 0})
    assert lead["email_tracking"]["status"] == "bounced"
    assert lead["email_tracking"]["bounced"] is True
