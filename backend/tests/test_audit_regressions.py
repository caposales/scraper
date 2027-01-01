"""Regression tests for backend audit fixes (owner lookup, CRM safety, export)."""

import asyncio
import copy
import csv
import io
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from functools import cmp_to_key
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.requests import Request

BACKEND_DIR = Path(__file__).resolve().parents[1]
os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "leadhunter_unit_test")
os.environ.setdefault("LEADHUNTER_DISABLE_ERROR_LOG", "1")
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import server


MISSING = object()


def _get(document, path):
    current = document
    for part in str(path).split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return MISSING
    return current


def _set(document, path, value):
    parts = str(path).split(".")
    current = document
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = copy.deepcopy(value)


def _matches_value(actual, expected):
    if isinstance(expected, dict) and any(k.startswith("$") for k in expected):
        if "$regex" in expected:
            return (
                isinstance(actual, str)
                and re.search(
                    expected["$regex"],
                    actual,
                    re.IGNORECASE if "i" in str(expected.get("$options", "")) else 0,
                )
                is not None
            )
        if "$exists" in expected:
            exists = actual is not MISSING
            if bool(expected["$exists"]) != exists:
                return False
        lookup = None if actual is MISSING else actual
        actual_is_list = isinstance(lookup, list)

        def _contains(options):
            if actual_is_list:
                return any(item in options for item in lookup)
            return lookup in options

        if "$in" in expected:
            options = [None if item is None else item for item in expected["$in"]]
            if not _contains(options):
                return False
        if "$nin" in expected:
            options = [None if item is None else item for item in expected["$nin"]]
            if _contains(options):
                return False
        if "$ne" in expected:
            requested = expected["$ne"]
            if requested is None:
                if lookup is None:
                    return False
            elif (requested in lookup) if actual_is_list else (lookup == requested):
                return False
        for operator, comparator in (
            ("$lt", lambda a, b: a < b),
            ("$lte", lambda a, b: a <= b),
            ("$gt", lambda a, b: a > b),
            ("$gte", lambda a, b: a >= b),
        ):
            if operator in expected:
                if actual is MISSING or actual is None:
                    return False
                try:
                    if not comparator(actual, expected[operator]):
                        return False
                except TypeError:
                    return False
        return True
    if expected is None:
        return actual is MISSING or actual is None
    if isinstance(actual, list):
        return expected in actual
    return actual is not MISSING and actual == expected


def _matches(document, query):
    for key, expected in query.items():
        if key == "$or":
            if not any(_matches(document, branch) for branch in expected):
                return False
        elif key == "$and":
            if not all(_matches(document, branch) for branch in expected):
                return False
        elif not _matches_value(_get(document, key), expected):
            return False
    return True


def _project(document, projection):
    if not projection:
        return copy.deepcopy(document)
    include = [key for key, value in projection.items() if value and key != "_id"]
    if include:
        return {key: copy.deepcopy(document[key]) for key in include if key in document}
    return {
        key: copy.deepcopy(value)
        for key, value in document.items()
        if key != "_id"
    }


