"""Tests for the cross-check / lookup tool (POST /api/lookup/cross-check)."""

import asyncio
import contextlib
import copy
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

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


JOB1 = {"id": "job-1", "category": "Roofing", "location": "Spokane, WA"}
JOB2 = {"id": "job-2", "category": "Plumbing", "location": "Spokane, WA"}
JOBS = [JOB1, JOB2]


def base_leads():
    return [
        {
            "_id": "mongo-1",
            "id": "lead-1",
            "job_id": "job-1",
            "name": "Acme Roofing LLC",
            "address": "123 Main St, Spokane, WA 99201",
            "phone": "(509) 555-0100",
            "email": "info@acmeroofing.com",
            "website": "https://www.AcmeRoofing.com/",
            "rating": 4.6,
            "review_count": 128,
            "lead_score": 88,
            "pipeline_status": "contacted",
            "unsubscribe_token": "secret-token-1",
            "unsubscribe_token_created_at": "2026-01-01T00:00:00+00:00",
            "internal_notes": "do not leak",
            "owner_info": {
                "owner_name": "Jane Doe",
                "owner_title": "Owner",
                "confidence": "high",
                "confidence_score": 92,
                "origin": "website",
                "personal_email": "jane@acmeroofing.com",
                "personal_phone": "509-555-0199",
                "other_owners": [
                    {
                        "name": "John Smith",
                        "title": "Co-Owner",
                        "confidence": "high",
                    }
                ],
            },
            "owner_review": {"status": "approved", "reviewer": "A"},
        },
        {
            "id": "lead-2",
            "job_id": "job-2",
            "name": "Acme Roofing",
            "address": "123 Main St, Spokane, WA 99201",
            "phone": "5095550100",
            "email": "INFO@acmeroofing.com",
            "website": "acmeroofing.com",
            "rating": 4.1,
            "review_count": 40,
            "lead_score": 71,
            "owner_info": {
                "owner_name": "Jane Doe",
                "owner_title": "Owner",
                "confidence": "medium",
                "confidence_score": 70,
                "origin": "website",
                "personal_email": "jane@acmeroofing.com",
                "personal_phone": "5095550199",
            },
            "owner_review": {"status": "unreviewed"},
            "unsubscribe_token": "secret-token-2",
        },
        {
            "id": "lead-3",
            "job_id": "job-2",
            "name": "Beta Plumbing & Heating Inc.",
            "address": "500 Oak Ave, Suite 200, Spokane, WA 99202",
            "phone": "509-555-0200",
            "email": "office@betaplumbing.com",
            "website": "betaplumbing.com",
            "owner_info": {
                "owner_name": "Robert Brown",
                "owner_title": "President",
                "confidence": "high",
                "confidence_score": 90,
                "personal_email": "rob@betaplumbing.com",
                "personal_phone": "509-555-0299",
            },
        },
        {
            "id": "lead-4",
            "job_id": "job-1",
            "name": "Gamma Electric",
            "address": "77 Pine Rd, Spokane, WA 99203",
            "phone": "509-555-0300",
            "email": "hello@gammaelectric.com",
            "website": "gammaelectric.com",
            "owner_name": "Alice Green",
            "owner_title": "Owner",
            "owner_email": "alice@gammaelectric.com",
            "owner_phone": "509-555-0399",
            "owner_info": {"status": "not_found"},
        },
        {
            "id": "lead-5",
            "job_id": "job-2",
            "name": "Delta Landscaping",
            "address": "9 Elm St, Spokane, WA 99204",
            "phone": "509-555-0400",
            "email": "contact@deltalandscaping.com",
            "website": "deltalandscaping.com",
            "owner_info": {"status": "not_found"},
        },
    ]


def _run(payload, db):
    old_db = server.db
    server.db = db
    try:
        return asyncio.run(
            server.cross_check_lookup(server.CrossCheckRequest(**payload))
        )
    finally:
        server.db = old_db


def xf(payload, leads=None, jobs=None):
    db = FakeDb(
        leads=base_leads() if leads is None else leads,
        scrape_jobs=JOBS if jobs is None else jobs,
        audit_events=[],
    )
    return _run(payload, db), db


def xf_error(payload, db=None):
    if db is None:
        db = FakeDb(leads=base_leads(), scrape_jobs=JOBS, audit_events=[])
    old_db = server.db
    server.db = db
    try:
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.cross_check_lookup(server.CrossCheckRequest(**payload))
            )
        return exc_info.value
    finally:
        server.db = old_db


