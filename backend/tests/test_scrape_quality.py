"""Regression tests for live Google Maps scrape reliability."""

import asyncio
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:27017")
os.environ.setdefault("DB_NAME", "leadhunter_unit_test")
os.environ.setdefault("LEADHUNTER_DISABLE_ERROR_LOG", "1")
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import server


SMILES_FULL = (
    "https://www.google.com/maps/place/Smiles+of+Spokane+--+Dr.+Nicholas+J.+Parque/"
    "data=!4m7!3m6!1s0x549e2267743be0d3:0x6ab9c50d237fdc26!8m2!3d47.621501"
    "!4d-117.3688943!16s%2Fg%2F12345y09l!19sChIJ0-A7dGcinlQRJtx_Iw3FuWo"
    "?authuser=0&hl=en&g_ep=EgoyMDI2MTIxNi4wIJJjKgBIAVAD&rclk=1"
)
SMILES_ROUNDED = (
    "https://www.google.com/maps/place/Smiles+of+Spokane+--+Dr.+Nicholas+J.+Parque/"
    "data=!4m7!3m6!1s0x549e2267743be0d3:0x6ab9c50d237fdc26!8m2!3d47.621501"
    "!4d-117.368894!16s%2Fg%2F12345y09l!19sChIJ0-A7dGcinlQRJtx_Iw3FuWo"
    "?authuser=0&hl=en&g_ep=EgoyMDI2MTIxNi4wIJJjKgBIAVAD&rclk=1"
)
ANOTHER_PLACE = (
    "https://www.google.com/maps/place/South+Regal+Dental/"
    "data=!4m7!3m6!1s0x549e2267743be0d4:0x1111111111111111!8m2!3d47.6!4d-117.3"
)
THIRD_PLACE = (
    "https://www.google.com/maps/place/CHAS+Maple+Dental+Clinic/"
    "data=!4m7!3m6!1s0x549e1965ffcbf7b5:0x498b5a360679f8ed!8m2!3d47.693936!4d-117.4357515"
)


def test_feed_dedupes_same_place_with_different_precision_and_tracking():
    listings = [
        {"name": "Smiles of Spokane -- Dr. Nicholas J. Parque", "href": SMILES_FULL},
        {"name": "Smiles of Spokane -- Dr. Nicholas J. Parque", "href": SMILES_ROUNDED},
        {"name": "South Regal Dental", "href": ANOTHER_PLACE},
    ]

    unique = server.dedupe_feed_listings(listings)

    assert [listing["href"] for listing in unique] == [SMILES_FULL, ANOTHER_PLACE]


def test_results_dedupe_same_google_place():
    results = [
        {
            "name": "Smiles of Spokane -- Dr. Nicholas J. Parque",
            "address": "3606 S Regal St, Spokane, WA 99223",
            "phone": "(509) 838-4165",
            "place_url": SMILES_FULL,
        },
        {
            "name": "Smiles of Spokane -- Dr. Nicholas J. Parque",
            "address": "3606 S Regal St, Spokane, WA 99223",
            "phone": "(509) 838-4165",
            "place_url": SMILES_ROUNDED,
        },
    ]

    unique = server.dedupe_scrape_results(results)

    assert unique == [results[0]]


def test_different_practices_sharing_phone_or_address_are_not_deduped():
    shared_contact = {
        "address": "3606 S Regal St, Spokane, WA 99223",
        "phone": "(509) 838-4165",
    }
    results = [
        {
            **shared_contact,
            "name": "Smiles of Spokane -- Dr. Nicholas J. Parque",
            "place_url": SMILES_FULL,
        },
        {
            **shared_contact,
            "name": "South Regal Dental",
            "place_url": ANOTHER_PLACE,
        },
        {
            "name": "CHAS Maple Dental Clinic | Spokane Dentist",
            "address": "3919 N Maple St, Spokane, WA 99205",
            "phone": "(509) 838-4165",
            "place_url": THIRD_PLACE,
        },
    ]

    unique = server.dedupe_scrape_results(results)

    assert [result["name"] for result in unique] == [
        "Smiles of Spokane -- Dr. Nicholas J. Parque",
        "South Regal Dental",
        "CHAS Maple Dental Clinic | Spokane Dentist",
    ]