class FakeCursor:
    def __init__(self, docs):
        self.docs = docs
        self._sort = None
        self._skip = 0
        self._limit = None

    def sort(self, spec, direction=None):
        self._sort = spec if direction is None else [(spec, direction)]
        return self

    def skip(self, count):
        self._skip = count
        return self

    def limit(self, count):
        self._limit = count
        return self

    def _resolve(self):
        docs = list(self.docs)
        if self._sort:
            specs = self._sort if isinstance(self._sort, list) else [(self._sort, 1)]
            for field, direction in reversed(specs):
                def compare(left, right, field=field, direction=direction):
                    a = _get(left, field)
                    b = _get(right, field)
                    a = None if a is MISSING else a
                    b = None if b is MISSING else b
                    try:
                        result = (a > b) - (a < b)
                    except TypeError:
                        result = (str(a) > str(b)) - (str(a) < str(b))
                    return result * (1 if direction >= 0 else -1)
                docs.sort(key=cmp_to_key(compare))
        docs = docs[self._skip:]
        if self._limit is not None:
            docs = docs[: self._limit]
        return docs

    async def to_list(self, length):
        docs = self._resolve()
        return docs if length is None else docs[:length]

    def __aiter__(self):
        async def iterator():
            for doc in self._resolve():
                yield doc

        return iterator()


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = copy.deepcopy(docs or [])

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if _matches(doc, query):
                return _project(doc, projection)
        return None

    def find(self, query, projection=None):
        return FakeCursor(
            [_project(doc, projection) for doc in self.docs if _matches(doc, query)]
        )

    async def insert_one(self, doc):
        self.docs.append(copy.deepcopy(doc))
        return SimpleNamespace(inserted_id=doc.get("id", "inserted"))

    async def count_documents(self, query):
        return sum(1 for doc in self.docs if _matches(doc, query))

    async def update_one(self, query, update, upsert=False):
        for index, doc in enumerate(self.docs):
            if not _matches(doc, query):
                continue
            before = copy.deepcopy(doc)
            for field, value in update.get("$set", {}).items():
                _set(doc, field, value)
            for field, value in update.get("$unset", {}).items():
                doc.pop(field, None)
            for field, value in update.get("$inc", {}).items():
                current = _get(doc, field)
                _set(doc, field, (0 if current is MISSING else current) + value)
            for field, value in update.get("$push", {}).items():
                items = value.get("$each", [value]) if isinstance(value, dict) else [value]
                current = doc.get(field)
                if not isinstance(current, list):
                    current = []
                current.extend(copy.deepcopy(items))
                if isinstance(value, dict) and "$slice" in value:
                    current = current[value["$slice"]:]
                doc[field] = current
            self.docs[index] = doc
            return SimpleNamespace(
                matched_count=1,
                modified_count=0 if doc == before else 1,
                upserted_id=None,
            )
        if not upsert:
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)
        # Minimal upsert support for event-dedup inserts ($setOnInsert).
        new_doc = {
            key: copy.deepcopy(value)
            for key, value in query.items()
            if not isinstance(value, dict) and not key.startswith("$")
        }
        for field, value in update.get("$setOnInsert", {}).items():
            _set(new_doc, field, copy.deepcopy(value))
        for field, value in update.get("$set", {}).items():
            _set(new_doc, field, copy.deepcopy(value))
        self.docs.append(new_doc)
        return SimpleNamespace(
            matched_count=0,
            modified_count=0,
            upserted_id=new_doc.get("_id") or new_doc.get("provider_event_id") or "upserted",
        )

    async def delete_one(self, query):
        for index, doc in enumerate(self.docs):
            if _matches(doc, query):
                self.docs.pop(index)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def delete_many(self, query):
        before = len(self.docs)
        self.docs = [doc for doc in self.docs if not _matches(doc, query)]
        return SimpleNamespace(deleted_count=before - len(self.docs))

    async def create_index(self, *args, **kwargs):
        return "ok"

    async def aggregate(self, pipeline):
        for stage in pipeline:
            if "$group" in stage and "$avg" in stage["$group"].get("avg", {}):
                field = stage["$group"]["avg"]["$avg"].lstrip("$")
                values = [
                    _get(doc, field)
                    for doc in self.docs
                    if isinstance(_get(doc, field), (int, float))
                ]
                return [
                    {"_id": None, "avg": sum(values) / len(values) if values else None}
                ]
        return []


class FakeDb:
    def __init__(self, **collections):
        for name, docs in collections.items():
            setattr(self, name, FakeCollection(docs))


def make_request(body, headers=None):
    raw = body if isinstance(body, bytes) else body.encode("utf-8")
    header_items = [(b"content-type", b"application/json")]
    for key, value in (headers or {}).items():
        header_items.append((key.lower().encode(), value.encode()))

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/webhooks/resend",
        "raw_path": b"/api/webhooks/resend",
        "query_string": b"",
        "headers": header_items,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
    }
    return Request(scope, receive)


# ---------------------------------------------------------------------------
# Owner lookup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "candidate,business,location",
    [
        ("Mountain Home", "River City Roofing", "Spokane, WA"),
        ("Spokane Property", "FX Remodeling & Exterior", "Spokane, WA"),
        ("Light Commercial", "Service Partners", "Spokane, WA"),
        ("Business Website", "Loon Lake Gutters", "Loon Lake, WA"),
    ],
)
def test_owner_name_validation_rejects_business_phrases(candidate, business, location):
    assert server.looks_like_real_name(candidate, business, location) is False


def test_owner_name_validation_accepts_people():
    assert server.looks_like_real_name("Joe Blakemore", "Loon Lake Gutters", "Loon Lake, WA")
    assert server.looks_like_real_name("Tristan Utley", "Inland Northwest Exterior Care", "Spokane, WA")
    assert server._clean_person_name("  Mr. Joe Blakemore, ") == "Joe Blakemore"


def test_owner_candidates_keep_page_order_and_other_owners():
    text = (
        "Meet Joe Blakemore, Owner of Loon Lake Gutters. "
        "Anne Blakemore, Co-Owner. Joe Blakemore founded the company."
    )
    candidates = server._extract_text_candidates(
        text, "https://loonlakegutters.example/about", "Loon Lake Gutters", "Loon Lake, WA"
    )
    names = [candidate["name"] for candidate in candidates]
    assert names[0] == "Joe Blakemore"
    assert "Anne Blakemore" in names[:2]
    assert candidates[0]["title"].lower() == "owner"
    assert candidates[0]["score"] > 80


def test_owner_candidates_preserve_founder_order():
    text = "Justin Reed, Owner. Dyanne Reed, Co-Owner. Curtis Reed, Founder."
    candidates = server._extract_text_candidates(
        text, "https://greateramerican.example/team", "Greater American Construction", "Spokane, WA"
    )
    assert [candidate["name"] for candidate in candidates] == [
        "Justin Reed",
        "Dyanne Reed",
        "Curtis Reed",
    ]