def run_async(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def test_route_registered():
    routes = [
        (route.path, set(getattr(route, "methods", set())))
        for route in server.app.routes
        if getattr(route, "path", "") == "/api/lookup/cross-check"
    ]
    assert routes, "cross-check route is not registered"
    assert any("POST" in methods for _, methods in routes)


# ---------------------------------------------------------------------------
# Freeform parsing
# ---------------------------------------------------------------------------


def test_freeform_name_address_phone_email():
    fields = server._xc_parse_freeform(
        "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, owner@acme.com"
    )
    assert fields["name"] == "Acme Roofing"
    assert fields["address"] == "123 Main St, Spokane, WA"
    assert fields["phone"] == "509-555-0100"
    assert fields["email"] == "owner@acme.com"
    assert fields["owner_name"] == ""
    assert fields["website"] == ""


def test_freeform_name_and_address_without_commas():
    fields = server._xc_parse_freeform(
        "Acme Roofing 123 Main St Spokane WA 509-555-0100"
    )
    assert fields["name"] == "Acme Roofing"
    assert fields["address"] == "123 Main St Spokane WA"
    assert fields["phone"] == "509-555-0100"


def test_freeform_owner_prefixes():
    fields = server._xc_parse_freeform(
        "Jane Doe | owner: Jane Doe | jane@acme.com | (509) 555-0100"
    )
    assert fields["name"] == "Jane Doe"
    assert fields["owner_name"] == "Jane Doe"
    assert fields["email"] == "jane@acme.com"
    assert fields["phone"] == "(509) 555-0100"


def test_freeform_owner_email_and_phone_prefixes():
    fields = server._xc_parse_freeform(
        "Acme Roofing, owner email: owner@acme.com, owner phone: (509) 555-0199"
    )
    assert fields["name"] == "Acme Roofing"
    assert fields["email"] == ""
    assert fields["owner_email"] == "owner@acme.com"
    assert fields["owner_phone"] == "(509) 555-0199"


def test_freeform_generic_labels_and_website():
    fields = server._xc_parse_freeform(
        "Acme Roofing | phone: 509-555-0100 | email: info@acme.com | website: acme.com"
    )
    assert fields["name"] == "Acme Roofing"
    assert fields["phone"] == "509-555-0100"
    assert fields["email"] == "info@acme.com"
    assert fields["website"] == "acme.com"


def test_freeform_all_labelled_fields():
    fields = server._xc_parse_freeform(
        "name: Acme Roofing, address: 123 Main St, phone: 509-555-0100, "
        "email: info@acme.com, website: acme.com, owner: Jane Doe"
    )
    assert fields["name"] == "Acme Roofing"
    assert fields["address"] == "123 Main St"
    assert fields["phone"] == "509-555-0100"
    assert fields["email"] == "info@acme.com"
    assert fields["website"] == "acme.com"
    assert fields["owner_name"] == "Jane Doe"


def test_freeform_address_first():
    fields = server._xc_parse_freeform(
        "123 Main St, Spokane, WA 99201, (509) 555-0100, info@acme.com"
    )
    assert fields["name"] == ""
    assert fields["address"] == "123 Main St, Spokane, WA 99201"
    assert fields["phone"] == "(509) 555-0100"
    assert fields["email"] == "info@acme.com"


def test_freeform_preserves_numeric_business_name():
    fields = server._xc_parse_freeform("24 Hour Plumbing, 123 Main St")
    assert fields["name"] == "24 Hour Plumbing"
    assert fields["address"] == "123 Main St"


def test_freeform_two_emails_and_two_phones():
    fields = server._xc_parse_freeform(
        "Acme Roofing, info@acme.com, owner@acme.com, 509-555-0100, 509-555-0199"
    )
    assert fields["email"] == "info@acme.com"
    assert fields["owner_email"] == "owner@acme.com"
    assert fields["phone"] == "509-555-0100"
    assert fields["owner_phone"] == "509-555-0199"


def test_freeform_bare_domain_and_url():
    assert server._xc_parse_freeform("Acme Roofing - acme.com")["website"] == "acme.com"
    assert (
        server._xc_parse_freeform("Acme Roofing, https://www.acme.com/contact")[
            "website"
        ]
        == "https://www.acme.com/contact"
    )


def test_freeform_blank():
    fields = server._xc_parse_freeform("   ")
    assert all(value == "" for value in fields.values())


# ---------------------------------------------------------------------------
# Pasted text / header / structured row parsing
# ---------------------------------------------------------------------------


def test_parse_text_header_reordered_and_quoted():
    text = (
        'email, business name, address, phone\n'
        '"info@acmeroofing.com","Acme Roofing, Inc.","123 Main St, Spokane, WA","509-555-0100"'
    )
    rows = server._xc_parse_text(text)
    assert len(rows) == 1
    fields = rows[0]["fields"]
    assert fields["email"] == "info@acmeroofing.com"
    assert fields["name"] == "Acme Roofing, Inc."
    assert fields["address"] == "123 Main St, Spokane, WA"
    assert fields["phone"] == "509-555-0100"
    assert rows[0]["source"] == "text"
    assert rows[0]["raw"].startswith('"info@acmeroofing.com"')


def test_parse_text_full_header_aliases():
    text = (
        "\ufeffname,address,phone,email,website,owner_name,owner_phone,owner_email\r\n"
        "Acme Roofing,123 Main St,509-555-0100,info@acme.com,acme.com,Jane Doe,"
        "509-555-0199,jane@acme.com\r\n"
        "\r\n"
    )
    rows = server._xc_parse_text(text)
    assert len(rows) == 1
    assert rows[0]["fields"] == {
        "name": "Acme Roofing",
        "address": "123 Main St",
        "phone": "509-555-0100",
        "email": "info@acme.com",
        "website": "acme.com",
        "owner_name": "Jane Doe",
        "owner_phone": "509-555-0199",
        "owner_email": "jane@acme.com",
    }


def test_parse_text_tab_pipe_semicolon_delimiters():
    for delimiter in ("\t", "|", ";"):
        text = delimiter.join(
            ["Acme Roofing", "123 Main St", "info@acme.com", "509-555-0100"]
        )
        rows = server._xc_parse_text(text)
        assert len(rows) == 1, delimiter
        fields = rows[0]["fields"]
        assert fields["name"] == "Acme Roofing", delimiter
        assert fields["address"] == "123 Main St", delimiter
        assert fields["email"] == "info@acme.com", delimiter
        assert fields["phone"] == "509-555-0100", delimiter


def test_parse_text_headerless_csv_line():
    text = "Acme Roofing,123 Main St,Spokane,WA,info@acme.com"
    rows = server._xc_parse_text(text)
    assert len(rows) == 1
    fields = rows[0]["fields"]
    assert fields["name"] == "Acme Roofing"
    assert fields["address"] == "123 Main St, Spokane, WA"
    assert fields["email"] == "info@acme.com"


def test_parse_text_single_column_header():
    rows = server._xc_parse_text("name\nAcme Roofing\nBeta Plumbing")
    assert [row["fields"]["name"] for row in rows] == ["Acme Roofing", "Beta Plumbing"]


def test_parse_text_keeps_hash_lines_and_drops_blank_lines():
    rows = server._xc_parse_text("\n  \n# Notes\nAcme Roofing\n\n")
    assert len(rows) == 2
    assert rows[0]["fields"]["name"] == "# Notes"
    assert rows[1]["fields"]["name"] == "Acme Roofing"


def test_parse_text_skips_fully_empty_rows():
    rows = server._xc_parse_text("name,email\n,\nAcme Roofing,info@acme.com\n , \n")
    assert len(rows) == 1
    assert rows[0]["fields"]["name"] == "Acme Roofing"


def test_parse_text_single_identifier_line_is_not_header():
    rows = server._xc_parse_text("info@acme.com\n509-555-0100\nhttps://acme.com\n")
    assert len(rows) == 3
    assert rows[0]["fields"]["email"] == "info@acme.com"
    assert rows[1]["fields"]["phone"] == "509-555-0100"
    assert rows[2]["fields"]["website"] == "https://acme.com"


def test_rows_to_inputs_cleans_and_lowercases():
    rows = [
        server.CrossCheckRow(
            name="  Acme   Roofing  ",
            email="  INFO@Acme.COM ",
            owner_email="Owner@Acme.com",
            phone=" (509) 555-0100 ",
        ),
        server.CrossCheckRow(name="   "),
    ]
    inputs = server._xc_rows_to_inputs(rows)
    assert len(inputs) == 1
    fields = inputs[0]["fields"]
    assert fields["name"] == "Acme Roofing"
    assert fields["email"] == "info@acme.com"
    assert fields["owner_email"] == "owner@acme.com"
    assert fields["phone"] == "(509) 555-0100"
    assert inputs[0]["source"] == "rows"
    assert inputs[0]["raw"] == ""


def test_rows_truncate_long_fields():
    row = server.CrossCheckRow(name="A" * 500, email="B" * 500)
    inputs = server._xc_rows_to_inputs([row])
    fields = inputs[0]["fields"]
    assert len(fields["name"]) == 300
    assert len(fields["email"]) == 320


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_validation_empty_payload():
    exc = xf_error({})
    assert exc.status_code == 400
    assert exc.detail == "Provide a pasted list of leads or structured rows to cross-check"
    assert xf_error({"text": "   \n  "}).status_code == 400
    assert xf_error({"rows": []}).status_code == 400


def test_validation_all_empty_rows():
    exc = xf_error({"rows": [{"name": "  "}, {}]})
    assert exc.status_code == 400
    assert exc.detail == "Provide a pasted list of leads or structured rows to cross-check"


def test_validation_unparseable_text():
    exc = xf_error({"text": "---\n|||"})
    assert exc.status_code == 400
    assert exc.detail == "No valid lead rows were found in the pasted text"


def test_validation_text_too_long():
    exc = xf_error({"text": "A" * 50001})
    assert exc.status_code == 400
    assert exc.detail == "text must be 50,000 characters or fewer"


def test_validation_text_at_limit_is_accepted():
    response, _ = xf({"text": "Acme Roofing" + " " * 49987})
    assert response["summary"]["inputs"] == 1
    assert response["summary"]["matched_inputs"] == 1


def test_validation_too_many_text_lines():
    text = "\n".join(f"Lead {index}" for index in range(501))
    exc = xf_error({"text": text})
    assert exc.status_code == 400
    assert exc.detail == "At most 500 rows can be cross-checked at a time"


def test_validation_too_many_rows():
    rows = [{"name": f"Lead {index}"} for index in range(501)]
    exc = xf_error({"rows": rows})
    assert exc.status_code == 400
    assert exc.detail == "At most 500 rows can be cross-checked at a time"


def test_validation_parsed_total_over_limit():
    text = "\n".join(f"Lead {index}" for index in range(500))
    exc = xf_error({"text": text, "rows": [{"name": "One Too Many"}]})
    assert exc.status_code == 400
    assert exc.detail == "At most 500 rows can be cross-checked at a time"


def test_validation_five_hundred_lines_accepted():
    text = "\n".join(f"Lead {index}" for index in range(500))
    response, _ = xf({"text": text}, leads=[])
    assert response["summary"]["inputs"] == 500
    assert response["summary"]["unmatched_inputs"] == 500


def test_validation_max_results_bounds():
    for value in (0, 201, -5):
        exc = xf_error({"text": "Acme Roofing", "max_results": value})
        assert exc.status_code == 400
        assert exc.detail == "max_results must be between 1 and 200"


def test_validation_max_results_boundaries_accepted():
    for value in (1, 200):
        response, _ = xf({"text": "Acme Roofing", "max_results": value})
        assert response["summary"]["matched_inputs"] == 1


def test_validation_unknown_job_returns_404():
    exc = xf_error({"text": "Acme Roofing", "job_id": "missing-job"})
    assert exc.status_code == 404
    assert exc.detail == "Job not found"


def test_validation_job_without_scrape_jobs_collection_returns_404():
    db = FakeDb(leads=base_leads(), audit_events=[])
    exc = xf_error({"text": "Acme Roofing", "job_id": "job-1"}, db=db)
    assert exc.status_code == 404
    assert exc.detail == "Job not found"


def test_validation_all_jobs_ignores_missing_job():
    db = FakeDb(leads=base_leads(), audit_events=[])
    response = _run(
        {"text": "Acme Roofing", "job_id": "missing-job", "all_jobs": True}, db
    )
    assert response["scope"]["all_jobs"] is True
    assert response["scope"]["job_id"] is None
    assert response["scope"]["job"] is None
    assert response["scope"]["scanned_leads"] == 5


# ---------------------------------------------------------------------------
# Endpoint: parsing combinations, scope, response shape
# ---------------------------------------------------------------------------


def test_text_and_rows_combined_order_and_sources():
    payload = {
        "text": "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA",
        "rows": [{"name": "Acme Roofing", "email": "info@acmeroofing.com"}],
    }
    response, _ = xf(payload)
    assert response["summary"]["inputs"] == 2
    assert [item["source"] for item in response["inputs"]] == ["text", "rows"]
    assert response["inputs"][0]["fields"]["name"] == "Zeta Window Cleaning"
    assert response["inputs"][1]["fields"]["name"] == "Acme Roofing"
    assert response["inputs"][1]["raw"] == ""
    assert response["inputs"][0]["matched"] is False
    assert response["inputs"][1]["matched"] is True


def test_header_only_text_with_rows_is_allowed():
    payload = {
        "text": "name,email\n",
        "rows": [{"name": "Acme Roofing", "phone": "509-555-0100", "job_id": "job-2"}],
    }
    response, _ = xf(payload)
    assert response["summary"]["inputs"] == 1
    assert response["inputs"][0]["source"] == "rows"
    assert response["summary"]["matched_inputs"] == 1


def test_rows_with_extra_fields_are_ignored():
    payload = {
        "rows": [
            {
                "name": "Zeta Window Cleaning",
                "job_id": "job-1",
                "unsubscribe_token": "evil",
                "extra": "ignored",
            }
        ]
    }
    response, _ = xf(payload)
    assert response["summary"]["unmatched_inputs"] == 1
    assert response["unmatched"][0]["fields"] == {
        "name": "Zeta Window Cleaning",
        "address": "",
        "phone": "",
        "email": "",
        "website": "",
        "owner_name": "",
        "owner_phone": "",
        "owner_email": "",
    }


def test_response_shape_and_no_internal_leakage():
    payload = {
        "text": (
            "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, "
            "info@acmeroofing.com\n"
            "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA"
        )
    }
    response, db = xf(payload)
    assert set(response) == {
        "generated_at",
        "scope",
        "summary",
        "inputs",
        "clusters",
        "unmatched",
    }
    assert set(response["scope"]) == {"all_jobs", "job_id", "job", "scanned_leads"}
    assert set(response["summary"]) == {
        "inputs",
        "matched_inputs",
        "unmatched_inputs",
        "matched_leads",
        "clusters",
        "cross_job_clusters",
        "scanned_leads",
        "truncated_inputs",
    }
    assert response["summary"] == {
        "inputs": 2,
        "matched_inputs": 1,
        "unmatched_inputs": 1,
        "matched_leads": 2,
        "clusters": 1,
        "cross_job_clusters": 1,
        "scanned_leads": 5,
        "truncated_inputs": 0,
    }
    assert set(response["inputs"][0]) == {
        "input_index",
        "source",
        "raw",
        "fields",
        "matched",
        "match_count",
        "matches_truncated",
        "matches",
        "cluster_ids",
    }
    assert set(response["unmatched"][0]) == {
        "input_index",
        "source",
        "raw",
        "fields",
    }
    cluster = response["clusters"][0]
    assert set(cluster) == {
        "cluster_id",
        "label",
        "confidence",
        "match_score_max",
        "cross_job",
        "signals",
        "input_indexes",
        "input_count",
        "lead_count",
        "lead_ids",
        "jobs",
        "leads",
        "owners",
        "shared",
    }
    assert set(cluster["shared"]) == {
        "emails",
        "phones",
        "domains",
        "addresses",
        "owner_names",
        "owner_emails",
        "owner_phones",
    }
    assert cluster["input_count"] == 1
    assert cluster["input_indexes"] == [0]
    assert cluster["lead_count"] == 2
    assert cluster["lead_ids"] == ["lead-1", "lead-2"]
    assert cluster["cross_job"] is True
    assert [job["id"] for job in cluster["jobs"]] == ["job-2", "job-1"]
    assert cluster["confidence"] == "high"
    assert cluster["match_score_max"] == 100
    assert cluster["label"] == "Acme Roofing LLC"
    assert set(cluster["leads"][0]) == {
        "lead_id",
        "name",
        "address",
        "phone",
        "email",
        "website",
        "rating",
        "review_count",
        "lead_score",
        "pipeline_status",
        "job_id",
        "job",
        "owner",
        "matched_on",
        "match_score",
        "confidence",
        "evidence",
    }
    assert set(cluster["leads"][0]["owner"]) == {
        "name",
        "title",
        "email",
        "phone",
        "confidence",
        "confidence_score",
        "review_status",
        "origin",
    }
    assert set(cluster["owners"][0]) == {
        "owner_name",
        "owner_title",
        "owner_email",
        "owner_phone",
        "lead_ids",
        "lead_count",
        "jobs",
        "confidence",
        "confidence_score",
        "review_statuses",
        "overridden",
    }
    assert set(response["unmatched"][0]["fields"]) == {
        "name",
        "address",
        "phone",
        "email",
        "website",
        "owner_name",
        "owner_phone",
        "owner_email",
    }
    dump = json.dumps(response)
    for forbidden in (
        "unsubscribe_token",
        "secret-token",
        "mongo-1",
        "internal_notes",
        "do not leak",
    ):
        assert forbidden not in dump
    keys = []

    def collect_keys(value):
        if isinstance(value, dict):
            for key, item in value.items():
                keys.append(key)
                collect_keys(item)
        elif isinstance(value, list):
            for item in value:
                collect_keys(item)

    collect_keys(response)
    assert "_id" not in keys
    assert not any(
        "unsubscribe" in key or "internal" in key or key.startswith("_") for key in keys
    )
    assert response["inputs"][0]["cluster_ids"] == ["cluster-1"]
    assert response["unmatched"][0]["input_index"] == 1


def test_response_does_not_leak_unmatched_inputs_into_other_fields():
    response, _ = xf({"text": "info@acmeroofing.com"})
    dump = json.dumps(response)
    assert "unsubscribe_token" not in dump
    assert "owner_review" not in dump


def test_primary_cluster_fields_and_matches():
    payload = {
        "text": (
            "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, "
            "info@acmeroofing.com"
        )
    }
    response, _ = xf(payload)
    item = response["inputs"][0]
    assert item["matched"] is True
    assert item["match_count"] == 2
    assert item["matches_truncated"] is False
    assert [match["lead_id"] for match in item["matches"]] == ["lead-1", "lead-2"]
    for match in item["matches"]:
        assert match["match_score"] == 100
        assert match["confidence"] == "high"
        assert match["matched_on"] == ["email", "phone", "name+address", "name"]
        assert len(match["evidence"]) == len(match["matched_on"])
        assert all(isinstance(text, str) and text for text in match["evidence"])
    by_id = {match["lead_id"]: match for match in item["matches"]}
    lead1 = by_id["lead-1"]
    assert lead1["name"] == "Acme Roofing LLC"
    assert lead1["job"] == {"id": "job-1", "category": "Roofing", "location": "Spokane, WA"}
    assert lead1["rating"] == 4.6
    assert lead1["review_count"] == 128
    assert lead1["lead_score"] == 88
    assert lead1["pipeline_status"] == "contacted"
    assert lead1["owner"] == {
        "name": "Jane Doe",
        "title": "Owner",
        "email": "jane@acmeroofing.com",
        "phone": "509-555-0199",
        "confidence": "high",
        "confidence_score": 92,
        "review_status": "approved",
        "origin": "website",
    }
    lead2 = by_id["lead-2"]
    assert lead2["pipeline_status"] == "new"
    assert lead2["owner"]["confidence"] == "medium"
    assert lead2["owner"]["confidence_score"] == 70
    assert lead2["owner"]["review_status"] == "unreviewed"


def test_cluster_shared_and_owners_aggregation():
    response, _ = xf(
        {
            "text": (
                "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, "
                "info@acmeroofing.com"
            )
        }
    )
    cluster = response["clusters"][0]
    assert cluster["shared"] == {
        "emails": ["info@acmeroofing.com"],
        "phones": ["5095550100"],
        "domains": ["acmeroofing.com"],
        "addresses": ["123 Main St, Spokane, WA 99201"],
        "owner_names": ["Jane Doe", "John Smith"],
        "owner_emails": ["jane@acmeroofing.com"],
        "owner_phones": ["5095550199"],
    }
    owners = cluster["owners"]
    assert [owner["owner_name"] for owner in owners] == ["Jane Doe", "John Smith"]
    jane = owners[0]
    assert jane["owner_title"] == "Owner"
    assert jane["owner_email"] == "jane@acmeroofing.com"
    assert jane["owner_phone"] == "509-555-0199"
    assert jane["lead_ids"] == ["lead-1", "lead-2"]
    assert jane["lead_count"] == 2
    assert [job["id"] for job in jane["jobs"]] == ["job-2", "job-1"]
    assert jane["confidence"] == "high"
    assert jane["confidence_score"] == 92
    assert jane["review_statuses"] == ["approved", "unreviewed"]
    assert jane["overridden"] is False
    john = owners[1]
    assert john["lead_ids"] == ["lead-1"]
    assert john["confidence_score"] == 90
    assert john["confidence"] == "high"


def test_job_scope_limits_matches_and_scope_metadata():
    payload = {
        "text": "Acme Roofing, 123 Main St, Spokane, WA, info@acmeroofing.com",
        "job_id": "job-1",
    }
    response, _ = xf(payload)
    assert response["scope"] == {
        "all_jobs": False,
        "job_id": "job-1",
        "job": JOB1,
        "scanned_leads": 2,
    }
    assert response["summary"]["scanned_leads"] == 2
    assert response["summary"]["matched_leads"] == 1
    assert response["clusters"][0]["lead_ids"] == ["lead-1"]
    assert response["clusters"][0]["cross_job"] is False
    assert [job["id"] for job in response["clusters"][0]["jobs"]] == ["job-1"]
    match = response["inputs"][0]["matches"][0]
    assert match["lead_id"] == "lead-1"


def test_job_scope_with_no_matches():
    payload = {"text": "Gamma Electric", "job_id": "job-2"}
    response, _ = xf(payload)
    assert response["summary"]["matched_inputs"] == 0
    assert response["summary"]["matched_leads"] == 0
    assert response["clusters"] == []
    assert response["unmatched"][0]["input_index"] == 0
    assert response["inputs"][0]["cluster_ids"] == []


def test_all_jobs_flag_overrides_job_id():
    payload = {
        "text": "Acme Roofing",
        "job_id": "job-1",
        "all_jobs": True,
    }
    response, _ = xf(payload)
    assert response["scope"]["all_jobs"] is True
    assert response["scope"]["job_id"] is None
    assert response["scope"]["job"] is None
    assert response["scope"]["scanned_leads"] == 5
    assert response["summary"]["matched_leads"] == 2
    assert response["clusters"][0]["cross_job"] is True


def test_no_leads_collection_returns_empty_result():
    db = FakeDb(scrape_jobs=JOBS, audit_events=[])
    response = _run({"text": "Acme Roofing"}, db)
    assert response["summary"]["scanned_leads"] == 0
    assert response["summary"]["matched_inputs"] == 0
    assert response["clusters"] == []
    assert response["unmatched"][0]["fields"]["name"] == "Acme Roofing"


def test_empty_leads_collection_returns_empty_result():
    response, _ = xf({"text": "Acme Roofing"}, leads=[])
    assert response["summary"]["scanned_leads"] == 0
    assert response["summary"]["clusters"] == 0


def test_leads_without_id_are_counted_but_not_matched():
    leads = base_leads() + [
        {"name": "Acme Roofing", "email": "info@acmeroofing.com", "job_id": "job-1"}
    ]
    response, _ = xf({"text": "info@acmeroofing.com"}, leads=leads)
    assert response["summary"]["scanned_leads"] == 6
    assert response["summary"]["matched_leads"] == 2
    assert all(
        match["lead_id"] != "" for match in response["inputs"][0]["matches"]
    )


# ---------------------------------------------------------------------------
# Matching signals and confidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload,expected_score,expected_signals",
    [
        (
            {"text": "info@acmeroofing.com", "job_id": "job-1"},
            100,
            ["email"],
        ),
        (
            {"text": "jane@acmeroofing.com", "job_id": "job-1"},
            90,
            ["owner_email"],
        ),
        (
            {"rows": [{"email": "jane@acmeroofing.com", "job_id": "job-1"}], "job_id": "job-1"},
            90,
            ["owner_email"],
        ),
        (
            {"rows": [{"owner_email": "jane@acmeroofing.com"}], "job_id": "job-1"},
            90,
            ["owner_email"],
        ),
        (
            {"rows": [{"owner_email": "info@acmeroofing.com"}], "job_id": "job-1"},
            90,
            ["email"],
        ),
        (
            {"rows": [{"phone": "5095550100"}], "job_id": "job-1"},
            100,
            ["phone"],
        ),
        (
            {"rows": [{"phone": "5550100"}], "job_id": "job-1"},
            85,
            ["phone"],
        ),
        (
            {"rows": [{"phone": "509-555-0199"}], "job_id": "job-1"},
            90,
            ["owner_phone"],
        ),
        (
            {"rows": [{"owner_phone": "509-555-0100"}], "job_id": "job-1"},
            90,
            ["phone"],
        ),
        (
            {"rows": [{"owner_phone": "5095550199"}], "job_id": "job-1"},
            100,
            ["owner_phone"],
        ),
        (
            {"rows": [{"website": "www.acmeroofing.com"}], "job_id": "job-1"},
            90,
            ["website"],
        ),
        (
            {"text": "Acme Roofing", "job_id": "job-1"},
            55,
            ["name"],
        ),
        (
            {"text": "Acme Roofing LLC", "job_id": "job-1"},
            55,
            ["name"],
        ),
        (
            {"text": "Acme Roofing, 123 Main St, Spokane, WA", "job_id": "job-1"},
            100,
            ["name+address", "name"],
        ),
        (
            {"rows": [{"name": "Acme Roofng", "address": "123 Main St, Spokane, WA"}], "job_id": "job-1"},
            100,
            ["name_fuzzy+address", "name_fuzzy"],
        ),
        (
            {"rows": [{"name": "Acme Roofng"}], "job_id": "job-1"},
            50,
            ["name_fuzzy"],
        ),
        (
            {"text": "123 Main St, Spokane, WA", "job_id": "job-1"},
            50,
            ["address"],
        ),
        (
            {"rows": [{"name": "Wrong Name", "address": "123 Main St, Spokane, WA"}], "job_id": "job-1"},
            None,
            None,
        ),
        (
            {"rows": [{"owner_name": "Doe, Jane"}], "job_id": "job-1"},
            80,
            ["owner_name"],
        ),
        (
            {"text": "Jane Doe", "job_id": "job-1"},
            80,
            ["owner_name"],
        ),
        (
            {"rows": [{"name": "Acme Roofing", "phone": "509-555-0100", "website": "acmeroofing.com"}], "job_id": "job-1"},
            100,
            ["phone", "website", "name"],
        ),
    ],
)
def test_matching_signals(payload, expected_score, expected_signals):
    response, _ = xf(payload)
    matches = response["inputs"][0]["matches"]
    if expected_score is None:
        assert matches == []
        assert response["inputs"][0]["matched"] is False
        return
    assert len(matches) == 1
    match = matches[0]
    assert match["lead_id"] == "lead-1"
    assert match["match_score"] == expected_score
    assert match["matched_on"] == expected_signals
    expected_confidence = server._xc_confidence(expected_score)
    assert match["confidence"] == expected_confidence
    assert len(match["evidence"]) == len(expected_signals)


