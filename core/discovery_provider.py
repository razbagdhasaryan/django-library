"""Small, identified Open Library client for requests made by a human reader.

Only the Search API is fetched. Covers and public reading links are displayed as
provider links, never fetched or copied into the local lending catalogue.
"""

import json
import math
import re
import socket
import time
import unicodedata
from http.client import HTTPException
from datetime import datetime, timezone as datetime_timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings


PAGE_SIZE = 24
MAX_PAGE = 200
MAX_QUERY_LENGTH = 120
MAX_RESPONSE_BYTES = 1_048_576
SEARCH_URL = "https://openlibrary.org/search.json"
WORK_ID_RE = re.compile(r"OL[1-9][0-9]{0,11}W\Z")
EDITION_ID_RE = re.compile(r"OL[1-9][0-9]{0,11}M\Z")
ACCESS_VALUES = frozenset({"public", "borrowable", "printdisabled", "no_ebook"})
LANGUAGES = {
    "en": ("eng", "English"),
    "hy": ("arm", "Armenian"),
    "ru": ("rus", "Russian"),
    "fr": ("fre", "French"),
    "es": ("spa", "Spanish"),
    "de": ("ger", "German"),
    "zh": ("chi", "Chinese"),
    "ar": ("ara", "Arabic"),
    "pt": ("por", "Portuguese"),
}
LANGUAGE_OPTIONS = tuple((code, label) for code, (_, label) in LANGUAGES.items())
_LANGUAGE_ALIASES = {value[0]: key for key, value in LANGUAGES.items()}
_LANGUAGE_ALIASES.update({"hye": "hy", "fra": "fr", "deu": "de", "zho": "zh"})
SEARCH_FIELDS = ",".join((
    "key", "title", "author_name", "first_publish_year", "cover_i",
    "edition_count", "ebook_access", "public_scan_b", "language", "first_sentence",
    "editions", "editions.key", "editions.title", "editions.ebook_access",
    "editions.language", "editions.cover_i",
))


class DiscoveryValidationError(ValueError):
    """A search or identifier is outside the deliberately bounded interface."""


class DiscoveryProviderError(Exception):
    def __init__(self, code="unavailable", retry_after=60):
        self.code = code
        self.retry_after = max(1, min(86_400, int(retry_after)))
        super().__init__(code)


def timeout_seconds():
    try:
        value = float(getattr(settings, "DISCOVERY_TIMEOUT_SECONDS", 10))
    except (TypeError, ValueError):
        value = 10
    return max(1.0, min(10.0, value)) if math.isfinite(value) else 10.0


def validate_work_id(value):
    if not isinstance(value, str) or not WORK_ID_RE.fullmatch(value):
        raise DiscoveryValidationError("Use a valid Open Library work identifier.")
    return value


def normalize_language(value):
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > 3:
        raise DiscoveryValidationError("Choose a supported book language.")
    code = value.lower()
    code = _LANGUAGE_ALIASES.get(code, code)
    if code not in LANGUAGES:
        raise DiscoveryValidationError("Choose a supported book language.")
    return code


def normalize_search(query, page=1, language="", readable_only=False):
    if not isinstance(query, str) or len(query) > MAX_QUERY_LENGTH:
        raise DiscoveryValidationError(f"Search using at most {MAX_QUERY_LENGTH} characters.")
    query = " ".join(unicodedata.normalize("NFKC", query).split())
    if any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in query):
        raise DiscoveryValidationError("Search using ordinary letters and numbers.")
    if len(query) > MAX_QUERY_LENGTH or sum(ch.isalnum() for ch in query) < 2:
        raise DiscoveryValidationError("Enter at least two letters or numbers to search.")
    # Each word is a quoted literal. User input cannot add Solr fields, wildcards,
    # regexes, boosts, fuzzy searches or boolean operators to the server query.
    words = re.findall(r"[^\W_]+(?:['’\-][^\W_]+)*", query, flags=re.UNICODE)
    if not words or len(words) > 16:
        raise DiscoveryValidationError("Search using at most 16 words.")
    if isinstance(page, bool) or not isinstance(page, (str, int)):
        raise DiscoveryValidationError("Choose a page between 1 and 200.")
    if isinstance(page, str) and not re.fullmatch(r"[0-9]{1,3}", page):
        raise DiscoveryValidationError("Choose a page between 1 and 200.")
    page = int(page)
    if not 1 <= page <= MAX_PAGE:
        raise DiscoveryValidationError("Choose a page between 1 and 200.")
    if readable_only not in (True, False, "1", "0", "true", "false", "", None):
        raise DiscoveryValidationError("Choose a valid reading filter.")
    readable_only = readable_only in (True, "1", "true")
    language = normalize_language(language)
    expression = " AND ".join('"' + word.replace("\\", "\\\\").replace('"', '\\"') + '"' for word in words)
    if language:
        expression += f" AND language:{LANGUAGES[language][0]}"
    if readable_only:
        expression += " AND ebook_access:public"
    return {
        "query": query, "page": page, "language": language,
        "readable_only": readable_only, "expression": expression,
    }


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    value = " ".join("".join(ch if unicodedata.category(ch) not in {"Cc", "Cs"} else " " for ch in value).split())
    return value[:limit]


