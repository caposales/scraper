"""Tests for human review, lead operations, outreach safety, and audit history."""

import asyncio
import contextlib
import csv
import io
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.background import BackgroundTasks
from starlette.responses import HTMLResponse

BACKEND_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(BACKEND_DIR), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "leadhunter_unit_test")
os.environ.setdefault("LEADHUNTER_DISABLE_ERROR_LOG", "1")

from test_audit_regressions import FakeCollection, FakeDb  # noqa: E402
import server  # noqa: E402


@contextlib.contextmanager
def db_of(**collections):
    old_db = server.db
    db = FakeDb(**collections)
    server.db = db
    try:
        yield db
    finally:
        server.db = old_db


def json_text(value):
    return json.dumps(value, default=str)


def _error(call, *args, **kwargs):
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(call(*args, **kwargs))
    return exc_info.value


def _request(accept):
    return SimpleNamespace(headers={"accept": accept})


async def _collect_stream(response):
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
    return b"".join(chunks)


def _interval(start, end):
    return {"$gte": start, "$lte": end}


# ---------------------------------------------------------------- helpers


def test_helper_confidence_evidence_and_review_validation():
    assert server._normalize_override_confidence("") == (90, "high")
    assert server._normalize_override_confidence("high") == (90, "high")
    assert server._normalize_override_confidence(" Medium ") == (70, "medium")
    assert server._normalize_override_confidence("low") == (45, "low")
    assert server._normalize_override_confidence("0") == (0, "low")
    assert server._normalize_override_confidence("59") == (59, "low")
    assert server._normalize_override_confidence("60") == (60, "medium")
    assert server._normalize_override_confidence("84") == (84, "medium")
    assert server._normalize_override_confidence("85") == (85, "high")
    assert server._normalize_override_confidence("100") == (100, "high")
    assert server._normalize_override_confidence("72.6") == (73, "medium")
    assert server._normalize_override_confidence("101") == (None, None)
    assert server._normalize_override_confidence("-1") == (None, None)
    assert server._normalize_override_confidence("very sure") == (None, None)

    lead = {
        "id": "lead-1",
        "owner_info": {
            "owner_name": "Jane Owner",
            "confidence": "high",
            "evidence": "State license record",
            "website_email": "jane@example.com",
        },
        "owner_review": {"status": "approved", "note": "Checked"},
    }
    decorated = server._decorate_lead(lead)
    assert decorated["owner_info"]["confidence_score"] == 90
    assert decorated["confidence_score"] == 90
    assert decorated["owner_review"]["status"] == "approved"
    assert decorated["evidence_snippets"] == [
        {
            "text": "State license record",
            "source": "owner_lookup",
            "url": "",
        },
        {
            "text": "Website email: jane@example.com",
            "source": "website",
            "url": "",
        },
    ]
    # Existing list evidence, duplicates, and evidence URLs are normalized.
    listed = server._decorate_lead({
        "owner_info": {
            "source": "directory",
            "evidence_url": "https://directory.example/listing",
            "evidence": [
                {"text": "  Listed as owner  ", "source": "directory"},
                "Listed as owner",
                "Second source",
            ],
        }
    })
    assert [item["text"] for item in listed["evidence_snippets"]] == [
        "Listed as owner",
        "Second source",
    ]
    assert listed["evidence_snippets"][0]["url"] == "https://directory.example/listing"
    assert listed["owner_info"]["confidence_score"] == 0
    assert listed["owner_review"] == {
        "status": "unreviewed",
        "note": "",
        "reviewer": "",
        "reviewed_at": None,
        "override": None,
    }
    assert server._decorate_lead({})["confidence_score"] == 0

    stripped = server._strip_lead_internal_fields(
        {"id": "x", "unsubscribe_token": "secret", "unsubscribe_token_created_at": "now", "name": "Keep"}
    )
    assert stripped == {"id": "x", "name": "Keep"}

    with pytest.raises(ValidationError):
        server.OwnerReviewRequest(action="delete")
    with pytest.raises(ValidationError):
        server.OwnerReviewRequest(action="approve", note="x" * 2001)
    with pytest.raises(ValidationError):
        server.OwnerReviewRequest(action="override", owner_name="A", evidence_url="ftp://example.com")
    with pytest.raises(ValidationError):
        server.OwnerReviewRequest(action="override", owner_name="A", linkedin_url="not-a-url")
    with pytest.raises(ValidationError):
        server.OwnerReviewRequest(action="override", owner_name="A", email="not-an-email")
    parsed = server.OwnerReviewRequest(action="  APPROVE  ", note="  ok  ")
    assert parsed.action == "approve"
    assert parsed.note == "ok"


def test_queue_reason_matrix_and_email_masking():
    def reasons(lead, job_status=None):
        return server._owner_review_queue_reasons(lead, job_owner_status=job_status)

    assert reasons({}, None) == []
    assert reasons({"owner_review": {"status": "approved"}}) == []
    assert reasons({"owner_review": {"status": "overridden"}}, "failed") == []
    assert reasons({"owner_review": {"status": "rejected"}}, "failed") == []
    assert reasons({}, "completed") == ["not_found", "unreviewed"]
    assert reasons({}, "failed") == ["error", "unreviewed"]
    assert reasons({}, "cancelled") == ["not_found", "unreviewed"]
    assert reasons({"owner_info": {"status": "error"}}, "completed") == ["error", "unreviewed"]
    assert reasons({"owner_info": {"status": "partial", "owner_name": "A"}}, "completed") == [
        "partial", "unreviewed"
    ]
    assert reasons({"owner_info": {"status": "not_found"}}, "completed") == [
        "not_found", "unreviewed"
    ]
    assert reasons({"owner_info": {"status": "found", "owner_name": "High", "confidence": "high"}}, "completed") == []
    assert reasons({"owner_info": {"status": "found", "owner_name": "Low", "confidence": "low"}}, "completed") == [
        "low_confidence", "unreviewed"
    ]
    assert reasons({"owner_info": {"status": "found", "owner_name": "Score", "confidence_score": 59}}) == [
        "low_confidence", "unreviewed"
    ]
    assert reasons({"owner_info": {"status": "found", "owner_name": "Score", "confidence_score": 60}}) == []
    # A found owner without a name falls back to the attempted/not-found path.
    assert reasons({"owner_info": {"status": "found"}}, "completed") == ["not_found", "unreviewed"]
    # Manual investigation without owner info still enters the queue.
    assert reasons({"owner_investigated_at": "2026-01-01T00:00:00+00:00"}) == [
        "not_found", "unreviewed"
    ]
    assert reasons({"owner_review": {"status": "needs_review"}}) == ["needs_review"]
    assert reasons(
        {"owner_review": {"status": "needs_review"}, "owner_info": {"status": "error"}},
        "completed",
    ) == ["needs_review", "error"]
    assert reasons(
        {"owner_review": {"status": "needs_review"}, "owner_info": {"status": "partial"}},
        "completed",
    ) == ["needs_review", "partial"]
    assert reasons({"owner_review": {"status": "needs_review"}}, "completed") == ["needs_review"]
    assert reasons({"owner_review": {"status": "needs_review"}, "owner_investigated_at": "x"}) == [
        "needs_review"
    ]

    assert server._mask_email("Owner@Example.com") == "O***@Example.com"
    assert server._mask_email("") == "***"
    assert server._mask_email("not-an-email") == "***"
    assert server._mask_email("@example.com") == "***@example.com"


# ------------------------------------------------------------- owner review


def _owned_lead(**overrides):
    lead = {
        "id": "lead-1",
        "job_id": "job-1",
        "name": "Prime Roofing",
        "owner_info": {
            "owner_name": "Auto Owner",
            "owner_title": "President",
            "personal_email": "auto@example.com",
            "confidence": "medium",
            "confidence_score": 70,
            "status": "found",
            "origin": "owner_lookup",
            "source": "State license",
            "evidence": "License filing",
            "evidence_url": "https://license.example/1",
        },
        "owner_review": {
            "status": "unreviewed",
            "note": "",
            "reviewer": "",
            "reviewed_at": None,
            "override": None,
        },
        "unsubscribe_token": "review-secret-token",
    }
    lead.update(overrides)
    return lead


def test_owner_review_override_approve_and_reset_lifecycle():
    lead = _owned_lead()
    with db_of(leads=[lead], scrape_jobs=[], audit_events=[]) as db:
        body = server.OwnerReviewRequest(
            action="override",
            owner_name="Manual Owner",
            owner_title="Founder",
            email="manual@example.com",
            phone="509-555-1212",
            linkedin_url="https://linkedin.example/manual",
            evidence="Secretary of State filing",
            evidence_url="https://sos.example/filing",
            confidence="92",
            note="Confirmed by phone",
            reviewer="Reviewer A",
        )
        result = asyncio.run(server.review_lead_owner("lead-1", body))

        assert result["status"] == "updated"
        assert result["confidence_score"] == 92
        assert result["owner_info"]["owner_name"] == "Manual Owner"
        assert result["owner_info"]["confidence"] == "high"
        assert result["owner_info"]["confidence_score"] == 92
        assert result["owner_info"]["status"] == "found"
        assert result["owner_info"]["origin"] == "manual_override"
        assert result["owner_info"]["source"] == "Manual review"
        assert result["owner_info"]["personal_email"] == "manual@example.com"
        assert result["owner_review"]["status"] == "overridden"
        assert result["owner_review"]["reviewer"] == "Reviewer A"
        assert result["owner_review"]["note"] == "Confirmed by phone"
        assert result["owner_review"]["override"]["owner_name"] == "Manual Owner"
        assert result["owner_review"]["override"]["confidence_score"] == 92
        assert [s["text"] for s in result["evidence_snippets"]] == ["Secretary of State filing"]
        assert "unsubscribe_token" not in json_text(result)
        assert "review-secret-token" not in json_text(result)

        stored = asyncio.run(db.leads.find_one({"id": "lead-1"}, {"_id": 0}))
        assert stored["auto_owner_info"]["owner_name"] == "Auto Owner"
        assert stored["auto_owner_info"]["personal_email"] == "auto@example.com"
        assert stored["owner_info"]["owner_name"] == "Manual Owner"
        assert stored["owner_investigated_at"]
        assert stored["owner_reviewed_at"]
        assert stored["unsubscribe_token"] == "review-secret-token"

        audits = db.audit_events.docs
        assert len(audits) == 1
        assert audits[0]["action"] == "owner.review.overridden"
        assert audits[0]["entity_type"] == "lead"
        assert audits[0]["entity_id"] == "lead-1"
        assert audits[0]["lead_id"] == "lead-1"
        assert audits[0]["job_id"] == "job-1"
        assert audits[0]["details"]["email_masked"] == "m***@example.com"
        assert audits[0]["details"]["confidence_score"] == 92
        assert audits[0]["details"]["has_evidence"] is True
        assert "manual@example.com" not in json_text(audits)
        assert "review-secret-token" not in json_text(audits)

        # Approving a manual override keeps it overridden and preserves the snapshot.
        approved = asyncio.run(
            server.review_lead_owner(
                "lead-1",
                server.OwnerReviewRequest(action="approve", note="Still right", reviewer="Reviewer B"),
            )
        )
        assert approved["owner_review"]["status"] == "overridden"
        assert approved["owner_info"]["owner_name"] == "Manual Owner"
        stored = asyncio.run(db.leads.find_one({"id": "lead-1"}, {"_id": 0}))
        assert stored["auto_owner_info"]["owner_name"] == "Auto Owner"
        assert [{**a} for a in db.audit_events.docs][-1]["action"] == "owner.review.approved"
        assert db.audit_events.docs[-1]["details"]["status"] == "overridden"

        # A second override keeps the original automatic owner as the snapshot.
        second = asyncio.run(
            server.review_lead_owner(
                "lead-1",
                server.OwnerReviewRequest(
                    action="override", owner_name="Second Owner", confidence="72", reviewer="Reviewer C"
                ),
            )
        )
        assert second["owner_info"]["confidence"] == "medium"
        assert second["confidence_score"] == 72
        stored = asyncio.run(db.leads.find_one({"id": "lead-1"}, {"_id": 0}))
        assert stored["auto_owner_info"]["owner_name"] == "Auto Owner"
        assert stored["owner_info"]["owner_name"] == "Second Owner"
        assert "manual@example.com" not in json_text(second)

        # Rejecting restores the automatic owner and clears the override.
        rejected = asyncio.run(
            server.review_lead_owner(
                "lead-1",
                server.OwnerReviewRequest(action="reject", note="Bad lead", reviewer="Reviewer D"),
            )
        )
        assert rejected["owner_review"]["status"] == "rejected"
        assert rejected["owner_review"]["override"] is None
        assert rejected["owner_info"]["owner_name"] == "Auto Owner"
        assert rejected["owner_info"]["origin"] == "owner_lookup"
        stored = asyncio.run(db.leads.find_one({"id": "lead-1"}, {"_id": 0}))
        assert stored["auto_owner_info"]["owner_name"] == "Auto Owner"
        assert stored["owner_review"]["override"] is None

        # Reset restores the automatic owner, clears the snapshot, and clears notes.
        reset = asyncio.run(
            server.review_lead_owner("lead-1", server.OwnerReviewRequest(action="reset"))
        )
        assert reset["owner_review"]["status"] == "unreviewed"
        assert reset["owner_review"]["note"] == ""
        assert reset["owner_review"]["reviewer"] == ""
        assert reset["owner_review"]["reviewed_at"] is None
        assert reset["owner_review"]["override"] is None
        assert reset["owner_info"]["owner_name"] == "Auto Owner"
        stored = asyncio.run(db.leads.find_one({"id": "lead-1"}, {"_id": 0}))
        assert "auto_owner_info" not in stored
        assert "owner_reviewed_at" in stored and stored["owner_reviewed_at"] is None
        actions = [event["action"] for event in db.audit_events.docs]
        assert actions == [
            "owner.review.overridden",
            "owner.review.approved",
            "owner.review.overridden",
            "owner.review.rejected",
            "owner.review.reset",
        ]


def test_owner_review_approve_needs_review_and_manual_only_clear():
    auto_lead = _owned_lead()
    manual_lead = {
        "id": "lead-2",
        "job_id": "job-1",
        "name": "Manual Only Co",
        "owner_info": {
            "owner_name": "Typed Owner",
            "confidence": "high",
            "confidence_score": 90,
            "status": "found",
            "origin": "manual_override",
            "source": "Manual review",
        },
        "owner_review": {
            "status": "overridden",
            "override": {"owner_name": "Typed Owner"},
            "note": "typed",
            "reviewer": "R",
            "reviewed_at": "2026-01-01T00:00:00+00:00",
        },
    }
    with db_of(
        leads=[auto_lead, manual_lead],
        scrape_jobs=[{
            "id": "job-1", "category": "Roofing", "location": "Spokane, WA",
            "owner_status": "completed",
        }],
        audit_events=[],
    ) as db:
        approved = asyncio.run(
            server.review_lead_owner(
                "lead-1",
                server.OwnerReviewRequest(action="approve", note="Looks right", reviewer="  "),
            )
        )
        assert approved["owner_review"]["status"] == "approved"
        assert approved["owner_review"]["reviewer"] == "Manual reviewer"
        assert approved["owner_review"]["override"] is None
        assert approved["confidence_score"] == 70
        assert "auto_owner_info" not in asyncio.run(
            db.leads.find_one({"id": "lead-1"}, {"_id": 0})
        )
        assert db.audit_events.docs[-1]["action"] == "owner.review.approved"
        assert db.audit_events.docs[-1]["details"]["status"] == "approved"
        assert db.audit_events.docs[-1]["details"]["owner_name"] == "Auto Owner"

        flagged = asyncio.run(
            server.review_lead_owner(
                "lead-1", server.OwnerReviewRequest(action="needs_review", note="Call back")
            )
        )
        assert flagged["owner_review"]["status"] == "needs_review"
        assert flagged["owner_review"]["note"] == "Call back"
        assert flagged["owner_info"]["owner_name"] == "Auto Owner"
        assert db.audit_events.docs[-1]["action"] == "owner.review.needs_review"
        # The queue still includes needs_review leads.
        queue = asyncio.run(server.get_review_queue(reason="needs_review"))
        assert [item["id"] for item in queue["items"]] == ["lead-1"]

        rejected = asyncio.run(
            server.review_lead_owner(
                "lead-2", server.OwnerReviewRequest(action="reject", note="Wrong person")
            )
        )
        assert rejected["owner_info"] == {}
        assert rejected["confidence_score"] == 0
        assert rejected["owner_review"]["status"] == "rejected"
        assert "auto_owner_info" not in asyncio.run(
            db.leads.find_one({"id": "lead-2"}, {"_id": 0})
        )

        reset = asyncio.run(
            server.review_lead_owner("lead-2", server.OwnerReviewRequest(action="reset"))
        )
        assert reset["owner_info"] == {}
        assert reset["owner_review"]["status"] == "unreviewed"
        assert "auto_owner_info" not in asyncio.run(
            db.leads.find_one({"id": "lead-2"}, {"_id": 0})
        )


def test_owner_review_route_validation_and_missing_lead():
    lead = {
        "id": "no-owner",
        "job_id": "job-1",
        "name": "No Owner Co",
        "owner_info": {},
    }
    with db_of(leads=[lead], audit_events=[]) as db:
        exc = _error(server.review_lead_owner, "missing", server.OwnerReviewRequest(action="approve"))
        assert exc.status_code == 404
        assert exc.detail == "Lead not found"

        exc = _error(server.review_lead_owner, "no-owner", server.OwnerReviewRequest(action="approve"))
        assert exc.status_code == 400
        assert exc.detail == "Cannot approve a lead without an owner name"

        exc = _error(
            server.review_lead_owner,
            "no-owner",
            server.OwnerReviewRequest(action="override", owner_name=""),
        )
        assert exc.status_code == 400
        assert exc.detail == "owner_name is required for a manual override"

        exc = _error(
            server.review_lead_owner,
            "no-owner",
            server.OwnerReviewRequest(action="override", owner_name="Someone", confidence="120"),
        )
        assert exc.status_code == 400
        assert "confidence must be" in exc.detail

        # Failed validation never mutated data or wrote audits.
        assert asyncio.run(db.leads.find_one({"id": "no-owner"}, {"_id": 0})) == lead
        assert db.audit_events.docs == []
        with pytest.raises(ValidationError):
            server.OwnerReviewRequest(action="nonsense")

        # Rejecting an automatic lead without a manual override keeps its owner.
        owned = _owned_lead(id="owned")
        asyncio.run(db.leads.insert_one(owned))
        rejected = asyncio.run(
            server.review_lead_owner("owned", server.OwnerReviewRequest(action="reject"))
        )
        assert rejected["owner_info"]["owner_name"] == "Auto Owner"
        assert rejected["owner_review"]["status"] == "rejected"


# ------------------------------------------------------------- review queue