def test_owner_name_match_against_multiple_leads():
    response, _ = xf({"text": "Jane Doe"})
    assert response["summary"]["matched_inputs"] == 1
    assert response["summary"]["matched_leads"] == 2
    assert response["summary"]["clusters"] == 1
    assert response["clusters"][0]["cross_job"] is True
    for match in response["inputs"][0]["matches"]:
        assert match["match_score"] == 80
        assert match["matched_on"] == ["owner_name"]
        assert match["confidence"] == "medium"


def test_fuzzy_owner_name_match():
    leads = [
        {
            "id": "fuzzy-lead",
            "job_id": "job-1",
            "name": "Smith Consulting",
            "owner_info": {
                "owner_name": "Jonathan Smith",
                "confidence": "high",
                "confidence_score": 90,
            },
        }
    ]
    response, _ = xf(
        {"rows": [{"owner_name": "Jonathon Smith"}], "all_jobs": True}, leads=leads
    )
    match = response["inputs"][0]["matches"][0]
    assert match["lead_id"] == "fuzzy-lead"
    assert match["match_score"] == 55
    assert match["matched_on"] == ["owner_name_fuzzy"]
    assert match["confidence"] == "low"


def test_owner_fallback_fields_and_review_status():
    response, _ = xf({"rows": [{"owner_phone": "509-555-0399"}], "job_id": "job-1"})
    match = response["inputs"][0]["matches"][0]
    assert match["lead_id"] == "lead-4"
    assert match["owner"] == {
        "name": "Alice Green",
        "title": "Owner",
        "email": "alice@gammaelectric.com",
        "phone": "509-555-0399",
        "confidence": "",
        "confidence_score": 0,
        "review_status": "unreviewed",
        "origin": "",
    }
    assert match["matched_on"] == ["owner_phone"]
    assert match["match_score"] == 100


