"""Tests for Owner & Business Lookup import, search, and lead cross-match."""

import asyncio
import contextlib
import io
import os
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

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

from test_audit_regressions import FakeDb  # noqa: E402
import owner_data as od  # noqa: E402
import server  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SENSITIVE_COLUMNS = {
    "home_market_value",
    "est_income",
    "summarized_credit_score",
    "est_age",
    "gender",
    "marital_status_in_the_hhld",
    "homeowner",
    "state_code",
    "zip4",
}


def _col_letter(index):
    result = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def make_xlsx(rows):
    """Build a minimal valid single-sheet workbook using shared strings."""
    shared = []
    shared_index = {}
    for row in rows:
        for value in row:
            if value is None or str(value) == "":
                continue
            text = str(value)
            if text not in shared_index:
                shared_index[text] = len(shared)
                shared.append(text)

    sheet_rows = []
    for row_index, row in enumerate(rows, start=1):
        cells = []
        for column_index, value in enumerate(row):
            if value is None or str(value) == "":
                continue
            ref = f"{_col_letter(column_index)}{row_index}"
            cells.append(
                f'<c r="{ref}" t="s"><v>{shared_index[str(value)]}</v></c>'
            )
        sheet_rows.append(f'<row r="{row_index}">' + "".join(cells) + "</row>")

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(sheet_rows) + "</sheetData></worksheet>"
    )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared)}" uniqueCount="{len(shared)}">'
        + "".join(f"<si><t>{escape(text)}</t></si>" for text in shared)
        + "</sst>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buffer.getvalue()


SAMPLE_HEADERS = [
    "first",
    "last",
    "address1",
    "address2",
    "city",
    "state",
    "zip",
    "zip4",
    "county",
    "cell",
    "homeowner",
    "home_market_value",
    "est_income",
    "summarized_credit_score",
    "est_age",
    "gender",
    "marital_status_in_the_hhld",
    "state_code",
]

SAMPLE_ROWS = [
    ["CARA", "RUSSELL", "10205 W GABI CT", "", "CHENEY", "WA", "99004", "5128", "SPOKANE", "3609608522", "O", "J", "G", "B", "46", "F", "S", "WA"],
    ["WILLIAM", "WYMAN", "PO BOX 6262", "", "SPOKANE", "WA", "99217", "905", "SPOKANE", "5099811356", "", "J", "B", "B", "59", "M", "M", "WA"],
    ["KYLI", "HARP", "12552 SNOWBIRD CT", "# 4", "NINE MILE FALLS", "WA", "99026", "9391", "SPOKANE", "8016687607", "R", "Q", "O", "E", "27", "U", "A", "WA"],
]


def sample_csv():
    return (
        "Owner Name,Phone,Email,Business Name,Registration Number,Registration Status,"
        "Address,City,State,ZIP,County\n"
        "Jane Doe,(509) 555-0100,jane@example.com,Doe Consulting LLC,UBI-123,Active,"
        "123 Main St,Spokane,WA,99201,Spokane\n"
        "John Smith,509.555.0200,office@smithplumbing.com,Smith Plumbing Inc,UBI-456,Active,"
        "500 Oak Ave,Spokane,WA,99202,Spokane\n"
        "Jane Doe,509-555-0101,jane.doe@example.org,Northwest Roofing,UBI-789,Inactive,"
        "77 Pine Rd,Spokane Valley,WA,99206,Spokane\n"
        "Mary Jones,5095550102,mary@example.net,Acme Roofing Co,UBI-321,Active,"
        "9 Elm St,Spokane,WA,99203,Spokane\n"
    ).encode("utf-8")