def test_results_without_place_url_dedupe_by_normalized_name_and_address():
    results = [
        {
            "name": "  Smiles   of Spokane ",
            "address": "3606 S Regal St, Spokane, WA 99223",
            "place_url": "",
        },
        {
            "name": "smiles of spokane",
            "address": "3606 S REGAL ST, Spokane, WA 99223",
            "place_url": "",
        },
    ]

    unique = server.dedupe_scrape_results(results)

    assert unique == [results[0]]


def test_playwright_temp_dir_is_created_and_exported(monkeypatch, tmp_path):
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, "placeholder")

    browser_temp = server.configure_playwright_temp_dir(tmp_path)

    assert browser_temp == tmp_path / "leadhunter-browser-temp"
    assert browser_temp.is_dir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        assert os.environ[name] == str(browser_temp)
    probe = browser_temp / "probe.txt"
    probe.write_text("ok", encoding="utf-8")
    assert probe.read_text(encoding="utf-8") == "ok"


COMPLETE_DETAILS = {
    "name": "Smiles of Spokane -- Dr. Nicholas J. Parque",
    "address": "3606 S Regal St, Spokane, WA 99223",
    "phone": "(509) 838-4165",
    "website": "http://www.smilesofspokane.com/",
    "rating": 4.9,
    "review_count": 200,
}


class FakePlacePage:
    def __init__(self, details_sequence, goto_failures=0):
        self.details_sequence = list(details_sequence)
        self.goto_failures = goto_failures
        self.goto_calls = 0
        self.evaluate_calls = 0
        self.waits = []

    async def goto(self, url, **kwargs):
        self.goto_calls += 1
        if self.goto_calls <= self.goto_failures:
            raise RuntimeError("Timeout 25000ms exceeded")
        return None

    async def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)

    async def evaluate(self, script):
        self.evaluate_calls += 1
        index = min(self.evaluate_calls - 1, len(self.details_sequence) - 1)
        return dict(self.details_sequence[index])


def test_load_place_details_retries_after_navigation_error():
    page = FakePlacePage([COMPLETE_DETAILS], goto_failures=1)
    listing = {"name": COMPLETE_DETAILS["name"], "href": SMILES_FULL}

    details = asyncio.run(server.load_place_details(page, listing))

    assert details == COMPLETE_DETAILS
    assert page.goto_calls == 2
    assert page.waits == [2000]


def test_load_place_details_waits_for_fields_to_hydrate():
    empty_details = {
        "name": COMPLETE_DETAILS["name"],
        "address": "",
        "phone": "",
        "website": "",
        "rating": None,
        "review_count": None,
    }
    page = FakePlacePage([empty_details, COMPLETE_DETAILS])
    listing = {"name": COMPLETE_DETAILS["name"], "href": SMILES_FULL}

    details = asyncio.run(server.load_place_details(page, listing))

    assert details == COMPLETE_DETAILS
    assert page.goto_calls == 1
    assert page.evaluate_calls == 2
    assert page.waits == [500]


def test_load_place_details_gives_up_after_max_attempts():
    page = FakePlacePage([COMPLETE_DETAILS], goto_failures=10)
    listing = {"name": COMPLETE_DETAILS["name"], "href": SMILES_FULL}

    with pytest.raises(RuntimeError, match="after 3 attempts"):
        asyncio.run(server.load_place_details(page, listing))

    assert page.goto_calls == 3
    assert page.waits == [2000, 4000]


class FakeScrollPage:
    def __init__(self, feed_present=True):
        self.feed_present = feed_present
        self.scroll_calls = 0
        self.waits = []

    async def evaluate(self, script):
        self.scroll_calls += 1
        return self.feed_present

    async def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)