def _integer(value, maximum, default=0):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        return default
    return value


def _record_id(value, prefix, pattern):
    if not isinstance(value, str):
        return ""
    if value.startswith(prefix):
        value = value[len(prefix):]
    return value if pattern.fullmatch(value) else ""


def _string_list(value, limit, item_length):
    if not isinstance(value, list):
        return []
    result = []
    for item in value[:100]:
        text = _text(item, item_length)
        if text and text not in result:
            result.append(text)
        if len(result) == limit:
            break
    return result


def normalize_book(record):
    if not isinstance(record, dict):
        return None
    work_id = _record_id(record.get("key"), "/works/", WORK_ID_RE)
    title = _text(record.get("title"), 400)
    if not work_id or not title:
        return None
    editions = record.get("editions")
    edition_docs = editions.get("docs") if isinstance(editions, dict) else []
    edition = edition_docs[0] if isinstance(edition_docs, list) and edition_docs and isinstance(edition_docs[0], dict) else {}
    edition_id = _record_id(edition.get("key"), "/books/", EDITION_ID_RE)
    edition_access = edition.get("ebook_access")
    if not isinstance(edition_access, str) or edition_access not in ACCESS_VALUES:
        edition_access = "unknown"
    access = edition_access
    if access == "unknown":
        work_access = record.get("ebook_access")
        access = work_access if isinstance(work_access, str) and work_access in ACCESS_VALUES else "unknown"
    read_url = ""
    # Work-level availability alone does not establish the selected edition's
    # reading rights. Never turn borrowable/print-disabled books into free links.
    if edition_access == "public" and edition_id:
        # IA identifiers can refer to audio as well as scans. The edition page
        # presents the actual formats and current rights without inventing a
        # BookReader URL or promising that every public item is a text ebook.
        read_url = f"https://openlibrary.org/books/{edition_id}"
    cover_id = _integer(edition.get("cover_i"), 2_147_483_647, None)
    if not cover_id:
        cover_id = _integer(record.get("cover_i"), 2_147_483_647, None)
    if not cover_id:
        cover_id = None
    languages = [code for code in _string_list(record.get("language", []), 20, 3) if re.fullmatch(r"[a-z]{3}", code)]
    selected_languages = [code for code in _string_list(edition.get("language", []), 10, 3) if re.fullmatch(r"[a-z]{3}", code)]
    language_codes = list(dict.fromkeys(_LANGUAGE_ALIASES[code] for code in languages if code in _LANGUAGE_ALIASES))
    first_sentence = record.get("first_sentence", "")
    if isinstance(first_sentence, list):
        first_sentence = first_sentence[0] if first_sentence else ""
    if isinstance(first_sentence, dict):
        first_sentence = first_sentence.get("value", "")
    year = _integer(record.get("first_publish_year"), 9999, None) or None
    return {
        "work_id": work_id,
        "title": title,
        "authors": _string_list(record.get("author_name", []), 12, 160),
        "year": year,
        "first_publish_year": year,
        "cover_id": cover_id,
        "cover_url": f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg?default=false" if cover_id else "",
        "edition_count": _integer(record.get("edition_count"), 10_000_000),
        "ebook_access": access,
        "source_url": f"https://openlibrary.org/works/{work_id}",
        "read_url": read_url,
        "readable": bool(read_url),
        "edition_id": edition_id,
        "languages": languages,
        "language_codes": language_codes,
        "language_names": [LANGUAGES[code][1] for code in language_codes],
        "edition_languages": selected_languages,
        "summary": _text(first_sentence, 600),
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Even a future redirect to an arbitrary host must never become a fetch.
        fp.close()
        raise DiscoveryProviderError("redirect", 60)


def _retry_after(value):
    if not isinstance(value, str) or len(value) > 100:
        return 60
    try:
        if re.fullmatch(r"[0-9]{1,8}", value.strip()):
            return max(1, min(86_400, int(value)))
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=datetime_timezone.utc)
        return max(1, min(86_400, math.ceil((date - datetime.now(datetime_timezone.utc)).total_seconds())))
    except (TypeError, ValueError, OverflowError):
        return 60