def sample_lead_set():
    return [
        {
            "id": "lead-jane",
            "job_id": "job-1",
            "name": "Acme Roofing LLC",
            "address": "123 Main St, Spokane, WA 99201",
            "phone": "509-555-0300",
            "email": "info@acmeroofing.com",
            "website": "acmeroofing.com",
            "unsubscribe_token": "secret-token",
            "internal_notes": "do not leak",
            "owner_info": {
                "owner_name": "Jane Doe",
                "confidence": "high",
                "personal_email": "jane@example.com",
                "personal_phone": "509-555-0100",
                "other_owners": [
                    {"name": "John Smith", "title": "Co-Owner", "email": "john@example.com"},
                ],
            },
        },
        {
            "id": "lead-smith",
            "job_id": "job-2",
            "name": "Smith Plumbing Inc",
            "address": "500 Oak Ave, Spokane, WA 99202",
            "phone": "5095550200",
            "email": "office@smithplumbing.com",
            "owner_info": {"status": "not_found"},
        },
        {
            "id": "lead-other",
            "job_id": "job-2",
            "name": "Unrelated Bakery",
            "address": "9 Elm St, Spokane, WA 99203",
            "phone": "5095550999",
            "email": "hello@bakery.example",
            "owner_info": {"owner_name": "Robert Brown", "personal_phone": "5095550199"},
        },
    ]


SAMPLE_JOBS = {
    "job-1": {"id": "job-1", "category": "Roofing", "location": "Spokane, WA"},
    "job-2": {"id": "job-2", "category": "Plumbing", "location": "Spokane, WA"},
}


class FakeUploadRequest:
    def __init__(self, data, chunk_size=None):
        self._data = data
        self._chunk_size = chunk_size or max(1, len(data))

    async def stream(self):
        for start in range(0, len(self._data), self._chunk_size):
            yield self._data[start : start + self._chunk_size]


@contextlib.contextmanager
def use_db(db):
    old_db = server.db
    server.db = db
    try:
        yield db
    finally:
        server.db = old_db


def dataset_db(leads=None, datasets=None, records=None):
    return FakeDb(
        owner_records=records or [],
        owner_datasets=datasets or [],
        leads=leads if leads is not None else sample_lead_set(),
        scrape_jobs=list(SAMPLE_JOBS.values()),
        audit_events=[],
    )


async def import_sample(db, raw=None, filename="owners.csv", name="Sample owners"):
    return await server.import_owner_data(
        request=FakeUploadRequest(sample_csv() if raw is None else raw),
        filename=filename,
        name=name,
    )


# ---------------------------------------------------------------------------
# Parsing and privacy boundary
# ---------------------------------------------------------------------------


def test_parse_xlsx_combines_names_and_ignores_sensitive_columns():
    raw = make_xlsx([SAMPLE_HEADERS] + SAMPLE_ROWS)
    parsed = od.parse_owner_spreadsheet(raw, "spokane_sample.xlsx")
    assert parsed["format"] == "xlsx"
    assert len(parsed["records"]) == 3
    assert parsed["header_row"] == 1
    assert parsed["skipped_rows"] == 0
    assert parsed["fields"] == [
        "name",
        "phone",
        "address",
        "address2",
        "city",
        "state",
        "zip",
        "county",
    ]
    assert parsed["source_columns"]["name"] == "first + last"
    assert parsed["source_columns"]["phone"] == "cell"
    assert set(SENSITIVE_COLUMNS) <= set(parsed["ignored_columns"])
    first = parsed["records"][0]
    assert first["name"] == "CARA RUSSELL"
    assert first["phone_norm"] == "3609608522"
    assert first["address_norm"] == "10205 w gabi court"
    assert first["email"] == ""
    assert first["business_name"] == ""
    for record in parsed["records"]:
        assert not (SENSITIVE_COLUMNS & set(record))
        for field in ("homeowner", "est_income", "summarized_credit_score", "est_age", "gender"):
            assert field not in record
    assert parsed["records"][2]["address2"] == "# 4"