def _queue_fixture():
    jobs = [
        {"id": "j1", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed"},
        {"id": "j2", "category": "Plumbing", "location": "Coeur d'Alene, ID", "owner_status": "failed"},
    ]
    leads = [
        {
            "id": "l1", "job_id": "j1", "name": "Alpha Roofing", "lead_score": 50,
            "owner_info": {"status": "error", "error": "timeout"},
            "owner_review": {"status": "unreviewed"},
            "unsubscribe_token": "queue-secret-token",
        },
        {
            "id": "l8", "job_id": "j1", "name": "Bravo Roofing", "lead_score": 80,
            "owner_info": {"status": "error", "error": "timeout"},
            "owner_review": {"status": "unreviewed"},
        },
        {
            "id": "l2", "job_id": "j1", "name": "Charlie Roofing", "lead_score": 60,
            "owner_info": {"status": "not_found"},
            "owner_review": {"status": "unreviewed"},
        },
        {
            "id": "l7", "job_id": "j2", "name": "Delta Plumbing", "lead_score": 20,
            "owner_investigated_at": "2026-01-01T00:00:00+00:00",
            "owner_review": {"status": "unreviewed"},
        },
        {
            "id": "l9", "job_id": "j1", "name": "Echo Roofing", "lead_score": 90,
            "owner_info": {
                "owner_name": "Echo Owner", "status": "found", "confidence": "high",
                "confidence_score": 90, "evidence": "Echo evidence",
            },
            "owner_review": {"status": "needs_review", "note": "Check the name"},
        },
        {
            "id": "l4", "job_id": "j1", "name": "Foxtrot Roofing", "lead_score": 40,
            "owner_info": {"owner_name": "Maybe Owner", "status": "found", "confidence": "low"},
            "owner_review": {"status": "unreviewed"},
        },
        {
            "id": "l3", "job_id": "j1", "name": "Golf Roofing", "lead_score": 70,
            "owner_info": {"owner_name": "Partial Owner", "status": "partial", "confidence": "medium"},
            "owner_review": {"status": "unreviewed"},
        },
        {
            "id": "l5", "job_id": "j1", "name": "Hotel Roofing", "lead_score": 95,
            "owner_info": {"owner_name": "High Owner", "status": "found", "confidence": "high"},
            "owner_review": {"status": "unreviewed"},
        },
        {
            "id": "l6", "job_id": "j1", "name": "India Roofing", "lead_score": 10,
            "owner_info": {"status": "not_found"},
            "owner_review": {"status": "approved", "note": "No owner", "reviewer": "Reviewer R"},
        },
    ]
    return jobs, leads


def test_review_queue_default_sorting_counts_and_token_stripping():
    jobs, leads = _queue_fixture()
    with db_of(leads=leads, scrape_jobs=jobs, audit_events=[]) as db:
        result = asyncio.run(server.get_review_queue())
        assert [item["id"] for item in result["items"]] == [
            "l8", "l1", "l7", "l2", "l9", "l4", "l3",
        ]
        assert result["total"] == 7
        assert result["page"] == 1
        assert result["per_page"] == 50
        assert result["total_pages"] == 1
        assert result["counts"]["total"] == 9
        assert result["counts"]["all"] == 9
        assert result["counts"]["actionable"] == 7
        assert result["counts"]["by_status"] == {
            "unreviewed": 7, "approved": 1, "overridden": 0, "rejected": 0, "needs_review": 1,
            "all": 9,
        }
        assert result["counts"]["by_reason"] == {
            "all": 7, "error": 3, "not_found": 1, "needs_review": 1,
            "low_confidence": 1, "partial": 1, "unreviewed": 6,
        }
        assert result["by_status"] == result["counts"]["by_status"]
        assert result["by_reason"] == result["counts"]["by_reason"]
        assert result["job_id"] is None
        assert result["reason"] == "all"
        assert result["status"] is None
        assert result["include_reviewed"] is False

        by_id = {item["id"]: item for item in result["items"]}
        assert by_id["l1"]["queue_reasons"] == ["error", "unreviewed"]
        assert by_id["l1"]["job"] == {
            "id": "j1", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed",
        }
        # A failed owner lookup on the job is surfaced as an error even when
        # the lead has no owner_info document yet.
        assert by_id["l7"]["queue_reasons"] == ["error", "unreviewed"]
        assert by_id["l7"]["job"]["owner_status"] == "failed"
        assert by_id["l9"]["queue_reasons"] == ["needs_review"]
        assert by_id["l9"]["owner_review_status"] == "needs_review"
        assert by_id["l9"]["evidence_snippets"] == [
            {"text": "Echo evidence", "source": "owner_lookup", "url": ""}
        ]
        assert by_id["l4"]["queue_reasons"] == ["low_confidence", "unreviewed"]
        assert by_id["l4"]["confidence_score"] == 45
        assert by_id["l3"]["queue_reasons"] == ["partial", "unreviewed"]
        assert by_id["l3"]["owner_review"]["status"] == "unreviewed"
        assert by_id["l8"]["owner_review"]["note"] == ""
        assert db.audit_events.docs == []
        text = json_text(result)
        assert "queue-secret-token" not in text
        assert "unsubscribe_token" not in text


def test_review_queue_job_scope_filters_and_statuses():
    jobs, leads = _queue_fixture()
    with db_of(leads=leads, scrape_jobs=jobs, audit_events=[]):
        j1 = asyncio.run(server.get_review_queue(job_id="j1"))
        assert [item["id"] for item in j1["items"]] == ["l8", "l1", "l2", "l9", "l4", "l3"]
        assert j1["total"] == 6
        assert j1["counts"]["total"] == 8
        assert j1["counts"]["actionable"] == 6
        assert j1["counts"]["by_reason"] == {
            "all": 6, "error": 2, "not_found": 1, "needs_review": 1,
            "low_confidence": 1, "partial": 1, "unreviewed": 5,
        }
        assert j1["counts"]["by_status"]["unreviewed"] == 6
        assert j1["job_id"] == "j1"

        j2 = asyncio.run(server.get_review_queue(job_id="j2"))
        assert [item["id"] for item in j2["items"]] == ["l7"]
        assert j2["counts"]["total"] == 1

        assert [item["id"] for item in asyncio.run(
            server.get_review_queue(reason="low_confidence")
        )["items"]] == ["l4"]
        assert [item["id"] for item in asyncio.run(
            server.get_review_queue(reason="needs_review")
        )["items"]] == ["l9"]
        assert [item["id"] for item in asyncio.run(
            server.get_review_queue(reason="partial")
        )["items"]] == ["l3"]

        approved = asyncio.run(server.get_review_queue(reason="approved"))
        assert [item["id"] for item in approved["items"]] == ["l6"]
        assert approved["total"] == 1
        assert approved["items"][0]["queue_reasons"] == []
        assert approved["items"][0]["owner_review"]["note"] == "No owner"
        assert approved["items"][0]["owner_review"]["reviewer"] == "Reviewer R"

        unreviewed = asyncio.run(server.get_review_queue(status="unreviewed"))
        assert [item["id"] for item in unreviewed["items"]] == [
            "l8", "l1", "l7", "l2", "l4", "l3",
        ]
        assert unreviewed["total"] == 6

        unreviewed_all = asyncio.run(
            server.get_review_queue(status="unreviewed", include_reviewed=True)
        )
        assert [item["id"] for item in unreviewed_all["items"]] == [
            "l8", "l1", "l7", "l2", "l4", "l3", "l5",
        ]
        assert unreviewed_all["include_reviewed"] is True

        all_items = asyncio.run(server.get_review_queue(include_reviewed=True))
        assert [item["id"] for item in all_items["items"]] == [
            "l8", "l1", "l7", "l2", "l9", "l4", "l3", "l5", "l6",
        ]
        assert all_items["total"] == 9
        assert all_items["items"][-1]["owner_review_status"] == "approved"

        by_reason_and_job = asyncio.run(
            server.get_review_queue(job_id="j1", reason="error", status="unreviewed")
        )
        assert [item["id"] for item in by_reason_and_job["items"]] == ["l8", "l1"]
        assert by_reason_and_job["counts"]["total"] == 8

        paged = asyncio.run(server.get_review_queue(per_page=2, page=2))
        assert [item["id"] for item in paged["items"]] == ["l7", "l2"]
        assert paged["total"] == 7
        assert paged["total_pages"] == 4
        assert [item["id"] for item in asyncio.run(
            server.get_review_queue(per_page=2, page=4)
        )["items"]] == ["l3"]
        beyond = asyncio.run(server.get_review_queue(per_page=2, page=5))
        assert beyond["items"] == []
        assert beyond["total"] == 7
        assert beyond["total_pages"] == 4

        assert _error(server.get_review_queue, job_id="missing-job").status_code == 404
        assert _error(server.get_review_queue, page=0).status_code == 400
        assert _error(server.get_review_queue, per_page=0).status_code == 400
        assert _error(server.get_review_queue, per_page=201).status_code == 400
        assert _error(server.get_review_queue, reason="bogus").status_code == 400
        assert _error(server.get_review_queue, status="bogus").status_code == 400


# ------------------------------------------------------- duplicates and merge


def _duplicate_fixture():
    jobs = [
        {"id": "job-1", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed"},
        {"id": "job-2", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed"},
        {"id": "job-3", "category": "Gutters", "location": "Coeur d'Alene, ID", "owner_status": "completed"},
        {"id": "job-4", "category": "Gutters", "location": "Coeur d'Alene, ID", "owner_status": "completed"},
    ]
    leads = [
        {
            "id": "a1", "job_id": "job-1", "name": "Acme Roofing",
            "address": "123 Main St, Spokane, WA 99201", "phone": "(509) 555-0101",
            "owner_info": {"owner_name": "Old Owner", "status": "found", "confidence": "low"},
            "owner_review": {"status": "unreviewed"},
            "created_at": "2026-01-01T00:00:00+00:00", "unsubscribe_token": "dup-secret-token",
        },
        {
            "id": "a2", "job_id": "job-2", "name": "Acme Roofing",
            "address": "123 Main St, Spokane, WA 99201", "phone": "509-555-0101",
            "email": "owner@acme.example",
            "owner_info": {"owner_name": "Right Owner", "status": "found", "confidence": "high"},
            "owner_review": {"status": "approved"},
            "created_at": "2026-01-02T00:00:00+00:00",
        },
        {
            "id": "b1", "job_id": "job-1", "name": "Bravo Plumbing",
            "address": "2 Oak Ave, Spokane, WA 99202", "phone": "(509) 555-0102",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
        {
            "id": "b2", "job_id": "job-2", "name": "Bravo Plumbing LLC",
            "address": "2 Oak Ave, Spokane, WA 99202", "phone": "509.555.0102",
            "created_at": "2026-01-03T00:00:00+00:00",
        },
        {
            "id": "d1", "job_id": "job-1", "name": "Delta Dental",
            "address": "4 Pine St, Spokane, WA 99204",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
        {
            "id": "d2", "job_id": "job-2", "name": "Delta Dental",
            "address": "4 Pine St, Spokane, WA 99204",
            "created_at": "2026-01-02T00:00:00+00:00",
        },
        {
            "id": "e1", "job_id": "job-1", "name": "Echo Roofing",
            "address": "5 Birch St, Spokane, WA 99205", "phone": "509-555-0105",
        },
        {
            "id": "e2", "job_id": "job-1", "name": "Echo Roofing",
            "address": "5 Birch St, Spokane, WA 99205", "phone": "(509) 555-0105",
        },
        {"id": "c1", "job_id": "job-1", "name": "Solo Company", "address": "9 Solo Rd, Spokane, WA 99209"},
        {
            "id": "f1", "job_id": "job-3", "name": "Foxtrot Gutters",
            "address": "6 Elm St, Coeur d'Alene, ID 83814", "phone": "509-555-8888",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
        {
            "id": "f2", "job_id": "job-4", "name": "Foxtrot Gutters",
            "address": "7 Elm St, Coeur d'Alene, ID 83814", "phone": "(509) 555-8888",
            "created_at": "2026-01-02T00:00:00+00:00",
        },
    ]
    return jobs, leads


def test_duplicate_components_detect_transitive_shared_identity():
    leads = [
        {"id": "z", "phone": "(509) 555-0300"},
        {"id": "y", "phone": "509-555-0300"},
        {"id": "x", "phone": "509.555.0300"},
        {"id": "w", "name": "Same Name LLC", "address": "10 Long Address Street, Spokane, WA"},
        {"id": "v", "name": "Same Name LLC", "address": "10 Long Address Street, Spokane, WA"},
        {"id": "u", "name": "Same Name LLC", "address": "Other Address Street, Spokane, WA"},
    ]
    components = server._duplicate_components(leads)
    by_ids = {tuple(c["lead_ids"]): c for c in components}
    assert ("x", "y", "z") in by_ids
    assert by_ids[("x", "y", "z")]["shared_phones"] == ["(509) 555-0300"]
    assert by_ids[("x", "y", "z")]["match_reasons"] == ["shared phone"]
    assert ("v", "w") in by_ids
    assert by_ids[("v", "w")]["shared_name_addresses"] == [
        "Same Name LLC | 10 Long Address Street, Spokane, WA"
    ]
    assert by_ids[("v", "w")]["match_reasons"] == ["shared name + address"]
    assert ("u",) in by_ids
    assert len(components) == 3

    # Phone matching must ignore too-short values and non-phone noise.
    weak = server._duplicate_components([
        {"id": "p1", "phone": "12345"}, {"id": "p2", "phone": "12345"},
        {"id": "p3", "name": "Short", "address": "Short"},
        {"id": "p4", "name": "Short", "address": "Short"},
    ])
    assert sorted(tuple(c["lead_ids"]) for c in weak) == [("p1",), ("p2",), ("p3",), ("p4",)]


def test_list_duplicate_groups_ranks_primaries_and_hides_tokens():
    jobs, leads = _duplicate_fixture()
    with db_of(leads=leads, scrape_jobs=jobs, audit_events=[]):
        result = asyncio.run(server.list_duplicate_groups())
        groups = result["groups"]
        assert result["total_groups"] == 4
        assert result["total_duplicate_leads"] == 8
        assert result["scanned_leads"] == 11
        assert result["limit"] == 100
        assert result["job_id"] is None
        assert [g["recommended_primary_id"] for g in groups] == ["a2", "b1", "d1", "f1"]
        assert [g["recommended_primary_name"] for g in groups] == [
            "Acme Roofing", "Bravo Plumbing", "Delta Dental", "Foxtrot Gutters",
        ]
        assert [g["lead_ids"] for g in groups] == [
            ["a2", "a1"], ["b1", "b2"], ["d1", "d2"], ["f1", "f2"],
        ]
        assert all(len(group["leads"]) == 2 for group in groups)
        assert all(len(group["jobs"]) == 2 for group in groups)
        assert len({group["id"] for group in groups}) == 4

        acme, bravo, delta, foxtrot = groups
        assert acme["match_reasons"] == ["shared phone", "shared name + address"]
        assert acme["shared_phones"] == ["(509) 555-0101"]
        assert acme["shared_name_addresses"] == [
            "Acme Roofing | 123 Main St, Spokane, WA 99201"
        ]
        assert [lead["id"] for lead in acme["leads"]] == ["a2", "a1"]
        assert acme["jobs"] == [
            {"id": "job-1", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed"},
            {"id": "job-2", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed"},
        ]
        assert bravo["match_reasons"] == ["shared phone"]
        assert bravo["shared_phones"] == ["(509) 555-0102"]
        assert bravo["shared_name_addresses"] == []
        assert delta["match_reasons"] == ["shared name + address"]
        assert delta["shared_phones"] == []
        assert foxtrot["match_reasons"] == ["shared phone"]
        assert foxtrot["shared_phones"] == ["509-555-8888"]

        group_ids = {lead_id for group in groups for lead_id in group["lead_ids"]}
        assert group_ids == {"a1", "a2", "b1", "b2", "d1", "d2", "f1", "f2"}
        assert "e1" not in group_ids and "e2" not in group_ids and "c1" not in group_ids
        assert set(result["jobs"]) == {"job-1", "job-2", "job-3", "job-4"}
        text = json_text(result)
        assert "dup-secret-token" not in text
        assert "unsubscribe_token" not in text

        j1 = asyncio.run(server.list_duplicate_groups(job_id="job-1"))
        assert [g["recommended_primary_id"] for g in j1["groups"]] == ["a2", "b1", "d1"]
        assert j1["total_groups"] == 3
        assert j1["total_duplicate_leads"] == 6
        assert j1["scanned_leads"] == 11
        assert j1["job_id"] == "job-1"
        assert set(j1["jobs"]) == {"job-1", "job-2", "job-3", "job-4"}

        j3 = asyncio.run(server.list_duplicate_groups(job_id="job-3"))
        assert [g["recommended_primary_id"] for g in j3["groups"]] == ["f1"]
        assert j3["total_duplicate_leads"] == 2

        missing = asyncio.run(server.list_duplicate_groups(job_id="job-missing"))
        assert missing["groups"] == []
        assert missing["total_groups"] == 0
        assert missing["total_duplicate_leads"] == 0

        limited = asyncio.run(server.list_duplicate_groups(limit=2))
        assert [g["recommended_primary_id"] for g in limited["groups"]] == ["a2", "b1"]
        assert limited["total_groups"] == 4
        assert limited["total_duplicate_leads"] == 8
        assert limited["limit"] == 2

        assert _error(server.list_duplicate_groups, limit=0).status_code == 400
        assert _error(server.list_duplicate_groups, limit=501).status_code == 400


def _merge_fixture():
    primary = {
        "_id": "oid-p1",
        "id": "p1",
        "job_id": "job-1",
        "name": "Prime Roofing",
        "address": "10 Main St, Spokane, WA 99201",
        "phone": "(509) 555-0200",
        "website": "",
        "email": "",
        "rating": None,
        "review_count": None,
        "pipeline_status": "contacted",
        "pipeline_notes": "Called client",
        "owner_info": {
            "owner_name": "Manual Owner",
            "owner_title": "Owner",
            "confidence": "high",
            "confidence_score": 90,
            "origin": "manual_override",
            "status": "found",
            "evidence": "License lookup",
        },
        "owner_review": {
            "status": "overridden",
            "note": "Verified",
            "reviewer": "Alex",
            "reviewed_at": "2026-01-05T00:00:00+00:00",
            "override": {"owner_name": "Manual Owner", "confidence": "high", "confidence_score": 90},
        },
        "auto_owner_info": {"owner_name": "Old Auto", "confidence": "low"},
        "email_tracking": {"id": "trk-p1", "lead_id": "p1", "status": "sent"},
        "unsubscribe_token": "primary-token-secret",
        "unsubscribe_token_created_at": "2026-01-01T00:00:00+00:00",
        "created_at": "2026-01-01T00:00:00+00:00",
        "lead_score": 30,
    }
    duplicate = {
        "_id": "oid-p2",
        "id": "p2",
        "job_id": "job-2",
        "name": "Prime Roofing",
        "address": "10 Main St, Spokane, WA 99201",
        "phone": "509-555-0200",
        "website": "https://prime.example",
        "email": "merged@example.com",
        "email_status": "found",
        "rating": 4.8,
        "review_count": 42,
        "reviews": [{"rating": 5, "text": "Great work", "author": "Pat", "source": "Google Places"}],
        "review_analysis": {"status": "completed", "total_reviews": 42, "pain_points": ["unreachable"]},
        "reviews_source": "Google Places",
        "reviews_synced_at": "2026-01-02T00:00:00+00:00",
        "reviews_synced_count": 1,
        "reviews_provider": "Google Places",
        "pipeline_status": "contacted",
        "pipeline_notes": "Email opened",
        "owner_info": {"owner_name": "Dup Owner", "status": "found", "confidence": "high", "confidence_score": 90},
        "owner_review": {"status": "approved"},
        "email_tracking": {"_id": "oid-trk-p2", "id": "trk-p2", "lead_id": "p2", "status": "opened"},
        "outreach_email_id": "email-p2",
        "outreach_history": [
            {"email_id": "email-p1", "sent_at": "2026-01-02T00:00:00+00:00", "subject": "Hello"},
            {"email_id": "email-p2", "sent_at": "2026-01-03T00:00:00+00:00", "subject": "Follow up"},
        ],
        "created_at": "2026-01-02T00:00:00+00:00",
        "lead_score": 77,
    }
    jobs = [
        {"id": "job-1", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed"},
        {"id": "job-2", "category": "Roofing", "location": "Spokane, WA", "owner_status": "completed"},
    ]
    tracking = [
        {"_id": "oid-trk-p2", "id": "trk-p2", "lead_id": "p2", "status": "opened"},
        {"_id": "oid-trk-x", "id": "trk-x", "lead_id": "other", "status": "sent"},
    ]
    events = [
        {"_id": "oid-ev-p2", "id": "ev-p2", "lead_id": "p2", "type": "opened"},
        {"_id": "oid-ev-x", "id": "ev-x", "lead_id": "other", "type": "clicked"},
    ]
    tokens = [
        {"_id": "oid-tok-p2", "token": "tok-p2", "lead_id": "p2"},
        {"_id": "oid-tok-x", "token": "tok-x", "lead_id": "other"},
    ]
    return primary, duplicate, jobs, tracking, events, tokens


def test_resolve_duplicates_dry_run_previews_without_writing():
    primary, duplicate, jobs, tracking, events, tokens = _merge_fixture()
    with db_of(
        leads=[primary, duplicate], scrape_jobs=jobs,
        email_tracking=tracking, email_events=events,
        unsubscribe_tokens=tokens, audit_events=[],
    ) as db:
        # The cross-job scanner recommends the richer duplicate, but the merge
        # target is explicitly chosen by the caller.
        listed = asyncio.run(server.list_duplicate_groups())
        assert listed["total_groups"] == 1
        assert listed["groups"][0]["recommended_primary_id"] == "p2"

        body = server.DuplicateResolveRequest(
            groups=[server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=["p2"])],
            dry_run=True,
        )
        result = asyncio.run(server.resolve_duplicate_groups(body))
        assert result["status"] == "preview"
        assert result["dry_run"] is True
        assert result["merged_count"] == 0
        assert result["would_merge_count"] == 1
        assert len(result["groups"]) == 1
        group_result = result["groups"][0]
        assert group_result["primary_lead_id"] == "p1"
        assert group_result["duplicate_lead_ids"] == ["p2"]
        preview = group_result["preview"]
        assert result["primary"] == preview
        assert preview["id"] == "p1"
        assert preview["email"] == "merged@example.com"
        assert preview["email_status"] == "found"
        assert preview["website"] == "https://prime.example"
        assert preview["rating"] == 4.8
        assert preview["review_count"] == 42
        assert preview["reviews_provider"] == "Google Places"
        assert preview["review_analysis"]["total_reviews"] == 42
        assert preview["owner_info"]["owner_name"] == "Manual Owner"
        assert preview["owner_review"]["status"] == "overridden"
        assert preview["auto_owner_info"]["owner_name"] == "Old Auto"
        assert preview["pipeline_status"] == "contacted"
        assert preview["email_tracking"]["status"] == "opened"
        assert preview["outreach_email_id"] == "email-p2"
        assert [entry["email_id"] for entry in preview["outreach_history"]] == [
            "email-p1", "email-p2",
        ]
        assert preview["merged_from"] == ["p2"]
        for note in ("Called client", "Email opened"):
            assert note in preview["pipeline_notes"]
        assert preview["lead_score"] >= 0
        assert "unsubscribe_token" not in json_text(result)
        assert "primary-token-secret" not in json_text(result)
        changed = group_result["fields_changed"]
        for field in (
            "email", "website", "rating", "review_count", "review_analysis",
            "email_tracking", "outreach_history", "merged_from", "pipeline_notes",
        ):
            assert field in changed
        assert "owner_info" not in changed
        assert "pipeline_status" not in changed
        assert "unsubscribe_token" not in changed

        # Nothing was persisted.
        stored_p1 = asyncio.run(db.leads.find_one({"id": "p1"}, {"_id": 0}))
        stored_p2 = asyncio.run(db.leads.find_one({"id": "p2"}, {"_id": 0}))
        assert stored_p1["email"] == ""
        assert stored_p1["owner_info"]["owner_name"] == "Manual Owner"
        assert stored_p2["id"] == "p2"
        assert db.audit_events.docs == []
        assert asyncio.run(db.email_tracking.count_documents({"lead_id": "p2"})) == 1


def test_resolve_duplicates_merges_fields_tracking_and_audits():
    primary, duplicate, jobs, tracking, events, tokens = _merge_fixture()
    with db_of(
        leads=[primary, duplicate], scrape_jobs=jobs,
        email_tracking=tracking, email_events=events,
        unsubscribe_tokens=tokens, audit_events=[],
    ) as db:
        body = server.DuplicateResolveRequest(
            groups=[server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=["p2"])],
            dry_run=False,
        )
        result = asyncio.run(server.resolve_duplicate_groups(body))
        assert result["status"] == "merged"
        assert result["dry_run"] is False
        assert result["merged_count"] == 1
        assert result["primary"]["id"] == "p1"
        assert result["primary"]["email"] == "merged@example.com"
        assert result["primary"]["merged_from"] == ["p2"]
        assert "unsubscribe_token" not in json_text(result)

        stored = asyncio.run(db.leads.find_one({"id": "p1"}, {"_id": 0}))
        assert stored["email"] == "merged@example.com"
        assert stored["website"] == "https://prime.example"
        assert stored["rating"] == 4.8 and stored["review_count"] == 42
        assert stored["review_analysis"]["total_reviews"] == 42
        assert stored["owner_info"]["owner_name"] == "Manual Owner"
        assert stored["owner_review"]["status"] == "overridden"
        assert stored["owner_review"]["note"] == "Verified"
        assert stored["auto_owner_info"]["owner_name"] == "Old Auto"
        assert stored["email_tracking"]["status"] == "opened"
        assert stored["outreach_email_id"] == "email-p2"
        assert [entry["email_id"] for entry in stored["outreach_history"]] == [
            "email-p1", "email-p2",
        ]
        assert stored["merged_from"] == ["p2"]
        assert stored["unsubscribe_token"] == "primary-token-secret"
        assert stored["pipeline_status"] == "contacted"
        assert "Called client" in stored["pipeline_notes"]
        assert "Email opened" in stored["pipeline_notes"]
        assert stored["updated_at"]
        assert asyncio.run(db.leads.find_one({"id": "p2"})) is None
        assert asyncio.run(db.leads.count_documents({})) == 1

        # Related records now point at the surviving primary; unrelated ones stay.
        assert asyncio.run(db.email_tracking.find_one({"_id": "oid-trk-p2"}))["lead_id"] == "p1"
        assert asyncio.run(db.email_tracking.find_one({"_id": "oid-trk-x"}))["lead_id"] == "other"
        assert asyncio.run(db.email_events.find_one({"_id": "oid-ev-p2"}))["lead_id"] == "p1"
        assert asyncio.run(db.email_events.find_one({"_id": "oid-ev-x"}))["lead_id"] == "other"
        assert asyncio.run(db.unsubscribe_tokens.find_one({"_id": "oid-tok-p2"}))["lead_id"] == "p1"
        assert asyncio.run(db.unsubscribe_tokens.find_one({"_id": "oid-tok-x"}))["lead_id"] == "other"

        events_list = db.audit_events.docs
        assert [event["action"] for event in events_list] == ["lead.merged", "duplicates.resolved"]
        merged_event, resolved_event = events_list
        assert merged_event["entity_type"] == "lead"
        assert merged_event["entity_id"] == "p1"
        assert merged_event["lead_id"] == "p1"
        assert merged_event["job_id"] == "job-1"
        assert merged_event["details"]["primary_lead_id"] == "p1"
        assert merged_event["details"]["duplicate_lead_id"] == "p2"
        assert merged_event["details"]["duplicate_job_id"] == "job-2"
        assert "email" in merged_event["details"]["fields_changed"]
        assert resolved_event["details"]["duplicate_lead_ids"] == ["p2"]
        assert resolved_event["details"]["duplicate_count"] == 1
        audit_text = json_text(events_list)
        assert "merged@example.com" not in audit_text
        assert "primary-token-secret" not in audit_text
        assert "tok-p2" not in audit_text

        after = asyncio.run(server.list_duplicate_groups())
        assert after["groups"] == []
        assert after["total_groups"] == 0
        assert after["total_duplicate_leads"] == 0
        assert after["scanned_leads"] == 1


def test_resolve_duplicates_validation_rejects_without_writing():
    leads = [
        {"_id": "oid-1", "id": "p1", "job_id": "job-1", "name": "One", "phone": "509-555-0401"},
        {"_id": "oid-2", "id": "p2", "job_id": "job-2", "name": "One", "phone": "509-555-0401"},
        {"_id": "oid-3", "id": "p3", "job_id": "job-3", "name": "Different Co", "phone": "509-555-0403", "email": "keep@example.com"},
        {"_id": "oid-4", "id": "p4", "job_id": "job-4", "name": "Other Co", "phone": "509-555-0404"},
    ]
    with db_of(leads=leads, scrape_jobs=[], audit_events=[]) as db:
        before = json_text(db.leads.docs)

        exc = _error(
            server.resolve_duplicate_groups,
            server.DuplicateResolveRequest(groups=[
                server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=["p1"])
            ]),
        )
        assert exc.status_code == 400
        assert "primary and a duplicate" in exc.detail

        exc = _error(
            server.resolve_duplicate_groups,
            server.DuplicateResolveRequest(groups=[
                server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=["p2"]),
                server.DuplicateResolutionGroup(primary_lead_id="p2", duplicate_lead_ids=["p3"]),
            ]),
        )
        assert exc.status_code == 400
        assert "only once" in exc.detail

        exc = _error(
            server.resolve_duplicate_groups,
            server.DuplicateResolveRequest(groups=[
                server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=["missing-id"])
            ]),
        )
        assert exc.status_code == 404
        assert exc.detail == "Lead not found: missing-id"

        exc = _error(
            server.resolve_duplicate_groups,
            server.DuplicateResolveRequest(groups=[
                server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=["p3"])
            ]),
        )
        assert exc.status_code == 400
        assert exc.detail == "Leads p1 and p3 are not detected as duplicates"

        with pytest.raises(ValidationError):
            server.DuplicateResolveRequest(groups=[])
        with pytest.raises(ValidationError):
            server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=[])
        with pytest.raises(ValidationError):
            server.DuplicateResolutionGroup(primary_lead_id="  ", duplicate_lead_ids=["p2"])
        with pytest.raises(ValidationError):
            server.DuplicateResolveRequest(groups=[
                server.DuplicateResolutionGroup(primary_lead_id="p1", duplicate_lead_ids=[f"d{i}" for i in range(201)])
            ])

        assert json_text(db.leads.docs) == before
        assert db.audit_events.docs == []


# --------------------------------------------------------------- CSV export


async def _run_export(request):
    response = await server.export_leads(request)
    body = await _collect_stream(response)
    return response, body.decode("utf-8")


def _export_rows(csv_text):
    reader = csv.DictReader(io.StringIO(csv_text))
    return reader.fieldnames, list(reader)


def test_export_selected_leads_preserves_order_neutralizes_formulas_and_audits():
    jobs = [
        {"id": "job-1", "category": "Roofing", "location": "Spokane, WA"},
        {"id": "job-2", "category": "Plumbing", "location": "Coeur d'Alene, ID"},
    ]
    leads = [
        {
            "id": "s1", "job_id": "job-1", "name": "Second Selected",
            "address": "10 Main St, Spokane, WA 99201", "phone": "(509) 555-0100",
            "website": "https://s1.example", "email": "s1@example.com",
            "rating": 4.5, "review_count": 12, "lead_score": 80,
            "pipeline_status": "contacted",
            "owner_info": {
                "owner_name": "Sam One", "owner_title": "Owner",
                "confidence": "high", "confidence_score": 90,
                "source": "State license", "evidence": "License #123",
                "evidence_url": "https://license.example/s1",
            },
            "owner_review": {"status": "approved", "note": "Verified by phone", "reviewer": "Alex"},
            "unsubscribe_token": "secret-export-token",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
        {
            "id": "s2", "job_id": "job-2", "name": '=HYPERLINK("http://evil.example")',
            "phone": "+1 509 555 0101", "email": "-danger@example.com",
            "website": "@evil.example", "lead_score": 95, "pipeline_status": "new",
            "unsubscribe_token": "another-secret-token",
            "review_analysis": {
                "pain_points": ["slow_response"],
                "service_opportunities": [{"service": "Answering Service", "quotes": ["Never answered"]}],
            },
        },
    ]
    request = server.LeadExportRequest(
        lead_ids=["s1", "s2", "missing"], all_jobs=True,
    )

    with db_of(leads=leads, scrape_jobs=jobs, audit_events=[]) as db:
        response, text = asyncio.run(_run_export(request))
        fields, rows = _export_rows(text)

        assert fields == server.CSV_EXPORT_FIELDS
        assert len(fields) == 31
        # Selected order wins over score, and unknown IDs are ignored.
        assert [row["name"] for row in rows] == [
            "Second Selected", '\'=HYPERLINK("http://evil.example")',
        ]
        first, second = rows
        assert first["email"] == "s1@example.com"
        assert first["phone"] == "(509) 555-0100"
        assert first["job_id"] == "job-1"
        assert first["job_category"] == "Roofing"
        assert first["job_location"] == "Spokane, WA"
        assert first["owner_name"] == "Sam One"
        assert first["owner_title"] == "Owner"
        assert first["owner_confidence"] == "high"
        assert first["owner_confidence_score"] == "90"
        assert first["owner_source"] == "State license"
        assert first["owner_evidence"] == "License #123"
        assert first["owner_evidence_url"] == "https://license.example/s1"
        assert first["owner_review_status"] == "approved"
        assert first["owner_review_note"] == "Verified by phone"
        assert first["email_opted_out"] == "no"
        assert first["pain_points"] == ""
        assert first["rating"] == "4.5"
        assert first["review_count"] == "12"

        # Cells that a spreadsheet could interpret as formulas are prefixed.
        assert second["name"] == '\'=HYPERLINK("http://evil.example")'
        assert second["phone"] == "'+1 509 555 0101"
        assert second["email"] == "'-danger@example.com"
        assert second["website"] == "'@evil.example"
        assert second["job_category"] == "Plumbing"
        assert second["owner_review_status"] == "unreviewed"
        assert second["owner_confidence_score"] == "0"
        assert second["pain_points"] == "slow_response"
        assert second["service_opportunities"] == "Answering Service"
        assert second["sample_quotes"] == "Never answered"
        assert "secret-export-token" not in text
        assert "unsubscribe_token" not in fields

        assert response.media_type == "text/csv; charset=utf-8"
        assert response.headers["x-export-count"] == "2"
        disposition = response.headers["content-disposition"]
        match = re.fullmatch(
            r'attachment; filename="leads-selected-2-(\d{8}-\d{6})\.csv"; '
            r"filename\*=UTF-8''leads-selected-2-(\d{8}-\d{6})\.csv",
            disposition,
        )
        assert match, disposition
        assert match.group(1) == match.group(2)

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "leads.exported"
        assert audit["entity_type"] == "export"
        assert audit["entity_id"] == f"leads-selected-2-{match.group(1)}"
        assert audit["lead_id"] is None
        assert audit["job_id"] is None
        assert audit["details"] == {
            "count": 2,
            "scope": "selected",
            "selected_count": 2,
            "all_jobs": True,
            "filters": {
                "search": "", "score_filter": "all", "email_filter": "all",
                "site_filter": "all", "status_filter": "all",
            },
            "sort": {"field": "lead_score", "dir": "desc"},
            "filename": f"leads-selected-2-{match.group(1)}.csv",
        }


def _export_leads():
    return [
        {
            "id": "f1", "job_id": "j1", "name": "Alpha Roofing",
            "address": "1 A St, Spokane, WA", "phone": "509-555-0001",
            "email": "alpha@example.com", "website": "https://alpha.example",
            "lead_score": 90, "rating": 4.8, "review_count": 30,
            "pipeline_status": "new", "created_at": "2026-01-01T00:00:00+00:00",
        },
        {
            "id": "f2", "job_id": "j1", "name": "Beta Roofing",
            "address": "2 B St, Spokane, WA", "phone": "509-555-0002",
            "email": "", "website": "", "lead_score": 40, "rating": None,
            "review_count": None, "pipeline_status": "contacted",
            "created_at": "2026-01-02T00:00:00+00:00",
        },
        {
            "id": "f3", "job_id": "j1", "name": "Gamma Roofing",
            "address": "3 C St, Spokane, WA", "phone": "509-555-0003",
            "email": "gamma@example.com", "website": "", "lead_score": 20,
            "rating": 3.1, "review_count": 4, "pipeline_status": "new",
            "created_at": "2026-01-03T00:00:00+00:00",
        },
        {
            "id": "f4", "job_id": "j1", "name": "Delta Roofing",
            "address": "4 D St, Spokane, WA", "phone": "509-555-0004",
            "email": "delta@example.com", "website": "https://delta.example",
            "lead_score": 70, "rating": None, "review_count": None,
            "pipeline_status": "interested", "created_at": "2026-01-04T00:00:00+00:00",
        },
        {
            "id": "z1", "job_id": "j2", "name": "Zeta Roofing",
            "address": "9 Z St, Coeur d'Alene, ID", "phone": "208-555-0009",
            "email": "zeta@example.com", "website": "https://zeta.example",
            "lead_score": 99, "rating": 5, "review_count": 10,
            "pipeline_status": "new", "created_at": "2026-01-05T00:00:00+00:00",
        },
    ]


def test_export_filtered_job_scope_sorts_csv_safe_and_audits_filters():
    jobs = [
        {"id": "j1", "category": "Roofing", "location": "Spokane, WA"},
        {"id": "j2", "category": "Plumbing", "location": "Coeur d'Alene, ID"},
    ]
    request = server.LeadExportRequest(
        job_id="j1", search="roof", score_filter="hot", email_filter="found",
        site_filter="has", sort_field="lead_score", sort_dir="asc",
    )

    with db_of(leads=_export_leads(), scrape_jobs=jobs, audit_events=[]) as db:
        response, text = asyncio.run(_run_export(request))
        _fields, rows = _export_rows(text)

        # Only job j1; hot (>=70), email found, website present; ascending score.
        assert [row["name"] for row in rows] == ["Delta Roofing", "Alpha Roofing"]
        assert [row["lead_score"] for row in rows] == ["70", "90"]
        assert rows[0]["job_category"] == "Roofing"
        assert rows[0]["job_location"] == "Spokane, WA"
        assert response.headers["x-export-count"] == "2"

        disposition = response.headers["content-disposition"]
        match = re.fullmatch(
            r'attachment; filename="Roofing_Spokane_WA-(\d{8}-\d{6})\.csv"; '
            r"filename\*=UTF-8''Roofing_Spokane%2C%20WA-(\d{8}-\d{6})\.csv",
            disposition,
        )
        assert match, disposition
        assert match.group(1) == match.group(2)

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "leads.exported"
        assert audit["entity_type"] == "export"
        assert audit["entity_id"] == f"Roofing_Spokane_WA-{match.group(1)}"
        assert audit["job_id"] == "j1"
        assert audit["lead_id"] is None
        assert audit["details"] == {
            "count": 2,
            "scope": "job",
            "selected_count": None,
            "all_jobs": False,
            "filters": {
                "search": "roof", "score_filter": "hot", "email_filter": "found",
                "site_filter": "has", "status_filter": "all",
            },
            "sort": {"field": "lead_score", "dir": "asc"},
            "filename": f"Roofing_Spokane_WA-{match.group(1)}.csv",
        }


def test_export_all_jobs_name_sort_custom_prefix_and_selected_scopes():
    jobs = [
        {"id": "j1", "category": "Roofing", "location": "Spokane, WA"},
        {"id": "j2", "category": "Plumbing", "location": "Coeur d'Alene, ID"},
    ]
    leads = _export_leads()

    with db_of(leads=leads, scrape_jobs=jobs, audit_events=[]) as db:
        # All jobs, name ascending, default prefix.
        response, text = asyncio.run(
            _run_export(server.LeadExportRequest(sort_field="name", sort_dir="asc"))
        )
        _fields, rows = _export_rows(text)
        assert [row["name"] for row in rows] == [
            "Alpha Roofing", "Beta Roofing", "Delta Roofing", "Gamma Roofing", "Zeta Roofing",
        ]
        assert rows[-1]["job_category"] == "Plumbing"
        assert rows[-1]["job_location"] == "Coeur d'Alene, ID"
        disposition = response.headers["content-disposition"]
        match = re.fullmatch(
            r'attachment; filename="leads-all-jobs-(\d{8}-\d{6})\.csv"; '
            r"filename\*=UTF-8''leads-all-jobs-(\d{8}-\d{6})\.csv",
            disposition,
        )
        assert match, disposition
        audit = db.audit_events.docs[-1]
        assert audit["action"] == "leads.exported"
        assert audit["job_id"] is None
        assert audit["details"]["scope"] == "all_jobs"
        assert audit["details"]["count"] == 5
        assert audit["details"]["all_jobs"] is False
        assert audit["details"]["filters"]["status_filter"] == "all"
        assert audit["details"]["sort"] == {"field": "name", "dir": "asc"}
        assert audit["details"]["filename"] == f"leads-all-jobs-{match.group(1)}.csv"

        # A custom prefix is sanitized by the request model.
        assert server.LeadExportRequest(filename_prefix="  Q1 Report!!  ").filename_prefix == "Q1-Report"
        custom = server.LeadExportRequest(
            sort_field="name", sort_dir="asc", filename_prefix=" Monthly Leads!! ",
        )
        assert custom.filename_prefix == "Monthly-Leads"
        response, _text = asyncio.run(_run_export(custom))
        disposition = response.headers["content-disposition"]
        match = re.fullmatch(
            r'attachment; filename="Monthly-Leads-(\d{8}-\d{6})\.csv"; '
            r"filename\*=UTF-8''Monthly-Leads-(\d{8}-\d{6})\.csv",
            disposition,
        )
        assert match, disposition
        assert db.audit_events.docs[-1]["details"]["filename"] == f"Monthly-Leads-{match.group(1)}.csv"

        # Selected leads scoped to one job: only that job's selected leads export.
        response, text = asyncio.run(
            _run_export(server.LeadExportRequest(
                lead_ids=["z1", "f1", "missing"], job_id="j1",
            ))
        )
        _fields, rows = _export_rows(text)
        assert [row["name"] for row in rows] == ["Alpha Roofing"]
        assert response.headers["x-export-count"] == "1"
        disposition = response.headers["content-disposition"]
        match = re.fullmatch(
            r'attachment; filename="leads-selected-1-(\d{8}-\d{6})\.csv"; '
            r"filename\*=UTF-8''leads-selected-1-(\d{8}-\d{6})\.csv",
            disposition,
        )
        assert match, disposition
        audit = db.audit_events.docs[-1]
        assert audit["job_id"] == "j1"
        assert audit["details"]["scope"] == "selected_job"
        assert audit["details"]["all_jobs"] is False
        assert audit["details"]["selected_count"] == 1

        # Selected across all jobs preserves selection order and ignores job scope.
        response, text = asyncio.run(
            _run_export(server.LeadExportRequest(
                lead_ids=["z1", "f1", "missing"], job_id="j1", all_jobs=True,
            ))
        )
        _fields, rows = _export_rows(text)
        assert [row["name"] for row in rows] == ["Zeta Roofing", "Alpha Roofing"]
        disposition = response.headers["content-disposition"]
        match = re.fullmatch(
            r'attachment; filename="leads-selected-2-(\d{8}-\d{6})\.csv"; '
            r"filename\*=UTF-8''leads-selected-2-(\d{8}-\d{6})\.csv",
            disposition,
        )
        assert match, disposition
        audit = db.audit_events.docs[-1]
        assert audit["job_id"] is None
        assert audit["details"]["scope"] == "selected"
        assert audit["details"]["all_jobs"] is True
        assert audit["details"]["selected_count"] == 2

        # An explicit empty selection never silently falls back to all leads.
        empty = server.LeadExportRequest(lead_ids=[])
        assert empty.lead_ids == []
        exc = _error(server.export_leads, empty)
        assert exc.status_code == 404
        assert exc.detail == "No leads found for export"

        no_match = server.LeadExportRequest(job_id="j1", search="zzzz-not-present")
        exc = _error(server.export_leads, no_match)
        assert exc.status_code == 404
        assert exc.detail == "No leads found for export"

        # The failed exports produced no additional audit events.
        assert len(db.audit_events.docs) == 4
        assert db.leads.docs == leads


def test_export_request_validation_and_prefix_normalization():
    cleaned = server.LeadExportRequest(lead_ids=[" a ", "a", "", "b"])
    assert cleaned.lead_ids == ["a", "b"]
    assert server.LeadExportRequest().filename_prefix == "leadhunter"
    assert server.LeadExportRequest(filename_prefix="").filename_prefix == "leadhunter"
    assert server.LeadExportRequest(filename_prefix="!!!").filename_prefix == "leadhunter"
    assert server.LeadExportRequest(filename_prefix="a" * 60).filename_prefix == "a" * 40

    with pytest.raises(ValidationError):
        server.LeadExportRequest(lead_ids=[f"l{i}" for i in range(5001)])
    with pytest.raises(ValidationError):
        server.LeadExportRequest(score_filter="scorching")
    with pytest.raises(ValidationError):
        server.LeadExportRequest(email_filter="maybe")
    with pytest.raises(ValidationError):
        server.LeadExportRequest(site_filter="yes")
    with pytest.raises(ValidationError):
        server.LeadExportRequest(status_filter="pending")
    with pytest.raises(ValidationError):
        server.LeadExportRequest(sort_field="phone")
    with pytest.raises(ValidationError):
        server.LeadExportRequest(sort_dir="sideways")


def test_export_filter_matrix_score_email_site_status_and_null_ordering():
    leads = _export_leads()
    jobs = [
        {"id": "j1", "category": "Roofing", "location": "Spokane, WA"},
        {"id": "j2", "category": "Plumbing", "location": "Coeur d'Alene, ID"},
    ]

    with db_of(leads=leads, scrape_jobs=jobs, audit_events=[]) as db:
        def names(**kwargs):
            _response, text = asyncio.run(_run_export(server.LeadExportRequest(**kwargs)))
            return [row["name"] for row in _export_rows(text)[1]]

        # Cold: score below 40.
        assert names(score_filter="cold", sort_field="name", sort_dir="asc") == ["Gamma Roofing"]
        # Warm: 40 <= score < 70.
        assert names(score_filter="warm", sort_field="name", sort_dir="asc") == ["Beta Roofing"]
        # Hot: score >= 70.
        assert names(score_filter="hot", sort_field="name", sort_dir="asc") == [
            "Alpha Roofing", "Delta Roofing", "Zeta Roofing",
        ]
        # Missing email / missing website.
        assert names(email_filter="missing", sort_field="name", sort_dir="asc") == ["Beta Roofing"]
        assert names(site_filter="none", sort_field="name", sort_dir="asc") == [
            "Beta Roofing", "Gamma Roofing",
        ]
        # Pipeline status.
        assert names(status_filter="new", sort_field="name", sort_dir="asc") == [
            "Alpha Roofing", "Gamma Roofing", "Zeta Roofing",
        ]
        # Search spans name, address, phone, email, and website.
        assert names(search="208-555-0009", sort_field="name", sort_dir="asc") == ["Zeta Roofing"]
        assert names(search="DELTA.EXAMPLE", sort_field="name", sort_dir="asc") == ["Delta Roofing"]
        assert names(search="4 d st", sort_field="name", sort_dir="asc") == ["Delta Roofing"]

        # Numeric descending sort puts null ratings last, ordered by ID.
        assert names(sort_field="rating", sort_dir="desc") == [
            "Zeta Roofing", "Alpha Roofing", "Gamma Roofing", "Beta Roofing", "Delta Roofing",
        ]
        # Numeric ascending sort also puts nulls last.
        assert names(sort_field="rating", sort_dir="asc") == [
            "Gamma Roofing", "Alpha Roofing", "Zeta Roofing", "Beta Roofing", "Delta Roofing",
        ]
        # Default score descending order.
        assert names() == [
            "Zeta Roofing", "Alpha Roofing", "Delta Roofing", "Beta Roofing", "Gamma Roofing",
        ]
        # All values are strings, including numeric columns for spreadsheets.
        _response, text = asyncio.run(
            _run_export(server.LeadExportRequest(sort_field="name", sort_dir="asc"))
        )
        rows = _export_rows(text)[1]
        assert rows[0]["rating"] == "4.8"
        assert rows[0]["lead_score"] == "90"
        assert rows[1]["rating"] == ""
        assert db.audit_events.docs  # exports recorded
        assert db.leads.docs == leads


# ------------------------------------------------------------ cancel / retry


def test_cancel_pending_job_immediately_and_reject_terminal_jobs():
    jobs = [
        {
            "id": "pending-job", "status": "pending", "category": "Roofing",
            "location": "Spokane, WA", "progress": 0, "error_message": None,
        },
        {
            "id": "completed-job", "status": "completed", "category": "Roofing",
            "location": "Spokane, WA", "progress": 100,
        },
    ]
    with db_of(scrape_jobs=jobs, audit_events=[]) as db:
        result = asyncio.run(server.cancel_scrape_job("pending-job"))
        assert result == {
            "status": "cancelled",
            "job_id": "pending-job",
            "cancel_requested": True,
            "owner_cancel_requested": False,
            "mode": "pending",
        }
        updated = asyncio.run(db.scrape_jobs.find_one({"id": "pending-job"}, {"_id": 0}))
        assert updated["status"] == "cancelled"
        assert updated["cancelled_at"]
        assert updated["cancel_requested"] is False
        assert updated["cancel_requested_at"] is None
        assert updated["owner_cancel_requested"] is False
        assert updated["owner_cancel_requested_at"] is None
        assert updated["error_message"] == "Cancelled by user"
        assert updated["failed_stage"] is None
        assert updated["error_log_id"] is None
        assert updated["progress"] == 0

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "job.cancelled"
        assert audit["summary"] == "Pending scrape job cancelled: Roofing in Spokane, WA"
        assert audit["job_id"] == "pending-job"
        assert audit["entity_type"] == "job"
        assert audit["entity_id"] == "pending-job"
        assert audit["details"] == {
            "mode": "pending", "category": "Roofing", "location": "Spokane, WA",
        }

        # Cancelling an already-finished job is a conflict and writes nothing.
        before = json_text(db.scrape_jobs.docs)
        exc = _error(server.cancel_scrape_job, "completed-job")
        assert exc.status_code == 409
        assert exc.detail == "Job is not running"
        assert json_text(db.scrape_jobs.docs) == before
        assert len(db.audit_events.docs) == 1

        exc = _error(server.cancel_scrape_job, "missing-job")
        assert exc.status_code == 404
        assert exc.detail == "Job not found"
        assert len(db.audit_events.docs) == 1


def test_cancel_running_jobs_requests_cooperative_cancellation_by_mode():
    jobs = [
        {"id": "running-job", "status": "scraping", "category": "Roofing", "location": "Spokane, WA"},
        {
            "id": "extract-job", "status": "extracting_emails", "active_task": "extract",
            "category": "Roofing", "location": "Spokane, WA",
        },
        {
            "id": "owner-job", "status": "completed", "owner_status": "running",
            "category": "Roofing", "location": "Spokane, WA",
        },
        {"id": "cancelling-job", "status": "enriching", "cancel_requested": True,
         "category": "Roofing", "location": "Spokane, WA"},
    ]
    with db_of(scrape_jobs=jobs, audit_events=[]) as db:
        result = asyncio.run(server.cancel_scrape_job("running-job"))
        assert result == {
            "status": "cancelling", "job_id": "running-job",
            "cancel_requested": True, "owner_cancel_requested": False, "mode": "scrape",
        }
        doc = asyncio.run(db.scrape_jobs.find_one({"id": "running-job"}, {"_id": 0}))
        assert doc["status"] == "scraping"
        assert doc["cancel_requested"] is True
        assert doc["cancel_requested_at"]
        assert "owner_cancel_requested" not in doc
        audit = db.audit_events.docs[-1]
        assert audit["action"] == "job.cancel_requested"
        assert audit["summary"] == "Cancellation requested for scrape job (scrape)"
        assert audit["job_id"] == "running-job"
        assert audit["details"]["mode"] == "scrape"
        assert audit["details"]["active_task"] is None

        result = asyncio.run(server.cancel_scrape_job("extract-job"))
        assert result["mode"] == "derived"
        assert result["status"] == "cancelling"
        assert result["owner_cancel_requested"] is False
        doc = asyncio.run(db.scrape_jobs.find_one({"id": "extract-job"}, {"_id": 0}))
        assert doc["cancel_requested"] is True
        assert doc["cancel_requested_at"]
        audit = db.audit_events.docs[-1]
        assert audit["action"] == "job.cancel_requested"
        assert audit["details"]["mode"] == "derived"
        assert audit["details"]["active_task"] == "extract"

        result = asyncio.run(server.cancel_scrape_job("owner-job"))
        assert result == {
            "status": "cancelling", "job_id": "owner-job",
            "cancel_requested": True, "owner_cancel_requested": True, "mode": "owner",
        }
        doc = asyncio.run(db.scrape_jobs.find_one({"id": "owner-job"}, {"_id": 0}))
        assert doc["status"] == "completed"
        assert doc["cancel_requested"] is True
        assert doc["cancel_requested_at"]
        assert doc["owner_cancel_requested"] is True
        assert doc["owner_cancel_requested_at"]
        audit = db.audit_events.docs[-1]
        assert audit["action"] == "job.cancel_requested"
        assert audit["details"]["mode"] == "owner"

        # A derived job that is already marked for cancellation can be asked again.
        result = asyncio.run(server.cancel_scrape_job("cancelling-job"))
        assert result["mode"] == "derived"
        assert result["cancel_requested"] is True

        assert [doc["action"] for doc in db.audit_events.docs] == [
            "job.cancel_requested", "job.cancel_requested", "job.cancel_requested",
            "job.cancel_requested",
        ]


def test_retry_job_validation_before_creating_anything():
    jobs = [
        {"id": "error-job", "status": "error", "category": "Roofing", "location": "Spokane, WA"},
        {"id": "cancelled-job", "status": "cancelled", "category": "Roofing", "location": "Spokane, WA"},
        {"id": "completed-job", "status": "completed", "category": "Roofing", "location": "Spokane, WA"},
        {"id": "pending-job", "status": "pending", "category": "Roofing", "location": "Spokane, WA"},
        {
            "id": "active-job", "status": "error", "active_task": "scrape",
            "category": "Roofing", "location": "Spokane, WA",
        },
        {
            "id": "owner-job", "status": "cancelled", "owner_status": "running",
            "category": "Roofing", "location": "Spokane, WA",
        },
    ]
    with db_of(scrape_jobs=jobs, audit_events=[]) as db:
        before = json_text(db.scrape_jobs.docs)
        exc = _error(server.retry_scrape_job, "missing-job", BackgroundTasks())
        assert exc.status_code == 404
        assert exc.detail == "Job not found"

        for job_id in ("completed-job", "pending-job"):
            exc = _error(server.retry_scrape_job, job_id, BackgroundTasks())
            assert exc.status_code == 409
            assert exc.detail == "Only failed or cancelled jobs can be retried"
        for job_id in ("active-job", "owner-job"):
            exc = _error(server.retry_scrape_job, job_id, BackgroundTasks())
            assert exc.status_code == 409
            assert exc.detail == "Job is still running"

        assert json_text(db.scrape_jobs.docs) == before
        assert db.audit_events.docs == []


def test_retry_error_job_copies_parameters_schedules_runner_and_audits(monkeypatch):
    jobs = [
        {
            "id": "err-1", "status": "error", "category": "Roofing",
            "location": "Spokane, WA", "schedule_id": "sched-1",
            "error_message": "boom", "progress": 33,
        },
        {"id": "done-1", "status": "completed", "category": "Roofing", "location": "Spokane, WA"},
    ]
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "")

    with db_of(scrape_jobs=jobs, audit_events=[]) as db:
        tasks = BackgroundTasks()
        new_job = asyncio.run(server.retry_scrape_job("err-1", tasks))

        assert new_job["id"] != "err-1"
        assert len(new_job["id"]) == 36
        assert new_job["category"] == "Roofing"
        assert new_job["location"] == "Spokane, WA"
        assert new_job["status"] == "pending"
        assert new_job["progress"] == 0
        assert new_job["total_leads"] == 0
        assert new_job["emails_found"] == 0
        assert new_job["error_message"] is None
        assert new_job["retried_from_job_id"] == "err-1"
        assert new_job["schedule_id"] == "sched-1"
        assert new_job["cancel_requested"] is False
        assert new_job["cancel_requested_at"] is None
        assert new_job["owner_cancel_requested"] is False
        assert new_job["owner_cancel_requested_at"] is None
        assert new_job["created_at"]
        assert new_job.get("batch") is None
        assert new_job.get("locations") is None

        stored = asyncio.run(db.scrape_jobs.find_one({"id": new_job["id"]}, {"_id": 0}))
        assert stored == new_job
        original = asyncio.run(db.scrape_jobs.find_one({"id": "err-1"}, {"_id": 0}))
        assert original["status"] == "error"
        assert original["retried_as_job_id"] == new_job["id"]
        assert original["last_retried_at"]
        assert original["error_message"] == "boom"

        assert len(tasks.tasks) == 1
        task = tasks.tasks[0]
        assert task.func is server.run_scrape_job
        assert task.args == (new_job["id"], "Roofing", "Spokane, WA")

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "job.retried"
        assert audit["summary"] == "Retried job as a new scrape: Roofing in Spokane, WA"
        assert audit["job_id"] == new_job["id"]
        assert audit["entity_type"] == "job"
        assert audit["entity_id"] == new_job["id"]
        assert audit["details"] == {
            "original_job_id": "err-1",
            "new_job_id": new_job["id"],
            "category": "Roofing",
            "location": "Spokane, WA",
            "batch": False,
        }

        # Only the new job was added and the original received retry markers.
        assert len(db.scrape_jobs.docs) == 3


def test_retry_cancelled_batch_and_google_places_jobs(monkeypatch):
    locations = ["Coeur d'Alene, ID", "Post Falls, ID"]
    jobs = [
        {
            "id": "batch-1", "status": "cancelled", "batch": True,
            "category": "Plumbing", "location": "Coeur d'Alene, ID",
            "locations": locations,
        },
        {
            "id": "batch-lite", "status": "cancelled", "batch": True,
            "category": "Roofing", "location": "Post Falls, ID",
        },
        {
            "id": "google-1", "status": "error", "category": "Roofing",
            "location": "Spokane, WA",
        },
    ]
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "")

    with db_of(scrape_jobs=jobs, audit_events=[]) as db:
        tasks = BackgroundTasks()
        new_batch = asyncio.run(server.retry_scrape_job("batch-1", tasks))
        assert new_batch["batch"] is True
        assert new_batch["locations"] == locations
        assert new_batch["location"] == "Coeur d'Alene, ID"
        assert len(tasks.tasks) == 1
        assert tasks.tasks[0].func is server.run_batch_scrape
        assert tasks.tasks[0].args == (new_batch["id"], "Plumbing", locations)
        audit = db.audit_events.docs[-1]
        assert audit["details"]["batch"] is True

        # A batch flag alone schedules the batch runner even without a list.
        tasks = BackgroundTasks()
        new_lite = asyncio.run(server.retry_scrape_job("batch-lite", tasks))
        assert new_lite["batch"] is True
        assert "locations" not in new_lite
        assert tasks.tasks[0].func is server.run_batch_scrape
        assert tasks.tasks[0].args == (new_lite["id"], "Roofing", ["Post Falls, ID"])

        # With no custom provider, a Google Places key routes single jobs to
        # the Places API runner.
        monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "fake-google-key")
        tasks = BackgroundTasks()
        new_google = asyncio.run(server.retry_scrape_job("google-1", tasks))
        assert new_google["retried_from_job_id"] == "google-1"
        assert "batch" not in new_google
        assert tasks.tasks[0].func is server.run_scrape_job_places_api
        assert tasks.tasks[0].args == (new_google["id"], "Roofing", "Spokane, WA")

        assert [doc["action"] for doc in db.audit_events.docs] == [
            "job.retried", "job.retried", "job.retried",
        ]
        assert len(db.scrape_jobs.docs) == 6


