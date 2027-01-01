"""Tests for the Washington L&I business-affiliation registry."""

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
import business_registry as br  # noqa: E402
import server  # noqa: E402


GENERAL_JANE = {
    "businessname": "ACME ROOFING LLC",
    "contractorlicensenumber": "ACME*123AB",
    "contractorlicensetypecode": "CC",
    "contractorlicensetypecodedesc": "CONSTRUCTION CONTRACTOR",
    "address1": "123 Main St",
    "address2": "Suite 4",
    "city": "Spokane",
    "state": "WA",
    "zip": "99201-1234",
    "phonenumber": "509-555-1212",
    "ubi": "601234567",
    "primaryprincipalname": "DOE, JANE A",
    "contractorlicensestatus": "ACTIVE",
}

GENERAL_JOHN = {
    "businessname": "JOHN SMITH HANDYMAN",
    "contractorlicensenumber": "SMITH*456CD",
    "contractorlicensetypecode": "CC",
    "contractorlicensetypecodedesc": "CONSTRUCTION CONTRACTOR",
    "address1": "77 Cedar Ave",
    "city": "Spokane",
    "state": "WA",
    "zip": "99202",
    "phonenumber": "5095550000",
    "ubi": "601234568",
    "primaryprincipalname": "SMITH, JOHN",
    "contractorlicensestatus": "EXPIRED",
}

PRINCIPAL_JANE = {
    "businessname": "ACME ROOFING LLC",
    "contractorlicensenumber": "ACME*123AB",
    "contractorlicensetypecode": "CC",
    "contractorlicensetypecodedesc": "CONSTRUCTION CONTRACTOR",
    "businesstypecode": "L",
    "businesstypecodedesc": "Limited Liability Company",
    "ubi": "601234567",
    "principalname": "DOE, JANE A",
    "startdate": "2015-02-03T00:00:00",
}

PRINCIPAL_JANE_ENDED = {
    **PRINCIPAL_JANE,
    "contractorlicensenumber": "ACME*999ZZ",
    "startdate": "2010-01-01T00:00:00",
    "enddate": "2014-12-31T00:00:00",
}


def jane_person(**overrides):
    person = {
        "name": "Jane Doe",
        "phone": "509-555-1212",
        "address": "123 Main St",
        "city": "Spokane",
        "state": "WA",
        "zip": "99201",
    }
    person.update(overrides)
    return person


def build_sample_affiliations(generation="gen-1"):
    return br.build_affiliations(
        [GENERAL_JANE, GENERAL_JOHN],
        [PRINCIPAL_JANE, PRINCIPAL_JANE_ENDED],
        generation,
        "2026-01-01T00:00:00+00:00",
    )


def registry_state(generation="gen-1", status="synced"):
    return {
        "id": br.REGISTRY_ID,
        "active_generation": generation,
        "last_synced_at": "2026-01-01T00:00:00+00:00",
        "source_updated_at": "2025-12-31T00:00:00+00:00",
        "counts": {"affiliations": 4},
        "sync": {
            "status": status,
            "phase": "complete" if status == "synced" else "general",
            "message": "The business registry index is ready",
            "generation": generation,
            "rows_fetched": 4,
            "rows_total": 4,
            "datasets": {
                "general": {"rows_fetched": 2, "rows_total": 2},
                "principals": {"rows_fetched": 2, "rows_total": 2},
            },
            "error": "",
            "started_at": "2026-01-01T00:00:00+00:00",
            "finished_at": "2026-01-01T00:00:00+00:00",
        },
    }


def sample_records():
    return [
        {
            "id": "rec-jane",
            "dataset_id": "ds-1",
            "name": "Jane Doe",
            "phone": "509-555-1212",
            "address": "123 Main St",
            "city": "Spokane",
            "state": "WA",
            "zip": "99201",
        },
        {
            "id": "rec-john",
            "dataset_id": "ds-1",
            "name": "John Smith",
            "phone": "",
            "address": "",
            "city": "",
            "state": "",
            "zip": "",
        },
        {
            "id": "rec-unmatched",
            "dataset_id": "ds-1",
            "name": "Zelda Quartermain",
            "phone": "",
            "address": "",
            "city": "",
            "state": "",
            "zip": "",
        },
        {
            "id": "rec-noname",
            "dataset_id": "ds-1",
            "name": "",
            "phone": "5095553333",
            "address": "9 Blank Lane",
            "city": "Spokane",
            "state": "WA",
            "zip": "99201",
        },
    ]