def _headers():
    agent = _text(getattr(settings, "DISCOVERY_USER_AGENT", "Folio/6.0"), 180) or "Folio/6.0"
    # Headers must be ASCII; user-provided deployment configuration is not an URL.
    agent = agent.encode("ascii", "ignore").decode("ascii") or "Folio/6.0"
    email = str(getattr(settings, "DISCOVERY_CONTACT_EMAIL", ""))
    headers = {"Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": agent}
    if re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", email) and len(email) <= 200:
        headers["User-Agent"] += f" (mailto:{email})"
        headers["From"] = email
    return headers


def _request(parameters):
    request = Request(SEARCH_URL + "?" + urlencode(parameters), headers=_headers(), method="GET")
    deadline = time.monotonic() + timeout_seconds()
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout_seconds()) as response:
            # The redirect handler enforces the endpoint. This second check also
            # rejects a surprising custom transport response before parsing it.
            final_url = response.geturl()
            if not isinstance(final_url, str) or not final_url.startswith(SEARCH_URL + "?"):
                raise DiscoveryProviderError("redirect")
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type and content_type not in {"application/json", "text/json"}:
                raise DiscoveryProviderError("invalid_response")
            length = response.headers.get("Content-Length", "")
            if length.isdigit() and int(length) > MAX_RESPONSE_BYTES:
                raise DiscoveryProviderError("response_too_large")
            chunks, size = [], 0
            while True:
                if time.monotonic() > deadline:
                    raise DiscoveryProviderError("unavailable")
                # read1 performs one buffered read, allowing a deadline check
                # between chunks instead of waiting for an entire large body.
                chunk = response.read1(min(16_384, MAX_RESPONSE_BYTES + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise DiscoveryProviderError("response_too_large")
                chunks.append(chunk)
            payload = json.loads(b"".join(chunks))
            if not isinstance(payload, dict) or not isinstance(payload.get("docs"), list):
                raise DiscoveryProviderError("invalid_response")
            return payload
    except HTTPError as exc:
        try:
            retry = _retry_after(exc.headers.get("Retry-After", "")) if exc.headers else 60
            if exc.code == 429:
                raise DiscoveryProviderError("rate_limited", retry) from exc
            if exc.code == 404:
                raise DiscoveryProviderError("unavailable", 60) from exc
            raise DiscoveryProviderError("unavailable", retry) from exc
        finally:
            exc.close()
    except (URLError, socket.timeout, TimeoutError, ConnectionError, OSError, HTTPException) as exc:
        raise DiscoveryProviderError("unavailable", 60) from exc
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise DiscoveryProviderError("invalid_response", 60) from exc


def search_books(query, page=1, language="", readable_only=False):
    criteria = normalize_search(query, page, language, readable_only)
    parameters = {
        "q": criteria["expression"], "page": criteria["page"],
        "limit": PAGE_SIZE, "fields": SEARCH_FIELDS,
    }
    if criteria["language"]:
        parameters["lang"] = criteria["language"]
    payload = _request(parameters)
    books, seen = [], set()
    for record in payload["docs"][:PAGE_SIZE]:
        book = normalize_book(record)
        if book and book["work_id"] not in seen:
            books.append(book)
            seen.add(book["work_id"])
    total = _integer(payload.get("numFound", payload.get("num_found", 0)), 1_000_000_000)
    return {
        "books": books, "total": total, "page": criteria["page"], "page_size": PAGE_SIZE,
        "has_next": criteria["page"] < MAX_PAGE and criteria["page"] * PAGE_SIZE < total,
        "max_page": MAX_PAGE, "truncated": total > MAX_PAGE * PAGE_SIZE,
        "query": criteria["query"], "language": criteria["language"],
        "readable_only": criteria["readable_only"],
    }


def fetch_book(work_id):
    work_id = validate_work_id(work_id)
    payload = _request({"q": f'key:"/works/{work_id}"', "limit": 1, "fields": SEARCH_FIELDS})
    for record in payload["docs"][:1]:
        book = normalize_book(record)
        if book and book["work_id"] == work_id:
            return book
    if payload["docs"]:
        raise DiscoveryProviderError("invalid_response")
    return None