def test_parse_xlsx_handles_inline_strings_and_skips_leading_rows():
    raw_rows = [
        ["Spokane County sample export"],
        [],
        ["Owner Name", "Email", "LLC"],
        ["Ada Lovelace", "ada@example.com", "Analytical Engines LLC"],
        ["", "", ""],
    ]
    # Build inlineStr cells directly rather than shared strings.
    buffer = io.BytesIO()
    sheet_rows = []
    for r_idx, row in enumerate(raw_rows, start=1):
        cells = []
        for c_idx, value in enumerate(row):
            if value == "":
                continue
            ref = f"{_col_letter(c_idx)}{r_idx}"
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
        sheet_rows.append(f'<row r="{r_idx}">' + "".join(cells) + "</row>")
    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(sheet_rows) + "</sheetData></worksheet>"
    )
    workbook = (
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    parsed = od.parse_owner_spreadsheet(buffer.getvalue(), "inline.xlsx")
    assert parsed["header_row"] == 3
    assert len(parsed["records"]) == 1
    assert parsed["records"][0]["name"] == "Ada Lovelace"
    assert parsed["records"][0]["email_norm"] == "ada@example.com"
    assert parsed["records"][0]["business_name"] == "Analytical Engines LLC"


def test_parse_csv_maps_business_email_and_registration_fields():
    parsed = od.parse_owner_spreadsheet(sample_csv(), "owners.csv")
    assert parsed["format"] == "csv"
    assert len(parsed["records"]) == 4
    assert parsed["fields"] == [
        "name",
        "business_name",
        "registration_id",
        "registration_status",
        "phone",
        "email",
        "address",
        "city",
        "state",
        "zip",
        "county",
    ]
    first = parsed["records"][0]
    assert first["name"] == "Jane Doe"
    assert first["phone"] == "(509) 555-0100"
    assert first["phone_norm"] == "5095550100"
    assert first["email_norm"] == "jane@example.com"
    assert first["business_name"] == "Doe Consulting LLC"
    assert first["registration_id"] == "UBI-123"
    assert first["registration_status"] == "Active"
    assert first["zip"] == "99201"
    assert parsed["ignored_columns"] == []


def test_parse_rejects_bad_files_with_safe_messages():
    with pytest.raises(od.OwnerDataError, match="empty"):
        od.parse_owner_spreadsheet(b"", "owners.csv")
    with pytest.raises(od.OwnerDataError, match="Unsupported file type"):
        od.parse_owner_spreadsheet(b"a,b\n1,2\n", "owners.xls")
    with pytest.raises(od.OwnerDataError):
        od.parse_owner_spreadsheet(b"not a zip", "owners.xlsx")
    with pytest.raises(od.OwnerDataError, match="recognizable owner columns"):
        od.parse_owner_spreadsheet(b"foo,bar\n1,2\n", "owners.csv")
    with pytest.raises(od.OwnerDataError, match="No owner records"):
        od.parse_owner_spreadsheet(b"Owner Name,Phone\n", "owners.csv")


def test_parse_xlsx_missing_shared_strings_works():
    buffer = io.BytesIO()
    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Email</t></is></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>solo@example.com</t></is></c></row>'
        "</sheetData></worksheet>"
    )
    workbook = (
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="worksheet" Target="/xl/worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    parsed = od.parse_owner_spreadsheet(buffer.getvalue(), "single.xlsx")
    assert len(parsed["records"]) == 1
    assert parsed["records"][0]["email"] == "solo@example.com"
    assert parsed["fields"] == ["email"]


# ---------------------------------------------------------------------------
# Normalization / names
# ---------------------------------------------------------------------------


def test_phone_name_business_and_address_normalization():
    assert od.normalize_owner_phone("+1 (509) 555-0100 ext. 42") == "5095550100"
    assert od.normalize_owner_phone("509.555.0100") == "5095550100"
    assert od.normalize_owner_phone("") == ""
    assert "doe jane" in od.owner_name_keys("Doe, Jane")
    assert "jane doe" in od.owner_name_keys("Jane A. Doe")
    keys = od.owner_name_keys("Jane Doe")
    assert "jane doe" in keys and "doe jane" in keys
    assert "acme roofing" in od.business_name_keys("Acme Roofing, LLC")
    assert "acme roofing" in od.business_name_keys("Acme Roofing Inc.")
    assert od.normalize_owner_address("123 Main St # 200, Spokane, WA") == "123 main street"
    assert od.normalize_owner_address("500 Oak Ave Suite 210") == "500 oak avenue"
    assert od.normalize_owner_address("PO BOX 6262") == "po box 6262"


def test_address_matching_handles_street_suffix_and_prefix():
    assert od._addresses_match("123 main street", "123 main st")
    assert od._addresses_match(
        "123 main street", "123 main street apartment 4"
    )
    assert not od._addresses_match("123 main street", "123 oak street")


# ---------------------------------------------------------------------------
# Search / filter / sort
# ---------------------------------------------------------------------------


def parsed_csv_with_ids():
    parsed = od.parse_owner_spreadsheet(sample_csv(), "owners.csv")
    records = []
    for index, record in enumerate(parsed["records"], start=1):
        item = dict(record)
        item["id"] = f"rec-{index}"
        item["dataset_id"] = "ds-1"
        records.append(item)
    return records, parsed


def test_filter_owner_records_by_fields_and_full_text():
    records, _ = parsed_csv_with_ids()
    assert [r["id"] for r in od.filter_owner_records(records, name="Jane Doe")] == [
        "rec-1",
        "rec-3",
    ]
    assert [r["id"] for r in od.filter_owner_records(records, name="Doe, Jane")] == [
        "rec-1",
        "rec-3",
    ]
    assert [r["id"] for r in od.filter_owner_records(records, phone="5550101")] == ["rec-3"]
    assert [r["id"] for r in od.filter_owner_records(records, phone="509-555-0100")] == ["rec-1"]
    assert [r["id"] for r in od.filter_owner_records(records, email="jane.doe@example")] == ["rec-3"]
    assert [r["id"] for r in od.filter_owner_records(records, business="Acme Roofing")] == ["rec-4"]
    assert [r["id"] for r in od.filter_owner_records(records, business="LLC")] == ["rec-1"]
    assert [r["id"] for r in od.filter_owner_records(records, registration="UBI-456")] == ["rec-2"]
    assert [r["id"] for r in od.filter_owner_records(records, registration="Inactive")] == ["rec-3"]
    assert [r["id"] for r in od.filter_owner_records(records, address="500 Oak")] == ["rec-2"]
    assert [r["id"] for r in od.filter_owner_records(records, city="Spokane Valley")] == ["rec-3"]
    assert [r["id"] for r in od.filter_owner_records(records, zip="99202")] == ["rec-2"]
    assert [r["id"] for r in od.filter_owner_records(records, county="Spokane")] == [
        "rec-1",
        "rec-2",
        "rec-3",
        "rec-4",
    ]
    assert [r["id"] for r in od.filter_owner_records(records, q="roofing")] == ["rec-3", "rec-4"]
    assert [r["id"] for r in od.filter_owner_records(records, q="5095550102")] == ["rec-4"]
    assert od.filter_owner_records(records, phone="abc") == []
    assert len(od.filter_owner_records(records, phone="", name="", q="")) == 4
    assert [r["id"] for r in od.filter_owner_records(records, name="Jane", business="Roofing")] == [
        "rec-3"
    ]
    assert [
        r["id"]
        for r in od.filter_owner_records(records, name="Jane", business="Roofing", city="Spokane")
    ] == ["rec-3"]


def test_filter_owner_records_match_mode():
    records, _ = parsed_csv_with_ids()
    matching = {"rec-1": {"count": 1, "matches": []}, "rec-3": {"count": 2, "matches": []}}
    assert [r["id"] for r in od.filter_owner_records(records, match="matched", matches_by_id=matching)] == [
        "rec-1",
        "rec-3",
    ]
    assert [r["id"] for r in od.filter_owner_records(records, match="unmatched", matches_by_id=matching)] == [
        "rec-2",
        "rec-4",
    ]
    assert len(od.filter_owner_records(records, match="all", matches_by_id=matching)) == 4


def test_sort_owner_records_modes():
    records, _ = parsed_csv_with_ids()
    assert [r["name"] for r in od.sort_owner_records(records, "source")] == [
        "Jane Doe",
        "John Smith",
        "Jane Doe",
        "Mary Jones",
    ]
    assert [r["name"] for r in od.sort_owner_records(records, "name")] == [
        "Jane Doe",
        "Jane Doe",
        "John Smith",
        "Mary Jones",
    ]
    assert [r["city"] for r in od.sort_owner_records(records, "city")] == [
        "Spokane",
        "Spokane",
        "Spokane",
        "Spokane Valley",
    ]
    assert [r["zip"] for r in od.sort_owner_records(records, "zip")] == [
        "99201",
        "99202",
        "99203",
        "99206",
    ]
    assert [r["id"] for r in od.sort_owner_records(records, "bogus")] == [
        "rec-1",
        "rec-2",
        "rec-3",
        "rec-4",
    ]


# ---------------------------------------------------------------------------
# LeadHunter cross-matching
# ---------------------------------------------------------------------------


def test_match_owner_records_by_phone_email_name_address_and_business():
    records, _ = parsed_csv_with_ids()
    records_by_id = {record["id"]: record for record in records}
    # Jane Doe's phone/email/name+address all point at lead-jane.
    matches = od.match_owner_records(records, sample_lead_set(), SAMPLE_JOBS)
    jane = matches["rec-1"]
    assert jane["count"] == 1
    jane_lead = next(m for m in jane["matches"] if m["lead_id"] == "lead-jane")
    assert jane_lead["confidence"] == "high"
    assert jane_lead["score"] == 98
    labels = [reason["label"] for reason in jane_lead["reasons"]]
    assert "Owner name + address" in labels
    assert "Owner name match" in labels
    assert "Owner phone exact" in labels
    assert "Owner email exact" in labels
    assert jane_lead["job"] == {
        "id": "job-1",
        "category": "Roofing",
        "location": "Spokane, WA",
    }
    jane_lead_text = str(jane_lead)
    for secret in ("unsubscribe_token", "internal_notes", "secret-token", "do not leak"):
        assert secret not in jane_lead_text
    assert "other_owners" not in jane_lead_text

    # John Smith: business name is suffix-tolerant and business phone/email match.
    smith = matches["rec-2"]
    smith_lead = next(m for m in smith["matches"] if m["lead_id"] == "lead-smith")
    smith_labels = [reason["label"] for reason in smith_lead["reasons"]]
    assert "Business / LLC name match" in smith_labels
    assert "Business phone exact" in smith_labels
    assert "Business email exact" in smith_labels
    assert smith_lead["score"] == 90  # exact "Smith Plumbing Inc"

    suffix_records = [
        {
            "id": "suffix-only",
            "name": "",
            "phone_norm": "",
            "email_norm": "",
            "business_name": "Smith Plumbing",
        }
    ]
    suffix_matches = od.match_owner_records(suffix_records, sample_lead_set(), SAMPLE_JOBS)
    assert suffix_matches["suffix-only"]["matches"][0]["score"] == 86
    assert suffix_matches["suffix-only"]["matches"][0]["confidence"] == "medium"

    # Jane Doe #2 (different phone/email/address) still matches only by name.
    second_jane = matches["rec-3"]
    assert second_jane["count"] == 1
    only = second_jane["matches"][0]
    assert only["lead_id"] == "lead-jane"
    assert only["score"] == 80
    assert only["confidence"] == "medium"
    assert [reason["label"] for reason in only["reasons"]] == ["Owner name match"]

    # Mary Jones' "Acme Roofing Co" matches "Acme Roofing LLC" after stripping
    # a legal suffix: a useful but medium-confidence business-name signal.
    acme = matches["rec-4"]
    assert acme["count"] == 1
    assert acme["matches"][0]["lead_id"] == "lead-jane"
    assert acme["matches"][0]["score"] == 86
    assert acme["matches"][0]["confidence"] == "medium"
    assert [r["label"] for r in acme["matches"][0]["reasons"]] == [
        "Business / LLC name match"
    ]
    assert records_by_id["rec-4"]["business_name"] == "Acme Roofing Co"


def test_match_owner_records_does_not_fuzzy_match_different_people():
    records = [
        {"id": "r1", "name": "Jane Smith", "phone_norm": "", "email_norm": "", "business_name": ""},
        {"id": "r2", "name": "J. Doe", "phone_norm": "", "email_norm": "", "business_name": ""},
    ]
    matches = od.match_owner_records(records, sample_lead_set(), SAMPLE_JOBS)
    assert matches["r1"]["count"] == 0
    assert matches["r2"]["count"] == 0


def test_match_owner_records_supports_legacy_owner_fields_and_caps_matches():
    records = [
        {
            "id": "legacy",
            "name": "Alice Green",
            "email_norm": "alice@example.com",
            "phone_norm": "",
            "business_name": "",
        },
        {
            "id": "many",
            "name": "Sam Rep",
            "phone_norm": "",
            "email_norm": "",
            "business_name": "",
        },
    ]
    leads = [
        {
            "id": "legacy-lead",
            "job_id": "job-1",
            "name": "Gamma Electric",
            "owner_name": "Alice Green",
            "owner_email": "alice@example.com",
            "owner_phone": "509-555-0399",
        }
    ]
    for index in range(12):
        leads.append(
            {
                "id": f"same-name-{index}",
                "job_id": "job-2",
                "name": f"Company {index}",
                "owner_info": {"owner_name": "Sam Rep"},
            }
        )
    matches = od.match_owner_records(records, leads, SAMPLE_JOBS)
    legacy = matches["legacy"]
    assert legacy["count"] == 1
    assert legacy["matches"][0]["owner_name"] == "Alice Green"
    assert legacy["matches"][0]["score"] == 95
    assert [reason["label"] for reason in legacy["matches"][0]["reasons"]] == [
        "Owner email exact",
        "Owner name match",
    ]
    many = matches["many"]
    assert many["count"] == 12
    assert len(many["matches"]) == od.MAX_MATCHES_PER_RECORD == 10


def test_match_owner_records_matches_other_owners():
    records = [
        {
            "id": "co-owner",
            "name": "John Smith",
            "phone_norm": "",
            "email_norm": "",
            "business_name": "",
        }
    ]
    matches = od.match_owner_records(records, sample_lead_set(), SAMPLE_JOBS)
    jane_lead = matches["co-owner"]["matches"][0]
    assert jane_lead["lead_id"] == "lead-jane"
    assert jane_lead["score"] == 80


def test_public_owner_record_whitelists_fields_and_drops_normalized_values():
    record = {
        "id": "rec-1",
        "dataset_id": "ds-1",
        "name": "Jane Doe",
        "phone": "5095550100",
        "phone_norm": "5095550100",
        "email": "jane@example.com",
        "email_norm": "jane@example.com",
        "address": "123 Main St",
        "address_norm": "123 main street",
        "ignored_raw_blob": "should not leak",
    }
    item = od.public_owner_record(record, ["name", "phone", "email", "address"])
    assert item == {
        "id": "rec-1",
        "dataset_id": "ds-1",
        "name": "Jane Doe",
        "phone": "5095550100",
        "email": "jane@example.com",
        "address": "123 Main St",
    }


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------


def test_owner_data_routes_are_registered():
    paths = {getattr(route, "path", "") for route in server.app.routes}
    assert "/api/owner-data/datasets" in paths
    assert "/api/owner-data/import" in paths
    assert "/api/owner-data/records" in paths
    assert "/api/owner-data/datasets/{dataset_id}" in paths


def test_import_endpoint_persists_safe_dataset_and_audit_event():
    raw = make_xlsx([SAMPLE_HEADERS] + SAMPLE_ROWS)
    db = dataset_db()
    with use_db(db):
        result = asyncio.run(
            server.import_owner_data(
                request=FakeUploadRequest(raw, chunk_size=127),
                filename=r"C:\fakepath\spokane_county_5k_sample.xlsx",
                name="Spokane sample",
            )
        )
    dataset = result["dataset"]
    assert result["imported"] == 3
    assert result["skipped_rows"] == 0
    assert dataset["name"] == "Spokane sample"
    assert dataset["filename"] == "spokane_county_5k_sample.xlsx"
    assert dataset["format"] == "xlsx"
    assert dataset["record_count"] == 3
    assert dataset["fields"] == [
        "name",
        "phone",
        "address",
        "address2",
        "city",
        "state",
        "zip",
        "county",
    ]
    assert set(SENSITIVE_COLUMNS) <= set(dataset["ignored_columns"])
    assert len(db.owner_datasets.docs) == 1
    assert len(db.owner_records.docs) == 3
    assert len(db.audit_events.docs) == 1
    assert db.audit_events.docs[0]["action"] == "owner_data.imported"
    for stored in db.owner_records.docs:
        assert set(stored) & SENSITIVE_COLUMNS == set()
        assert stored["dataset_id"] == dataset["id"]
        assert stored["id"].startswith(dataset["id"] + "-")
    assert db.owner_records.docs[0]["name"] == "CARA RUSSELL"


def test_import_endpoint_default_name_and_cleanup_on_storage_failure():
    db = dataset_db()
    with use_db(db):
        result = asyncio.run(
            server.import_owner_data(
                request=FakeUploadRequest(sample_csv()),
                filename="my_owner_list.csv",
                name="",
            )
        )
    assert result["dataset"]["name"] == "my owner list"

    class BrokenCollection:
        async def insert_one(self, document):
            return None

        async def insert_many(self, documents, ordered=False):
            raise RuntimeError("boom")

        async def delete_many(self, query):
            self.deleted = True

        async def delete_one(self, query):
            self.removed = True

    broken = BrokenCollection()
    db2 = FakeDb(owner_datasets=[], owner_records=broken, leads=[], scrape_jobs=[], audit_events=[])
    db2.owner_records = broken
    with use_db(db2):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.import_owner_data(
                    request=FakeUploadRequest(sample_csv()),
                    filename="owners.csv",
                    name="Broken",
                )
            )
    assert exc_info.value.status_code == 500
    assert getattr(broken, "deleted", False)
    assert db2.owner_datasets.docs == []