def test_owner_override_is_reflected_and_flagged_in_cluster_owners():
    leads = base_leads()
    for lead in leads:
        if lead["id"] == "lead-2":
            lead["owner_info"] = {
                "owner_name": "Jane Doe",
                "owner_title": "Managing Member",
                "confidence": "high",
                "confidence_score": 96,
                "origin": "manual_override",
                "personal_email": "jane.doe@acmeroofing.com",
                "personal_phone": "509-555-0199",
            }
            lead["owner_review"] = {
                "status": "overridden",
                "reviewer": "B",
                "override": {"owner_name": "Jane Doe", "confidence": "high"},
            }
    response, _ = xf({"text": "info@acmeroofing.com"}, leads=leads)
    cluster = response["clusters"][0]
    jane = next(owner for owner in cluster["owners"] if owner["owner_name"] == "Jane Doe")
    assert jane["overridden"] is True
    assert "overridden" in jane["review_statuses"]
    assert jane["confidence_score"] == 96
    assert jane["confidence"] == "high"
    assert jane["owner_email"] == "jane@acmeroofing.com"
    lead2 = next(match for match in cluster["leads"] if match["lead_id"] == "lead-2")
    assert lead2["owner"]["origin"] == "manual_override"
    assert lead2["owner"]["review_status"] == "overridden"
    assert lead2["owner"]["confidence_score"] == 96


