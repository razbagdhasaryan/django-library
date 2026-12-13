import re
import unicodedata
from difflib import SequenceMatcher
from functools import reduce
from operator import or_

from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Case, Func, IntegerField, Q, Value, When
from django.db.models.functions import Collate, Upper
from django.urls import reverse
from django.utils.http import urlencode

from .isbn import normalize_isbn


LANGUAGE_OPTIONS = (
    ("en", "English"), ("hy", "Armenian"), ("ru", "Russian"),
    ("fr", "French"), ("es", "Spanish"), ("de", "German"),
    ("zh", "Chinese"), ("ar", "Arabic"), ("pt", "Portuguese"),
)
LANGUAGE_NAMES = dict(LANGUAGE_OPTIONS)
LANGUAGE_ALIASES = {name.casefold(): code for code, name in LANGUAGE_OPTIONS}
LANGUAGE_ALIASES.update({
    "eng": "en", "arm": "hy", "hye": "hy", "rus": "ru", "fre": "fr", "fra": "fr",
    "spa": "es", "ger": "de", "deu": "de", "chi": "zh", "zho": "zh", "ara": "ar", "por": "pt",
})


def normalized_query(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split())[:100]


def language_code(value):
    value = str(value or "").strip().casefold()
    value = LANGUAGE_ALIASES.get(value, value)
    return value if value in LANGUAGE_NAMES else ""


def search_url(query="", *, source="all", language="", readable=False, **options):
    params = {"source": source}
    params.update({"q": query, "language": language_code(language)})
    if readable:
        params["readable"] = "1"
    params.update(options)
    return reverse("explore") + "?" + urlencode({key: value for key, value in params.items() if value})


def scope_urls(query, language=""):
    return {
        "all_search_url": search_url(query, language=language),
        "local_search_url": search_url(query, source="local", language=language),
        "online_search_url": search_url(query, source="world", language=language, readable=True),
        "global_search_url": search_url(query, language=language),
    }


def isbn_query(query):
    value = unicodedata.normalize("NFKC", query).strip()
    value = re.sub(r"^isbn(?:[-\s]?(?:10|13))?\s*:?\s*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[\u2010-\u2015\u2212]", "-", value)
    if not re.fullmatch(r"[0-9Xx\s-]{10,30}", value):
        return ""
    try:
        return normalize_isbn(value)
    except ValidationError:
        return ""


def _fold(field):
    if connection.vendor == "sqlite":
        return Func(field, function="folio_casefold")
    return Upper(Collate(field, "folio_unicode"))


def _fold_text(value):
    return value.casefold() if connection.vendor == "sqlite" else value.upper()


def matching_words(queryset, query, fields):
    if "isbn" in fields and (isbn := isbn_query(query)):
        return queryset.filter(isbn=isbn)
    terms = normalized_query(query).split()[:5]
    if not terms:
        return queryset
    terms = [_fold_text(word) for word in terms]
    aliases = {f"search_fold_{i}": _fold(field) for i, field in enumerate(fields)}
    queryset = queryset.alias(**aliases)
    for term in terms:
        queryset = queryset.filter(reduce(or_, (Q(**{f"{name}__contains": term}) for name in aliases)))
    return queryset


def rank_matches(queryset, query):
    value = _fold_text(normalized_query(query))
    return queryset.alias(search_title=_fold("title"), search_author=_fold("author")).annotate(
        search_relevance=Case(
            When(search_title=value, then=Value(0)),
            When(search_title__startswith=value, then=Value(1)),
            When(search_author=value, then=Value(2)),
            When(search_author__startswith=value, then=Value(3)),
            default=Value(4), output_field=IntegerField(),
        )
    )


def local_suggestions(query):
    from .models import Book

    query = normalized_query(query)
    if sum(char.isalnum() for char in query) < 2:
        return []
    exact = matching_words(Book.objects.only("id", "title", "author"), query, ("title", "author", "isbn"))
    books = list(rank_matches(exact, query).order_by("search_relevance", "title", "pk")[:6])
    if not books and len(query) >= 4:
        words = re.findall(r"[^\W_]+", query.casefold())[:5]
        if words:
            candidates = Book.objects.only("id", "title", "author").alias(search_title=_fold("title"), search_author=_fold("author"))
            prefixes = [word[:3] for word in words if len(word) >= 3]
            conditions = [Q(**{f"{field}__contains": _fold_text(prefix)}) for prefix in prefixes for field in ("search_title", "search_author")]
            if conditions:
                candidates = candidates.filter(reduce(or_, conditions)).order_by("pk")[:200]
                scored = []
                for book in candidates:
                    values = [book.title.casefold(), book.author.casefold()]
                    tokens = re.findall(r"[^\W_]+", " ".join(values))
                    score = max(SequenceMatcher(None, query.casefold(), value).ratio() for value in values)
                    if len(words) == 1:
                        score = max([score, *(SequenceMatcher(None, words[0], token).ratio() for token in tokens)])
                    if score >= 0.78:
                        scored.append((score, book))
                books = [book for _, book in sorted(scored, key=lambda item: (-item[0], item[1].pk))[:6]]
    return [{"title": book.title, "author": book.author, "url": reverse("book_detail", args=[book.pk]), "query": book.title} for book in books]