def test_owner_email_inference_requires_name_signal():
    assert (
        server.infer_name_from_email_local("kyledavis1960", "Raindrop Raingutters", "Spokane, WA")
        == "Kyle Davis"
    )
    assert (
        server.infer_name_from_email_local("spokepressurewash", "Pacific Exterior Cleaning", "Spokane, WA")
        == ""
    )


# ---------------------------------------------------------------------------
# Identity / dedupe / scoring
# ---------------------------------------------------------------------------


def test_lead_identity_fields_normalize_phone_and_text():
    identity = server.lead_identity_fields(
        {
            "phone": "+1 (509) 555-1234 ext. 9",
            "name": "  Acme   Plumbing  ",
            "address": "123 Main St,\n Spokane, WA",
        }
    )
    assert identity["phone_normalized"] == "5095551234"
    assert identity["name_normalized"] == "acme plumbing"
    assert identity["address_normalized"] == "123 main st, spokane, wa"


def test_find_duplicate_matches_legacy_phone_and_excludes_current_job():
    db = FakeDb(
        leads=[
            {"id": "old", "job_id": "job-1", "phone": "(509) 555-1234", "name": "Acme", "address": "1 Main St"},
            {"id": "same-job", "job_id": "job-2", "phone": "(509) 555-9999", "name": "Other", "address": "2 Main St"},
        ]
    )

    async def run():
        duplicate = await server.find_duplicate(
            {"phone": "+1 509-555-1234", "name": "Acme", "address": "1 Main St"}, "job-2"
        )
        same_job_only = await server.find_duplicate(
            {"phone": "(509) 555-9999", "name": "Other", "address": "2 Main St"}, "job-2"
        )
        return duplicate, same_job_only

    old_db = server.db
    server.db = db
    try:
        duplicate, same_job_only = asyncio.run(run())
    finally:
        server.db = old_db
    assert duplicate["id"] == "old"
    assert same_job_only is None


def test_find_duplicate_matches_legacy_name_and_address_case_insensitively():
    db = FakeDb(
        leads=[
            {
                "id": "old",
                "job_id": "job-1",
                "phone": "",
                "name": "Acme Plumbing",
                "address": "123 Main Street, Spokane, WA 99201",
            }
        ]
    )

    async def run():
        return await server.find_duplicate(
            {
                "phone": "",
                "name": "acme plumbing",
                "address": "123 main street, spokane, wa 99201",
            },
            "job-2",
        )

    old_db = server.db
    server.db = db
    try:
        duplicate = asyncio.run(run())
    finally:
        server.db = old_db
    assert duplicate["id"] == "old"


def test_score_with_review_analysis_is_deterministic_and_caps_bonus():
    lead = {
        "name": "Acme Plumbing",
        "phone": "5095551234",
        "website": "https://acme.example",
        "rating": 4.9,
        "review_count": 120,
    }
    base_score, base_reasons = server.score_with_review_analysis(lead, {})
    repeat_score, _ = server.score_with_review_analysis(lead, {})
    assert base_score == repeat_score
    assert not any("pain point" in reason for reason in base_reasons)

    pain_analysis = {"pain_points": ["a", "b", "c", "d", "e", "f", "g", "h"]}
    with_bonus, bonus_reasons = server.score_with_review_analysis(lead, pain_analysis)
    assert with_bonus == min(base_score + 25, 100)
    assert "8 review pain points" in bonus_reasons

    lead_with_embedded = dict(lead, review_analysis=pain_analysis)
    assert server.score_with_review_analysis(lead_with_embedded) == (with_bonus, bonus_reasons)


# ---------------------------------------------------------------------------
# Email generation / export / response validation
# ---------------------------------------------------------------------------


def test_outreach_email_escapes_html_and_strips_name_newlines():
    subject, body = server.generate_outreach_email(
        {
            "name": "Acme <script>alert(1)</script>\nEvil",
            "review_analysis": {
                "service_opportunities": [
                    {
                        "label": "Reviews <b>low</b>",
                        "service": "Reputation",
                        "pitch_angle": "Fix <img src=x onerror=alert(1)> reviews",
                    }
                ]
            },
            "score_reasons": ["No website"],
        }
    )
    assert "\n" not in subject
    assert "<script>" not in body
    assert "&lt;script&gt;" in body
    assert "<b>low</b>" not in body
    assert "&lt;b&gt;low&lt;/b&gt;" in body
    assert "<img" not in body


def test_request_models_reject_oversized_notes_and_client_context():
    with pytest.raises(ValidationError):
        server.LeadNotesUpdate(notes="x" * 10001)
    with pytest.raises(ValidationError):
        server.ClientErrorRequest(message="boom", context={"payload": "x" * 10001})
    assert server.ClientErrorRequest(message="boom", context={"a": 1}).context == {"a": 1}


async def _read_streaming_response(response):
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
    return b"".join(chunks)