def test_address_prefix_and_unit_handling():
    response, _ = xf(
        {"rows": [{"address": "500 Oak Ave, Spokane, WA"}], "all_jobs": True}
    )
    match = response["inputs"][0]["matches"][0]
    assert match["lead_id"] == "lead-3"
    assert match["matched_on"] == ["address"]
    assert match["match_score"] == 50
    response2, _ = xf(
        {"rows": [{"address": "500 Oak Ave, Suite 200, Spokane, WA 99202"}], "job_id": "job-2"}
    )
    assert response2["inputs"][0]["matches"][0]["lead_id"] == "lead-3"


def test_multiple_signals_score_is_capped_at_100():
    response, _ = xf(
        {
            "rows": [
                {
                    "email": "info@acmeroofing.com",
                    "phone": "509-555-0100",
                    "owner_email": "jane@acmeroofing.com",
                    "owner_phone": "509-555-0199",
                    "website": "acmeroofing.com",
                    "name": "Acme Roofing",
                    "address": "123 Main St, Spokane, WA",
                    "owner_name": "Jane Doe",
                }
            ],
            "job_id": "job-1",
        }
    )
    match = response["inputs"][0]["matches"][0]
    assert match["match_score"] == 100
    assert match["confidence"] == "high"
    assert match["matched_on"] == [
        "email",
        "owner_email",
        "phone",
        "owner_phone",
        "website",
        "name+address",
        "owner_name",
        "name",
    ]