def registry_db(affiliations=None, state=None, records=None, **extra):
    data = dict(
        audit_events=[],
        leads=[],
        scrape_jobs=[],
        owner_datasets=[
            {
                "id": "ds-1",
                "name": "Sample owners",
                "fields": ["name", "phone", "address", "city", "state", "zip"],
            }
        ],
        owner_records=records if records is not None else sample_records(),
        owner_business_affiliations=[],
        business_registry_affiliations=(
            affiliations
            if affiliations is not None
            else build_sample_affiliations()
        ),
        business_registry_state=state if state is not None else [registry_state()],
    )
    data.update(extra)
    return FakeDb(**data)


@contextlib.contextmanager
def use_db(db):
    old_db = server.db
    server.db = db
    try:
        yield db
    finally:
        server.db = old_db


class RecordingCollection(FakeCollection):
    def __init__(self, docs=None):
        super().__init__(docs)
        self.updates = []

    async def update_one(self, query, update, upsert=False):
        self.updates.append(copy.deepcopy(update))
        return await super().update_one(query, update, upsert=upsert)


# ---------------------------------------------------------------------------
# Source URLs, fetching, and row transforms
# ---------------------------------------------------------------------------


def test_socrata_urls_fields_and_fetch_headers():
    page_url = br.build_page_url(
        br.GENERAL_DATASET_ID, br.GENERAL_SELECT, limit=2, offset=3
    )
    assert f"/{br.GENERAL_DATASET_ID}.json?" in page_url
    assert "contractorlicensenumber" in page_url
    assert "$limit=2" in page_url
    assert "$offset=3" in page_url
    assert "$order=:id" in page_url
    assert "principalname" in ",".join(br.PRINCIPAL_SELECT)
    assert "principalname" not in br.GENERAL_SELECT
    assert br.build_count_url(br.GENERAL_DATASET_ID).endswith(
        f"/{br.GENERAL_DATASET_ID}.json?$select=count(*)"
    )
    assert br.build_metadata_url(br.PRINCIPAL_DATASET_ID).endswith(
        f"/api/views/{br.PRINCIPAL_DATASET_ID}.json"
    )

    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'[{"count":"7"}]'

    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["timeout"] = timeout
        return Response()

    payload = br.fetch_json(
        br.build_count_url(br.GENERAL_DATASET_ID),
        app_token="test-token",
        timeout=9,
        opener=opener,
    )
    assert payload == [{"count": "7"}]
    assert captured["timeout"] == 9
    assert captured["headers"].get("X-app-token") == "test-token"
    assert "LeadHunter" in captured["headers"].get("User-agent", "")
    assert br.fetch_socrata_count(
        br.GENERAL_DATASET_ID, lambda url: [{"count": "123"}]
    ) == 123
    assert br.metadata_updated_at({"rowsUpdatedAt": 0}) == ""
    assert br.metadata_updated_at({"rowsUpdatedAt": "not-a-date"}) == ""
    assert br.metadata_updated_at({"rowsUpdatedAt": 1700000000}).startswith(
        "2023-11-"
    )


def test_general_and_principal_rows_join_into_affiliations():
    docs = build_sample_affiliations()
    principals = [doc for doc in docs if doc["role"] == "principal"]
    general = [doc for doc in docs if doc["role"] == "primary_principal"]
    assert len(principals) == 2
    assert len(general) == 2

    active = next(doc for doc in principals if doc["principal_end_date"] == "")
    assert active["business_name"] == "ACME ROOFING LLC"
    assert active["person_name"] == "DOE, JANE A"
    assert "jane doe" in active["name_keys"]
    assert active["active"] is True
    assert active["license_status"] == "ACTIVE"
    assert active["address"] == "123 Main St"
    assert active["phone_norm"] == "5095551212"
    assert active["zip5"] == "99201"
    assert active["principal_start_date"] == "2015-02-03T00:00:00"
    assert active["source_dataset_ids"] == sorted(
        [br.GENERAL_DATASET_ID, br.PRINCIPAL_DATASET_ID]
    )
    assert active["license_type"] == "CONSTRUCTION CONTRACTOR"

    ended = next(doc for doc in principals if doc["principal_end_date"])
    assert ended["active"] is False
    assert ended["principal_end_date"] == "2014-12-31T00:00:00"

    primary = next(doc for doc in general if doc["person_name"] == "DOE, JANE A")
    assert primary["role"] == "primary_principal"
    assert primary["source_dataset_ids"] == [br.GENERAL_DATASET_ID]
    assert primary["active"] is True
    assert next(doc for doc in general if doc["person_name"] == "SMITH, JOHN")[
        "active"
    ] is False