# ------------------------------------------------------- outreach opt-out


def test_opt_out_lead_marks_lead_suppresses_address_and_audits():
    lead = {
        "id": "lead-1",
        "job_id": "job-1",
        "name": "Owner One",
        "email": "Owner@Example.com",
        "pipeline_notes": "Called about quote.",
        "email_tracking": {
            "id": "trk-1", "lead_id": "lead-1", "status": "delivered",
            "recipient": "Owner@Example.com",
        },
    }
    with db_of(
        leads=[lead], email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        response = asyncio.run(server.opt_out_lead(
            "lead-1",
            server.LeadOptOutRequest(reason="manual", note="Asked to stop"),
        ))

        assert response == {
            "status": "opted_out",
            "lead_id": "lead-1",
            "reason": "manual",
            "requested_reason": "manual",
            "email_opt_out": True,
            "already_suppressed": False,
            "suppression": {
                "reason": "manual",
                "created": True,
                "already_suppressed": False,
                "email_masked": "O***@Example.com",
            },
        }

        assert len(db.email_suppressions.docs) == 1
        suppression = db.email_suppressions.docs[0]
        assert suppression["email"] == "Owner@Example.com"
        assert suppression["email_lower"] == "owner@example.com"
        assert suppression["reason"] == "manual"
        assert suppression["last_reason"] == "manual"
        assert suppression["lead_id"] == "lead-1"
        assert suppression["job_id"] == "job-1"
        assert suppression["source"] == "manual_opt_out"
        assert suppression["details"] == {"note": "Asked to stop"}
        assert suppression["created_at"] == suppression["updated_at"]
        assert suppression["created_at"] == suppression["last_seen_at"]
        assert isinstance(suppression["id"], str) and len(suppression["id"]) == 36

        updated = asyncio.run(db.leads.find_one({"id": "lead-1"}, {"_id": 0}))
        assert updated["email_opt_out"] is True
        assert updated["email_opt_out_reason"] == "manual"
        assert updated["email_suppressed"] is True
        assert updated["email_suppressed_reason"] == "manual"
        assert updated["email_opt_out_at"]
        assert updated["email_suppressed_at"]
        assert updated["pipeline_notes"] == "Called about quote.\nAsked to stop"
        tracking = updated["email_tracking"]
        assert tracking["status"] == "unsubscribed"
        assert tracking["unsubscribed_at"]
        assert tracking["last_event"] == "unsubscribe"
        assert tracking["recipient"] == "Owner@Example.com"

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "email.opted_out"
        assert audit["summary"] == "O***@Example.com opted out of outreach emails (manual)"
        assert audit["job_id"] == "job-1"
        assert audit["lead_id"] == "lead-1"
        assert audit["entity_type"] == "lead"
        assert audit["entity_id"] == "lead-1"
        assert audit["details"] == {
            "email_masked": "O***@Example.com",
            "reason": "manual",
            "requested_reason": "manual",
            "source": "manual_opt_out",
            "note": "Asked to stop",
            "already_suppressed": False,
        }
        audit_text = json_text(db.audit_events.docs)
        assert "Owner@Example.com" not in audit_text
        assert "owner@example.com" not in audit_text
        assert "Asked to stop" in audit_text  # note is user-entered, not PII-free


def test_opt_out_lead_keeps_stronger_existing_suppression_and_reports_it():
    lead = {"id": "lead-2", "job_id": "job-2", "email": "person@example.com"}
    existing = {
        "id": "sup-1",
        "email": "person@example.com",
        "email_lower": "person@example.com",
        "reason": "unsubscribed",
        "last_reason": "unsubscribed",
        "source": "link",
        "lead_id": "lead-2",
        "job_id": "job-2",
        "details": {"channel": "email", "source": "link"},
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "last_seen_at": "2026-01-01T00:00:00+00:00",
    }
    with db_of(
        leads=[lead], email_suppressions=[existing], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        response = asyncio.run(server.opt_out_lead(
            "lead-2", server.LeadOptOutRequest(reason="manual"),
        ))
        assert response["reason"] == "unsubscribed"
        assert response["requested_reason"] == "manual"
        assert response["already_suppressed"] is True
        assert response["email_opt_out"] is True
        assert response["suppression"] == {
            "reason": "unsubscribed",
            "created": False,
            "already_suppressed": True,
            "email_masked": "p***@example.com",
        }

        assert len(db.email_suppressions.docs) == 1
        suppression = db.email_suppressions.docs[0]
        assert suppression["reason"] == "unsubscribed"
        assert suppression["last_reason"] == "manual"
        assert suppression["source"] == "link"
        assert suppression["details"] == {"channel": "email", "source": "link"}
        assert suppression["created_at"] == "2026-01-01T00:00:00+00:00"
        assert suppression["updated_at"] != "2026-01-01T00:00:00+00:00"
        assert suppression["last_seen_at"] != "2026-01-01T00:00:00+00:00"

        updated = asyncio.run(db.leads.find_one({"id": "lead-2"}, {"_id": 0}))
        assert updated["email_opt_out"] is True
        assert updated["email_opt_out_reason"] == "manual"
        assert updated["email_suppressed"] is True
        assert updated["email_suppressed_reason"] == "manual"
        assert "Manually marked as email opt-out" in updated["pipeline_notes"]

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "email.opted_out"
        assert audit["summary"] == "p***@example.com opted out of outreach emails (unsubscribed)"
        assert audit["details"] == {
            "email_masked": "p***@example.com",
            "reason": "unsubscribed",
            "requested_reason": "manual",
            "source": "manual_opt_out",
            "note": "",
            "already_suppressed": True,
        }


def test_opt_out_lead_rejects_missing_lead_and_missing_email_without_side_effects():
    with db_of(
        leads=[{"id": "lead-x", "job_id": "job-x", "email": "   "}],
        email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        missing = _error(
            server.opt_out_lead, "nope", server.LeadOptOutRequest(reason="manual"),
        )
        assert missing.status_code == 404
        assert missing.detail == "Lead not found"

        no_email = _error(
            server.opt_out_lead, "lead-x", server.LeadOptOutRequest(reason="unsubscribe"),
        )
        assert no_email.status_code == 400
        assert no_email.detail == "This lead has no email address to opt out"

        assert db.email_suppressions.docs == []
        assert db.audit_events.docs == []
        assert db.unsubscribe_tokens.docs == []
        assert db.leads.docs[0].get("email_opt_out") is None

    with pytest.raises(ValidationError):
        server.LeadOptOutRequest(reason="bogus")
    with pytest.raises(ValidationError):
        server.LeadOptOutRequest(note="x" * 501)
    defaulted = server.LeadOptOutRequest()
    assert defaulted.reason == "manual"
    assert defaulted.note == ""


def test_opt_out_lead_falls_back_to_tracking_recipient():
    lead = {
        "id": "lead-3",
        "job_id": "job-3",
        "email": "",
        "email_tracking": {"recipient": "Backup@Example.com", "status": "sent"},
    }
    with db_of(
        leads=[lead], email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        response = asyncio.run(server.opt_out_lead(
            "lead-3", server.LeadOptOutRequest(reason="unsubscribe"),
        ))
        assert response["reason"] == "unsubscribed"
        assert response["requested_reason"] == "unsubscribe"
        assert response["already_suppressed"] is False
        assert response["suppression"] == {
            "reason": "unsubscribed",
            "created": True,
            "already_suppressed": False,
            "email_masked": "B***@Example.com",
        }

        suppression = db.email_suppressions.docs[0]
        assert suppression["email_lower"] == "backup@example.com"
        assert suppression["source"] == "manual_opt_out"
        assert suppression["details"] == {}
        assert suppression["lead_id"] == "lead-3"
        assert suppression["job_id"] == "job-3"

        updated = asyncio.run(db.leads.find_one({"id": "lead-3"}, {"_id": 0}))
        assert updated["email_opt_out"] is True
        assert updated["email_opt_out_reason"] == "unsubscribe"
        assert updated["email_suppressed"] is True
        assert updated["email_suppressed_reason"] == "unsubscribed"
        assert "Unsubscribed from email outreach" in updated["pipeline_notes"]
        assert updated["email_tracking"]["status"] == "unsubscribed"
        assert updated["email_tracking"]["recipient"] == "Backup@Example.com"

        audit = db.audit_events.docs[0]
        assert audit["summary"] == "B***@Example.com opted out of outreach emails (unsubscribed)"
        assert audit["details"]["note"] == ""
        assert audit["details"]["reason"] == "unsubscribed"
        assert audit["details"]["requested_reason"] == "unsubscribe"
        assert "Backup@Example.com" not in json_text(db.audit_events.docs)
        assert "backup@example.com" not in json_text(db.audit_events.docs)


def test_check_outreach_suppression_covers_address_lead_flags_and_tracking():
    suppressions = [{
        "id": "sup", "email": "blocked@example.com",
        "email_lower": "blocked@example.com", "reason": "complained",
    }]
    with db_of(email_suppressions=suppressions, leads=[]) as db:
        check = server.check_outreach_suppression
        run = lambda lead, recipient: asyncio.run(check(lead, recipient))
        assert run({"id": "x"}, "   ") == "A valid recipient email address is required"
        assert run({"id": "x"}, "not-an-email") == "A valid recipient email address is required"
        assert run({"id": "x"}, " Blocked@Example.com ") == (
            "This recipient is suppressed (complained) and cannot be emailed."
        )
        assert run({"id": "x", "email_opt_out": True}, "Blocked@Example.com") == (
            "This recipient is suppressed (complained) and cannot be emailed."
        )

        ok_lead = {"id": "ok", "email": "ok@example.com"}
        assert run(ok_lead, "ok@example.com") is None
        assert run(ok_lead, "other@example.com") is None

        opted = {"id": "o", "email": "opted@example.com", "email_opt_out": True}
        assert run(opted, "opted@example.com") == "This lead has opted out of email outreach."
        assert run(opted, "other@example.com") == "This lead has opted out of email outreach."

        flagged = {
            "id": "f", "email": "flagged@example.com",
            "email_suppressed": True, "email_suppressed_reason": "bounced",
        }
        assert run(flagged, "flagged@example.com") == "This lead's email is marked bounced."
        assert run(flagged, "different@example.com") is None
        flagged_default = {"id": "fd", "email": "fd@example.com", "email_suppressed": True}
        assert run(flagged_default, "fd@example.com") == "This lead's email is marked suppressed."

        tracked = {
            "id": "t", "email": "primary@example.com",
            "email_tracking": {"recipient": "tracked@example.com", "status": "bounced"},
        }
        assert run(tracked, "Tracked@Example.com") == (
            "Previous email to this recipient is marked bounced."
        )
        assert run(tracked, "primary@example.com") is None
        tracked_complained = {
            "id": "tc", "email": "primary@example.com",
            "email_tracking": {"recipient": "tracked2@example.com", "status": "complained"},
        }
        assert run(tracked_complained, "tracked2@example.com") == (
            "Previous email to this recipient is marked complained."
        )
        tracked_flag = {
            "id": "tf", "email": "primary@example.com",
            "email_suppressed": True, "email_suppressed_reason": "complained",
            "email_tracking": {"recipient": "tracked@example.com", "status": "delivered"},
        }
        assert run(tracked_flag, "tracked@example.com") == (
            "This recipient is marked complained."
        )
        tracked_default_flag = {
            "id": "tdf", "email": "primary@example.com",
            "email_suppressed": True,
            "email_tracking": {"recipient": "tracked@example.com", "status": "sent"},
        }
        assert run(tracked_default_flag, "tracked@example.com") == (
            "This recipient is marked suppressed."
        )


def test_send_outreach_email_blocks_suppressed_and_opted_out_before_sending(monkeypatch):
    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test_key")
    leads = [
        {"id": "lead-sup", "job_id": "job-1", "email": "owner@example.com"},
        {
            "id": "lead-opt", "job_id": "job-1", "email": "opted@example.com",
            "email_opt_out": True,
        },
    ]
    suppressions = [{
        "id": "sup-1", "email": "owner@example.com",
        "email_lower": "owner@example.com", "reason": "manual",
    }]
    with db_of(
        leads=leads, email_suppressions=suppressions, unsubscribe_tokens=[],
        audit_events=[], error_logs=[],
    ) as db:
        before = json_text(db.leads.docs)
        blocked = [
            (
                "lead-sup", "Owner@Example.com",
                "This recipient is suppressed (manual) and cannot be emailed.",
            ),
            (
                "lead-opt", "opted@example.com",
                "This lead has opted out of email outreach.",
            ),
        ]
        for lead_id, recipient, expected in blocked:
            request = server.OutreachEmailRequest(
                lead_id=lead_id, recipient_email=recipient,
                subject="Hello", body_html="<p>Hi</p>",
            )
            exc = _error(server.send_outreach_email, lead_id, request)
            assert exc.status_code == 409
            assert exc.detail == expected

        assert json_text(db.leads.docs) == before
        assert db.audit_events.docs == []
        assert db.unsubscribe_tokens.docs == []
        assert db.error_logs.docs == []

        mismatch = server.OutreachEmailRequest(
            lead_id="lead-opt", recipient_email="opted@example.com",
            subject="Hi", body_html="<p>Hi</p>",
        )
        exc = _error(server.send_outreach_email, "lead-sup", mismatch)
        assert exc.status_code == 400
        assert exc.detail == "lead_id in body must match the URL"

        missing = server.OutreachEmailRequest(
            lead_id="missing", recipient_email="x@example.com",
            subject="Hi", body_html="<p>Hi</p>",
        )
        exc = _error(server.send_outreach_email, "missing", missing)
        assert exc.status_code == 404
        assert exc.detail == "Lead not found"

    monkeypatch.setattr(server, "RESEND_API_KEY", "")
    with db_of(
        leads=leads, email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ):
        request = server.OutreachEmailRequest(
            lead_id="lead-opt", recipient_email="opted@example.com",
            subject="Hi", body_html="<p>Hi</p>",
        )
        exc = _error(server.send_outreach_email, "lead-opt", request)
        assert exc.status_code == 400
        assert exc.detail == "Resend API key not configured"


# ------------------------------------------------------- unsubscribe links


def _unsubscribe_fixture():
    return {
        "id": "lead-u",
        "job_id": "job-1",
        "name": "Person One",
        "email": "Person@Example.com",
        "email_tracking": {
            "id": "trk-u", "lead_id": "lead-u", "status": "sent",
            "recipient": "Person@Example.com",
        },
    }


def test_unsubscribe_json_get_confirms_then_is_idempotent_and_audited_once():
    lead = _unsubscribe_fixture()
    with db_of(
        leads=[lead], email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        token = asyncio.run(server.create_unsubscribe_token(lead, "Person@Example.com"))
        assert isinstance(token, str) and len(token) >= 20
        token_doc = asyncio.run(
            db.unsubscribe_tokens.find_one({"token": token}, {"_id": 0})
        )
        assert token_doc["source"] == "outreach"
        assert token_doc["email"] == "Person@Example.com"
        assert token_doc["email_lower"] == "person@example.com"
        assert token_doc["lead_id"] == "lead-u"
        assert token_doc["job_id"] == "job-1"
        assert token_doc["used_at"] is None
        assert token_doc["last_used_at"] is None
        assert token_doc["created_at"]

        pending = asyncio.run(
            server.unsubscribe_landing(token, _request("application/json"))
        )
        assert pending == {
            "valid": True,
            "unsubscribed": False,
            "already_unsubscribed": False,
            "masked_email": "P***@Example.com",
            "lead_id": "lead-u",
            "suppression_reason": None,
            "message": "Confirm unsubscription to stop receiving outreach emails.",
        }
        pending_text = json_text(pending)
        assert token not in pending_text
        assert "Person@Example.com" not in pending_text
        assert "person@example.com" not in pending_text.lower()
        assert db.email_suppressions.docs == []
        assert db.audit_events.docs == []
        unchanged = asyncio.run(db.leads.find_one({"id": "lead-u"}, {"_id": 0}))
        assert unchanged.get("email_opt_out") is None
        assert unchanged["email_tracking"]["status"] == "sent"

        confirmed = asyncio.run(
            server.unsubscribe_landing(
                token, _request("application/json"), confirm=" YES ",
            )
        )
        assert confirmed == {
            "valid": True,
            "status": "unsubscribed",
            "unsubscribed": True,
            "already_unsubscribed": False,
            "masked_email": "P***@Example.com",
            "lead_id": "lead-u",
            "suppression_reason": "unsubscribed",
        }
        assert token not in json_text(confirmed)
        assert "Person@Example.com" not in json_text(confirmed)

        updated = asyncio.run(db.leads.find_one({"id": "lead-u"}, {"_id": 0}))
        assert updated["email_opt_out"] is True
        assert updated["email_opt_out_reason"] == "unsubscribe"
        assert updated["email_suppressed"] is True
        assert updated["email_suppressed_reason"] == "unsubscribed"
        assert updated["email_opt_out_at"]
        assert updated["email_suppressed_at"]
        assert "Unsubscribed from email outreach" in updated["pipeline_notes"]
        tracking = updated["email_tracking"]
        assert tracking["status"] == "unsubscribed"
        assert tracking["unsubscribed_at"]
        assert tracking["last_event"] == "unsubscribe"
        assert tracking["_rev"] == 1
        assert tracking["recipient"] == "Person@Example.com"

        assert len(db.email_suppressions.docs) == 1
        suppression = db.email_suppressions.docs[0]
        assert suppression["email"] == "Person@Example.com"
        assert suppression["email_lower"] == "person@example.com"
        assert suppression["reason"] == "unsubscribed"
        assert suppression["last_reason"] == "unsubscribed"
        assert suppression["lead_id"] == "lead-u"
        assert suppression["job_id"] == "job-1"
        assert suppression["source"] == "link"
        assert suppression["details"] == {"channel": "email", "source": "link"}

        used_token = asyncio.run(
            db.unsubscribe_tokens.find_one({"token": token}, {"_id": 0})
        )
        assert used_token["used_at"]
        assert used_token["last_used_at"]
        assert used_token["used_source"] == "link"
        assert used_token["source"] == "outreach"

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "email.unsubscribed"
        assert audit["summary"] == "Unsubscribed P***@Example.com from outreach emails"
        assert audit["job_id"] == "job-1"
        assert audit["lead_id"] == "lead-u"
        assert audit["entity_type"] == "lead"
        assert audit["entity_id"] == "lead-u"
        assert audit["details"] == {
            "email_masked": "P***@Example.com",
            "reason": "unsubscribed",
            "source": "link",
            "previous_suppression_reason": None,
        }
        audit_text = json_text(db.audit_events.docs)
        assert "Person@Example.com" not in audit_text
        assert "person@example.com" not in audit_text
        assert token not in audit_text

        # Repeating the confirmation via GET or one-click POST changes nothing.
        again = asyncio.run(
            server.unsubscribe_landing(
                token, _request("application/json"), confirm="1",
            )
        )
        assert again == {
            "valid": True,
            "status": "unsubscribed",
            "unsubscribed": True,
            "already_unsubscribed": True,
            "masked_email": "P***@Example.com",
            "lead_id": "lead-u",
            "suppression_reason": "unsubscribed",
        }
        posted = asyncio.run(
            server.unsubscribe_one_click(token, _request("application/json"))
        )
        assert posted == again
        assert len(db.email_suppressions.docs) == 1
        assert len(db.audit_events.docs) == 1
        token_after = asyncio.run(
            db.unsubscribe_tokens.find_one({"token": token}, {"_id": 0})
        )
        assert token_after["used_at"] == used_token["used_at"]
        assert token_after["used_source"] == "link"

        page = asyncio.run(
            server.unsubscribe_landing(token, _request("text/html,application/xhtml+xml"))
        )
        assert isinstance(page, HTMLResponse)
        assert page.status_code == 200
        assert "<title>You are already unsubscribed</title>" in page.body.decode()


def test_unsubscribe_html_confirm_and_one_click_flow():
    lead = {
        "id": "lead-h", "job_id": "job-h", "email": "Html@Example.com",
        "email_tracking": {
            "id": "trk-h", "lead_id": "lead-h", "status": "sent",
            "recipient": "Html@Example.com",
        },
    }
    accept_html = "text/html,application/xhtml+xml"
    with db_of(
        leads=[lead], email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        token = asyncio.run(server.create_unsubscribe_token(lead, "Html@Example.com"))

        pending_response = asyncio.run(
            server.unsubscribe_landing(token, _request(accept_html))
        )
        assert isinstance(pending_response, HTMLResponse)
        assert pending_response.status_code == 200
        pending_page = pending_response.body.decode()
        assert "<title>Unsubscribe from emails</title>" in pending_page
        assert "H***@Example.com" in pending_page
        assert f'action="/api/unsubscribe/{token}"' in pending_page
        assert "Html@Example.com" not in pending_page
        assert "html@example.com" not in pending_page
        assert 'method="post"' in pending_page
        assert "Confirm that" in pending_page
        assert db.email_suppressions.docs == []
        assert db.audit_events.docs == []
        assert asyncio.run(db.leads.find_one({"id": "lead-h"}, {"_id": 0})).get("email_opt_out") is None
        assert asyncio.run(
            db.unsubscribe_tokens.find_one({"token": token}, {"_id": 0})
        )["used_at"] is None

        # An explicit JSON preference keeps responses machine-readable.
        mixed = asyncio.run(
            server.unsubscribe_landing(token, _request("text/html, application/json"))
        )
        assert isinstance(mixed, dict)
        assert mixed["unsubscribed"] is False
        assert mixed["already_unsubscribed"] is False

        # RFC 8058 one-click POST from an HTML browser gets a readable page.
        done = asyncio.run(server.unsubscribe_one_click(token, _request(accept_html)))
        assert isinstance(done, HTMLResponse)
        assert done.status_code == 200
        done_page = done.body.decode()
        assert "<title>You are unsubscribed</title>" in done_page
        assert "H***@Example.com" in done_page
        assert "Html@Example.com" not in done_page
        assert "will no longer receive" in done_page

        updated = asyncio.run(db.leads.find_one({"id": "lead-h"}, {"_id": 0}))
        assert updated["email_opt_out"] is True
        assert updated["email_suppressed"] is True
        assert updated["email_tracking"]["status"] == "unsubscribed"
        suppression = db.email_suppressions.docs[0]
        assert suppression["source"] == "one_click"
        assert suppression["details"] == {"channel": "email", "source": "one_click"}
        used_token = asyncio.run(
            db.unsubscribe_tokens.find_one({"token": token}, {"_id": 0})
        )
        assert used_token["used_source"] == "one_click"
        assert used_token["used_at"]
        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "email.unsubscribed"
        assert audit["details"] == {
            "email_masked": "H***@Example.com",
            "reason": "unsubscribed",
            "source": "one_click",
            "previous_suppression_reason": None,
        }
        audit_text = json_text(db.audit_events.docs)
        assert "Html@Example.com" not in audit_text
        assert "html@example.com" not in audit_text
        assert token not in audit_text

        # Revisiting or re-posting reports "already" without another audit.
        revisit = asyncio.run(server.unsubscribe_landing(token, _request(accept_html)))
        assert isinstance(revisit, HTMLResponse)
        assert revisit.status_code == 200
        assert "<title>You are already unsubscribed</title>" in revisit.body.decode()
        repost = asyncio.run(server.unsubscribe_one_click(token, _request(accept_html)))
        assert isinstance(repost, HTMLResponse)
        assert "<title>You are already unsubscribed</title>" in repost.body.decode()
        json_again = asyncio.run(
            server.unsubscribe_landing(token, _request("application/json"))
        )
        assert json_again["already_unsubscribed"] is True
        assert json_again["unsubscribed"] is True
        assert len(db.audit_events.docs) == 1
        assert len(db.email_suppressions.docs) == 1
        assert asyncio.run(
            db.unsubscribe_tokens.find_one({"token": token}, {"_id": 0})
        )["used_source"] == "one_click"

        # Invalid tokens never confirm or leak anything.
        for bad in ("bogus-token", "x" * 300, ""):
            json_exc = _error(
                server.unsubscribe_landing, bad, _request("application/json"),
            )
            assert json_exc.status_code == 404
            assert json_exc.detail == "Invalid or expired unsubscribe link"

            html_page = asyncio.run(
                server.unsubscribe_landing(bad, _request(accept_html))
            )
            assert isinstance(html_page, HTMLResponse)
            assert html_page.status_code == 404
            html_body = html_page.body.decode()
            assert "<title>Invalid unsubscribe link</title>" in html_body
            assert "Invalid or expired unsubscribe link" in html_body

            post_exc = _error(
                server.unsubscribe_one_click, bad, _request("application/json"),
            )
            assert post_exc.status_code == 404
            assert post_exc.detail == "Invalid or expired unsubscribe link"
            post_page = asyncio.run(
                server.unsubscribe_one_click(bad, _request(accept_html))
            )
            assert isinstance(post_page, HTMLResponse)
            assert post_page.status_code == 404
            assert "<title>Invalid unsubscribe link</title>" in post_page.body.decode()

        # Mixed Accept prefers JSON, so invalid tokens raise rather than render.
        mixed_exc = _error(
            server.unsubscribe_landing, "bogus-token",
            _request("text/html, application/json"),
        )
        assert mixed_exc.status_code == 404
        assert mixed_exc.detail == "Invalid or expired unsubscribe link"
        # A token that is too long is treated as invalid, not queried.
        assert len(db.audit_events.docs) == 1
        assert len(db.email_suppressions.docs) == 1


def test_unsubscribe_works_after_lead_was_deleted_and_audits_masked_address():
    lead = {"id": "lead-d", "job_id": "job-d", "email": "Deleted@Example.com"}
    with db_of(
        leads=[lead], email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        token = asyncio.run(server.create_unsubscribe_token(lead, "Deleted@Example.com"))
        asyncio.run(db.leads.delete_many({"id": "lead-d"}))

        result = asyncio.run(
            server.unsubscribe_one_click(token, _request("application/json"))
        )
        assert result == {
            "valid": True,
            "status": "unsubscribed",
            "unsubscribed": True,
            "already_unsubscribed": False,
            "masked_email": "D***@Example.com",
            "lead_id": None,
            "suppression_reason": "unsubscribed",
        }
        assert len(db.email_suppressions.docs) == 1
        suppression = db.email_suppressions.docs[0]
        assert suppression["email_lower"] == "deleted@example.com"
        assert suppression["lead_id"] is None
        assert suppression["job_id"] == "job-d"
        assert suppression["source"] == "one_click"
        assert suppression["reason"] == "unsubscribed"

        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "email.unsubscribed"
        assert audit["summary"] == "Unsubscribed D***@Example.com from outreach emails"
        assert audit["job_id"] == "job-d"
        assert audit["lead_id"] is None
        assert audit["entity_type"] == "lead"
        assert audit["entity_id"] == "D***@Example.com"
        assert audit["details"]["source"] == "one_click"
        assert audit["details"]["previous_suppression_reason"] is None
        audit_text = json_text(db.audit_events.docs)
        assert "Deleted@Example.com" not in audit_text
        assert "deleted@example.com" not in audit_text
        assert token not in audit_text

        again = asyncio.run(
            server.unsubscribe_one_click(token, _request("application/json"))
        )
        assert again["already_unsubscribed"] is True
        assert again["unsubscribed"] is True
        assert again["lead_id"] is None
        assert len(db.audit_events.docs) == 1
        assert len(db.email_suppressions.docs) == 1


def test_unsubscribe_legacy_lead_token_flow():
    legacy = {
        "id": "lead-l", "job_id": "job-l", "email": "Legacy@Example.com",
        "unsubscribe_token": "legacy-token-123",
    }
    with db_of(
        leads=[legacy], email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        pending = asyncio.run(
            server.unsubscribe_landing("legacy-token-123", _request("application/json"))
        )
        assert pending["valid"] is True
        assert pending["unsubscribed"] is False
        assert pending["already_unsubscribed"] is False
        assert pending["masked_email"] == "L***@Example.com"
        assert pending["lead_id"] == "lead-l"
        assert pending["suppression_reason"] is None
        assert pending["message"] == "Confirm unsubscription to stop receiving outreach emails."
        assert db.unsubscribe_tokens.docs == []
        assert db.email_suppressions.docs == []
        assert db.audit_events.docs == []

        result = asyncio.run(
            server.unsubscribe_landing(
                "legacy-token-123", _request("application/json"), confirm="yes",
            )
        )
        assert result["valid"] is True
        assert result["unsubscribed"] is True
        assert result["already_unsubscribed"] is False
        assert result["lead_id"] == "lead-l"
        assert result["masked_email"] == "L***@Example.com"
        assert result["suppression_reason"] == "unsubscribed"

        token_doc = asyncio.run(
            db.unsubscribe_tokens.find_one(
                {"token": "legacy-token-123"}, {"_id": 0},
            )
        )
        assert token_doc["source"] == "lead"
        assert token_doc["used_source"] == "link"
        assert token_doc["used_at"]
        assert token_doc["last_used_at"]
        assert token_doc["email"] == "Legacy@Example.com"
        assert token_doc["email_lower"] == "legacy@example.com"
        assert token_doc["lead_id"] == "lead-l"
        assert token_doc["job_id"] == "job-l"

        assert db.email_suppressions.docs[0]["source"] == "link"
        assert db.email_suppressions.docs[0]["email_lower"] == "legacy@example.com"
        updated = asyncio.run(db.leads.find_one({"id": "lead-l"}, {"_id": 0}))
        assert updated["email_opt_out"] is True
        assert updated["email_suppressed"] is True
        assert updated["email_opt_out_reason"] == "unsubscribe"
        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["lead_id"] == "lead-l"
        assert audit["entity_id"] == "lead-l"
        assert audit["details"]["source"] == "link"

        second = asyncio.run(
            server.unsubscribe_landing(
                "legacy-token-123", _request("application/json"), confirm="yes",
            )
        )
        assert second["already_unsubscribed"] is True
        assert len(db.audit_events.docs) == 1
        assert len(db.email_suppressions.docs) == 1


def test_unsubscribe_token_reuse_and_rotation_for_stored_lead_token():
    lead = {"id": "lead-t", "job_id": "job-t", "email": "Token@Example.com"}
    with db_of(
        leads=[lead], email_suppressions=[], unsubscribe_tokens=[], audit_events=[],
    ) as db:
        first = asyncio.run(server.create_unsubscribe_token(lead, "Token@Example.com"))
        assert asyncio.run(
            db.unsubscribe_tokens.find_one({"token": first}, {"_id": 0})
        )["source"] == "outreach"

        # The send flow stores the token on the lead; subsequent sends reuse it.
        lead["unsubscribe_token"] = first
        again = asyncio.run(server.create_unsubscribe_token(lead, "token@example.com"))
        assert again == first
        assert len(db.unsubscribe_tokens.docs) == 1

        asyncio.run(server.unsubscribe_one_click(first, _request("application/json")))
        rotated = asyncio.run(server.create_unsubscribe_token(lead, "Token@Example.com"))
        assert rotated != first
        assert len(db.unsubscribe_tokens.docs) == 2
        fresh_doc = asyncio.run(
            db.unsubscribe_tokens.find_one({"token": rotated}, {"_id": 0})
        )
        assert fresh_doc["used_at"] is None
        assert fresh_doc["lead_id"] == "lead-t"
        assert fresh_doc["email_lower"] == "token@example.com"
        assert fresh_doc["job_id"] == "job-t"

        # A used token still resolves so the landing page can report "already".
        used_doc = asyncio.run(server.resolve_unsubscribe_token(first))
        assert used_doc["used_at"]
        assert used_doc["used_source"] == "one_click"

        assert asyncio.run(server.resolve_unsubscribe_token("")) is None
        assert asyncio.run(server.resolve_unsubscribe_token("x" * 257)) is None
        assert asyncio.run(server.resolve_unsubscribe_token("missing-token")) is None


# ------------------------------------------------------- suppression listing


def test_list_outreach_suppressions_is_masked_ordered_and_paginated():
    docs = [
        {
            "_id": "mongo-s1", "id": "s1", "email": "Owner@Example.com",
            "email_lower": "owner@example.com", "reason": "manual",
            "last_reason": "manual", "source": "manual_opt_out",
            "lead_id": "lead-1", "job_id": "job-1",
            "details": {"secret": "do-not-leak"},
            "created_at": "2026-01-02T00:00:00+00:00",
            "updated_at": "2026-01-02T00:00:00+00:00",
            "last_seen_at": "2026-01-02T00:00:00+00:00",
        },
        {
            "_id": "mongo-s2", "id": "s2", "email": "Two@Example.com",
            "email_lower": "two@example.com", "reason": "bounced",
            "last_reason": "bounced", "source": "webhook",
            "lead_id": "lead-2", "job_id": "job-2",
            "details": {"secret": "do-not-leak"},
            "created_at": "2026-01-03T00:00:00+00:00",
            "updated_at": "2026-01-03T00:00:00+00:00",
            "last_seen_at": "2026-01-03T00:00:00+00:00",
        },
        {
            "_id": "mongo-s3", "id": "s3", "email": "Three@Example.com",
            "email_lower": "three@example.com", "reason": "unsubscribed",
            "last_reason": "unsubscribed", "source": "link",
            "lead_id": None, "job_id": None,
            "details": {"secret": "do-not-leak"},
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
            "last_seen_at": "2026-01-01T00:00:00+00:00",
        },
    ]
    expected_keys = {
        "email_masked", "reason", "last_reason", "source", "lead_id", "job_id",
        "created_at", "updated_at", "last_seen_at",
    }
    with db_of(email_suppressions=docs):
        page = asyncio.run(server.list_outreach_suppressions(limit=2))
        assert page["total"] == 3
        assert page["limit"] == 2
        assert len(page["items"]) == 2
        assert [item["email_masked"] for item in page["items"]] == [
            "T***@Example.com", "O***@Example.com",
        ]
        assert page["items"][0]["reason"] == "bounced"
        assert page["items"][0]["created_at"] == "2026-01-03T00:00:00+00:00"
        assert page["items"][1]["lead_id"] == "lead-1"
        for item in page["items"]:
            assert set(item) == expected_keys

        text = json_text(page)
        for forbidden in (
            "Two@Example.com", "two@example.com", "Owner@Example.com",
            "owner@example.com", "do-not-leak", '"email"', "email_lower", "details",
        ):
            assert forbidden not in text

        one = asyncio.run(server.list_outreach_suppressions(limit=1))
        assert one["total"] == 3
        assert [item["email_masked"] for item in one["items"]] == ["T***@Example.com"]

        default = asyncio.run(server.list_outreach_suppressions())
        assert default["limit"] == 100
        assert default["total"] == 3
        assert [item["email_masked"] for item in default["items"]] == [
            "T***@Example.com", "O***@Example.com", "T***@Example.com",
        ]

        for bad in (0, -1, 501):
            exc = _error(server.list_outreach_suppressions, limit=bad)
            assert exc.status_code == 400
            assert exc.detail == "limit must be between 1 and 500"

    with db_of():
        empty = asyncio.run(server.list_outreach_suppressions())
        assert empty == {"items": [], "total": 0, "limit": 100}


# ------------------------------------------------------- audit + lead history


def _audit_fixture():
    return [
        {
            "_id": "mongo-e1", "id": "e1", "action": "lead.merged",
            "summary": "Merged duplicate lead into lead-1",
            "created_at": "2026-01-01T00:00:00+00:00", "actor": "user",
            "entity_type": "lead", "entity_id": "lead-1",
            "job_id": "job-1", "lead_id": "lead-1", "details": {"primary": "lead-1"},
        },
        {
            "_id": "mongo-e2", "id": "e2", "action": "job.retried",
            "summary": "Retried scrape job job-2",
            "created_at": "2026-01-03T00:00:00+00:00", "actor": "user",
            "entity_type": "job", "entity_id": "job-2",
            "job_id": "job-2", "lead_id": None, "details": {},
        },
        {
            "_id": "mongo-e3", "id": "e3", "action": "lead.merged",
            "summary": "Merged duplicate lead into lead-2",
            "created_at": "2026-01-02T00:00:00+00:00", "actor": "user",
            "entity_type": "lead", "entity_id": "lead-2",
            "job_id": "job-1", "lead_id": "lead-2", "details": {"primary": "lead-2"},
        },
        {
            "_id": "mongo-e4", "id": "e4", "action": "leads.exported",
            "summary": "Exported leads",
            "created_at": "2026-01-02T00:00:00+00:00", "actor": "user",
            "entity_type": "export", "entity_id": "export-1",
            "job_id": None, "lead_id": None, "details": {},
        },
        {
            "_id": "mongo-e5", "id": "e5", "action": "owner.review.approved",
            "summary": "Approved owner for lead-1",
            "created_at": "2026-01-04T00:00:00+00:00", "actor": "user",
            "entity_type": "lead", "entity_id": "lead-1",
            "job_id": "job-1", "lead_id": "lead-1", "details": {},
        },
    ]


def test_list_audit_events_orders_filters_and_paginates():
    lead = {"id": "lead-1", "name": "Lead One", "job_id": "job-1"}
    with db_of(audit_events=_audit_fixture(), leads=[lead]):
        default = asyncio.run(server.list_audit_events())
        assert default["total"] == 5
        assert default["limit"] == 100
        assert default["skip"] == 0
        assert [event["id"] for event in default["events"]] == ["e5", "e2", "e4", "e3", "e1"]
        for event in default["events"]:
            assert "_id" not in event

        by_job = asyncio.run(server.list_audit_events(job_id="job-1"))
        assert [event["id"] for event in by_job["events"]] == ["e5", "e3", "e1"]
        assert by_job["total"] == 3

        by_lead = asyncio.run(server.list_audit_events(lead_id="lead-1"))
        assert [event["id"] for event in by_lead["events"]] == ["e5", "e1"]
        assert by_lead["total"] == 2

        by_entity = asyncio.run(server.list_audit_events(entity_type="export"))
        assert [event["id"] for event in by_entity["events"]] == ["e4"]

        by_action = asyncio.run(server.list_audit_events(action="lead.merged"))
        assert [event["id"] for event in by_action["events"]] == ["e3", "e1"]

        combined = asyncio.run(
            server.list_audit_events(job_id="job-1", lead_id="lead-1")
        )
        assert [event["id"] for event in combined["events"]] == ["e5", "e1"]

        action_lead = asyncio.run(
            server.list_audit_events(action="lead.merged", lead_id="lead-1")
        )
        assert [event["id"] for event in action_lead["events"]] == ["e1"]

        unknown = asyncio.run(server.list_audit_events(job_id="missing"))
        assert unknown["events"] == []
        assert unknown["total"] == 0

        blank = asyncio.run(
            server.list_audit_events(job_id="  ", lead_id=" ", entity_type="", action="")
        )
        assert blank["total"] == 5
        assert [event["id"] for event in blank["events"]] == ["e5", "e2", "e4", "e3", "e1"]

        trimmed = asyncio.run(server.list_audit_events(job_id=" job-1 ", action=" lead.merged "))
        assert [event["id"] for event in trimmed["events"]] == ["e3", "e1"]

        page = asyncio.run(server.list_audit_events(limit=2, skip=1))
        assert [event["id"] for event in page["events"]] == ["e2", "e4"]
        assert page["total"] == 5
        assert page["limit"] == 2
        assert page["skip"] == 1

        tail = asyncio.run(server.list_audit_events(limit=2, skip=4))
        assert [event["id"] for event in tail["events"]] == ["e1"]
        assert tail["total"] == 5

        beyond = asyncio.run(server.list_audit_events(limit=2, skip=10))
        assert beyond["events"] == []
        assert beyond["total"] == 5

        first = asyncio.run(server.list_audit_events(limit=1))
        assert [event["id"] for event in first["events"]] == ["e5"]
        assert first["total"] == 5

        for kwargs in ({"limit": 0}, {"limit": 501}, {"skip": -1}):
            exc = _error(server.list_audit_events, **kwargs)
            assert exc.status_code == 400
        assert _error(server.list_audit_events, limit=0).detail == "limit must be between 1 and 500"
        assert _error(server.list_audit_events, skip=-1).detail == "skip must be 0 or greater"

    with db_of(leads=[]):
        missing = asyncio.run(server.list_audit_events())
        assert missing == {"events": [], "total": 0, "limit": 100, "skip": 0}


def test_get_lead_history_is_scoped_ordered_and_limited():
    lead = {"id": "lead-1", "name": "Lead One", "job_id": "job-1"}
    other_lead = {"id": "lead-3", "name": "Lead Three", "job_id": "job-1"}
    with db_of(audit_events=_audit_fixture(), leads=[lead, other_lead]):
        history = asyncio.run(server.get_lead_history("lead-1"))
        assert history["lead_id"] == "lead-1"
        assert history["total"] == 2
        assert [event["id"] for event in history["events"]] == ["e5", "e1"]
        assert all("_id" not in event for event in history["events"])

        limited = asyncio.run(server.get_lead_history("lead-1", limit=1))
        assert [event["id"] for event in limited["events"]] == ["e5"]
        assert limited["total"] == 2

        empty_lead = asyncio.run(server.get_lead_history("lead-3"))
        assert empty_lead == {"lead_id": "lead-3", "events": [], "total": 0}

        missing = _error(server.get_lead_history, "missing-lead")
        assert missing.status_code == 404
        assert missing.detail == "Lead not found"

        for bad in (0, 201):
            exc = _error(server.get_lead_history, "lead-1", limit=bad)
            assert exc.status_code == 400
            assert exc.detail == "limit must be between 1 and 200"

    with db_of(leads=[lead]):
        no_collection = asyncio.run(server.get_lead_history("lead-1"))
        assert no_collection == {"lead_id": "lead-1", "events": [], "total": 0}


# ------------------------------------------------------- config + review providers


PROVIDER_ENV_NAMES = (
    "GOOGLE_PLACES_KEY", "RESEND_API_KEY", "RESEND_WEBHOOK_SECRET",
    "REVIEW_PROVIDER_URL", "REVIEW_PROVIDER_API_KEY", "REVIEW_PROVIDER_NAME",
    "PUBLIC_BASE_URL", "OUTREACH_REPLY_TO",
)


def test_get_config_reports_provider_and_outreach_configuration(monkeypatch):
    for name in PROVIDER_ENV_NAMES:
        monkeypatch.setattr(server, name, "")
    assert asyncio.run(server.get_config()) == {
        "scraper_ready": True,
        "google_places_configured": False,
        "resend_configured": False,
        "resend_webhook_configured": False,
        "review_provider_configured": False,
        "review_provider_name": "",
        "review_provider_mode": "none",
        "public_base_url_configured": False,
        "reply_to_configured": False,
    }

    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "google-key")
    cfg = asyncio.run(server.get_config())
    assert cfg["google_places_configured"] is True
    assert cfg["review_provider_configured"] is True
    assert cfg["review_provider_mode"] == "google_places"
    assert cfg["review_provider_name"] == "Google Places"

    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "https://reviews.example/api")
    cfg = asyncio.run(server.get_config())
    assert cfg["review_provider_mode"] == "custom"
    assert cfg["review_provider_name"] == "Custom review provider"

    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "ReviewHub")
    monkeypatch.setattr(server, "RESEND_API_KEY", "re_key")
    monkeypatch.setattr(server, "RESEND_WEBHOOK_SECRET", "whsec")
    monkeypatch.setattr(server, "PUBLIC_BASE_URL", "https://leadhunter.example")
    monkeypatch.setattr(server, "OUTREACH_REPLY_TO", "reply@leadhunter.example")
    cfg = asyncio.run(server.get_config())
    assert cfg == {
        "scraper_ready": True,
        "google_places_configured": True,
        "resend_configured": True,
        "resend_webhook_configured": True,
        "review_provider_configured": True,
        "review_provider_name": "ReviewHub",
        "review_provider_mode": "custom",
        "public_base_url_configured": True,
        "reply_to_configured": True,
    }

    # Google mode can also use an explicit display name; without any provider
    # name the helper falls back to an empty string.
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "My Reviews")
    cfg = asyncio.run(server.get_config())
    assert cfg["review_provider_mode"] == "google_places"
    assert cfg["review_provider_name"] == "My Reviews"
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "")
    cfg = asyncio.run(server.get_config())
    assert cfg["review_provider_mode"] == "none"
    assert cfg["review_provider_name"] == ""
    assert cfg["review_provider_configured"] is False


def test_extract_place_id_handles_explicit_ids_and_maps_urls():
    assert server._extract_place_id({"place_id": "  places/ChIJa  "}) == "ChIJa"
    assert server._extract_place_id(
        {"place_url": "https://x.example/?query_place_id=places%2FChIJb&x=1"}
    ) == "ChIJb"
    assert server._extract_place_id(
        {"place_url": "https://x.example/?place_id=ChIJc&foo=1"}
    ) == "ChIJc"
    assert server._extract_place_id(
        {"place_url": "https://x.example/place_id:ChIJd?x=1"}
    ) == "ChIJd"
    assert server._extract_place_id(
        {"place_url": "https://x.example/?query_place_id=ChIJquery", "place_id": "ChIJexplicit"}
    ) == "ChIJexplicit"
    assert server._extract_place_id({"place_url": "https://x.example/maps"}) == ""
    assert server._extract_place_id({}) == ""
    assert server._extract_place_id({"place_id": "   "}) == ""
    assert server._extract_place_id({"place_id": "x" * 400}) == "x" * 300


def test_normalize_provider_payload_handles_nested_and_google_shapes():
    nested = {
        "data": {
            "reviews": [
                {
                    "review_text": "  Slow response  ", "stars": "2",
                    "reviewer_name": {"name": "Bob"}, "date": {"value": "2026-02-01"},
                },
                {"snippet": {"value": "Lovely"}, "score": {"rating": "4.7"}, "user": "Sue"},
                {"rating": 4, "text": ""},
                {"rating": 9, "text": "out of range"},
                {"text": "missing rating"},
                "not a dict",
            ],
            "average_rating": 3.9,
            "total_reviews": "42",
        },
        "source_url": "https://reviews.example/place",
        "rating": 4.6,
    }
    result = server._normalize_provider_payload(nested, "ReviewHub")
    assert result == {
        "reviews": [
            {
                "rating": 2.0, "text": "Slow response", "author": "Bob",
                "published_at": "2026-02-01", "source": "ReviewHub",
            },
            {
                "rating": 4.7, "text": "Lovely", "author": "Sue",
                "published_at": "", "source": "ReviewHub",
            },
        ],
        "rating": 4.6,
        "review_count": 42,
        "provider": "ReviewHub",
        "source_url": "https://reviews.example/place",
    }

    google_shape = {
        "id": "ChIJx",
        "displayName": {"text": "Acme"},
        "rating": 4.4,
        "userRatingCount": 12,
        "reviews": [
            {
                "authorAttribution": {"displayName": "Dana"},
                "rating": 5,
                "text": {"text": "Great service"},
                "publishTime": "2026-01-02T00:00:00Z",
            },
            {"author": "No Stars", "text": "plain"},
        ],
        "googleMapsUri": "https://maps.google.com/?cid=1",
    }
    result = server._normalize_provider_payload(google_shape, "Google Places")
    assert result == {
        "reviews": [
            {
                "rating": 5.0, "text": "Great service", "author": "Dana",
                "published_at": "2026-01-02T00:00:00Z", "source": "Google Places",
            },
        ],
        "rating": 4.4,
        "review_count": 12,
        "provider": "Google Places",
        "source_url": "https://maps.google.com/?cid=1",
    }

    # Bare list payloads and `data` lists are accepted.
    as_list = server._normalize_provider_payload(
        [{"rating": 5, "text": "Great", "author": "A"}], "P", lead=None
    )
    assert as_list["reviews"] == [
        {"rating": 5.0, "text": "Great", "author": "A", "published_at": "", "source": "P"}
    ]
    assert as_list["rating"] is None
    assert as_list["review_count"] is None
    assert as_list["provider"] == "P"
    assert as_list["source_url"] == ""

    data_list = server._normalize_provider_payload(
        {"data": [{"rating": 3, "text": "Meh"}], "url": "not-a-url"},
        "P",
        lead={"place_url": "https://maps.example/fallback"},
    )
    assert [item["text"] for item in data_list["reviews"]] == ["Meh"]
    assert data_list["source_url"] == "https://maps.example/fallback"

    # `result.reviews`, dict ratings and numeric-string counts are coerced.
    wrapped = server._normalize_provider_payload(
        {
            "result": {
                "reviews": [{"rating": 4, "content": "Good", "author_name": "Ren"}],
                "rating_count": "7",
                "averageRating": {"value": "4.2"},
            },
        },
        "P",
    )
    assert [item["text"] for item in wrapped["reviews"]] == ["Good"]
    assert wrapped["reviews"][0]["author"] == "Ren"
    assert wrapped["review_count"] == 7
    assert wrapped["rating"] == 4.2

    # A lead's place_url is only a fallback for missing/non-HTTP source URLs.
    explicit = server._normalize_provider_payload(
        {"reviews": [], "provider_url": "https://provider.example/x"},
        "P",
        lead={"place_url": "https://maps.example/fallback"},
    )
    assert explicit["source_url"] == "https://provider.example/x"
    http_preferred = server._normalize_provider_payload(
        {
            "reviews": [],
            "source_url": "https://reviews.example/place",
            "url": "https://other.example/place",
        },
        "P",
    )
    assert http_preferred["source_url"] == "https://reviews.example/place"

    # Never more than 50 reviews are normalized.
    many = server._normalize_provider_payload(
        {"reviews": [{"rating": 5, "text": f"Review {i}"} for i in range(55)]}, "P"
    )
    assert len(many["reviews"]) == 50


@pytest.mark.parametrize(
    ("payload", "expected_message"),
    [
        ("bad", "ReviewHub returned an invalid response"),
        ({"reviews": "nope"}, "ReviewHub returned an invalid reviews payload"),
        ({"data": {"reviews": 7}}, "ReviewHub returned an invalid reviews payload"),
    ],
)
def test_normalize_provider_payload_rejects_invalid_shapes(payload, expected_message):
    with pytest.raises(server.ReviewProviderError) as exc_info:
        server._normalize_provider_payload(payload, "ReviewHub")
    assert exc_info.value.status_code == 502
    assert str(exc_info.value) == expected_message


class _FakeProviderResponse:
    def __init__(self, payload=None, status_code=200, json_error=None):
        self._payload = payload
        self.status_code = status_code
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _FakeProviderClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.init_kwargs = None
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def _respond(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response

    async def post(self, url, **kwargs):
        return await self._respond("POST", url, kwargs)

    async def get(self, url, **kwargs):
        return await self._respond("GET", url, kwargs)


def _install_fake_provider_client(monkeypatch, *, response=None, error=None):
    instances = []

    def factory(**kwargs):
        client = _FakeProviderClient(response=response, error=error)
        client.init_kwargs = kwargs
        instances.append(client)
        return client

    monkeypatch.setattr(server.httpx, "AsyncClient", factory)
    return instances


def test_fetch_lead_reviews_custom_provider_contract(monkeypatch):
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "https://reviews.example/api")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_API_KEY", "secret-key")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "ReviewHub")
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "google-key")
    payload = {
        "reviews": [
            {
                "rating": 4,
                "text": {"text": "Fast and friendly"},
                "author": {"displayName": "Dana"},
                "publishTime": "2026-01-02T00:00:00Z",
            },
        ],
        "rating": 4.5,
        "userRatingCount": 88,
        "googleMapsUri": "https://maps.example/place",
    }
    instances = _install_fake_provider_client(
        monkeypatch, response=_FakeProviderResponse(payload)
    )
    lead = {
        "id": "lead-1",
        "name": "Acme Roofing",
        "address": "1 Main St, Spokane, WA",
        "phone": "509-555-0100",
        "website": "https://acme.example",
        "place_id": "places/ChIJabc",
        "place_url": "https://maps.example/?query_place_id=ignored",
    }
    result = asyncio.run(server.fetch_lead_reviews_from_provider(lead))
    assert result == {
        "reviews": [
            {
                "rating": 4.0, "text": "Fast and friendly", "author": "Dana",
                "published_at": "2026-01-02T00:00:00Z", "source": "ReviewHub",
            },
        ],
        "rating": 4.5,
        "review_count": 88,
        "provider": "ReviewHub",
        "source_url": "https://maps.example/place",
    }
    assert len(instances) == 1
    client = instances[0]
    assert client.init_kwargs == {"timeout": 15.0, "follow_redirects": False}
    assert len(client.calls) == 1
    method, url, kwargs = client.calls[0]
    assert method == "POST"
    assert url == "https://reviews.example/api"
    assert kwargs == {
        "json": {
            "name": "Acme Roofing",
            "address": "1 Main St, Spokane, WA",
            "phone": "509-555-0100",
            "website": "https://acme.example",
            "place_id": "ChIJabc",
            "place_url": "https://maps.example/?query_place_id=ignored",
        },
        "headers": {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Bearer secret-key",
        },
    }


def test_fetch_lead_reviews_custom_provider_without_key_or_fields(monkeypatch):
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "https://reviews.example/api")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_API_KEY", "")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "")
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "")
    payload = {"reviews": [], "rating": "4.8", "rating_count": "12"}
    instances = _install_fake_provider_client(
        monkeypatch, response=_FakeProviderResponse(payload)
    )
    result = asyncio.run(server.fetch_lead_reviews_from_provider({"id": "lead-2"}))
    assert result == {
        "reviews": [],
        "rating": 4.8,
        "review_count": 12,
        "provider": "Custom review provider",
        "source_url": "",
    }
    method, url, kwargs = instances[0].calls[0]
    assert method == "POST"
    assert url == "https://reviews.example/api"
    assert kwargs["headers"] == {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    assert kwargs["json"] == {
        "name": "", "address": "", "phone": "", "website": "",
        "place_id": "", "place_url": "",
    }


def test_fetch_lead_reviews_google_provider_uses_place_id_and_field_mask(monkeypatch):
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "")
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "google-key")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "")
    payload = {
        "reviews": [
            {
                "authorAttribution": {"displayName": "Dana"},
                "rating": 5,
                "text": {"text": "Great service"},
                "publishTime": "2026-01-02T00:00:00Z",
            },
        ],
        "rating": 4.4,
        "userRatingCount": 12,
        "googleMapsUri": "https://maps.google.com/?cid=1",
    }
    instances = _install_fake_provider_client(
        monkeypatch, response=_FakeProviderResponse(payload)
    )
    lead = {
        "id": "lead-g",
        "name": "Google Roofing",
        "place_url": "https://www.google.com/maps/place/Foo/data=!4m2!3m1!1s?query_place_id=ChIJ123",
    }
    result = asyncio.run(server.fetch_lead_reviews_from_provider(lead))
    assert result["provider"] == "Google Places"
    assert result["rating"] == 4.4
    assert result["review_count"] == 12
    assert result["source_url"] == "https://maps.google.com/?cid=1"
    assert result["reviews"] == [
        {
            "rating": 5.0, "text": "Great service", "author": "Dana",
            "published_at": "2026-01-02T00:00:00Z", "source": "Google Places",
        }
    ]
    client = instances[0]
    assert client.init_kwargs == {"timeout": 15.0, "follow_redirects": False}
    assert client.calls == [
        (
            "GET",
            "https://places.googleapis.com/v1/places/ChIJ123",
            {
                "headers": {
                    "X-Goog-Api-Key": "google-key",
                    "X-Goog-FieldMask": "id,displayName,rating,userRatingCount,reviews,googleMapsUri",
                },
            },
        )
    ]