def test_owner_with_main_owner_and_other_owners_is_not_duplicated():
    candidate = server._xc_build_profile(
        {
            "id": "p1",
            "name": "Acme",
            "owner_info": {
                "owner_name": "Jane Doe",
                "other_owners": [
                    {"name": "Jane Doe", "confidence": "high"},
                    {"name": "John Smith", "confidence": "high"},
                ],
            },
            "owner_name": "Jane Doe",
        }
    )
    assert [entry["name"] for entry in candidate["owner_entries"]] == [
        "Jane Doe",
        "John Smith",
    ]


def test_profile_email_and_phone_normalization():
    profile = server._xc_build_profile(
        {
            "id": "p2",
            "name": "Acme Roofing LLC",
            "address": "123 Main St, Spokane, WA 99201",
            "email": "INFO@Acme.com",
            "website": "https://www.ACME.com/path",
            "phone": "+1 (509) 555-0100",
            "owner_info": {
                "website_email": "sales@acme.com",
                "personal_email": "Jane@Acme.com",
                "personal_phone": "1-509-555-0199",
            },
        }
    )
    assert profile["emails"] == {"info@acme.com", "sales@acme.com"}
    assert profile["owner_emails"] == {"jane@acme.com"}
    assert profile["phone_norms"] == {"5095550100"}
    assert profile["owner_phone_norms"] == {"5095550199"}
    assert profile["domain"] == "acme.com"
    assert profile["name_norm"] == "acme roofing"
    assert profile["address_norm"] == "123 main street spokane wa 99201"