def test_csv_export_sanitizes_formulas_and_keeps_all_rows(monkeypatch):
    leads = []
    for index in range(505):
        leads.append(
            {
                "id": f"lead-{index:03d}",
                "job_id": "job-csv",
                "name": "=cmd|' /C calc'!A0" if index == 0 else f"Lead {index}",
                "phone": "+1 (509) 555-0000" if index == 0 else "5095550000",
                "website": "@evil.example" if index == 0 else "",
                "email": "-evil@example.com" if index == 0 else "",
                "lead_score": index,
                "score_reasons": ["No SSL"],
                "review_analysis": {"pain_points": ["slow"], "service_opportunities": []},
            }
        )
    db = FakeDb(
        scrape_jobs=[{"id": "job-csv", "category": "Roofing\r\nX-Injected: yes", "location": "Spokane, WA"}],
        leads=leads,
    )
    monkeypatch.setattr(server, "db", db)

    response = asyncio.run(server.download_csv("job-csv"))
    raw = asyncio.run(_read_streaming_response(response)).decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(raw)))
    assert len(rows) == 505
    formula_row = next(row for row in rows if row["name"].startswith("'="))
    assert formula_row["phone"].startswith("'+")
    assert formula_row["website"].startswith("'@")
    assert formula_row["email"].startswith("'-")
    assert any(row["name"] == "Lead 1" for row in rows)

    disposition = response.headers["content-disposition"]
    assert "\r" not in disposition and "\n" not in disposition
    assert 'filename="Roofing_X-Injected_yes_Spokane_WA.csv"' in disposition
    assert "filename*=UTF-8''" in disposition


def test_get_all_leads_validates_filters_and_phones_excludes_empty(monkeypatch):
    db = FakeDb(
        leads=[
            {"id": "a", "job_id": "j", "name": "A", "phone": "5095550100", "lead_score": 2},
            {"id": "b", "job_id": "j", "name": "B", "phone": "", "lead_score": 1},
            {"id": "c", "job_id": "j", "name": "C", "lead_score": 0},
            {"id": "d", "job_id": "j", "name": "D", "phone": None, "lead_score": 0},
        ],
        scrape_jobs=[{"id": "j", "category": "Roofing", "location": "Spokane, WA"}],
    )
    monkeypatch.setattr(server, "db", db)

    for args in (("bogus", 1, 50), ("all", 0, 50), ("all", 1, 0), ("all", 1, 201)):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(server.get_all_leads(*args))
        assert exc.value.status_code == 400

    result = asyncio.run(server.get_all_leads("phones", 1, 50))
    assert [lead["id"] for lead in result["leads"]] == ["a"]
    assert result["total"] == 1
    assert result["total_pages"] == 1
    assert result["leads"][0]["source_job"]["category"] == "Roofing"

    sorted_result = asyncio.run(server.get_all_leads("all", 1, 2))
    assert [lead["id"] for lead in sorted_result["leads"]] == ["a", "b"]
    assert sorted_result["total_pages"] == 2


def test_error_log_returns_basename_only(monkeypatch):
    monkeypatch.setattr(
        server,
        "ERROR_LOG_FILE",
        Path("/srv/private/secrets/backend-error.log"),
    )
    db = FakeDb(
        error_logs=[
            {
                "id": "e1",
                "timestamp": "2026-01-01T00:00:00+00:00",
                "message": "boom",
            }
        ]
    )
    monkeypatch.setattr(server, "db", db)
    result = asyncio.run(server.get_error_log())
    assert result["log_file"] == "backend-error.log"
    assert result["total"] == 1


# ---------------------------------------------------------------------------
# Tracking / webhook
# ---------------------------------------------------------------------------


def test_apply_tracking_event_is_monotonic_and_counts_events():
    tracking = {"status": "sent", "sent_at": "T0", "_rev": 0}
    tracking = server.apply_tracking_event(tracking, "email.delivered", "T1")
    assert tracking["status"] == "delivered"
    assert tracking["delivered_at"] == "T1"

    tracking = server.apply_tracking_event(tracking, "email.opened", "T2")
    tracking = server.apply_tracking_event(tracking, "email.opened", "T3")
    assert tracking["status"] == "opened"
    assert tracking["opened_at"] == "T2"
    assert tracking["open_count"] == 2

    tracking = server.apply_tracking_event(tracking, "email.clicked", "T4")
    tracking = server.apply_tracking_event(tracking, "email.delivered", "T5")
    assert tracking["status"] == "clicked"
    assert tracking["delivered_at"] == "T1"
    assert tracking["click_count"] == 1
    assert tracking["clicked_at"] == "T4"
    assert tracking["last_event"] == "email.delivered"
    assert tracking["last_event_at"] == "T5"
    assert tracking["_rev"] == 5


