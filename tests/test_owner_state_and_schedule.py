import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ["MONGO_URL"] = "mongodb://127.0.0.1:27017"
os.environ["DB_NAME"] = "leadhunter_test_helpers"
os.environ["GOOGLE_PLACES_KEY"] = ""
os.environ["RESEND_API_KEY"] = ""
os.environ["RESEND_WEBHOOK_SECRET"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import server  # noqa: E402


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("Spokane, WA", "WA"),
        ("123 Main St, Spokane, WA 99201", "WA"),
        ("Spokane WA", "WA"),
        ("Spokane", "WA"),
        ("Vancouver, Washington", "WA"),
        ("Coeur d'Alene, ID 83814", "ID"),
        ("Boise, Idaho", "ID"),
        ("Boise", "ID"),
        ("Iowa City, IA", ""),
        ("Wausau, WI", ""),
        ("Madrid, Spain", ""),
        ("Providence, RI", ""),
        ("Washington, PA", ""),
        ("Washington, DC", ""),
        ("", ""),
    ],
)
def test_detect_investigation_state(location, expected):
    assert server.detect_investigation_state(location) == expected


def test_monthly_schedule_clamps_to_end_of_february():
    result = server.calculate_next_run(
        "monthly", datetime(2026, 1, 31, 9, 30, tzinfo=timezone.utc)
    )

    assert result == "2026-02-28T09:30:00+00:00"


def test_monthly_schedule_handles_leap_year():
    result = server.calculate_next_run(
        "monthly", datetime(2028, 1, 31, 9, 30, tzinfo=timezone.utc)
    )

    assert result == "2028-02-29T09:30:00+00:00"


def test_monthly_schedule_rolls_over_year_and_clamps_april():
    december = server.calculate_next_run(
        "monthly", datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
    )
    april = server.calculate_next_run(
        "monthly", datetime(2026, 3, 31, 12, 0, tzinfo=timezone.utc)
    )

    assert december == "2027-01-31T12:00:00+00:00"
    assert april == "2026-04-30T12:00:00+00:00"


def test_daily_and_weekly_schedules_are_unchanged():
    base = datetime(2026, 1, 31, 12, 0, tzinfo=timezone.utc)

    assert server.calculate_next_run("daily", base) == (base + timedelta(days=1)).isoformat()
    assert server.calculate_next_run("weekly", base) == (base + timedelta(weeks=1)).isoformat()