def test_scoring_weights_cap_and_confidence_thresholds():
    affiliation = br.build_affiliations(
        [GENERAL_JANE], [PRINCIPAL_JANE], "gen-1"
    )[0]
    assert br.score_affiliation({"name": "Jane Doe"}, affiliation)[0] == 60
    assert br.score_affiliation(
        {"name": "Jane Doe", "phone": "+1 (509) 555-1212"}, affiliation
    )[0] == 95
    assert br.score_affiliation(jane_person(), affiliation)[0] == 100
    assert br.score_affiliation(
        {"name": "Jane Doe", "business_name": "Acme Roofing"}, affiliation
    )[0] == 90
    assert br.score_affiliation(
        {"name": "Jane Doe", "zip": "99201-9999"}, affiliation
    )[0] == 80
    assert br.score_affiliation(
        {"name": "Jane Doe", "city": "spokane"}, affiliation
    )[0] == 75
    assert br.score_affiliation(
        {"name": "Jane Doe", "phone": "123"}, affiliation
    )[0] == 60
    assert br.score_affiliation({"name": "Someone Else"}, affiliation)[0] == 0
    assert br.confidence_for_score(90) == "high"
    assert br.confidence_for_score(89) == "medium"
    assert br.confidence_for_score(75) == "medium"
    assert br.confidence_for_score(74) == "low"


def test_match_person_dedupes_by_ubi_merges_roles_and_limits_results():
    affiliations = build_sample_affiliations()
    result = br.match_person(jane_person(), affiliations)
    assert result["checked"] is True
    assert result["matched"] is True
    assert result["total"] == 1
    assert result["corroborated_count"] == 1
    assert result["name_only_count"] == 0
    item = result["affiliations"][0]
    assert item["business_name"] == "ACME ROOFING LLC"
    assert item["roles"] == ["primary_principal", "principal"]
    assert item["confidence"] == "high"
    assert item["confidence_score"] == 100
    assert item["active"] is True
    assert item["principal_end_date"] == ""
    assert item["license_status"] == "ACTIVE"
    assert set(item["license_numbers"]) == {"ACME*123AB", "ACME*999ZZ"}
    assert set(item["license_statuses"]) == {"ACTIVE"}
    assert "phone" in item["matched_on"] and "address" in item["matched_on"]

    name_only = br.match_person({"name": "John Smith"}, affiliations)
    assert name_only["matched"] is True
    assert name_only["corroborated_count"] == 0
    assert name_only["name_only_count"] == 1
    assert name_only["affiliations"][0]["confidence"] == "low"
    assert name_only["affiliations"][0]["corroborated"] is False

    limited = []
    for number in range(1, 13):
        limited.append(
            br.principal_affiliation_doc(
                {
                    "businessname": f"BUSINESS {number:02d} LLC",
                    "contractorlicensenumber": f"LIC{number:02d}",
                    "ubi": f"7000000{number:02d}",
                    "principalname": "Jane Doe",
                },
                {},
                "gen-1",
            )
        )
    many = br.match_person({"name": "Jane Doe"}, limited)
    assert many["total"] == 12
    assert len(many["affiliations"]) == 10
    assert many["affiliations_truncated"] is True
    assert [item["business_name"] for item in many["affiliations"]] == [
        f"BUSINESS {number:02d} LLC" for number in range(1, 11)
    ]
    assert br.match_person({"name": ""}, affiliations)["checked"] is False


