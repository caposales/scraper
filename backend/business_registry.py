"""Washington L&I contractor-license affiliation index.

This module builds a local, privacy-preserving business-affiliation index from
two official Washington State Department of Labor & Industries (L&I) open-data
datasets:

* ``m8qx-ubtq`` -- L&I Contractor License Data - General (license, business,
  location, phone, status, and primary principal name)
* ``4xk5-x9j6`` -- L&I Contractor License - Principal Data (owners associated
  with a registered license, plus principal start/end dates)

Both datasets are published by L&I, updated regularly by the agency, and
licensed under the Open Data Commons Public Domain Dedication and License
(PDDL). The module uses only the Python standard library. Network access is
isolated in small synchronous helpers so the FastAPI server can run them in a
worker thread and never block its event loop.

Important scope: this is a *contractor-license* source, not a complete
Washington business registry. Results are reported as registered affiliations,
not proof of ownership, and a missing match is not proof that a person owns no
business. WA DOR business lookup and WA SOS business search remain manual
lookup links and are never scraped or automated here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

from owner_data import (
    _addresses_match,
    business_name_keys,
    normalize_owner_address,
    normalize_owner_phone,
    normalize_owner_text,
    owner_name_keys,
)

REGISTRY_ID = "wa_lni_contractors"

GENERAL_DATASET_ID = "m8qx-ubtq"
PRINCIPAL_DATASET_ID = "4xk5-x9j6"
GENERAL_DATASET_NAME = "L&I Contractor License Data - General"
PRINCIPAL_DATASET_NAME = "L&I Contractor License - Principal Data"
GENERAL_DATASET_URL = f"https://data.wa.gov/d/{GENERAL_DATASET_ID}"
PRINCIPAL_DATASET_URL = f"https://data.wa.gov/d/{PRINCIPAL_DATASET_ID}"
SOCRATA_RESOURCE_BASE = "https://data.wa.gov/resource"
SOCRATA_METADATA_BASE = "https://data.wa.gov/api/views"
SOURCE_ATTRIBUTION = "Washington State Department of Labor & Industries"
SOURCE_LICENSE = "Open Data Commons Public Domain Dedication and License (PDDL)"
SOURCE_LICENSE_URL = "https://opendatacommons.org/licenses/pddl/1-0/"

MAX_LOOKUP_PEOPLE = 500
MAX_AFFILIATIONS_PER_PERSON = 10
SOCRATA_PAGE_SIZE = 50_000
REQUEST_TIMEOUT_SECONDS = 120

# Exact field names in the Socrata datasets (the camel-case display names are
# not valid query fields).
GENERAL_SELECT = (
    "businessname",
    "contractorlicensenumber",
    "contractorlicensetypecode",
    "contractorlicensetypecodedesc",
    "address1",
    "address2",
    "city",
    "state",
    "zip",
    "phonenumber",
    "ubi",
    "primaryprincipalname",
    "contractorlicensestatus",
    "businesstypecode",
    "businesstypecodedesc",
)
PRINCIPAL_SELECT = (
    "businessname",
    "contractorlicensenumber",
    "contractorlicensetypecode",
    "contractorlicensetypecodedesc",
    "businesstypecode",
    "businesstypecodedesc",
    "ubi",
    "principalname",
    "startdate",
    "enddate",
)

SOURCE_DATASETS = (
    {
        "id": GENERAL_DATASET_ID,
        "name": GENERAL_DATASET_NAME,
        "url": GENERAL_DATASET_URL,
    },
    {
        "id": PRINCIPAL_DATASET_ID,
        "name": PRINCIPAL_DATASET_NAME,
        "url": PRINCIPAL_DATASET_URL,
    },
)

# License states that mean the license is still in force. "RE-LICENSED" and
# "RESTORED FROM ARCHIVED" are treated as active; expired, suspended,
# superseded, inactive, out-of-business, revoked, and passed-away rows are not.
ACTIVE_LICENSE_STATUSES = frozenset(
    {"ACTIVE", "RE-LICENSED", "RESTORED FROM ARCHIVED"}
)

ROLE_LABELS = {
    "principal": "Principal",
    "primary_principal": "Primary principal",
}

AFFILIATION_PUBLIC_KEYS = (
    "business_name",
    "ubi",
    "license_numbers",
    "license_number",
    "license_types",
    "license_type",
    "license_statuses",
    "license_status",
    "business_type",
    "roles",
    "active",
    "corroborated",
    "confidence",
    "confidence_score",
    "score",
    "matched_on",
    "reasons",
    "principal_start_date",
    "principal_end_date",
    "address",
    "address2",
    "city",
    "state",
    "zip",
    "phone",
    "source_dataset_ids",
    "source_urls",
)


class BusinessRegistryError(RuntimeError):
    """A user-safe error while fetching or normalizing registry data."""


class BusinessRegistryUnavailableError(BusinessRegistryError):
    """The registry source could not be reached or returned unusable data."""


# ---------------------------------------------------------------------------
# Small normalization helpers
# ---------------------------------------------------------------------------


def _clean(value, limit=300):
    return re.sub(r"\s+", " ", str(value or "").strip())[:limit]


def _identifier(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return _clean(value, 80)


def normalize_ubi(value):
    text = _identifier(value)
    digits = re.sub(r"\D", "", text)
    return digits or text.lower()


def normalize_license_number(value):
    return re.sub(r"[^A-Z0-9]+", "", _identifier(value).upper())


def registry_name_keys(value):
    """Name keys that also understand the source's ``LAST, FIRST MIDDLE`` form."""
    text = _clean(value, 200)
    if "," in text:
        last, rest = text.split(",", 1)
        if last.strip() and rest.strip():
            text = f"{rest.strip()} {last.strip()}"
    return owner_name_keys(text)