def test_fetch_lead_reviews_google_requires_place_id(monkeypatch):
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "")
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "google-key")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "")
    instances = _install_fake_provider_client(
        monkeypatch, response=_FakeProviderResponse({"reviews": []})
    )
    with pytest.raises(server.ReviewProviderError) as exc_info:
        asyncio.run(server.fetch_lead_reviews_from_provider({"id": "lead-g", "name": "No Place"}))
    error = exc_info.value
    assert error.status_code == 400
    assert str(error) == (
        "This lead has no Google place ID or Maps URL; "
        "set REVIEW_PROVIDER_URL for a custom provider"
    )
    # No HTTP call is attempted without a place id.
    assert len(instances) == 1
    assert instances[0].calls == []


def test_fetch_lead_reviews_without_provider_raises_not_configured(monkeypatch):
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "")
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "")
    with pytest.raises(server.ReviewProviderError) as exc_info:
        asyncio.run(server.fetch_lead_reviews_from_provider({"id": "lead-1"}))
    error = exc_info.value
    assert error.status_code == 503
    assert str(error) == "Review provider is not configured"


@pytest.mark.parametrize(
    ("status_code", "json_error", "client_error", "expected_status", "expected_message"),
    [
        (500, None, None, 502, "ReviewHub returned HTTP 500"),
        (200, ValueError("not json"), None, 502, "ReviewHub returned invalid JSON"),
        (200, None, "timeout", 504, "ReviewHub timed out"),
        (200, None, "connect", 502, "Could not reach ReviewHub"),
        (200, None, "runtime", 502, "Could not reach ReviewHub"),
    ],
)
def test_fetch_lead_reviews_maps_provider_failures(
    monkeypatch, status_code, json_error, client_error, expected_status, expected_message
):
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "https://reviews.example/api")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_API_KEY", "")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", "ReviewHub")
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "")
    error = None
    if client_error == "timeout":
        error = httpx.TimeoutException("slow")
    elif client_error == "connect":
        error = httpx.ConnectError("refused")
    elif client_error == "runtime":
        error = RuntimeError("socket exploded")
    response = _FakeProviderResponse(
        {"reviews": []}, status_code=status_code, json_error=json_error
    )
    _install_fake_provider_client(monkeypatch, response=response, error=error)
    with pytest.raises(server.ReviewProviderError) as exc_info:
        asyncio.run(server.fetch_lead_reviews_from_provider({"id": "lead-1"}))
    mapped = exc_info.value
    assert mapped.status_code == expected_status
    assert str(mapped) == expected_message