def test_business_filter_modes_and_blank_name_check():
    records = [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]
    matches = {
        "a": {"checked": True, "total": 2, "corroborated_count": 1},
        "b": {"checked": True, "total": 1, "corroborated_count": 0},
        "c": {"checked": True, "total": 0, "corroborated_count": 0},
    }
    assert [r["id"] for r in br.filter_records_by_business_mode(records, matches, "all")] == [
        "a",
        "b",
        "c",
        "d",
    ]
    assert [r["id"] for r in br.filter_records_by_business_mode(records, matches, "matched")] == [
        "a",
        "b",
    ]
    assert [r["id"] for r in br.filter_records_by_business_mode(records, matches, "corroborated")] == [
        "a"
    ]
    assert [r["id"] for r in br.filter_records_by_business_mode(records, matches, "unmatched")] == [
        "c"
    ]
    assert [r["id"] for r in br.filter_records_by_business_mode(records, matches, "unchecked")] == [
        "d"
    ]
    with pytest.raises(ValueError):
        br.filter_records_by_business_mode(records, matches, "bogus")


# ---------------------------------------------------------------------------
# Background sync lifecycle
# ---------------------------------------------------------------------------


def _patch_sync_sources(monkeypatch, general_rows, principal_rows):
    async def fake_count(dataset_id):
        return len(
            general_rows
            if dataset_id == br.GENERAL_DATASET_ID
            else principal_rows
        )

    async def fake_page(dataset_id, select_fields, offset, page_size):
        rows = general_rows if dataset_id == br.GENERAL_DATASET_ID else principal_rows
        return rows[offset : offset + page_size]

    async def fake_updated():
        return "2025-12-31T00:00:00+00:00"

    monkeypatch.setattr(server, "_business_registry_fetch_count", fake_count)
    monkeypatch.setattr(server, "_business_registry_fetch_page", fake_page)
    monkeypatch.setattr(
        server, "_business_registry_fetch_source_updated_at", fake_updated
    )
    monkeypatch.setattr(server, "BUSINESS_REGISTRY_PAGE_SIZE", 2)


def test_claim_sync_runs_paginated_build_and_activates(monkeypatch):
    state_collection = RecordingCollection([])
    db = FakeDb(
        business_registry_state=None,
        business_registry_affiliations=[],
        audit_events=[],
    )
    db.business_registry_state = state_collection
    _patch_sync_sources(
        monkeypatch, [GENERAL_JANE, GENERAL_JOHN], [PRINCIPAL_JANE]
    )
    with use_db(db):
        generation = asyncio.run(server._claim_business_registry_sync())
        assert generation
        assert asyncio.run(server._claim_business_registry_sync()) is None
        assert state_collection.docs[0]["sync"]["status"] == "running"
        assert state_collection.docs[0]["active_generation"] is None
        asyncio.run(server._run_business_registry_sync(generation))

    state = state_collection.docs[0]
    assert state["active_generation"] == generation
    assert state["sync"]["status"] == "synced"
    assert state["sync"]["phase"] == "complete"
    assert state["counts"]["general_rows"] == 2
    assert state["counts"]["principal_rows"] == 1
    assert state["counts"]["affiliations"] == 3
    assert state["source_updated_at"] == "2025-12-31T00:00:00+00:00"
    assert all(doc["generation"] == generation for doc in db.business_registry_affiliations.docs)
    assert len(db.business_registry_affiliations.docs) == 3
    phases = {
        update.get("$set", {}).get("sync.phase")
        for update in state_collection.updates
        if update.get("$set", {}).get("sync.phase")
    }
    assert {"general", "principals", "activating"} <= phases
    assert len(db.audit_events.docs) == 1
    assert db.audit_events.docs[0]["action"] == "business_registry.synced"
    public = server._business_registry_public_status(state)
    assert public["ready"] is True
    assert public["source"]["attribution"] == br.SOURCE_ATTRIBUTION
    assert {
        item["url"] for item in public["source"]["manual_lookup_only"]
    } == {
        "https://secure.dor.wa.gov/gteunauth/?Link=Lookup",
        "https://ccfs.sos.wa.gov/#/AdvancedSearch",
    }


