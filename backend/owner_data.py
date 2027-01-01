"""Owner & Business Lookup: spreadsheet import, search, and LeadHunter matching.

Privacy boundary
----------------
Only an allow-listed set of owner/contact and business-registration columns is
mapped and persisted. Consumer-finance and demographic columns (for example
home value, estimated income, credit score, age, gender, and marital status)
are intentionally ignored: they are never mapped, stored, searched, or
returned by this module.

The module uses only the Python standard library so it works without adding
another runtime dependency to the backend.
"""

from __future__ import annotations

import csv
import io
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict

MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ROWS = 50_000
MAX_IMPORT_COLUMNS = 200
MAX_XLSX_PART_BYTES = 64 * 1024 * 1024
MAX_MATCHES_PER_RECORD = 10


class OwnerDataError(ValueError):
    """A user-safe validation error for an owner data import."""


OWNER_FIELD_ORDER = (
    "name",
    "business_name",
    "registration_id",
    "registration_status",
    "phone",
    "email",
    "address",
    "address2",
    "city",
    "state",
    "zip",
    "county",
)

OWNER_FIELD_LABELS = {
    "name": "Owner name",
    "business_name": "Business / LLC name",
    "registration_id": "Registration / UBI number",
    "registration_status": "Registration status",
    "phone": "Phone",
    "email": "Email",
    "address": "Street address",
    "address2": "Address line 2",
    "city": "City",
    "state": "State",
    "zip": "ZIP",
    "county": "County",
}

OWNER_FIELD_LIMITS = {
    "name": 200,
    "business_name": 300,
    "registration_id": 120,
    "registration_status": 80,
    "phone": 50,
    "email": 320,
    "address": 300,
    "address2": 120,
    "city": 120,
    "state": 60,
    "zip": 20,
    "county": 120,
}

# Only these fields are returned by the API for a persisted owner record.
OWNER_PUBLIC_FIELDS = OWNER_FIELD_ORDER

# ---------------------------------------------------------------------------
# Header aliases
# ---------------------------------------------------------------------------

_COLUMN_ALIASES = {
    "name": (
        "name",
        "full_name",
        "fullname",
        "owner_name",
        "ownername",
        "owner_full_name",
        "owner",
        "contact_name",
        "person_name",
        "individual_name",
        "governor",
        "governor_name",
        "member",
        "member_name",
        "registered_agent",
        "registered_agent_name",
        "agent_name",
        "principal_name",
        "officer_name",
    ),
    "first_name": (
        "first",
        "first_name",
        "firstname",
        "fname",
        "given_name",
        "givenname",
    ),
    "last_name": (
        "last",
        "last_name",
        "lastname",
        "lname",
        "surname",
        "family_name",
        "familyname",
    ),
    "business_name": (
        "business_name",
        "businessname",
        "business",
        "company",
        "company_name",
        "companyname",
        "llc",
        "llc_name",
        "llcname",
        "entity",
        "entity_name",
        "entityname",
        "legal_name",
        "legalname",
        "organization",
        "organization_name",
        "org_name",
        "business_entity",
        "trade_name",
        "dba",
        "corporation_name",
        "corp_name",
    ),
    "registration_id": (
        "registration_id",
        "registrationid",
        "registration_number",
        "registrationnumber",
        "registration_no",
        "registrationno",
        "reg_number",
        "reg_id",
        "llc_registration",
        "llc_registration_number",
        "llc_number",
        "llc_id",
        "entity_number",
        "entity_id",
        "ubi",
        "ubi_number",
        "ubinumber",
        "business_id",
        "license_number",
        "filing_number",
        "file_number",
        "charter_number",
        "registration",
    ),
    "registration_status": (
        "registration_status",
        "registrationstatus",
        "entity_status",
        "business_status",
        "llc_status",
        "filing_status",
        "status",
    ),
    "phone": (
        "phone",
        "phone_number",
        "phonenumber",
        "phone_no",
        "phone_1",
        "phone_1_number",
        "phone_number_1",
        "primary_phone",
        "cell",
        "cell_phone",
        "cellphone",
        "mobile",
        "mobile_phone",
        "mobilephone",
        "telephone",
        "telephone_number",
        "tel",
        "owner_phone",
        "contact_phone",
        "contact_number",
    ),
    "email": (
        "email",
        "email_address",
        "emailaddress",
        "e_mail",
        "email_1",
        "owner_email",
        "contact_email",
        "primary_email",
        "business_email",
    ),
    "address": (
        "address",
        "address1",
        "address_1",
        "address_line_1",
        "addressline1",
        "street",
        "street_address",
        "streetaddress",
        "mailing_address",
        "business_address",
        "owner_address",
        "primary_address",
        "physical_address",
        "location_address",
    ),
    "address2": (
        "address2",
        "address_2",
        "address_line_2",
        "addressline2",
        "suite",
        "suite_number",
        "unit",
        "unit_number",
        "apt",
        "apartment",
    ),
    "city": ("city", "town", "municipality", "locality"),
    "state": ("state", "state_code", "statecode", "st", "province", "province_code"),
    "zip": ("zip", "zip_code", "zipcode", "postal_code", "postalcode", "postal"),
    "county": ("county", "county_name", "countyname"),
}