# ------------------------------------------------------- review sync route


def _configure_review_provider(monkeypatch, name="TestReviews"):
    monkeypatch.setattr(server, "REVIEW_PROVIDER_URL", "https://reviews.example/api")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_API_KEY", "")
    monkeypatch.setattr(server, "REVIEW_PROVIDER_NAME", name)
    monkeypatch.setattr(server, "GOOGLE_PLACES_KEY", "")


def _sync_lead():
    return {
        "id": "sync-1",
        "job_id": "job-sync",
        "name": "Sync Roofing",
        "category": "Roofing",
        "address": "10 Main St, Spokane, WA",
        "phone": "509-555-0100",
        "website": "https://sync.example",
        "email": "owner@sync.example",
        "rating": 4.2,
        "review_count": 10,
        "lead_score": 41,
        "score_reasons": ["Few reviews"],
        "pipeline_status": "contacted",
        "pipeline_notes": "Existing note",
        "owner_info": {"owner_name": "Pat Owner", "confidence": "high"},
        "owner_review": {"status": "approved", "note": "Keep"},
    }


def test_sync_lead_reviews_updates_lead_rescores_and_audits(monkeypatch):
    _configure_review_provider(monkeypatch)
    lead = _sync_lead()
    fetched = {
        "reviews": [
            {
                "rating": 1,
                "text": "Nobody answered and the work was delayed.",
                "author": "A", "published_at": "2026-01-01", "source": "TestReviews",
            },
            {
                "rating": 2,
                "text": "Never called back after the estimate.",
                "author": "B", "published_at": "2026-01-02", "source": "TestReviews",
            },
            {
                "rating": 5,
                "text": "Great work, very happy.",
                "author": "C", "published_at": "2026-01-03", "source": "TestReviews",
            },
        ],
        "rating": 3.8,
        "review_count": 27,
        "provider": "TestReviews",
        "source_url": "https://reviews.example/business/sync-1",
    }
    fetched_leads = []

    async def fake_fetch(found_lead):
        fetched_leads.append(found_lead)
        return fetched

    monkeypatch.setattr(server, "fetch_lead_reviews_from_provider", fake_fetch)
    with db_of(leads=[lead], audit_events=[], error_logs=[]) as db:
        response = asyncio.run(server.sync_lead_reviews("sync-1"))

        assert fetched_leads == [lead]
        assert response["status"] == "synced"
        assert response["provider"] == "TestReviews"
        assert response["reviews_synced"] == 3
        assert response["review_count"] == 27
        assert response["rating"] == 3.8
        analysis = response["review_analysis"]
        assert analysis["status"] == "completed"
        assert analysis["total_reviews"] == 27
        assert analysis["negative_count"] == 2
        assert analysis["pain_points"] == ["unreachable", "slow_response"]
        assert analysis["reviews_analyzed"] == 3
        assert analysis["source"] == "TestReviews"
        assert analysis["synced_at"] == response["synced_at"]
        assert [item["category"] for item in analysis["service_opportunities"]] == [
            "unreachable", "slow_response",
        ]
        assert [item["mention_count"] for item in analysis["service_opportunities"]] == [2, 1]
        assert response["lead_score"] == 25
        assert response["score_reasons"] == [
            "Below avg rating", "Few reviews", "2 review pain points",
        ]

        saved = asyncio.run(db.leads.find_one({"id": "sync-1"}, {"_id": 0}))
        assert saved["reviews"] == fetched["reviews"]
        assert saved["reviews_source"] == "TestReviews"
        assert saved["reviews_provider"] == "TestReviews"
        assert saved["reviews_synced_count"] == 3
        assert saved["reviews_synced_at"] == response["synced_at"]
        assert saved["rating"] == 3.8
        assert saved["review_count"] == 27
        assert saved["review_analysis"] == analysis
        assert saved["lead_score"] == 25
        assert saved["score_reasons"] == response["score_reasons"]
        assert saved["updated_at"] == response["synced_at"]
        assert saved["pipeline_status"] == "contacted"
        assert saved["pipeline_notes"] == "Existing note"
        assert saved["owner_info"] == lead["owner_info"]
        assert saved["owner_review"] == lead["owner_review"]

        assert db.error_logs.docs == []
        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "reviews.synced"
        assert audit["summary"] == "Synced 3 review(s) from TestReviews"
        assert audit["job_id"] == "job-sync"
        assert audit["lead_id"] == "sync-1"
        assert audit["entity_type"] == "lead"
        assert audit["entity_id"] == "sync-1"
        assert audit["actor"] == "user"
        assert audit["details"] == {
            "provider": "TestReviews", "reviews_synced": 3, "review_count": 27,
        }
        audit_text = json_text(audit)
        assert "Nobody answered" not in audit_text
        assert "Never called back" not in audit_text
        assert "Great work" not in audit_text
        assert "owner@sync.example" not in audit_text