def test_failed_refresh_preserves_active_generation(monkeypatch):
    old_doc = build_sample_affiliations("old-gen")[0]
    old_state = registry_state("old-gen")
    state_collection = RecordingCollection([old_state])
    db = FakeDb(
        business_registry_affiliations=[old_doc],
        audit_events=[],
    )
    db.business_registry_state = state_collection

    async def fake_count(dataset_id):
        return 1

    async def failing_page(dataset_id, select_fields, offset, page_size):
        if dataset_id == br.PRINCIPAL_DATASET_ID:
            raise RuntimeError("secret upstream detail 5095551212")
        return [GENERAL_JANE]

    monkeypatch.setattr(server, "_business_registry_fetch_count", fake_count)
    monkeypatch.setattr(server, "_business_registry_fetch_page", failing_page)
    with use_db(db):
        generation = asyncio.run(server._claim_business_registry_sync())
        assert generation != "old-gen"
        asyncio.run(server._run_business_registry_sync(generation))

    state = state_collection.docs[0]
    assert state["active_generation"] == "old-gen"
    assert state["counts"] == old_state["counts"]
    assert state["sync"]["status"] == "error"
    assert state["sync"]["phase"] == "failed"
    assert state["sync"]["finished_at"]
    assert "secret upstream detail" not in state["sync"]["error"]
    assert "5095551212" not in state["sync"]["error"]
    assert [doc["generation"] for doc in db.business_registry_affiliations.docs] == [
        "old-gen"
    ]
    assert db.audit_events.docs == []
    public = server._business_registry_public_status(state)
    assert public["ready"] is True
    assert server._business_registry_availability_error(state) is None


def test_recovery_marks_interrupted_sync_failed_and_removes_partial():
    old_doc = build_sample_affiliations("old-gen")[0]
    partial_doc = build_sample_affiliations("new-gen")[0]
    state = registry_state("old-gen")
    state["sync"].update(
        {"status": "running", "generation": "new-gen", "phase": "general"}
    )
    db = FakeDb(
        business_registry_state=[state],
        business_registry_affiliations=[old_doc, partial_doc],
    )
    with use_db(db):
        recovered = asyncio.run(
            server._recover_interrupted_business_registry_sync()
        )
        assert recovered == 1
        assert asyncio.run(
            server._recover_interrupted_business_registry_sync()
        ) == 0
    saved = db.business_registry_state.docs[0]
    assert saved["active_generation"] == "old-gen"
    assert saved["sync"]["status"] == "error"
    assert saved["sync"]["phase"] == "interrupted"
    assert [doc["generation"] for doc in db.business_registry_affiliations.docs] == [
        "old-gen"
    ]


# ---------------------------------------------------------------------------
# Dataset lookup, list filters, ad-hoc lookup, and deletion
# ---------------------------------------------------------------------------