def test_apply_tracking_event_terminal_states_do_not_regress():
    bounced = server.apply_tracking_event(
        {"status": "clicked", "open_count": 2, "click_count": 1}, "email.bounced", "T6"
    )
    assert bounced["status"] == "bounced"
    assert bounced["bounced"] is True

    late_open = server.apply_tracking_event(bounced, "email.opened", "T7")
    assert late_open["status"] == "bounced"
    assert late_open["open_count"] == 3
    late_click = server.apply_tracking_event(late_open, "email.clicked", "T8")
    assert late_click["status"] == "bounced"
    assert late_click["click_count"] == 2

    complained = server.apply_tracking_event(late_click, "email.complained", "T9")
    assert complained["status"] == "complained"
    assert server.apply_tracking_event(complained, "email.delivered", "T10")["status"] == "complained"


def test_append_pipeline_note_preserves_manual_text():
    assert server.append_pipeline_note("", "system") == "system"
    assert server.append_pipeline_note("manual note", "system") == "manual note\nsystem"
    assert server.append_pipeline_note("manual note\n", "system") == "manual note\nsystem"


class FakeWebhook:
    fail = False
    seen = []

    def __init__(self, secret):
        self.secret = secret

    def verify(self, raw_body, headers):
        if FakeWebhook.fail:
            raise ValueError("bad signature")
        FakeWebhook.seen.append((self.secret, raw_body, headers))


def _secret_and_webhook(monkeypatch, secret="whsec_test"):
    monkeypatch.setattr(server, "RESEND_WEBHOOK_SECRET", secret)
    FakeWebhook.fail = False
    FakeWebhook.seen = []
    monkeypatch.setattr(server, "Webhook", FakeWebhook)


def test_webhook_fails_closed_when_secret_missing(monkeypatch):
    _secret_and_webhook(monkeypatch, secret="")
    monkeypatch.setattr(server, "db", FakeDb())
    request = make_request(json.dumps({"type": "email.opened", "data": {"email_id": "E1"}}))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.resend_webhook(request))
    assert exc.value.status_code == 503


def test_webhook_rejects_bad_signature_payload_and_shape(monkeypatch):
    _secret_and_webhook(monkeypatch)
    monkeypatch.setattr(server, "db", FakeDb())

    FakeWebhook.fail = True
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.resend_webhook(make_request("{}")))
    assert exc.value.status_code == 401
    FakeWebhook.fail = False

    invalid_payloads = [
        b"not json",
        b"[]",
        json.dumps({"data": {"email_id": "E1"}}).encode(),
        json.dumps({"type": "email.opened", "data": None}).encode(),
        json.dumps({"type": "email.opened", "data": []}).encode(),
        json.dumps({"type": "email.opened", "data": "E1"}).encode(),
    ]
    for payload in invalid_payloads:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(server.resend_webhook(make_request(payload)))
        assert exc.value.status_code == 400


def test_webhook_click_promotes_and_preserves_manual_notes(monkeypatch):
    _secret_and_webhook(monkeypatch)
    lead = {
        "id": "L1",
        "job_id": "J1",
        "pipeline_status": "contacted",
        "pipeline_notes": "Called owner; wants a quote",
        "email_tracking": {
            "status": "sent",
            "sent_at": "T0",
            "delivered_at": None,
            "opened_at": None,
            "clicked_at": None,
            "bounced": False,
            "open_count": 0,
            "click_count": 0,
            "_rev": 0,
        },
    }
    db = FakeDb(
        leads=[lead],
        email_tracking=[{"email_id": "E1", "lead_id": "L1"}],
        email_events=[],
    )
    monkeypatch.setattr(server, "db", db)
    payload = json.dumps(
        {
            "type": "email.clicked",
            "data": {"email_id": "E1", "click": {"link": "https://example.com"}},
        }
    )

    result = asyncio.run(server.resend_webhook(make_request(payload)))
    assert result == {"status": "processed", "event": "email.clicked", "lead_id": "L1"}
    updated = db.leads.docs[0]
    assert updated["email_tracking"]["status"] == "clicked"
    assert updated["email_tracking"]["click_count"] == 1
    assert updated["email_tracking"]["_rev"] == 1
    assert updated["pipeline_status"] == "interested"
    assert updated["pipeline_notes"].startswith("Called owner; wants a quote\nAuto-marked interested")
    assert len(db.email_events.docs) == 1
    assert db.email_events.docs[0]["event_type"] == "email.clicked"
    assert FakeWebhook.seen[0][0] == "whsec_test"


def test_webhook_click_does_not_clobber_closed_won_or_terminal_tracking(monkeypatch):
    _secret_and_webhook(monkeypatch)
    lead = {
        "id": "L2",
        "pipeline_status": "closed_won",
        "pipeline_notes": "Signed!",
        "email_tracking": {
            "status": "bounced",
            "bounced": True,
            "open_count": 0,
            "click_count": 0,
            "_rev": 4,
        },
    }
    db = FakeDb(
        leads=[lead],
        email_tracking=[{"email_id": "E2", "lead_id": "L2"}],
        email_events=[],
    )
    monkeypatch.setattr(server, "db", db)
    payload = json.dumps({"type": "email.clicked", "data": {"email_id": "E2"}})

    asyncio.run(server.resend_webhook(make_request(payload)))
    updated = db.leads.docs[0]
    assert updated["email_tracking"]["status"] == "bounced"
    assert updated["email_tracking"]["click_count"] == 1
    assert updated["email_tracking"]["_rev"] == 5
    assert updated["pipeline_status"] == "closed_won"
    assert updated["pipeline_notes"] == "Signed!"