def test_sync_lead_reviews_falls_back_when_summary_fields_missing(monkeypatch):
    _configure_review_provider(monkeypatch)
    lead = _sync_lead()

    async def fake_fetch(found_lead):
        return {
            "reviews": [
                {"rating": 1, "text": "Slow response, still waiting for a callback."},
            ],
            "rating": None,
            "review_count": "unknown",
            "provider": "",
        }

    monkeypatch.setattr(server, "fetch_lead_reviews_from_provider", fake_fetch)
    with db_of(leads=[lead], audit_events=[], error_logs=[]) as db:
        response = asyncio.run(server.sync_lead_reviews("sync-1"))
        assert response["provider"] == "TestReviews"
        assert response["reviews_synced"] == 1
        assert response["review_count"] == 1
        assert response["rating"] == 4.2
        analysis = response["review_analysis"]
        assert analysis["total_reviews"] == 1
        assert analysis["reviews_analyzed"] == 1
        assert analysis["source"] == "TestReviews"
        assert analysis["pain_points"] == ["slow_response"]

        saved = asyncio.run(db.leads.find_one({"id": "sync-1"}, {"_id": 0}))
        assert saved["reviews"] == [{
            "rating": 1,
            "text": "Slow response, still waiting for a callback.",
            "author": "",
            "published_at": "",
            "source": "TestReviews",
        }]
        assert saved["reviews_source"] == "TestReviews"
        assert saved["reviews_provider"] == "TestReviews"
        assert saved["reviews_synced_count"] == 1
        assert saved["rating"] == 4.2
        assert saved["review_count"] == 1
        assert saved["review_analysis"]["total_reviews"] == 1
        # rating 4.2 keeps the base score at 15 ("Very few reviews"), plus one pain point.
        assert saved["lead_score"] == 20
        assert saved["score_reasons"] == ["Very few reviews", "1 review pain points"]

        audit = db.audit_events.docs[0]
        assert audit["summary"] == "Synced 1 review(s) from TestReviews"
        assert audit["details"] == {
            "provider": "TestReviews", "reviews_synced": 1, "review_count": 1,
        }