def _zip5(value):
    text = _identifier(value)
    match = re.search(r"(\d{5})(?:-\d{4})?", text)
    return match.group(1) if match else ""


def _normalize_status(value):
    return _clean(value, 80).upper()


def _date_text(value):
    return _clean(value, 40)


def _row_key(parts):
    payload = "|".join(str(part or "") for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Socrata HTTP helpers (synchronous; call from a worker thread)
# ---------------------------------------------------------------------------


def build_resource_url(dataset_id, params):
    """Build a Socrata resource URL with Socrata operators preserved."""
    query = urllib.parse.urlencode(params, safe=",:*$()")
    return f"{SOCRATA_RESOURCE_BASE}/{dataset_id}.json?{query}"


def build_count_url(dataset_id):
    return build_resource_url(dataset_id, {"$select": "count(*)"})


def build_page_url(dataset_id, select_fields, *, limit=SOCRATA_PAGE_SIZE, offset=0):
    return build_resource_url(
        dataset_id,
        {
            "$select": ",".join(select_fields),
            "$limit": str(int(limit)),
            "$offset": str(int(offset)),
            "$order": ":id",
        },
    )


def build_metadata_url(dataset_id):
    return f"{SOCRATA_METADATA_BASE}/{dataset_id}.json"


def fetch_json(url, app_token="", timeout=REQUEST_TIMEOUT_SECONDS, opener=None):
    """Fetch one JSON document from data.wa.gov and return it decoded."""
    headers = {
        "Accept": "application/json",
        "User-Agent": "LeadHunter business-registry index/1.0",
    }
    token = str(app_token or os.environ.get("WA_OPEN_DATA_APP_TOKEN", "")).strip()
    if token:
        headers["X-App-Token"] = token
    request = urllib.request.Request(url, headers=headers)
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise BusinessRegistryUnavailableError(
            f"Washington open-data request failed with HTTP {exc.code}."
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BusinessRegistryUnavailableError(
            "Could not reach Washington open data. Check network access and retry."
        ) from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BusinessRegistryUnavailableError(
            "Washington open data returned an unreadable response."
        ) from exc


def fetch_socrata_count(dataset_id, fetch_json_fn=None):
    fetcher = fetch_json_fn or fetch_json
    payload = fetcher(build_count_url(dataset_id))
    if isinstance(payload, list) and payload:
        raw_count = payload[0].get("count") if isinstance(payload[0], dict) else payload[0]
    elif isinstance(payload, dict):
        raw_count = payload.get("count")
    else:
        raw_count = None
    try:
        count = int(str(raw_count).strip())
    except (TypeError, ValueError) as exc:
        raise BusinessRegistryUnavailableError(
            f"Could not read the row count for open-data dataset {dataset_id}."
        ) from exc
    if count < 0:
        raise BusinessRegistryUnavailableError(
            f"Open-data dataset {dataset_id} returned a negative row count."
        )
    return count


def fetch_dataset_metadata(dataset_id, fetch_json_fn=None):
    fetcher = fetch_json_fn or fetch_json
    payload = fetcher(build_metadata_url(dataset_id))
    if not isinstance(payload, dict):
        raise BusinessRegistryUnavailableError(
            f"Open-data dataset {dataset_id} returned invalid metadata."
        )
    return payload


def _epoch_to_iso(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    return datetime.fromtimestamp(number, tz=timezone.utc).isoformat()


def metadata_updated_at(metadata):
    if not isinstance(metadata, dict):
        return ""
    return _epoch_to_iso(metadata.get("rowsUpdatedAt"))


# ---------------------------------------------------------------------------
# Affiliation row construction
# ---------------------------------------------------------------------------


def _general_base(row):
    business_name = _clean(row.get("businessname"), 300)
    ubi = _identifier(row.get("ubi"))
    license_number = _clean(row.get("contractorlicensenumber"), 80)
    license_type_code = _clean(row.get("contractorlicensetypecode"), 40)
    license_type = _clean(row.get("contractorlicensetypecodedesc"), 120) or license_type_code
    business_type = _clean(row.get("businesstypecodedesc"), 120) or _clean(
        row.get("businesstypecode"), 40
    )
    status = _normalize_status(row.get("contractorlicensestatus"))
    address = _clean(row.get("address1"), 300)
    address2 = _clean(row.get("address2"), 120)
    city = _clean(row.get("city"), 120)
    state = _clean(row.get("state"), 30).upper()
    zip_code = _clean(row.get("zip"), 20)
    phone = _clean(row.get("phonenumber"), 50)
    return {
        "business_name": business_name,
        "business_name_keys": sorted(business_name_keys(business_name)),
        "ubi": ubi,
        "ubi_key": normalize_ubi(ubi),
        "license_number": license_number,
        "license_key": normalize_license_number(license_number),
        "license_type_code": license_type_code,
        "license_type": license_type,
        "business_type": business_type,
        "license_status": status,
        "address": address,
        "address2": address2,
        "address_norm": normalize_owner_address(
            " ".join(part for part in (address, address2) if part)
        ),
        "city": city,
        "city_norm": normalize_owner_text(city),
        "state": state,
        "zip": zip_code,
        "zip5": _zip5(zip_code),
        "phone": phone,
        "phone_norm": normalize_owner_phone(phone),
    }


def _general_list_item(row):
    return _general_base(row)


def _general_display_from_row(row):
    return _general_base(row)


def general_lookup_maps(general_rows):
    """Index general license rows by license, UBI, and UBI+license for joins."""
    by_license = {}
    by_ubi = defaultdict(list)
    by_ubi_license = {}
    for row in general_rows or []:
        record = _general_list_item(row)
        record["_active"] = record["license_status"] in ACTIVE_LICENSE_STATUSES
        license_key = record["license_key"]
        ubi_key = record["ubi_key"]
        if license_key:
            existing = by_license.get(license_key)
            if existing is None or (
                not existing["_active"] and record["_active"]
            ):
                by_license[license_key] = record
        if ubi_key:
            by_ubi[ubi_key].append(record)
            if license_key:
                existing = by_ubi_license.get((ubi_key, license_key))
                if existing is None or (
                    not existing["_active"] and record["_active"]
                ):
                    by_ubi_license[(ubi_key, license_key)] = record
    return {
        "by_license": by_license,
        "by_ubi": dict(by_ubi),
        "by_ubi_license": by_ubi_license,
    }


def _select_general_join(maps, ubi, license_key):
    maps = maps or {}
    ubi_key = normalize_ubi(ubi)
    license_key = normalize_license_number(license_key)
    if ubi_key and license_key:
        combined = (maps.get("by_ubi_license") or {}).get((ubi_key, license_key))
        if combined:
            return combined
    if license_key:
        by_license = (maps.get("by_license") or {}).get(license_key)
        if by_license and (
            not ubi_key or not by_license.get("ubi_key") or by_license["ubi_key"] == ubi_key
        ):
            return by_license
    candidates = (maps.get("by_ubi") or {}).get(ubi_key) or []
    if candidates:
        return sorted(
            candidates,
            key=lambda item: (
                not item.get("_active", False),
                item.get("license_key") or "",
            ),
        )[0]
    if license_key:
        by_license = (maps.get("by_license") or {}).get(license_key)
        if by_license and not ubi_key:
            return by_license
    return None


def _base_document(
    *,
    name,
    generation,
    fetched_at,
    role,
    business,
    joined,
    source_dataset_ids,
    source_urls,
    start_date="",
    end_date="",
    active=True,
):
    keys = sorted(registry_name_keys(name))
    if not keys:
        return None
    business_name = business.get("business_name") or (joined or {}).get("business_name") or ""
    business_keys = sorted(business_name_keys(business_name))
    ubi = business.get("ubi") or (joined or {}).get("ubi") or ""
    license_number = business.get("license_number") or (joined or {}).get("license_number") or ""
    license_type_code = (
        business.get("license_type_code")
        or (joined or {}).get("license_type_code")
        or ""
    )
    license_type = (
        business.get("license_type")
        or (joined or {}).get("license_type")
        or license_type_code
    )
    business_type = business.get("business_type") or (joined or {}).get("business_type") or ""
    status = (joined or {}).get("license_status") or ""
    address = (joined or {}).get("address") or ""
    address2 = (joined or {}).get("address2") or ""
    city = (joined or {}).get("city") or ""
    state = (joined or {}).get("state") or ""
    zip_code = (joined or {}).get("zip") or ""
    phone = (joined or {}).get("phone") or ""
    name_key = keys[0]
    doc_id = _row_key(
        (
            source_dataset_ids[0] if source_dataset_ids else "",
            ubi,
            license_number,
            name_key,
            role,
            business_name,
            start_date,
            end_date,
        )
    )
    return {
        "id": doc_id,
        "generation": generation,
        "source_dataset_ids": sorted(source_dataset_ids),
        "source_urls": list(source_urls),
        "fetched_at": fetched_at,
        "person_name": name,
        "name_keys": keys,
        "business_name": business_name,
        "business_name_keys": business_keys,
        "ubi": ubi,
        "license_number": license_number,
        "license_number_key": normalize_license_number(license_number),
        "license_type_code": license_type_code,
        "license_type": license_type,
        "business_type": business_type,
        "license_status": status,
        "role": role,
        "active": bool(active),
        "principal_start_date": start_date,
        "principal_end_date": end_date,
        "address": address,
        "address2": address2,
        "address_norm": normalize_owner_address(
            " ".join(part for part in (address, address2) if part)
        ),
        "city": city,
        "city_norm": normalize_owner_text(city),
        "state": state,
        "zip": zip_code,
        "zip5": _zip5(zip_code),
        "phone": phone,
        "phone_norm": normalize_owner_phone(phone),
    }


def general_affiliation_doc(row, generation, fetched_at=""):
    """Build the primary-principal affiliation represented by a general row."""
    name = _clean(row.get("primaryprincipalname"), 200)
    if not registry_name_keys(name):
        return None
    base = _general_base(row)
    active = base["license_status"] in ACTIVE_LICENSE_STATUSES
    return _base_document(
        name=name,
        generation=generation,
        fetched_at=fetched_at,
        role="primary_principal",
        business=base,
        joined=base,
        source_dataset_ids=[GENERAL_DATASET_ID],
        source_urls=[GENERAL_DATASET_URL],
        active=active,
    )


def general_affiliation_docs(general_rows, generation, fetched_at=""):
    docs = []
    seen = set()
    for row in general_rows or []:
        doc = general_affiliation_doc(row, generation, fetched_at)
        if doc is None or doc["id"] in seen:
            continue
        seen.add(doc["id"])
        docs.append(doc)
    return docs


def principal_affiliation_doc(row, general_maps, generation, fetched_at=""):
    """Build a principal (owner) affiliation, joining license details by key."""
    name = _clean(row.get("principalname"), 200)
    if not registry_name_keys(name):
        return None
    ubi = _identifier(row.get("ubi"))
    license_number = _clean(row.get("contractorlicensenumber"), 80)
    joined = _select_general_join(general_maps, ubi, license_number)
    start_date = _date_text(row.get("startdate"))
    end_date = _date_text(row.get("enddate"))
    # An absent end date is how the open dataset represents a current principal
    # relationship. A non-empty end date is a historical/ended affiliation.
    active = not end_date
    source_ids = [PRINCIPAL_DATASET_ID]
    source_urls = [PRINCIPAL_DATASET_URL]
    if joined:
        source_ids.append(GENERAL_DATASET_ID)
        source_urls.append(GENERAL_DATASET_URL)
    business_info = {
        "business_name": _clean(row.get("businessname"), 300),
        "ubi": ubi,
        "license_number": license_number,
        "license_type_code": _clean(row.get("contractorlicensetypecode"), 40),
        "license_type": _clean(row.get("contractorlicensetypecodedesc"), 120),
        "business_type": _clean(row.get("businesstypecodedesc"), 120)
        or _clean(row.get("businesstypecode"), 40),
    }
    return _base_document(
        name=name,
        generation=generation,
        fetched_at=fetched_at,
        role="principal",
        business=business_info,
        joined=joined,
        source_dataset_ids=source_ids,
        source_urls=source_urls,
        start_date=start_date,
        end_date=end_date,
        active=active,
    )


def principal_affiliation_docs(principal_rows, general_maps, generation, fetched_at=""):
    docs = []
    seen = set()
    for row in principal_rows or []:
        doc = principal_affiliation_doc(row, general_maps, generation, fetched_at)
        if doc is None or doc["id"] in seen:
            continue
        seen.add(doc["id"])
        docs.append(doc)
    return docs


def build_affiliations(
    general_rows,
    principal_rows,
    generation,
    fetched_at="",
):
    """Build all affiliation documents from both source datasets (tests/tools)."""
    maps = general_lookup_maps(general_rows)
    docs = general_affiliation_docs(general_rows, generation, fetched_at)
    docs.extend(
        principal_affiliation_docs(principal_rows, maps, generation, fetched_at)
    )
    return docs


# ---------------------------------------------------------------------------
# Matching and confidence
# ---------------------------------------------------------------------------


def confidence_for_score(score):
    if score >= 90:
        return "high"
    if score >= 75:
        return "medium"
    return "low"


_REASON_TEXT = {
    "name": "Name matches a registered principal",
    "phone": "Phone matches the license record",
    "address": "Street address matches the license record",
    "business_name": "Business name matches your list",
    "zip": "ZIP matches the license record",
    "city": "City matches the license record",
}
_MATCH_ORDER = ("name", "phone", "address", "business_name", "zip", "city")


def score_affiliation(person, affiliation):
    """Score one candidate affiliation for a person (name match is mandatory)."""
    person_keys = registry_name_keys((person or {}).get("name"))
    affiliation_keys = set(affiliation.get("name_keys") or [])
    if not person_keys or not (person_keys & affiliation_keys):
        return 0, [], []

    score = 60
    matched_on = ["name"]

    person_phone = normalize_owner_phone((person or {}).get("phone"))
    affiliation_phone = affiliation.get("phone_norm") or normalize_owner_phone(
        affiliation.get("phone")
    )
    if len(person_phone) == 10 and len(affiliation_phone) == 10 and person_phone == affiliation_phone:
        score += 35
        matched_on.append("phone")

    person_address = normalize_owner_address((person or {}).get("address"))
    affiliation_address = affiliation.get("address_norm") or normalize_owner_address(
        affiliation.get("address")
    )
    if person_address and affiliation_address and _addresses_match(
        (person or {}).get("address"), affiliation.get("address")
    ):
        score += 40
        matched_on.append("address")

    person_business_keys = business_name_keys((person or {}).get("business_name"))
    if person_business_keys and person_business_keys & set(
        affiliation.get("business_name_keys") or []
    ):
        score += 30
        matched_on.append("business_name")

    person_zip = _zip5((person or {}).get("zip"))
    affiliation_zip = affiliation.get("zip5") or _zip5(affiliation.get("zip"))
    if person_zip and affiliation_zip and person_zip == affiliation_zip:
        score += 20
        matched_on.append("zip")

    person_city = normalize_owner_text((person or {}).get("city"))
    affiliation_city = affiliation.get("city_norm") or normalize_owner_text(
        affiliation.get("city")
    )
    if person_city and affiliation_city and person_city == affiliation_city:
        score += 15
        matched_on.append("city")

    score = min(100, score)
    matched_on = [key for key in _MATCH_ORDER if key in matched_on]
    reasons = [_REASON_TEXT[key] for key in matched_on]
    return score, matched_on, reasons


def _active_affiliation(affiliation):
    return bool(affiliation.get("active"))


def _dedup_key(affiliation):
    ubi = normalize_ubi(affiliation.get("ubi"))
    if ubi:
        return f"ubi:{ubi}"
    license_key = affiliation.get("license_number_key") or normalize_license_number(
        affiliation.get("license_number")
    )
    if license_key:
        return f"license:{license_key}"
    name = normalize_owner_text(affiliation.get("business_name"))
    address = affiliation.get("address_norm") or normalize_owner_address(
        affiliation.get("address")
    )
    return f"name_address:{name}|{address}"


def _first_nonempty(rows, key, default=""):
    for row in rows:
        value = row["affiliation"].get(key)
        if value:
            return value
    return default


def _merge_group(rows):
    """Merge all raw registration rows for one deduplicated business."""
    ordered = sorted(
        rows,
        key=lambda row: (
            -row["score"],
            not _active_affiliation(row["affiliation"]),
            row["affiliation"].get("business_name") or "",
            row["affiliation"].get("license_number") or "",
        ),
    )
    best_score = max(row["score"] for row in ordered)
    matched_on_set = set()
    reasons = []
    for row in ordered:
        for key in row["matched_on"]:
            matched_on_set.add(key)
        for reason in row["reasons"]:
            if reason not in reasons:
                reasons.append(reason)
    matched_on = [key for key in _MATCH_ORDER if key in matched_on_set]

    roles = sorted(
        {
            row["affiliation"].get("role")
            for row in ordered
            if row["affiliation"].get("role")
        }
    )
    license_numbers = []
    license_types = []
    license_statuses = []
    source_ids = set()
    source_urls = []
    for row in ordered:
        aff = row["affiliation"]
        number = aff.get("license_number")
        if number and number not in license_numbers:
            license_numbers.append(number)
        type_item = {
            "code": aff.get("license_type_code") or "",
            "description": aff.get("license_type") or "",
        }
        if (type_item["code"] or type_item["description"]) and type_item not in license_types:
            license_types.append(type_item)
        status = aff.get("license_status")
        if status and status not in license_statuses:
            license_statuses.append(status)
        source_ids.update(aff.get("source_dataset_ids") or [])
        for url in aff.get("source_urls") or []:
            if url and url not in source_urls:
                source_urls.append(url)

    active = any(_active_affiliation(row["affiliation"]) for row in ordered)
    status_choice = ""
    for row in ordered:
        status = row["affiliation"].get("license_status")
        if row["affiliation"].get("active") and status:
            status_choice = status
            break
    if not status_choice:
        active_statuses = [
            status for status in license_statuses if status in ACTIVE_LICENSE_STATUSES
        ]
        status_choice = active_statuses[0] if active_statuses else (
            license_statuses[0] if license_statuses else ""
        )

    starts = [
        row["affiliation"].get("principal_start_date")
        for row in ordered
        if row["affiliation"].get("principal_start_date")
    ]
    principal_rows = [
        row for row in ordered if row["affiliation"].get("role") == "principal"
    ]
    principal_open = any(
        not row["affiliation"].get("principal_end_date") for row in principal_rows
    )
    ends = [
        row["affiliation"].get("principal_end_date")
        for row in principal_rows
        if row["affiliation"].get("principal_end_date")
    ]
    start_date = min(starts) if starts else ""
    end_date = "" if principal_open or not ends else max(ends)

    score = best_score
    confidence = confidence_for_score(score)
    return {
        "business_name": _first_nonempty(ordered, "business_name"),
        "ubi": _first_nonempty(ordered, "ubi"),
        "license_numbers": license_numbers,
        "license_number": license_numbers[0] if license_numbers else "",
        "license_types": license_types,
        "license_type": license_types[0]["description"] if license_types else "",
        "license_statuses": license_statuses,
        "license_status": status_choice,
        "business_type": _first_nonempty(ordered, "business_type"),
        "roles": roles,
        "active": active,
        "corroborated": score >= 75,
        "confidence": confidence,
        "confidence_score": score,
        "score": score,
        "matched_on": matched_on,
        "reasons": reasons,
        "principal_start_date": start_date,
        "principal_end_date": end_date,
        "address": _first_nonempty(ordered, "address"),
        "address2": _first_nonempty(ordered, "address2"),
        "city": _first_nonempty(ordered, "city"),
        "state": _first_nonempty(ordered, "state"),
        "zip": _first_nonempty(ordered, "zip"),
        "phone": _first_nonempty(ordered, "phone"),
        "source_dataset_ids": sorted(source_ids),
        "source_urls": source_urls,
    }


def match_person(person, candidate_affiliations, max_results=MAX_AFFILIATIONS_PER_PERSON):
    """Return ranked, deduplicated business affiliations for one person."""
    person_keys = registry_name_keys((person or {}).get("name"))
    if not person_keys:
        return {
            "checked": False,
            "matched": False,
            "corroborated": False,
            "total": 0,
            "corroborated_count": 0,
            "name_only_count": 0,
            "affiliations": [],
            "affiliations_truncated": False,
        }
    grouped = {}
    for affiliation in candidate_affiliations or []:
        if not (person_keys & set(affiliation.get("name_keys") or [])):
            continue
        score, matched_on, reasons = score_affiliation(person, affiliation)
        if score <= 0:
            continue
        key = _dedup_key(affiliation)
        grouped.setdefault(key, []).append(
            {
                "affiliation": affiliation,
                "score": score,
                "matched_on": matched_on,
                "reasons": reasons,
            }
        )

    merged = []
    for key, rows in grouped.items():
        item = _merge_group(rows)
        item["_dedup_key"] = key
        merged.append(item)

    # Corroborated first, then active relationships, then highest score, then
    # most recent principal start, with a deterministic name/key tie-break.
    merged.sort(key=lambda item: (item["business_name"].casefold(), item["_dedup_key"]))
    merged.sort(key=lambda item: item["principal_start_date"] or "", reverse=True)
    merged.sort(
        key=lambda item: (
            not item["corroborated"],
            not item["active"],
            -item["score"],
        )
    )
    for item in merged:
        item.pop("_dedup_key", None)

    total = len(merged)
    corroborated_count = sum(1 for item in merged if item["corroborated"])
    name_only_count = total - corroborated_count
    limited = [
        {key: item.get(key) for key in AFFILIATION_PUBLIC_KEYS}
        for item in merged[: max(1, int(max_results or 1))]
    ]
    return {
        "checked": True,
        "matched": total > 0,
        "corroborated": corroborated_count > 0,
        "total": total,
        "corroborated_count": corroborated_count,
        "name_only_count": name_only_count,
        "affiliations": limited,
        "affiliations_truncated": total > len(limited),
    }


def filter_records_by_business_mode(records, matches_by_record, mode="all"):
    """Filter records using persisted or freshly computed business-match state."""
    normalized = str(mode or "all").strip().lower()
    if normalized == "all":
        return list(records or [])
    out = []
    for record in records or []:
        match = (matches_by_record or {}).get(record.get("id"))
        checked = bool(match and match.get("checked"))
        total = int((match or {}).get("total") or 0)
        corroborated = int((match or {}).get("corroborated_count") or 0)
        if normalized == "unchecked":
            if not checked:
                out.append(record)
        elif normalized == "unmatched":
            if checked and total == 0:
                out.append(record)
        elif normalized == "matched":
            if checked and total > 0:
                out.append(record)
        elif normalized == "corroborated":
            if checked and corroborated > 0:
                out.append(record)
        elif normalized == "name_only":
            if checked and total > 0 and corroborated == 0:
                out.append(record)
        else:
            raise ValueError(
                "business_match must be all, matched, corroborated, name_only, unmatched, or unchecked"
            )
    return out


def public_registry_source():
    return {
        "id": REGISTRY_ID,
        "attribution": SOURCE_ATTRIBUTION,
        "license": SOURCE_LICENSE,
        "license_url": SOURCE_LICENSE_URL,
        "datasets": [dict(item) for item in SOURCE_DATASETS],
        "manual_lookup_only": [
            {
                "name": "WA Department of Revenue Business Lookup",
                "url": "https://secure.dor.wa.gov/gteunauth/?Link=Lookup",
                "note": "Interactive owner/officer search. Requires browser cookies and verification; not automated.",
            },
            {
                "name": "WA Secretary of State Advanced Business Search",
                "url": "https://ccfs.sos.wa.gov/#/AdvancedSearch",
                "note": "Interactive business/entity search. Bulk extract is not available; not automated.",
            },
        ],
        "coverage_note": (
            "Automatic affiliations cover Washington licensed contractors only. "
            "Use the manual DOR and SOS links for other business types or broader coverage."
        ),
    }