# ---------------------------------------------------------------------------
# Clusters, union, truncation, ordering
# ---------------------------------------------------------------------------


def test_multi_input_same_lead_cluster():
    payload = {
        "text": "info@acmeroofing.com\n509-555-0100\nAcme Roofing",
        "job_id": "job-1",
    }
    response, _ = xf(payload)
    assert response["summary"]["inputs"] == 3
    assert response["summary"]["matched_inputs"] == 3
    assert response["summary"]["matched_leads"] == 1
    assert response["summary"]["clusters"] == 1
    cluster = response["clusters"][0]
    assert cluster["lead_ids"] == ["lead-1"]
    assert cluster["input_count"] == 3
    assert cluster["input_indexes"] == [0, 1, 2]
    assert cluster["match_score_max"] == 100
    assert cluster["signals"] == ["email", "phone", "name"]
    lead = cluster["leads"][0]
    assert lead["match_score"] == 100
    assert lead["matched_on"] == ["email", "phone", "name"]
    assert all(item["cluster_ids"] == ["cluster-1"] for item in response["inputs"])


def test_single_input_bridges_two_unrelated_leads():
    leads = [
        {
            "id": "bridge-x",
            "job_id": "job-1",
            "name": "X Co",
            "email": "x@example.com",
            "phone": "509-555-0600",
        },
        {
            "id": "bridge-y",
            "job_id": "job-2",
            "name": "Y Co",
            "email": "y@example.com",
            "phone": "509-555-0700",
        },
    ]
    payload = {
        "rows": [{"email": "x@example.com", "phone": "509-555-0700"}],
        "all_jobs": True,
    }
    response, _ = xf(payload, leads=leads)
    assert response["summary"]["matched_inputs"] == 1
    assert response["summary"]["matched_leads"] == 2
    assert response["summary"]["clusters"] == 1
    cluster = response["clusters"][0]
    assert cluster["lead_ids"] == ["bridge-x", "bridge-y"]
    assert cluster["input_count"] == 1
    assert cluster["input_indexes"] == [0]
    assert cluster["cross_job"] is True
    assert [job["id"] for job in cluster["jobs"]] == ["job-2", "job-1"]
    assert cluster["match_score_max"] == 100
    assert cluster["label"] == "X Co"
    by_id = {match["lead_id"]: match for match in response["inputs"][0]["matches"]}
    assert by_id["bridge-x"]["matched_on"] == ["email"]
    assert by_id["bridge-y"]["matched_on"] == ["phone"]


def test_multiple_clusters_sorted_and_labelled():
    payload = {
        "text": (
            "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, "
            "info@acmeroofing.com\n"
            "Beta Plumbing & Heating, 500 Oak Ave, Spokane, WA\n"
            "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA"
        )
    }
    response, _ = xf(payload)
    assert response["summary"]["inputs"] == 3
    assert response["summary"]["matched_inputs"] == 2
    assert response["summary"]["unmatched_inputs"] == 1
    assert response["summary"]["matched_leads"] == 3
    assert response["summary"]["clusters"] == 2
    assert response["summary"]["cross_job_clusters"] == 1
    assert [cluster["cluster_id"] for cluster in response["clusters"]] == [
        "cluster-1",
        "cluster-2",
    ]
    first, second = response["clusters"]
    assert first["label"] == "Acme Roofing LLC"
    assert first["lead_count"] == 2
    assert first["input_indexes"] == [0]
    assert second["label"] == "Beta Plumbing & Heating Inc."
    assert second["lead_count"] == 1
    assert second["input_indexes"] == [1]
    assert response["inputs"][0]["cluster_ids"] == ["cluster-1"]
    assert response["inputs"][1]["cluster_ids"] == ["cluster-2"]
    assert response["inputs"][2]["cluster_ids"] == []
    beta = second["leads"][0]
    assert beta["matched_on"] == ["name+address", "name"]
    assert beta["match_score"] == 100
    assert second["label"] == "Beta Plumbing & Heating Inc."


def test_cluster_label_tie_prefers_highest_score_then_lead_id():
    leads = [
        {"id": "z-lead", "job_id": "job-2", "name": "Tie Name A", "email": "tie@example.com"},
        {"id": "a-lead", "job_id": "job-1", "name": "Tie Name B", "email": "tie@example.com"},
    ]
    response, _ = xf({"rows": [{"email": "tie@example.com"}]}, leads=leads)
    assert response["clusters"][0]["lead_ids"] == ["a-lead", "z-lead"]
    assert response["clusters"][0]["label"] == "Tie Name B"
    assert {job["id"] for job in response["clusters"][0]["jobs"]} == {
        "job-1",
        "job-2",
    }


def test_max_results_truncation():
    leads = [
        {"id": "lead-c", "job_id": "job-1", "name": "Same Co", "email": "shared@example.com"},
        {"id": "lead-a", "job_id": "job-1", "name": "Same Co", "email": "shared@example.com"},
        {"id": "lead-b", "job_id": "job-1", "name": "Same Co", "email": "shared@example.com"},
    ]
    response, _ = xf(
        {"text": "shared@example.com", "max_results": 2, "job_id": "job-1"},
        leads=leads,
    )
    item = response["inputs"][0]
    assert item["match_count"] == 3
    assert item["matches_truncated"] is True
    assert [match["lead_id"] for match in item["matches"]] == ["lead-a", "lead-b"]
    assert response["summary"]["matched_leads"] == 2
    assert response["summary"]["truncated_inputs"] == 1
    assert response["clusters"][0]["lead_count"] == 2
    assert response["clusters"][0]["lead_ids"] == ["lead-a", "lead-b"]


def test_max_results_large_enough_not_truncated():
    leads = [
        {"id": "lead-c", "job_id": "job-1", "name": "Same Co", "email": "shared@example.com"},
        {"id": "lead-a", "job_id": "job-1", "name": "Same Co", "email": "shared@example.com"},
        {"id": "lead-b", "job_id": "job-1", "name": "Same Co", "email": "shared@example.com"},
    ]
    response, _ = xf(
        {"text": "shared@example.com", "max_results": 3, "job_id": "job-1"},
        leads=leads,
    )
    item = response["inputs"][0]
    assert item["matches_truncated"] is False
    assert item["match_count"] == 3
    assert len(item["matches"]) == 3
    assert response["summary"]["truncated_inputs"] == 0


def test_response_is_deterministic():
    payload = {
        "text": (
            "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, "
            "info@acmeroofing.com\n"
            "Beta Plumbing & Heating, 500 Oak Ave, Spokane, WA\n"
            "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA"
        )
    }
    first, _ = xf(payload)
    second, _ = xf(payload)
    first.pop("generated_at")
    second.pop("generated_at")
    assert first == second