def test_sync_lead_reviews_caps_saved_reviews_at_fifty(monkeypatch):
    _configure_review_provider(monkeypatch)
    lead = _sync_lead()
    raw_reviews = [
        {
            "rating": 1,
            "text": f"Complaint number {i} about a late arrival.",
            "author": f"A{i}",
            "published_at": f"2026-02-{(i % 28) + 1:02d}",
            "source": "TestReviews",
        }
        for i in range(55)
    ]

    async def fake_fetch(found_lead):
        return {
            "reviews": raw_reviews,
            "rating": 1.5,
            "review_count": 55,
            "provider": "TestReviews",
        }

    monkeypatch.setattr(server, "fetch_lead_reviews_from_provider", fake_fetch)
    with db_of(leads=[lead], audit_events=[], error_logs=[]) as db:
        response = asyncio.run(server.sync_lead_reviews("sync-1"))
        assert response["reviews_synced"] == 50
        assert response["review_count"] == 55
        assert response["rating"] == 1.5
        assert response["review_analysis"]["reviews_analyzed"] == 50
        assert response["review_analysis"]["total_reviews"] == 55
        assert response["review_analysis"]["negative_count"] == 50

        saved = asyncio.run(db.leads.find_one({"id": "sync-1"}, {"_id": 0}))
        assert len(saved["reviews"]) == 50
        assert saved["reviews_synced_count"] == 50
        assert saved["reviews"][0]["text"] == "Complaint number 0 about a late arrival."
        assert saved["reviews"][-1]["text"] == "Complaint number 49 about a late arrival."
        assert db.audit_events.docs[0]["details"] == {
            "provider": "TestReviews", "reviews_synced": 50, "review_count": 55,
        }