def test_import_endpoint_validation_errors():
    db = dataset_db()
    with use_db(db):
        cases = [
            ({"filename": "", "name": "x"}, sample_csv()),
            ({"filename": "owners.pdf", "name": "x"}, sample_csv()),
            ({"filename": "owners.csv", "name": "x"}, b""),
            ({"filename": "owners.xlsx", "name": "x"}, b"not a workbook"),
            ({"filename": "owners.csv", "name": "x"}, b"foo,bar\n1,2\n"),
        ]
        for params, data in cases:
            with pytest.raises(HTTPException) as exc_info:
                asyncio.run(
                    server.import_owner_data(
                        request=FakeUploadRequest(data),
                        **params,
                    )
                )
            assert exc_info.value.status_code == 400
        assert db.owner_datasets.docs == []
        assert db.owner_records.docs == []


def test_import_endpoint_rejects_too_large_payload(monkeypatch):
    db = dataset_db()
    monkeypatch.setattr(server, "MAX_IMPORT_BYTES", 32)
    with use_db(db):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                server.import_owner_data(
                    request=FakeUploadRequest(b"x" * 64, chunk_size=8),
                    filename="owners.csv",
                    name="Too big",
                )
            )
    assert exc_info.value.status_code == 413
    assert db.owner_datasets.docs == []