def test_scroll_feed_keeps_scrolling_through_pauses_until_budget_spent():
    page = FakeScrollPage()

    scrolls = asyncio.run(server.scroll_feed(page, max_scrolls=12))

    assert scrolls == 12
    assert page.scroll_calls == 12
    assert page.waits == [2000] * 12


def test_scroll_feed_stops_when_feed_is_missing():
    page = FakeScrollPage(feed_present=False)

    scrolls = asyncio.run(server.scroll_feed(page, max_scrolls=12))

    assert scrolls == 0
    assert page.scroll_calls == 1
    assert page.waits == []


class FakeResponse:
    def __init__(self, status=200):
        self.status = status


class FakeLocator:
    def __init__(self, text=""):
        self.text = text

    async def inner_text(self):
        return self.text


class FakeMapsSearchPage:
    def __init__(
        self,
        goto_failures=0,
        statuses=None,
        ready_failures=0,
        feed_present=True,
        h1_present=True,
        body_text="Google Maps",
    ):
        self.goto_failures = goto_failures
        self.statuses = list(statuses or [200])
        self.ready_failures = ready_failures
        self.feed_present = feed_present
        self.h1_present = h1_present
        self.body_text = body_text
        self.goto_calls = 0
        self.goto_kwargs = []
        self.selector_calls = 0
        self.waits = []

    async def goto(self, url, **kwargs):
        self.goto_calls += 1
        self.goto_kwargs.append(kwargs)
        if self.goto_calls <= self.goto_failures:
            raise RuntimeError("Page.goto: Timeout 30000ms exceeded")
        index = min(self.goto_calls - 1, len(self.statuses) - 1)
        return FakeResponse(self.statuses[index])

    async def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)

    async def wait_for_selector(self, selector, timeout=None):
        self.selector_calls += 1
        if self.selector_calls <= self.ready_failures:
            raise RuntimeError("Timeout waiting for search results")
        if self.feed_present or self.h1_present:
            return object()
        return None

    async def query_selector(self, selector):
        if selector == '[role="feed"]' and self.feed_present:
            return object()
        if selector == "h1" and self.h1_present:
            return object()
        return None

    def locator(self, selector):
        return FakeLocator(self.body_text)


@pytest.fixture
def no_consent_prompt(monkeypatch):
    async def _noop(page):
        return None

    monkeypatch.setattr(server, "dismiss_consent", _noop)


def test_load_maps_search_retries_after_navigation_timeout(no_consent_prompt):
    page = FakeMapsSearchPage(goto_failures=1)

    result = asyncio.run(server.load_maps_search(page, "https://www.google.com/maps/search/test"))

    assert result["attempts"] == 2
    assert result["has_feed"] is True
    assert page.goto_calls == 2
    assert page.goto_kwargs[0]["timeout"] == 30000
    assert page.waits == [2000]


def test_load_maps_search_retries_transient_http_error(no_consent_prompt):
    page = FakeMapsSearchPage(statuses=[503, 200])

    result = asyncio.run(server.load_maps_search(page, "https://www.google.com/maps/search/test"))

    assert result["attempts"] == 2
    assert page.goto_calls == 2
    assert page.waits == [2000]


def test_load_maps_search_refreshes_when_results_do_not_render(no_consent_prompt):
    page = FakeMapsSearchPage(ready_failures=1, body_text="Something went wrong")

    result = asyncio.run(server.load_maps_search(page, "https://www.google.com/maps/search/test"))

    assert result["attempts"] == 2
    assert result["has_feed"] is True
    assert page.selector_calls == 2
    assert page.waits == [2000]


def test_load_maps_search_gives_up_after_max_attempts(no_consent_prompt):
    page = FakeMapsSearchPage(goto_failures=10)

    with pytest.raises(RuntimeError, match="Google Maps search failed after 3 attempts"):
        asyncio.run(server.load_maps_search(page, "https://www.google.com/maps/search/test"))

    assert page.goto_calls == 3
    assert page.waits == [2000, 4000]