def test_owner_lookup_persists_summary_filter_stale_and_delete():
    db = registry_db()
    with use_db(db):
        result = asyncio.run(
            server.lookup_owner_businesses(
                server.OwnerBusinessLookupRequest(dataset_id="ds-1")
            )
        )
        assert result["registry_generation"] == "gen-1"
        assert result["summary"] == {
            "business_checked": 3,
            "business_matched": 2,
            "business_corroborated": 1,
            "business_name_only": 1,
            "business_unmatched": 1,
            "business_unchecked": 1,
        }
        stored = {
            doc["record_id"]: doc
            for doc in db.owner_business_affiliations.docs
        }
        assert set(stored) == {"rec-jane", "rec-john", "rec-unmatched"}
        assert stored["rec-jane"]["checked"] is True
        assert stored["rec-jane"]["total"] == 1
        assert stored["rec-jane"]["corroborated_count"] == 1
        assert stored["rec-john"]["name_only_count"] == 1
        assert stored["rec-unmatched"]["total"] == 0
        assert stored["rec-jane"]["affiliations"][0]["business_name"] == "ACME ROOFING LLC"
        assert stored["rec-jane"]["registry_generation"] == "gen-1"

        all_items = asyncio.run(
            server.list_owner_records(dataset_id="ds-1", per_page=50)
        )
        assert all_items["summary"] == {
            "records": 4,
            "matched": 0,
            "unmatched": 4,
            "filtered": 4,
            "filtered_matched": 0,
            "filtered_unmatched": 4,
            "business_checked": 3,
            "business_matched": 2,
            "business_corroborated": 1,
            "business_name_only": 1,
            "business_unmatched": 1,
            "business_unchecked": 1,
        }
        items = {item["id"]: item for item in all_items["items"]}
        assert items["rec-jane"]["business_checked"] is True
        assert items["rec-jane"]["business_match_count"] == 1
        assert items["rec-jane"]["business_corroborated_count"] == 1
        assert items["rec-jane"]["business_stale"] is False
        assert items["rec-jane"]["business_affiliations"][0]["confidence"] == "high"
        assert items["rec-noname"]["business_checked"] is False
        assert items["rec-noname"]["business_affiliations"] == []
        assert all_items["business_registry"]["ready"] is True

        for mode, expected in (
            ("matched", {"rec-jane", "rec-john"}),
            ("corroborated", {"rec-jane"}),
            ("unmatched", {"rec-unmatched"}),
            ("unchecked", {"rec-noname"}),
        ):
            listed = asyncio.run(
                server.list_owner_records(
                    dataset_id="ds-1", business_match=mode, per_page=50
                )
            )
            assert {item["id"] for item in listed["items"]} == expected
            assert listed["summary"]["filtered"] == len(expected)
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.list_owner_records(
                    dataset_id="ds-1", business_match="name_only"
                )
            )
        assert exc_info.value.status_code == 400

        # A refreshed active generation makes persisted results visibly stale
        # until the dataset is checked again.
        db.business_registry_state.docs[0]["active_generation"] = "gen-2"
        stale = asyncio.run(
            server.list_owner_records(
                dataset_id="ds-1", business_match="matched"
            )
        )
        stale_items = {item["id"]: item for item in stale["items"]}
        assert stale_items["rec-jane"]["business_stale"] is True
        assert stale_items["rec-jane"]["business_match_count"] == 1

        rerun = asyncio.run(
            server.lookup_owner_businesses(
                server.OwnerBusinessLookupRequest(dataset_id="ds-1")
            )
        )
        assert rerun["registry_generation"] == "gen-2"
        assert rerun["summary"]["business_matched"] == 0
        assert rerun["summary"]["business_unmatched"] == 3
        assert all(
            doc["registry_generation"] == "gen-2"
            for doc in db.owner_business_affiliations.docs
        )
        assert len(db.owner_business_affiliations.docs) == 3

        deleted = asyncio.run(server.delete_owner_dataset("ds-1"))
        assert deleted["deleted"] is True
        assert deleted["records_deleted"] == 4
        assert deleted["business_affiliations_deleted"] == 3
        assert db.owner_business_affiliations.docs == []
        actions = [event["action"] for event in db.audit_events.docs]
        assert actions == [
            "owner_data.business_lookup",
            "owner_data.business_lookup",
            "owner_data.deleted",
        ]
        audit_text = json.dumps(db.audit_events.docs)
        assert "Jane Doe" not in audit_text
        assert "509-555-1212" not in audit_text


def test_owner_lookup_rejects_unsynced_or_running_registry():
    sync = "synced"
    for state in ([], [registry_state("gen-1", "running")], [registry_state("gen-1", "synced")]):
        db = registry_db(state=state)
        with use_db(db):
            if not state:
                with pytest.raises(HTTPException) as exc_info:
                    asyncio.run(
                        server.lookup_owner_businesses(
                            server.OwnerBusinessLookupRequest(dataset_id="ds-1")
                        )
                    )
                assert exc_info.value.status_code == 409
                continue
            if state[0]["sync"]["status"] == "running":
                with pytest.raises(HTTPException) as exc_info:
                    asyncio.run(
                        server.lookup_owner_businesses(
                            server.OwnerBusinessLookupRequest(dataset_id="ds-1")
                        )
                    )
                assert exc_info.value.status_code == 409
            else:
                # Sanity check that the synced fixture itself is usable.
                assert server._business_registry_availability_error(state[0]) is None