@pytest.mark.parametrize(
    ("bad_count", "expected_count"),
    [(None, 2), ("abc", 2), (True, 2), (False, 2), (2.5, 2), (-4, 0)],
)
def test_sync_lead_reviews_falls_back_for_non_integer_review_counts(
    monkeypatch, bad_count, expected_count
):
    _configure_review_provider(monkeypatch)
    lead = _sync_lead()

    async def fake_fetch(found_lead):
        return {
            "reviews": [
                {"rating": 1, "text": "First complaint."},
                {"rating": 2, "text": "Second complaint."},
            ],
            "rating": 2.5,
            "review_count": bad_count,
            "provider": "TestReviews",
        }

    monkeypatch.setattr(server, "fetch_lead_reviews_from_provider", fake_fetch)
    with db_of(leads=[lead], audit_events=[], error_logs=[]) as db:
        response = asyncio.run(server.sync_lead_reviews("sync-1"))
        assert response["reviews_synced"] == 2
        assert response["review_count"] == expected_count
        saved = asyncio.run(db.leads.find_one({"id": "sync-1"}, {"_id": 0}))
        assert saved["review_count"] == expected_count
        assert saved["review_analysis"]["total_reviews"] == expected_count
        assert db.audit_events.docs[0]["details"]["review_count"] == expected_count


def test_sync_lead_reviews_rejects_missing_lead_and_unconfigured_provider(monkeypatch):
    for name in ("REVIEW_PROVIDER_URL", "GOOGLE_PLACES_KEY", "REVIEW_PROVIDER_NAME"):
        monkeypatch.setattr(server, name, "")
    with db_of(leads=[_sync_lead()], audit_events=[], error_logs=[]) as db:
        missing = _error(server.sync_lead_reviews, "missing-lead")
        assert missing.status_code == 404
        assert missing.detail == "Lead not found"

        unconfigured = _error(server.sync_lead_reviews, "sync-1")
        assert unconfigured.status_code == 503
        assert unconfigured.detail == "Review provider is not configured"

        assert db.audit_events.docs == []
        assert db.error_logs.docs == []
        saved = asyncio.run(db.leads.find_one({"id": "sync-1"}, {"_id": 0}))
        assert "reviews" not in saved
        assert saved["rating"] == 4.2
        assert saved["lead_score"] == 41


@pytest.mark.parametrize(
    ("message", "status_code"),
    [
        ("TestReviews timed out", 504),
        ("ReviewHub returned HTTP 500", 502),
        ("Bad request", 400),
        ("ReviewHub returned invalid JSON", 502),
    ],
)
def test_sync_lead_reviews_passes_through_provider_errors(monkeypatch, message, status_code):
    _configure_review_provider(monkeypatch)

    async def fake_fetch(found_lead):
        raise server.ReviewProviderError(message, status_code)

    monkeypatch.setattr(server, "fetch_lead_reviews_from_provider", fake_fetch)
    with db_of(leads=[_sync_lead()], audit_events=[], error_logs=[]) as db:
        exc = _error(server.sync_lead_reviews, "sync-1")
        assert exc.status_code == status_code
        assert exc.detail == message
        assert db.audit_events.docs == []
        assert db.error_logs.docs == []
        saved = asyncio.run(db.leads.find_one({"id": "sync-1"}, {"_id": 0}))
        assert "reviews" not in saved
        assert saved["rating"] == 4.2
        assert saved["lead_score"] == 41


def test_sync_lead_reviews_logs_unexpected_provider_failure(monkeypatch):
    _configure_review_provider(monkeypatch)

    async def fake_fetch(found_lead):
        raise RuntimeError("socket exploded")

    monkeypatch.setattr(server, "fetch_lead_reviews_from_provider", fake_fetch)
    with db_of(leads=[_sync_lead()], audit_events=[], error_logs=[]) as db:
        exc = _error(server.sync_lead_reviews, "sync-1")
        assert exc.status_code == 502
        assert exc.detail == (
            "Review provider could not sync reviews. Check the Error Log for details."
        )
        assert db.audit_events.docs == []
        assert len(db.error_logs.docs) == 1
        entry = db.error_logs.docs[0]
        assert entry["level"] == "error"
        assert entry["source"] == "review_sync"
        assert entry["stage"] == "reviews_sync"
        assert entry["error_type"] == "RuntimeError"
        assert "socket exploded" in entry["message"]
        assert "sync-1" in entry["message"]
        assert "RuntimeError" in entry["traceback"]
        assert entry["job_id"] == "job-sync"
        assert entry["category"] == "Roofing"
        assert entry["context"] == {"lead_id": "sync-1"}

        saved = asyncio.run(db.leads.find_one({"id": "sync-1"}, {"_id": 0}))
        assert "reviews" not in saved
        assert saved["rating"] == 4.2
        assert saved["lead_score"] == 41
        assert "updated_at" not in saved