def test_webhook_ignores_unknown_email_and_missing_email_id(monkeypatch):
    _secret_and_webhook(monkeypatch)
    db = FakeDb(email_tracking=[], email_events=[], leads=[])
    monkeypatch.setattr(server, "db", db)
    for payload in (
        {"type": "email.opened", "data": {"email_id": "unknown"}},
        {"type": "email.opened", "data": {}},
    ):
        result = asyncio.run(server.resend_webhook(make_request(json.dumps(payload))))
        assert result["status"] == "ignored"
    assert db.email_events.docs == []


def test_get_lead_tracking_returns_data_for_lead_without_tracking(monkeypatch):
    db = FakeDb(
        leads=[{"id": "L3", "job_id": "J1", "name": "Plain Lead"}],
        email_events=[{"id": "ev", "lead_id": "L3", "received_at": "T1"}],
    )
    monkeypatch.setattr(server, "db", db)
    result = asyncio.run(server.get_lead_tracking("L3"))
    assert result["lead_id"] == "L3"
    assert result["tracking"] is None
    assert result["outreach_email_id"] is None
    assert result["outreach_history"] == []
    assert result["events"][0]["id"] == "ev"
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.get_lead_tracking("missing"))
    assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# Send email
# ---------------------------------------------------------------------------


def _email_db(lead=None):
    lead = lead or {
        "id": "L1",
        "job_id": "J1",
        "name": "Acme",
        "pipeline_status": "new",
        "pipeline_notes": "Manual note",
    }
    return FakeDb(leads=[lead], email_tracking=[], error_logs=[])


def _email_request(lead_id="L1", **overrides):
    payload = {
        "lead_id": lead_id,
        "recipient_email": "owner@acme.example",
        "subject": "Quick question",
        "body_html": "<p>Hello</p>",
    }
    payload.update(overrides)
    return server.OutreachEmailRequest(**payload)


def _fake_resend(monkeypatch, *, result=None, error=None, calls=None):
    calls = calls if calls is not None else []

    def send(params):
        calls.append(params)
        if error is not None:
            raise error
        return result

    monkeypatch.setattr(
        server,
        "resend",
        SimpleNamespace(Emails=SimpleNamespace(send=staticmethod(send))),
    )
    return calls


def test_send_email_validates_identity_config_and_lead(monkeypatch):
    db = _email_db()
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "RESEND_API_KEY", "")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.send_outreach_email("L1", _email_request("WRONG")))
    assert exc.value.status_code == 400
    assert "match" in exc.value.detail

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.send_outreach_email("L1", _email_request()))
    assert exc.value.status_code == 400
    assert "not configured" in exc.value.detail

    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.send_outreach_email("missing", _email_request("missing")))
    assert exc.value.status_code == 404


def test_send_email_provider_failure_is_sanitized_and_preserves_lead(monkeypatch):
    db = _email_db()
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test")
    _fake_resend(monkeypatch, error=RuntimeError("provider key sk_live_SECRET exploded"))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.send_outreach_email("L1", _email_request()))
    assert exc.value.status_code == 502
    assert "sk_live_SECRET" not in exc.value.detail
    assert "exploded" not in exc.value.detail
    lead = db.leads.docs[0]
    assert lead["pipeline_status"] == "new"
    assert lead["pipeline_notes"] == "Manual note"
    assert "email_tracking" not in lead
    assert "outreach_history" not in lead
    assert db.error_logs.docs
    assert "sk_live_SECRET" in db.error_logs.docs[0]["message"]


def test_send_email_requires_provider_message_id(monkeypatch):
    db = _email_db()
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test")
    _fake_resend(monkeypatch, result={})

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.send_outreach_email("L1", _email_request()))
    assert exc.value.status_code == 502
    assert "email_tracking" not in db.leads.docs[0]
    assert db.error_logs.docs


def test_send_email_records_history_and_promotes_only_new(monkeypatch):
    db = _email_db()
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test")
    calls = _fake_resend(monkeypatch, result={"id": "email-1"})

    result = asyncio.run(server.send_outreach_email("L1", _email_request()))
    assert result["status"] == "sent"
    assert result["email_id"] == "email-1"
    assert result["pipeline_status"] == "contacted"
    lead = db.leads.docs[0]
    assert lead["pipeline_status"] == "contacted"
    assert lead["outreach_email_id"] == "email-1"
    assert lead["email_tracking"]["status"] == "sent"
    assert lead["email_tracking"]["_rev"] == 0
    assert lead["pipeline_notes"].startswith("Manual note\nEmail sent to owner@acme.example")
    assert len(lead["outreach_history"]) == 1
    assert lead["outreach_history"][0]["email_id"] == "email-1"
    assert calls[0]["to"] == ["owner@acme.example"]
    assert db.email_tracking.docs[0]["email_id"] == "email-1"

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.send_outreach_email("L1", _email_request()))
    assert exc.value.status_code == 409
    assert len(calls) == 1

    asyncio.run(
        server.send_outreach_email(
            "L1", _email_request(subject="Different subject", body_html="<p>Updated</p>")
        )
    )
    assert len(db.leads.docs[0]["outreach_history"]) == 2