def test_adhoc_lookup_results_reasons_caps_and_audit():
    db = registry_db(owner_business_affiliations=None)
    people = [
        server.BusinessRegistryPerson(index=4, name="Jane Doe", phone="5095551212"),
        server.BusinessRegistryPerson(name="John Smith"),
        server.BusinessRegistryPerson(name="Zelda Quartermain"),
        server.BusinessRegistryPerson(name="   "),
    ]
    with use_db(db):
        response = asyncio.run(
            server.lookup_business_affiliations(
                server.BusinessRegistryLookupRequest(people=people)
            )
        )
        assert response["registry_generation"] == "gen-1"
        assert response["source"]["license"] == br.SOURCE_LICENSE
        assert response["summary"] == {
            "people": 4,
            "checked": 3,
            "matched": 2,
            "corroborated": 1,
            "name_only": 1,
            "unmatched": 1,
            "skipped_no_name": 1,
            "affiliations": 2,
        }
        results = response["results"]
        assert [item["index"] for item in results] == [4, 1, 2, 3]
        assert results[0]["matched"] is True
        assert results[0]["corroborated"] is True
        assert results[0]["affiliations"][0]["confidence"] == "high"
        assert results[1]["corroborated"] is False
        assert results[1]["affiliations"][0]["confidence"] == "low"
        assert results[2]["checked"] is True and results[2]["matched"] is False
        assert results[3]["checked"] is False
        assert results[3]["reason"] == "missing_name"
        assert all("email" not in item and "phone" not in item for item in results)
        assert len(db.audit_events.docs) == 1
        audit = db.audit_events.docs[0]
        assert audit["action"] == "lookup.business_affiliations"
        audit_text = json.dumps(audit)
        assert "Jane Doe" not in audit_text
        assert "5095551212" not in audit_text
        assert "Zelda" not in audit_text

        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.lookup_business_affiliations(
                    server.BusinessRegistryLookupRequest(people=[])
                )
            )
        assert exc_info.value.status_code == 400
        too_many = [
            server.BusinessRegistryPerson(name=f"Person {number}")
            for number in range(501)
        ]
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.lookup_business_affiliations(
                    server.BusinessRegistryLookupRequest(people=too_many)
                )
            )
        assert exc_info.value.status_code == 400
        for bad_person in (
            server.BusinessRegistryPerson(name="x" * 201),
            server.BusinessRegistryPerson(name="Jane Doe", index=500),
            server.BusinessRegistryPerson(name="Jane Doe", index=-1),
        ):
            with pytest.raises(HTTPException) as exc_info:
                asyncio.run(
                    server.lookup_business_affiliations(
                        server.BusinessRegistryLookupRequest(people=[bad_person])
                    )
                )
            assert exc_info.value.status_code == 400


def test_adhoc_lookup_requires_synced_registry_and_status_reports_progress():
    db = registry_db(state=[])
    with use_db(db):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.lookup_business_affiliations(
                    server.BusinessRegistryLookupRequest(
                        people=[server.BusinessRegistryPerson(name="Jane Doe")]
                    )
                )
            )
        assert exc_info.value.status_code == 409
        status = asyncio.run(server.get_business_registry_status())
        assert status["ready"] is False
        assert status["sync"]["status"] == "not_synced"
        assert status["source"]["manual_lookup_only"]
        state = registry_state("gen-1", "running")
        db.business_registry_state.docs.append(state)
        running = asyncio.run(server.get_business_registry_status())
        assert running["ready"] is False
        assert running["sync"]["datasets"]["general"]["rows_fetched"] == 2
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.lookup_business_affiliations(
                    server.BusinessRegistryLookupRequest(
                        people=[server.BusinessRegistryPerson(name="Jane Doe")]
                    )
                )
            )
        assert exc_info.value.status_code == 409


def test_owner_lookup_dataset_missing_and_record_cap(monkeypatch):
    db = registry_db()
    with use_db(db):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.lookup_owner_businesses(
                    server.OwnerBusinessLookupRequest(dataset_id="nope")
                )
            )
        assert exc_info.value.status_code == 404
        monkeypatch.setattr(server, "MAX_IMPORT_ROWS", 2)
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.lookup_owner_businesses(
                    server.OwnerBusinessLookupRequest(dataset_id="ds-1")
                )
            )
        assert exc_info.value.status_code == 400