_CANONICAL_FOR_HEADER = {}
for _field, _aliases in _COLUMN_ALIASES.items():
    for _alias in _aliases:
        _CANONICAL_FOR_HEADER.setdefault(_alias, _field)

_FIRST_LAST_LIMIT = 120

# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

_STREET_SUFFIX_MAP = {
    "st": "street",
    "rd": "road",
    "ave": "avenue",
    "av": "avenue",
    "blvd": "boulevard",
    "dr": "drive",
    "ln": "lane",
    "ct": "court",
    "pl": "place",
    "pkwy": "parkway",
    "hwy": "highway",
    "cir": "circle",
    "ter": "terrace",
    "trl": "trail",
    "sq": "square",
}

_ADDRESS_STOP_TOKENS = {
    "suite",
    "ste",
    "unit",
    "apt",
    "apartment",
    "bldg",
    "building",
    "floor",
    "fl",
    "rm",
    "room",
    "lot",
    "space",
    "spc",
}

_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}

_BUSINESS_SUFFIXES = {
    "llc",
    "pllc",
    "pllp",
    "llp",
    "lp",
    "inc",
    "incorporated",
    "corp",
    "corporation",
    "co",
    "company",
    "ltd",
    "limited",
    "pc",
    "pa",
    "ps",
    "plc",
}


def _normalize_header(value):
    text = str(value or "").replace("\ufeff", "").strip().lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def normalize_owner_text(value):
    """Case-fold and strip punctuation, keeping unicode letters and digits."""
    text = str(value or "").replace("\u2019", "'").casefold()
    text = text.replace("&", " and ").replace("'", "")
    text = re.sub(r"[^\w]+|_", " ", text)
    return " ".join(text.split())


def normalize_owner_name(value):
    return normalize_owner_text(value)


def owner_name_keys(value):
    """Return conservative comparison keys for a person or owner name."""
    norm = normalize_owner_name(value)
    if not norm:
        return set()
    tokens = norm.split()
    keys = {" ".join(tokens)}
    if len(tokens) >= 2:
        keys.add(" ".join(sorted(tokens)))
        trimmed_suffix = [t for t in tokens if t not in _NAME_SUFFIXES]
        if len(trimmed_suffix) >= 2 and trimmed_suffix != tokens:
            keys.add(" ".join(trimmed_suffix))
            keys.add(" ".join(sorted(trimmed_suffix)))
        # Drop a middle initial (e.g. "jane a doe" -> "jane doe") while keeping
        # the first and last tokens. This is only a fallback key.
        without_initials = [
            t for idx, t in enumerate(tokens)
            if len(t) > 1 or idx in (0, len(tokens) - 1)
        ]
        if len(without_initials) >= 2 and without_initials != tokens:
            keys.add(" ".join(without_initials))
            keys.add(" ".join(sorted(without_initials)))
    return {key for key in keys if key}


def normalize_business_name(value):
    return normalize_owner_text(value)


def business_name_keys(value):
    """Return full and legal-suffix-stripped keys for a business name."""
    norm = normalize_business_name(value)
    if not norm:
        return set()
    keys = {norm}
    tokens = norm.split()
    while len(tokens) > 1 and tokens[-1] in _BUSINESS_SUFFIXES:
        tokens.pop()
    while len(tokens) > 1 and tokens[-1] == "and":
        tokens.pop()
    base = " ".join(tokens)
    if base and base != norm:
        keys.add(base)
    return keys