@pytest.mark.parametrize("status", ["contacted", "interested", "closed_won", "closed_lost"])
def test_send_email_does_not_downgrade_existing_pipeline_status(monkeypatch, status):
    db = _email_db(
        {
            "id": "L1",
            "job_id": "J1",
            "name": "Acme",
            "pipeline_status": status,
            "pipeline_notes": "",
        }
    )
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "RESEND_API_KEY", "re_test")
    _fake_resend(monkeypatch, result={"id": "email-1"})

    result = asyncio.run(server.send_outreach_email("L1", _email_request()))
    assert result["pipeline_status"] == status
    assert db.leads.docs[0]["pipeline_status"] == status
    assert db.leads.docs[0]["outreach_email_id"] == "email-1"


# ---------------------------------------------------------------------------
# Derived tasks / schedules / recovery
# ---------------------------------------------------------------------------


class FakeBackgroundTasks:
    def __init__(self):
        self.tasks = []

    def add_task(self, func, *args, **kwargs):
        self.tasks.append((func, args, kwargs))


def test_derived_task_claims_atomically_and_rejects_busy_or_invalid_jobs(monkeypatch):
    db = FakeDb(
        scrape_jobs=[
            {"id": "job-done", "status": "completed", "active_task": None},
            {"id": "job-busy", "status": "completed", "active_task": "email_extraction", "active_started_at": datetime.now(timezone.utc).isoformat()},
            {"id": "job-active", "status": "scraping"},
            {"id": "job-empty", "status": "completed", "active_task": None},
            {
                "id": "job-stale",
                "status": "completed",
                "active_task": "email_extraction",
                "active_started_at": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
            },
        ],
        leads=[
            {"id": "lead-1", "job_id": "job-done"},
            {"id": "lead-2", "job_id": "job-busy"},
            {"id": "lead-3", "job_id": "job-stale"},
        ],
    )
    monkeypatch.setattr(server, "db", db)
    tasks = FakeBackgroundTasks()

    async def runner(job_id, run_id):
        return None

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server._start_derived_task("missing", "email_extraction", runner, tasks))
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server._start_derived_task("job-active", "email_extraction", runner, tasks))
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server._start_derived_task("job-empty", "email_extraction", runner, tasks))
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server._start_derived_task("job-busy", "email_extraction", runner, tasks))
    assert exc.value.status_code == 409
    assert tasks.tasks == []

    started = asyncio.run(server._start_derived_task("job-done", "email_extraction", runner, tasks))
    assert started["status"] == "started"
    assert started["run_id"]
    assert tasks.tasks[0][0] is runner
    assert tasks.tasks[0][1] == ("job-done", started["run_id"])
    job = next(job for job in db.scrape_jobs.docs if job["id"] == "job-done")
    assert job["active_task"] == "email_extraction"
    assert job["active_run_id"] == started["run_id"]

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server._start_derived_task("job-done", "email_extraction", runner, tasks))
    assert exc.value.status_code == 409

    stale_started = asyncio.run(server._start_derived_task("job-stale", "enrichment", runner, tasks))
    assert stale_started["status"] == "started"


def test_update_schedule_handles_missing_enable_pause_and_future(monkeypatch):
    future = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db = FakeDb(
        scheduled_jobs=[
            {"id": "disabled", "enabled": False, "frequency": "weekly", "next_run": past},
            {"id": "enabled", "enabled": True, "frequency": "daily", "next_run": future},
            {"id": "expired", "enabled": True, "frequency": "monthly", "next_run": past},
        ]
    )
    monkeypatch.setattr(server, "db", db)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.update_schedule("missing", server.ScheduleToggle(enabled=True)))
    assert exc.value.status_code == 404

    enabled = asyncio.run(server.update_schedule("disabled", server.ScheduleToggle(enabled=True)))
    assert enabled["enabled"] is True
    assert enabled["next_run"] > datetime.now(timezone.utc).isoformat()

    kept = asyncio.run(server.update_schedule("enabled", server.ScheduleToggle(enabled=True)))
    assert kept["next_run"] == future

    refreshed = asyncio.run(server.update_schedule("expired", server.ScheduleToggle(enabled=True)))
    assert refreshed["next_run"] > datetime.now(timezone.utc).isoformat()

    paused = asyncio.run(server.update_schedule("enabled", server.ScheduleToggle(enabled=False)))
    assert paused["enabled"] is False
    job = next(job for job in db.scheduled_jobs.docs if job["id"] == "enabled")
    assert job["enabled"] is False