def test_list_search_match_paginate_and_delete_via_endpoints():
    raw = make_xlsx([SAMPLE_HEADERS] + SAMPLE_ROWS)
    db = dataset_db(leads=[], datasets=[], records=[])
    db.leads = db.leads  # fake collection
    with use_db(db):
        imported = asyncio.run(
            server.import_owner_data(
                request=FakeUploadRequest(raw),
                filename="spokane.xlsx",
                name="Spokane sample",
            )
        )
        dataset_id = imported["dataset"]["id"]
        # Add two synthetic matching leads after import.
        first = db.owner_records.docs[0]
        db.leads.docs.extend(
            [
                {
                    "id": "lead-a",
                    "job_id": "job-1",
                    "name": "Match One",
                    "address": first["address"],
                    "phone": first["phone"],
                    "owner_info": {"owner_name": first["name"]},
                },
                {
                    "id": "lead-b",
                    "job_id": "job-2",
                    "name": "Match Two",
                    "owner_info": {"owner_name": db.owner_records.docs[1]["name"]},
                },
            ]
        )

        datasets = asyncio.run(server.list_owner_datasets())
        assert [item["id"] for item in datasets["datasets"]] == [dataset_id]

        response = asyncio.run(
            server.list_owner_records(
                dataset_id=dataset_id,
                page=1,
                per_page=2,
                sort="name",
            )
        )
        assert response["summary"] == {
            "records": 3,
            "matched": 2,
            "unmatched": 1,
            "filtered": 3,
            "filtered_matched": 2,
            "filtered_unmatched": 1,
            "business_checked": 0,
            "business_matched": 0,
            "business_corroborated": 0,
            "business_name_only": 0,
            "business_unmatched": 0,
            "business_unchecked": 3,
        }
        assert response["total"] == 3
        assert response["total_pages"] == 2
        assert len(response["items"]) == 2
        assert response["dataset"]["name"] == "Spokane sample"
        assert all("matches" in item for item in response["items"])
        names = [item["name"] for item in response["items"]]
        assert names == ["CARA RUSSELL", "KYLI HARP"]
        assert response["items"][0]["match_count"] == 1
        assert response["items"][0]["matches"][0]["lead_id"] == "lead-a"
        # Sensitive source columns never make it into the API payload.
        for item in response["items"]:
            assert not (set(item) & SENSITIVE_COLUMNS)
            assert "phone_norm" not in item and "address_norm" not in item

        matched = asyncio.run(
            server.list_owner_records(dataset_id=dataset_id, match="matched", per_page=50)
        )
        assert matched["total"] == 2
        assert {item["name"] for item in matched["items"]} == {"CARA RUSSELL", "WILLIAM WYMAN"}
        unmatched = asyncio.run(
            server.list_owner_records(dataset_id=dataset_id, match="unmatched", per_page=50)
        )
        assert unmatched["total"] == 1
        assert unmatched["items"][0]["name"] == "KYLI HARP"

        search = asyncio.run(
            server.list_owner_records(dataset_id=dataset_id, phone=first["phone"])
        )
        assert search["total"] == 1
        assert search["items"][0]["name"] == first["name"]
        city = asyncio.run(server.list_owner_records(dataset_id=dataset_id, city="Cheney"))
        assert city["total"] == 1
        q = asyncio.run(server.list_owner_records(dataset_id=dataset_id, q="991"))
        assert q["total"] == 0

        clamped = asyncio.run(
            server.list_owner_records(dataset_id=dataset_id, page=99, per_page=2)
        )
        assert clamped["page"] == 2
        assert len(clamped["items"]) == 1

        deleted = asyncio.run(server.delete_owner_dataset(dataset_id))
        assert deleted["deleted"] is True
        assert deleted["records_deleted"] == 3
        assert db.owner_records.docs == []
        assert db.owner_datasets.docs == []
        assert [event["action"] for event in db.audit_events.docs] == [
            "owner_data.imported",
            "owner_data.deleted",
        ]

        missing = asyncio.run(server.list_owner_datasets())
        assert missing["datasets"] == []
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(server.list_owner_records(dataset_id=dataset_id))
        assert exc_info.value.status_code == 404
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(server.delete_owner_dataset(dataset_id))
        assert exc_info.value.status_code == 404


def test_list_owner_records_validation_and_all_dataset_scope():
    raw = make_xlsx([SAMPLE_HEADERS] + SAMPLE_ROWS[:1])
    db = dataset_db(leads=[], datasets=[], records=[])
    with use_db(db):
        first = asyncio.run(
            server.import_owner_data(
                request=FakeUploadRequest(raw), filename="one.xlsx", name="One"
            )
        )
        second = asyncio.run(
            server.import_owner_data(
                request=FakeUploadRequest(raw), filename="two.xlsx", name="Two"
            )
        )
        across = asyncio.run(server.list_owner_records(per_page=50))
        assert across["dataset"] is None
        assert across["summary"]["records"] == 2
        assert {item["dataset_id"] for item in across["items"]} == {
            first["dataset"]["id"],
            second["dataset"]["id"],
        }
        for bad in (
            {"page": 0},
            {"per_page": 0},
            {"per_page": 201},
            {"match": "maybe"},
            {"sort": "bogus"},
            {"q": "x" * 301},
        ):
            with pytest.raises(HTTPException) as exc_info:
                asyncio.run(server.list_owner_records(dataset_id=first["dataset"]["id"], **bad))
            assert exc_info.value.status_code == 400