def normalize_owner_phone(value):
    raw = str(value or "").strip()
    raw = re.sub(r"(?i)\s*(?:x|ext\.?|extension)\s*\d+\s*$", "", raw)
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    elif len(digits) > 10:
        digits = digits[-10:]
    return digits


def normalize_owner_email(value):
    text = str(value or "").strip()
    if text.lower().startswith("mailto:"):
        text = text[7:]
    return text.lower()


def normalize_owner_address(value):
    """Return a compact street-address key, dropping unit/suite and city."""
    text = str(value or "").lower()
    text = text.split(",", 1)[0]
    text = text.split("#", 1)[0]
    tokens = re.findall(r"[a-z0-9]+", text)
    out = []
    for token in tokens:
        if token in _ADDRESS_STOP_TOKENS:
            break
        out.append(_STREET_SUFFIX_MAP.get(token, token))
    return " ".join(out)


def _addresses_match(left, right):
    left, right = normalize_owner_address(left), normalize_owner_address(right)
    if not left or not right:
        return False
    if left == right:
        return True
    short, longer = (left, right) if len(left) <= len(right) else (right, left)
    return len(short) >= 12 and longer.startswith(short + " ")


# ---------------------------------------------------------------------------
# Spreadsheet readers
# ---------------------------------------------------------------------------


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _decode_csv_bytes(data):
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise OwnerDataError("Could not read the text encoding of this CSV file.")


def _read_csv_rows(data):
    text = _decode_csv_bytes(data)
    if "\x00" in text:
        raise OwnerDataError("This file does not look like a text CSV file.")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    try:
        reader = csv.reader(io.StringIO(text, newline=""), dialect)
        rows = []
        for row in reader:
            rows.append([_cell_text(cell) for cell in row])
            if len(rows) > MAX_IMPORT_ROWS + 50:
                raise OwnerDataError(
                    f"This file has too many rows (limit {MAX_IMPORT_ROWS:,})."
                )
        return rows
    except csv.Error as exc:
        raise OwnerDataError("Could not read this CSV file. Check its formatting.") from exc


def _local_name(tag):
    return str(tag).rsplit("}", 1)[-1]


def _xlsx_xml(zf, path):
    try:
        info = zf.getinfo(path)
    except KeyError as exc:
        raise OwnerDataError("This Excel workbook is incomplete or damaged.") from exc
    if info.file_size > MAX_XLSX_PART_BYTES:
        raise OwnerDataError("This Excel worksheet is too large to import.")
    try:
        return ET.fromstring(zf.read(path))
    except (ET.ParseError, RuntimeError, zipfile.BadZipFile, OSError) as exc:
        raise OwnerDataError("This Excel workbook could not be read.") from exc


def _cell_column_index(cell_ref):
    match = re.match(r"^([A-Za-z]+)", str(cell_ref or ""))
    if not match:
        return None
    index = 0
    for ch in match.group(1).upper():
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def _xlsx_shared_strings(zf):
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = _xlsx_xml(zf, "xl/sharedStrings.xml")
    strings = []
    for item in root:
        if _local_name(item.tag) != "si":
            continue
        strings.append(
            "".join(
                node.text or ""
                for node in item.iter()
                if _local_name(node.tag) == "t"
            )
        )
    return strings


def _xlsx_worksheet_path(zf):
    workbook = _xlsx_xml(zf, "xl/workbook.xml")
    rels = {}
    rels_root = _xlsx_xml(zf, "xl/_rels/workbook.xml.rels")
    for rel in rels_root.iter():
        if _local_name(rel.tag) == "Relationship" and rel.get("Id"):
            rels[rel.get("Id")] = rel.get("Target") or ""
    sheet_targets = []
    for sheet in workbook.iter():
        if _local_name(sheet.tag) != "sheet":
            continue
        rel_id = None
        for key, value in sheet.attrib.items():
            if _local_name(key) == "id":
                rel_id = value
                break
        target = rels.get(rel_id or "")
        if not target:
            continue
        hidden = (sheet.get("state") or "visible") != "visible"
        if target.startswith("/"):
            path = posixpath.normpath(target.lstrip("/"))
        else:
            path = posixpath.normpath(posixpath.join("xl", target))
        sheet_targets.append((path, hidden))
    for path, hidden in sheet_targets:
        if not hidden and path in zf.namelist():
            return path
    for path, _ in sheet_targets:
        if path in zf.namelist():
            return path
    raise OwnerDataError("This Excel workbook has no readable worksheet.")