def test_recover_interrupted_tasks_and_backfill_identities(monkeypatch):
    db = FakeDb(
        scrape_jobs=[
            {
                "id": "derived",
                "status": "extracting_emails",
                "active_task": "email_extraction",
                "active_run_id": "run-1",
                "category": "Roofing",
                "location": "Spokane, WA",
            },
            {
                "id": "owner-stale",
                "status": "completed",
                "owner_status": "running",
                "owner_heartbeat": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
            },
            {
                "id": "owner-fresh",
                "status": "completed",
                "owner_status": "running",
                "owner_heartbeat": datetime.now(timezone.utc).isoformat(),
            },
        ],
        leads=[
            {
                "id": "legacy",
                "phone": "(509) 555-1234",
                "name": "Acme  Plumbing",
                "address": "1 Main St",
            },
            {
                "id": "migrated",
                "phone": "5095550000",
                "name": "Other",
                "address": "2 Main St",
                "phone_normalized": "5095550000",
                "name_normalized": "other",
                "address_normalized": "2 main st",
            },
        ],
        error_logs=[],
    )
    monkeypatch.setattr(server, "db", db)

    async def run():
        recovered = await server.recover_interrupted_tasks()
        updated = await server.backfill_lead_identities()
        return recovered, updated

    recovered, updated = asyncio.run(run())
    assert recovered == 2
    jobs = {job["id"]: job for job in db.scrape_jobs.docs}
    assert jobs["derived"]["status"] == "completed"
    assert jobs["derived"]["active_task"] is None
    assert jobs["derived"]["active_run_id"] is None
    assert "interrupted" in jobs["derived"]["warning_message"]
    assert jobs["owner-stale"]["owner_status"] == "error"
    assert "interrupted" in jobs["owner-stale"]["owner_error"]
    assert jobs["owner-fresh"]["owner_status"] == "running"
    assert "owner_error" not in jobs["owner-fresh"]
    assert len(db.error_logs.docs) == 2
    assert all(doc["level"] == "warning" for doc in db.error_logs.docs)

    assert updated == 1
    legacy = next(lead for lead in db.leads.docs if lead["id"] == "legacy")
    assert legacy["phone_normalized"] == "5095551234"
    assert legacy["name_normalized"] == "acme plumbing"
    assert legacy["address_normalized"] == "1 main st"
    migrated = next(lead for lead in db.leads.docs if lead["id"] == "migrated")
    assert migrated["phone_normalized"] == "5095550000"


def test_delete_job_blocks_active_tasks_and_removes_related_records(monkeypatch):
    db = FakeDb(
        scrape_jobs=[
            {"id": "active", "status": "scraping"},
            {"id": "owner-running", "status": "completed", "owner_status": "running"},
            {"id": "derived", "status": "completed", "active_task": "enrichment"},
            {"id": "deletable", "status": "completed", "category": "Roofing", "location": "Spokane, WA"},
        ],
        leads=[
            {"id": "L1", "job_id": "deletable"},
            {"id": "L2", "job_id": "other"},
        ],
        email_events=[{"id": "EV1", "lead_id": "L1"}, {"id": "EV2", "lead_id": "L2"}],
        email_tracking=[{"email_id": "E1", "lead_id": "L1"}, {"email_id": "E2", "lead_id": "L2"}],
        error_logs=[],
    )
    monkeypatch.setattr(server, "db", db)

    for job_id in ("active", "owner-running", "derived"):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(server.delete_job(job_id))
        assert exc.value.status_code == 409

    result = asyncio.run(server.delete_job("deletable"))
    assert result == {"status": "deleted"}
    assert [lead["id"] for lead in db.leads.docs] == ["L2"]
    assert [event["lead_id"] for event in db.email_events.docs] == ["L2"]
    assert [tracking["lead_id"] for tracking in db.email_tracking.docs] == ["L2"]
    assert [job["id"] for job in db.scrape_jobs.docs] == ["active", "owner-running", "derived"]


def test_unhandled_error_response_includes_cors_headers_for_allowed_origin(monkeypatch):
    db = FakeDb(error_logs=[])
    monkeypatch.setattr(server, "db", db)
    monkeypatch.setattr(server, "CORS_ORIGINS", ["http://localhost:3000"])

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/boom",
        "raw_path": b"/api/boom",
        "query_string": b"",
        "headers": [(b"origin", b"http://localhost:3000")],
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
    }
    response = asyncio.run(server.handle_unhandled_exception(Request(scope, receive), RuntimeError("boom")))
    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"

    scope["headers"] = [(b"origin", b"http://evil.example")]
    response = asyncio.run(server.handle_unhandled_exception(Request(scope, receive), RuntimeError("boom")))
    assert response.status_code == 500
    assert "access-control-allow-origin" not in response.headers