def test_load_maps_search_reports_single_place_without_feed(no_consent_prompt):
    page = FakeMapsSearchPage(feed_present=False, h1_present=True)

    result = asyncio.run(server.load_maps_search(page, "https://www.google.com/maps/search/test"))

    assert result["attempts"] == 1
    assert result["has_feed"] is False
    assert page.waits == []


class FakeErrorCollection:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        self.docs.append(doc)


class FakeErrorDb:
    def __init__(self):
        self.error_logs = FakeErrorCollection()


def test_record_error_persists_traceback_and_writes_error_file(tmp_path, monkeypatch):
    log_path = server.configure_error_logging(tmp_path / "logs" / "error.log")
    target = os.path.normcase(str(log_path.resolve()))
    fake_db = FakeErrorDb()
    monkeypatch.setattr(server, "db", fake_db)

    try:
        try:
            raise ValueError("simulated navigation timeout")
        except ValueError as caught:
            entry = asyncio.run(server.record_error(
                "scrape",
                "Google Maps search failed",
                error=caught,
                stage="navigate_maps",
                job_id="job-123",
                category="Plumbers",
                location="Austin, TX",
                context={"attempts": 3},
            ))
    finally:
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            if isinstance(handler, RotatingFileHandler) and os.path.normcase(handler.baseFilename) == target:
                root_logger.removeHandler(handler)
                handler.close()

    persisted = fake_db.error_logs.docs[0]
    assert persisted["job_id"] == "job-123"
    assert persisted["stage"] == "navigate_maps"
    assert persisted["error_type"] == "ValueError"
    assert "simulated navigation timeout" in persisted["traceback"]
    assert persisted["context"] == {"attempts": 3}
    assert entry["id"] == persisted["id"]

    log_text = log_path.read_text(encoding="utf-8")
    assert "[scrape] stage=navigate_maps job=job-123" in log_text
    assert "Plumbers" in log_text
    assert "simulated navigation timeout" in log_text


def test_extract_listing_result_keeps_place_details_when_enrichment_fails(monkeypatch):
    async def fake_load_place_details(page, listing):
        return {
            "name": "Example Plumbing",
            "address": "123 Main St, Austin, TX",
            "phone": "",
            "website": "",
            "rating": 4.8,
            "review_count": 42,
        }

    async def failing_enrichment(page, name, location):
        raise RuntimeError("secondary search timed out")

    monkeypatch.setattr(server, "load_place_details", fake_load_place_details)
    monkeypatch.setattr(server, "enrich_lead_from_google_search", failing_enrichment)

    result = asyncio.run(server.extract_listing_result(
        object(),
        {"name": "Fallback Name", "href": "https://maps.example/place"},
        "Austin, TX",
    ))

    assert result["name"] == "Example Plumbing"
    assert result["address"] == "123 Main St, Austin, TX"
    assert result["rating"] == 4.8
    assert result["review_count"] == 42
    assert result["place_url"] == "https://maps.example/place"


def test_report_client_error_records_frontend_entry(monkeypatch):
    fake_db = FakeErrorDb()
    monkeypatch.setattr(server, "db", fake_db)

    asyncio.run(server.report_client_error(server.ClientErrorRequest(
        message="Uncaught TypeError: boom",
        stack="TypeError: boom\n    at Dashboard.jsx:10",
        source="window.error",
        context={"url": "http://localhost:3000/"},
    )))

    doc = fake_db.error_logs.docs[0]
    assert doc["source"] == "frontend"
    assert doc["stage"] == "window.error"
    assert doc["error_type"] == "ClientError"
    assert doc["message"] == "Uncaught TypeError: boom"
    assert "Dashboard.jsx:10" in doc["traceback"]
    assert doc["context"] == {"url": "http://localhost:3000/"}