def _read_xlsx_rows(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise OwnerDataError(
            "Could not open this .xlsx workbook. Make sure it is not damaged or password-protected."
        ) from exc
    with zf:
        if "xl/workbook.xml" not in zf.namelist():
            raise OwnerDataError("Could not find worksheet data in this .xlsx workbook.")
        sheet_path = _xlsx_worksheet_path(zf)
        shared = _xlsx_shared_strings(zf)
        try:
            sheet = _xlsx_xml(zf, sheet_path)
        except OwnerDataError:
            raise
        rows = []
        for row_el in sheet.iter():
            if _local_name(row_el.tag) != "row":
                continue
            cells = {}
            next_col = 0
            for cell in row_el:
                if _local_name(cell.tag) != "c":
                    continue
                col = _cell_column_index(cell.get("r"))
                if col is None:
                    col = next_col
                next_col = col + 1
                if col < 0 or col >= MAX_IMPORT_COLUMNS:
                    continue
                cell_type = cell.get("t") or ""
                value = ""
                if cell_type == "inlineStr":
                    value = "".join(
                        node.text or ""
                        for node in cell.iter()
                        if _local_name(node.tag) == "t"
                    )
                else:
                    value_node = next(
                        (child for child in cell if _local_name(child.tag) == "v"),
                        None,
                    )
                    raw = (value_node.text or "") if value_node is not None else ""
                    if cell_type == "s":
                        try:
                            value = shared[int(raw)]
                        except (TypeError, ValueError, IndexError):
                            value = ""
                    elif cell_type == "b":
                        value = "TRUE" if raw == "1" else "FALSE"
                    elif cell_type == "e":
                        value = ""
                    else:
                        value = raw
                cells[col] = _cell_text(value)
            if cells:
                width = max(cells) + 1
                rows.append([cells.get(index, "") for index in range(width)])
            else:
                rows.append([])
            if len(rows) > MAX_IMPORT_ROWS + 50:
                raise OwnerDataError(
                    f"This workbook has too many rows (limit {MAX_IMPORT_ROWS:,})."
                )
        return rows


# ---------------------------------------------------------------------------
# Record parsing
# ---------------------------------------------------------------------------


def map_owner_headers(headers):
    """Map known header labels to canonical fields without storing other data."""
    mapping = {}
    source_columns = {}
    used = set()
    normalized_headers = [_normalize_header(header) for header in headers]
    for idx, key in enumerate(normalized_headers):
        canonical = _CANONICAL_FOR_HEADER.get(key)
        if not canonical or canonical in mapping:
            continue
        mapping[canonical] = idx
        source_columns[canonical] = str(headers[idx] or "").strip()
        used.add(idx)

    combine_name = (
        "name" not in mapping
        and "first_name" in mapping
        and "last_name" in mapping
    )
    if combine_name:
        used.add(mapping["first_name"])
        used.add(mapping["last_name"])
        source_columns["name"] = "first + last"
    ignored_columns = []
    for idx, raw in enumerate(headers):
        label = str(raw or "").strip()
        if label and idx not in used:
            ignored_columns.append(label)
    return {
        "mapping": mapping,
        "source_columns": source_columns,
        "used_indices": sorted(used),
        "combine_name": combine_name,
        "ignored_columns": ignored_columns,
    }


def _find_header_row(rows):
    best_index = None
    best_mapped = None
    best_score = 0
    for index, row in enumerate(rows[:12]):
        mapped = map_owner_headers(row)
        score = len(mapped["mapping"]) + (1 if mapped["combine_name"] else 0)
        if score > best_score:
            best_index = index
            best_mapped = mapped
            best_score = score
    if best_index is None or best_score < 1:
        raise OwnerDataError(
            "Could not find recognizable owner columns. Include column headers "
            "such as Owner Name, Phone, Email, Business / LLC, or Address."
        )
    return best_index, best_mapped


def _clean_field(value, limit):
    text = re.sub(r"\s+", " ", str(value or "").strip())
    return text[:limit]


def _row_value(row, index, limit):
    if index is None or index < 0 or index >= len(row):
        return ""
    return _clean_field(row[index], limit)


def _owner_record_from_row(row, mapped):
    direct = mapped["mapping"]
    record = {}
    for field in OWNER_FIELD_ORDER:
        index = direct.get(field)
        record[field] = _row_value(row, index, OWNER_FIELD_LIMITS[field])
    if mapped["combine_name"]:
        first = _row_value(row, direct["first_name"], _FIRST_LAST_LIMIT)
        last = _row_value(row, direct["last_name"], _FIRST_LAST_LIMIT)
        record["name"] = _clean_field(
            " ".join(part for part in (first, last) if part),
            OWNER_FIELD_LIMITS["name"],
        )
    if not any(
        record.get(field)
        for field in ("name", "business_name", "email", "phone", "registration_id")
    ):
        return None
    record["phone_norm"] = normalize_owner_phone(record["phone"])
    record["email_norm"] = normalize_owner_email(record["email"])
    record["address_norm"] = normalize_owner_address(
        " ".join(part for part in (record.get("address"), record.get("address2")) if part)
    )
    return record


def parse_owner_rows(rows):
    """Turn raw worksheet rows into canonical, privacy-limited records."""
    rows = [list(row) for row in rows if row is not None]
    if not rows:
        raise OwnerDataError("The uploaded file is empty.")
    header_index, mapped = _find_header_row(rows)
    headers = rows[header_index]
    if len(headers) > MAX_IMPORT_COLUMNS:
        raise OwnerDataError(
            f"This file has too many columns (limit {MAX_IMPORT_COLUMNS})."
        )
    records = []
    skipped_rows = 0
    for row in rows[header_index + 1 :]:
        if not any(str(cell or "").strip() for cell in row):
            continue
        record = _owner_record_from_row(row, mapped)
        if record is None:
            skipped_rows += 1
            continue
        if len(records) >= MAX_IMPORT_ROWS:
            raise OwnerDataError(
                f"This file has too many data rows (limit {MAX_IMPORT_ROWS:,})."
            )
        record["seq"] = len(records) + 1
        records.append(record)
    if not records:
        raise OwnerDataError(
            "No owner records were found below the header row. Check that the file has data."
        )
    fields = [
        field
        for field in OWNER_FIELD_ORDER
        if any(record.get(field) for record in records)
    ]
    return {
        "records": records,
        "fields": fields,
        "source_columns": mapped["source_columns"],
        "ignored_columns": mapped["ignored_columns"],
        "header_row": header_index + 1,
        "skipped_rows": skipped_rows,
    }


def parse_owner_spreadsheet(data, filename):
    """Read an .xlsx (first visible worksheet) or .csv file into records."""
    filename = str(filename or "").strip()
    ext = posixpath.splitext(filename)[1].lower()
    if not data:
        raise OwnerDataError("The uploaded file is empty.")
    if len(data) > MAX_IMPORT_BYTES:
        raise OwnerDataError(
            f"File is too large. Imports are limited to {MAX_IMPORT_BYTES // (1024 * 1024)} MB."
        )
    if ext == ".xlsx":
        rows = _read_xlsx_rows(data)
    elif ext == ".csv":
        rows = _read_csv_rows(data)
    else:
        raise OwnerDataError("Unsupported file type. Upload an .xlsx workbook or a .csv file.")
    parsed = parse_owner_rows(rows)
    parsed["format"] = ext.lstrip(".")
    parsed["filename"] = filename
    return parsed


# ---------------------------------------------------------------------------
# Search / filtering
# ---------------------------------------------------------------------------


def owner_record_search_blob(record):
    """Build a normalized text blob for free-text search over safe fields."""
    parts = [str(record.get(field) or "") for field in OWNER_FIELD_ORDER]
    blob = normalize_owner_text(" ".join(part for part in parts if part))
    phone_norm = record.get("phone_norm") or normalize_owner_phone(record.get("phone"))
    email_norm = record.get("email_norm") or normalize_owner_email(record.get("email"))
    extra = " ".join(part for part in (phone_norm, email_norm) if part)
    if extra:
        blob = f"{blob} {extra}".strip()
    return blob


def _tokens_all_in_text(value, query_tokens):
    if not query_tokens:
        return True
    haystack = set(normalize_owner_text(value).split())
    return all(token in haystack for token in query_tokens)


def _record_has_match(matches_by_id, record_id):
    entry = (matches_by_id or {}).get(record_id)
    if isinstance(entry, dict):
        return bool(entry.get("count"))
    return bool(entry)


def filter_owner_records(
    records,
    *,
    q="",
    name="",
    phone="",
    email="",
    business="",
    registration="",
    address="",
    city="",
    state="",
    zip="",
    county="",
    match="all",
    matches_by_id=None,
):
    """Return records matching all supplied filters; no pagination here."""
    q_tokens = normalize_owner_text(q).split()
    phone_digits = re.sub(r"\D", "", str(phone or ""))
    name_tokens = normalize_owner_text(name).split()
    email_tokens = normalize_owner_text(email).split()
    business_tokens = normalize_owner_text(business).split()
    registration_tokens = normalize_owner_text(registration).split()
    address_tokens = normalize_owner_text(address).split()
    city_tokens = normalize_owner_text(city).split()
    state_tokens = normalize_owner_text(state).split()
    zip_tokens = normalize_owner_text(zip).split()
    county_tokens = normalize_owner_text(county).split()
    match_mode = str(match or "all").strip().lower()

    out = []
    for record in records:
        if q_tokens:
            blob = owner_record_search_blob(record)
            haystack = set(blob.split())
            if not all(token in haystack for token in q_tokens):
                continue
        if phone:
            record_digits = (
                record.get("phone_norm") or normalize_owner_phone(record.get("phone"))
            )
            if not phone_digits or phone_digits not in record_digits:
                continue
        if name_tokens and not _tokens_all_in_text(record.get("name"), name_tokens):
            continue
        if email_tokens and not _tokens_all_in_text(record.get("email"), email_tokens):
            continue
        if business_tokens and not _tokens_all_in_text(
            record.get("business_name"), business_tokens
        ):
            continue
        if registration_tokens and not _tokens_all_in_text(
            " ".join(
                str(record.get(field) or "")
                for field in ("registration_id", "registration_status")
            ),
            registration_tokens,
        ):
            continue
        if address_tokens and not _tokens_all_in_text(
            " ".join(
                str(record.get(field) or "")
                for field in ("address", "address2", "city", "state", "zip")
            ),
            address_tokens,
        ):
            continue
        if city_tokens and not _tokens_all_in_text(record.get("city"), city_tokens):
            continue
        if state_tokens and not _tokens_all_in_text(record.get("state"), state_tokens):
            continue
        if zip_tokens and not _tokens_all_in_text(
            re.sub(r"[^0-9A-Za-z]+", " ", str(record.get("zip") or "")), zip_tokens
        ):
            continue
        if county_tokens and not _tokens_all_in_text(record.get("county"), county_tokens):
            continue
        is_matched = _record_has_match(matches_by_id, record.get("id"))
        if match_mode == "matched" and not is_matched:
            continue
        if match_mode == "unmatched" and is_matched:
            continue
        out.append(record)
    return out


def sort_owner_records(records, sort="source"):
    """Return a sorted copy; unrecognized sort modes fall back to source order."""
    mode = str(sort or "source").strip().lower()
    items = list(records)
    if mode == "name":
        return sorted(
            items,
            key=lambda record: (
                normalize_owner_name(record.get("name")),
                normalize_owner_text(record.get("city")),
                record.get("seq", 0),
            ),
        )
    if mode == "city":
        return sorted(
            items,
            key=lambda record: (
                normalize_owner_text(record.get("city")),
                normalize_owner_name(record.get("name")),
                record.get("seq", 0),
            ),
        )
    if mode == "zip":
        return sorted(
            items,
            key=lambda record: (
                normalize_owner_text(record.get("zip")),
                normalize_owner_name(record.get("name")),
                record.get("seq", 0),
            ),
        )
    return sorted(
        items,
        key=lambda record: (
            record.get("seq", 0),
            normalize_owner_name(record.get("name")),
            str(record.get("id") or ""),
        ),
    )


# ---------------------------------------------------------------------------
# LeadHunter matching
# ---------------------------------------------------------------------------


def _unique_texts(*values):
    out = []
    seen = set()
    for value in values:
        if isinstance(value, (list, tuple, set)):
            for item in value:
                text = str(item or "").strip()
                if text and text.casefold() not in seen:
                    seen.add(text.casefold())
                    out.append(text)
        else:
            text = str(value or "").strip()
            if text and text.casefold() not in seen:
                seen.add(text.casefold())
                out.append(text)
    return out


def _lead_owner_dicts(lead):
    info = lead.get("owner_info")
    if isinstance(info, dict):
        yield info
        others = info.get("other_owners")
        if isinstance(others, list):
            for other in others:
                if isinstance(other, dict):
                    yield other


def _lead_reference(lead, jobs_by_id):
    lead_id = lead.get("id")
    if not lead_id:
        return None
    info = lead.get("owner_info") if isinstance(lead.get("owner_info"), dict) else {}
    owner_dicts = list(_lead_owner_dicts(lead))
    owner_names = []
    owner_phones = []
    owner_emails = []
    for entry in owner_dicts:
        owner_names.extend(
            value for value in (entry.get("owner_name"), entry.get("name")) if value
        )
        owner_phones.extend(
            value
            for value in (entry.get("personal_phone"), entry.get("phone"))
            if value
        )
        owner_emails.extend(
            value
            for value in (entry.get("personal_email"), entry.get("email"))
            if value
        )
    owner_names.extend(value for value in (lead.get("owner_name"),) if value)
    owner_phones.extend(value for value in (lead.get("owner_phone"),) if value)
    owner_emails.extend(value for value in (lead.get("owner_email"),) if value)
    owner_names = _unique_texts(owner_names)
    owner_phones = _unique_texts(owner_phones)
    owner_emails = _unique_texts(owner_emails)

    business_names = _unique_texts(lead.get("name"))
    business_phones = _unique_texts(lead.get("phone"))
    business_emails = _unique_texts(
        lead.get("email"), info.get("website_email")
    )
    address_keys = set()
    for raw_address in _unique_texts(lead.get("address"), lead.get("address_normalized")):
        key = normalize_owner_address(raw_address)
        if key:
            address_keys.add(key)

    job_id = lead.get("job_id") or ""
    job = (jobs_by_id or {}).get(job_id) or {}
    primary_owner_name = owner_names[0] if owner_names else ""
    primary_owner_phone = owner_phones[0] if owner_phones else ""
    primary_owner_email = owner_emails[0] if owner_emails else ""

    return {
        "lead_id": lead_id,
        "job_id": job_id,
        "lead_name": str(lead.get("name") or "").strip(),
        "lead_address": str(lead.get("address") or "").strip(),
        "lead_phone": str(lead.get("phone") or "").strip(),
        "lead_email": str(lead.get("email") or "").strip(),
        "owner_name": primary_owner_name,
        "owner_phone": primary_owner_phone,
        "owner_email": primary_owner_email,
        "job": {
            "id": job_id,
            "category": str(job.get("category") or "").strip(),
            "location": str(job.get("location") or "").strip(),
        },
        "_owner_names": owner_names,
        "_owner_phones": owner_phones,
        "_owner_emails": owner_emails,
        "_business_names": business_names,
        "_business_phones": business_phones,
        "_business_emails": business_emails,
        "_address_keys": address_keys,
    }


def _public_lead_match(reference):
    return {
        key: value
        for key, value in reference.items()
        if not key.startswith("_")
    }


def match_owner_records(records, leads, jobs_by_id=None):
    """Cross-reference canonical owner records with stored LeadHunter leads.

    Matching is conservative and deterministic:
    * exact normalized phone/email
    * exact owner name (also order/initial/suffix-tolerant variants)
    * exact business / LLC name (also legal-suffix-tolerant)
    * owner name + matching street address boosts confidence

    No fuzzy edit-distance matching is done, so names that merely look similar
    are not reported as the same person. The returned structure is:
    ``{record_id: {"count": total_matches, "matches": [public lead matches]}}``.
    """
    by_phone_owner = defaultdict(list)
    by_phone_business = defaultdict(list)
    by_email_owner = defaultdict(list)
    by_email_business = defaultdict(list)
    by_owner_name = defaultdict(list)
    by_business_name = defaultdict(list)
    references = {}

    def add(bucket, key, lead_id, weight, label):
        if key:
            bucket[key].append((lead_id, weight, label))

    for lead in leads or []:
        reference = _lead_reference(lead, jobs_by_id)
        if reference is None:
            continue
        lead_id = reference["lead_id"]
        if lead_id in references:
            continue
        references[lead_id] = reference
        for phone in reference["_owner_phones"]:
            add(
                by_phone_owner,
                normalize_owner_phone(phone),
                lead_id,
                95,
                "Owner phone exact",
            )
        for phone in reference["_business_phones"]:
            add(
                by_phone_business,
                normalize_owner_phone(phone),
                lead_id,
                85,
                "Business phone exact",
            )
        for email in reference["_owner_emails"]:
            add(
                by_email_owner,
                normalize_owner_email(email),
                lead_id,
                95,
                "Owner email exact",
            )
        for email in reference["_business_emails"]:
            add(
                by_email_business,
                normalize_owner_email(email),
                lead_id,
                85,
                "Business email exact",
            )
        for name in reference["_owner_names"]:
            for key in owner_name_keys(name):
                add(by_owner_name, key, lead_id, 80, "Owner name match")
        for business in reference["_business_names"]:
            full = normalize_business_name(business)
            for key in business_name_keys(business):
                add(
                    by_business_name,
                    key,
                    lead_id,
                    90 if key == full else 86,
                    "Business / LLC name match",
                )

    results = {}
    for record in records or []:
        record_id = record.get("id")
        if record_id is None:
            continue
        reasons = {}

        def collect(lead_id, label, weight):
            existing = reasons.setdefault(lead_id, {})
            if weight > existing.get(label, 0):
                existing[label] = weight

        phone_norm = record.get("phone_norm") or normalize_owner_phone(
            record.get("phone")
        )
        email_norm = record.get("email_norm") or normalize_owner_email(
            record.get("email")
        )
        record_address = record.get("address_norm") or normalize_owner_address(
            " ".join(
                part
                for part in (record.get("address"), record.get("address2"))
                if part
            )
        )

        for lead_id, weight, label in by_phone_owner.get(phone_norm, []):
            collect(lead_id, label, weight)
        for lead_id, weight, label in by_phone_business.get(phone_norm, []):
            collect(lead_id, label, weight)
        for lead_id, weight, label in by_email_owner.get(email_norm, []):
            collect(lead_id, label, weight)
        for lead_id, weight, label in by_email_business.get(email_norm, []):
            collect(lead_id, label, weight)

        name_matched = set()
        for key in owner_name_keys(record.get("name")):
            for lead_id, weight, label in by_owner_name.get(key, []):
                name_matched.add(lead_id)
                collect(lead_id, label, weight)
        if record_address and name_matched:
            for lead_id in name_matched:
                reference = references.get(lead_id) or {}
                if any(
                    _addresses_match(record_address, lead_address)
                    for lead_address in reference.get("_address_keys", set())
                ):
                    collect(lead_id, "Owner name + address", 98)

        for key in business_name_keys(record.get("business_name")):
            for lead_id, weight, label in by_business_name.get(key, []):
                collect(lead_id, label, weight)

        leads_out = []
        for lead_id, labels in reasons.items():
            reference = references.get(lead_id)
            if reference is None:
                continue
            score = max(labels.values())
            confidence = "high" if score >= 90 else "medium" if score >= 75 else "low"
            match = _public_lead_match(reference)
            match["score"] = int(score)
            match["confidence"] = confidence
            match["reasons"] = [
                {"label": label, "score": int(weight)}
                for label, weight in sorted(
                    labels.items(), key=lambda item: (-item[1], item[0])
                )
            ]
            leads_out.append(match)
        leads_out.sort(
            key=lambda match: (
                -match["score"],
                match.get("lead_name", "").casefold(),
                str(match.get("lead_id") or ""),
            )
        )
        results[record_id] = {
            "count": len(leads_out),
            "matches": leads_out[:MAX_MATCHES_PER_RECORD],
        }
    return results


# ---------------------------------------------------------------------------
# API payload helpers
# ---------------------------------------------------------------------------


def public_owner_record(record, fields):
    """Return only allow-listed fields for one persisted owner record."""
    item = {
        "id": record.get("id"),
        "dataset_id": record.get("dataset_id"),
    }
    for field in OWNER_FIELD_ORDER:
        if field in set(fields or OWNER_FIELD_ORDER):
            item[field] = str(record.get(field) or "")
    return item