def test_generated_at_is_iso_utc():
    response, _ = xf({"text": "Acme Roofing"})
    from datetime import datetime

    parsed = datetime.fromisoformat(response["generated_at"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0


def test_missing_job_in_jobs_map_falls_back_to_minimal_job_summary():
    leads = [
        {
            "id": "orphan-lead",
            "job_id": "deleted-job",
            "name": "Orphan Co",
            "email": "orphan@example.com",
        }
    ]
    response, _ = xf({"text": "orphan@example.com"}, leads=leads, jobs=[])
    match = response["inputs"][0]["matches"][0]
    assert match["job_id"] == "deleted-job"
    assert match["job"] == {"id": "deleted-job", "category": "", "location": ""}
    cluster = response["clusters"][0]
    assert cluster["cross_job"] is False
    assert cluster["jobs"] == [{"id": "deleted-job", "category": "", "location": ""}]


# ---------------------------------------------------------------------------
# Audit and read-only guarantees
# ---------------------------------------------------------------------------


def test_audit_event_recorded_with_counts_and_no_pii():
    payload = {
        "text": (
            "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, "
            "info@acmeroofing.com\n"
            "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA"
        ),
        "max_results": 10,
    }
    response, db = xf(payload)
    events = db.audit_events.docs
    assert len(events) == 1
    event = events[0]
    assert event["action"] == "lookup.cross_checked"
    assert event["entity_type"] == "lookup"
    assert event["actor"] == "user"
    assert "Cross-checked 2 input(s) against 5 lead(s)" in event["summary"]
    assert "1 matched input(s)" in event["summary"]
    assert "2 matched lead(s)" in event["summary"]
    assert event["details"] == {
        "inputs": 2,
        "matched_inputs": 1,
        "unmatched_inputs": 1,
        "matched_leads": 2,
        "clusters": 1,
        "cross_job_clusters": 1,
        "truncated_inputs": 0,
        "scope": "all_jobs",
        "scanned_leads": 5,
        "max_results": 10,
    }
    dump = json.dumps(event)
    for forbidden in (
        "info@acmeroofing.com",
        "Acme Roofing",
        "Zeta Window Cleaning",
        "123 Main St",
        "555-0100",
        "unsubscribe",
    ):
        assert forbidden not in dump


def test_audit_event_recorded_for_scoped_job_and_empty_result():
    response, db = xf({"text": "No Match Here", "job_id": "job-2"})
    assert response["summary"]["matched_inputs"] == 0
    event = db.audit_events.docs[0]
    assert event["action"] == "lookup.cross_checked"
    assert event["job_id"] == "job-2"
    assert event["details"]["scope"] == "job"
    assert event["details"]["scanned_leads"] == 3
    assert event["details"]["matched_leads"] == 0


def test_audit_event_listable_by_lookup_action():
    payload = {"text": "Acme Roofing", "job_id": "job-1"}
    response, db = xf(payload)
    old_db = server.db
    server.db = db
    try:
        listing = run_async(
            server.list_audit_events(
                entity_type="lookup", action="lookup.cross_checked"
            )
        )
    finally:
        server.db = old_db
    assert listing["total"] == 1
    assert listing["events"][0]["action"] == "lookup.cross_checked"
    assert listing["events"][0]["job_id"] == "job-1"


def test_audit_failure_does_not_break_response():
    db = FakeDb(leads=base_leads(), scrape_jobs=JOBS)
    response = _run({"text": "Acme Roofing"}, db)
    assert response["summary"]["matched_inputs"] == 1


def test_cross_check_does_not_modify_leads_or_jobs():
    db = FakeDb(leads=base_leads(), scrape_jobs=copy.deepcopy(JOBS), audit_events=[])
    before_leads = copy.deepcopy(db.leads.docs)
    before_jobs = copy.deepcopy(db.scrape_jobs.docs)
    _run(
        {
            "text": (
                "Acme Roofing, 123 Main St, Spokane, WA, 509-555-0100, "
                "info@acmeroofing.com\n"
                "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA"
            )
        },
        db,
    )
    assert db.leads.docs == before_leads
    assert db.scrape_jobs.docs == before_jobs


def test_validation_errors_do_not_write_audit_events():
    db = FakeDb(leads=base_leads(), scrape_jobs=JOBS, audit_events=[])
    xf_error({"text": "Acme Roofing", "job_id": "missing"}, db=db)
    xf_error({"text": " "}, db=db)
    xf_error({"text": "Acme Roofing", "max_results": 999}, db=db)
    assert db.audit_events.docs == []


# ---------------------------------------------------------------------------
# Parsing of tricky text through the endpoint
# ---------------------------------------------------------------------------


def test_pasted_csv_with_header_matches_leads():
    text = (
        "email, business name, address, phone, website, owner name, owner email, owner phone\n"
        '"info@acmeroofing.com","Acme Roofing","123 Main St, Spokane, WA","509-555-0100",'
        '"acmeroofing.com","Jane Doe","jane@acmeroofing.com","509-555-0199"\r\n'
    )
    response, _ = xf({"text": text, "job_id": "job-2"})
    assert response["summary"]["inputs"] == 1
    match = response["inputs"][0]["matches"][0]
    assert match["lead_id"] == "lead-2"
    assert match["matched_on"] == [
        "email",
        "owner_email",
        "phone",
        "owner_phone",
        "website",
        "name+address",
        "owner_name",
        "name",
    ]
    assert match["match_score"] == 100


def test_unmatched_text_reports_parsed_fields():
    response, _ = xf(
        {"text": "Zeta Window Cleaning, 999 Nowhere Ln, Spokane, WA, info@zeta.com"}
    )
    unmatched = response["unmatched"][0]
    assert unmatched["input_index"] == 0
    assert unmatched["source"] == "text"
    assert unmatched["raw"].startswith("Zeta Window Cleaning")
    assert unmatched["fields"]["name"] == "Zeta Window Cleaning"
    assert unmatched["fields"]["address"] == "999 Nowhere Ln, Spokane, WA"
    assert unmatched["fields"]["email"] == "info@zeta.com"


def test_punctuation_only_text_is_rejected_but_mixed_rows_kept():
    response, _ = xf({"text": "---\n|||\nZeta Window Cleaning"})
    assert response["summary"]["inputs"] == 1
    assert response["unmatched"][0]["fields"]["name"] == "Zeta Window Cleaning"
