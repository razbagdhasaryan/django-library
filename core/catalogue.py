from dataclasses import dataclass, replace

from django.core.paginator import Paginator
from django.db.models import Case, Count, F, Q, Value, When
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from .models import Book, BookCopy, Loan, SavedBook
from .search import LANGUAGE_NAMES, LANGUAGE_OPTIONS, language_code, matching_words, normalized_query, rank_matches, search_url

SORTS = {
    "default": ("id",),
    "title": (Lower("title"), "id"),
    "recent": ("-pk",),
    "year-new": (F("publication_year").desc(nulls_last=True), "id"),
    "year-old": (F("publication_year").asc(nulls_last=True), "id"),
}
SORT_LABELS = (
    ("default", gettext_lazy("Shelf order")),
    ("title", gettext_lazy("Title A–Z")),
    ("recent", gettext_lazy("Recently added")),
    ("year-new", gettext_lazy("Newest publication")),
    ("year-old", gettext_lazy("Oldest publication")),
)


def personalize(context, member_id):
    visible = []
    for key in ("books", "related_books", "popular", "new_arrivals"):
        if key in context:
            context[key] = list(context[key])
            visible.extend(context[key])
    for key in ("book", "featured"):
        if isinstance(context.get(key), Book):
            visible.append(context[key])
    ids = {book.pk for book in visible}
    saved = set(SavedBook.objects.filter(member_id=member_id, book_id__in=ids).values_list("book_id", flat=True)) if member_id and ids else set()
    for book in visible:
        book.is_saved = book.pk in saved
    context["saved_book_ids"] = saved
    return context


def with_stock():
    return Book.objects.annotate(stock=Count("copies", filter=Q(copies__status="available")))


def library_stats():
    counts = Book.objects.aggregate(titles=Count("id"), genres=Count("genre", distinct=True))
    return counts | BookCopy.objects.aggregate(
        copies=Count("id"), available=Count("id", filter=Q(status="available"))
    )


def related_books(book):
    return (
        with_stock().exclude(pk=book.pk).filter(Q(genre=book.genre) | Q(author=book.author))
        .annotate(relevance=Case(When(author=book.author, then=Value(2)), default=Value(1)))
        .order_by("-relevance", "-stock", "title", "pk")[:4]
    )


def home_shelves(site_info=None):
    stock = with_stock()
    featured = stock.filter(pk=site_info.featured_book_id).first() if site_info and site_info.featured_book_id else None
    featured = featured or stock.filter(jacket="fahrenheit-451").first() or stock.order_by("pk").first()
    popular = list(
        Book.objects.annotate(
            checkouts=Count("copies__loans", filter=Q(copies__loans__picked_up_at__isnull=False))
        )
        .filter(checkouts__gt=0)
        .order_by("-checkouts", "title")[:4]
    )
    return {
        "featured": featured,
        "featured_books": ([featured] if featured else []) + list(stock.exclude(pk=featured.pk if featured else None).order_by("pk")[:2]),
        "books": stock.order_by("pk")[:6],
        "popular": popular,
        "new_arrivals": stock.order_by("-pk")[:4],
        "stats": library_stats(),
        "genres": Book.objects.order_by("genre").values_list("genre", flat=True).distinct()[:8],
    }


@dataclass(frozen=True)
class Filters:
    q: str
    genre: str
    language: str
    available: bool
    sort: str
    source: str = "all"

    @classmethod
    def read(cls, params, genres):
        genre, language, sort = (params.get(key, "") for key in ("genre", "language", "sort"))
        return cls(
            normalized_query(params.get("q", "")),
            genre if genre in genres else "",
            language_code(language),
            params.get("available") == "1",
            sort if sort in SORTS else "default",
            "local" if params.get("source") == "local" else "all",
        )

    def url(self, page=1):
        options = {
            "source": self.source,
            "q": self.q,
            "genre": self.genre,
            "language": self.language,
            "available": "1" if self.available else "",
            "sort": self.sort if self.sort != "default" else "",
            "page": page if page > 1 else "",
        }
        query = urlencode({key: value for key, value in options.items() if value})
        return reverse("explore") + ("?" + query if query else "")

    def books(self):
        books = with_stock()
        if self.genre:
            books = books.filter(genre=self.genre)
        if self.language:
            books = books.filter(language=LANGUAGE_NAMES[self.language])
        if self.available:
            books = books.filter(stock__gt=0)
        books = matching_words(books, self.q, ("title", "author", "isbn"))
        if self.q and self.sort == "default":
            return rank_matches(books, self.q).order_by("search_relevance", "title", "pk")
        return books.order_by(*SORTS[self.sort])


def summary(total, first, last):
    if total <= 1 or (first == 1 and last >= total):
        return ngettext("Showing %(n)s book", "Showing %(n)s books", total) % {"n": total}
    if first == 1:
        return _("Showing %(last)s of %(total)s books") % {"last": last, "total": total}
    return _("Showing %(first)s–%(last)s of %(total)s books") % {
        "first": first,
        "last": last,
        "total": total,
    }


def results(params, page_size):
    Loan.objects.release_expired_holds()
    present = set(Book.objects.order_by().values_list("genre", flat=True).distinct())
    genres = [g for g, _label in Book.GENRE_CHOICES if g in present]
    genres += sorted(present.difference(genres))
    filters = Filters.read(params, genres)
    page = Paginator(filters.books(), page_size).get_page(params.get("page"))
    total, first, last = page.paginator.count, page.start_index(), page.end_index()
    empty_kind = ""
    if not total:
        unfiltered = matching_words(Book.objects.all(), filters.q, ("title", "author", "isbn"))
        if unfiltered.exists() and (filters.genre or filters.language or filters.available):
            empty_kind = "filtered"
        else:
            empty_kind = "not_held" if filters.q else "empty"
    pills = [
        {
            "label": genre or _("All"),
            "genre": genre,
            "active": filters.genre == genre,
            "url": replace(filters, genre=genre).url(),
        }
        for genre in ["", *genres]
    ]
    return {
        "books": page.object_list,
        "filters": filters,
        "q": filters.q,
        "genre": filters.genre,
        "sort": filters.sort,
        "sort_options": [(key, _("Relevance") if key == "default" and filters.q else label) for key, label in SORT_LABELS],
        "languages": LANGUAGE_OPTIONS,
        "language": filters.language,
        "pills": pills,
        "total": total,
        "first": first,
        "last": last,
        "page_number": page.number,
        "summary": summary(total, first, last),
        "next_url": filters.url(page.next_page_number()) if page.has_next() else "",
        "prev_url": filters.url(page.previous_page_number()) if page.has_previous() else "",
        "has_filters": bool(filters.q or filters.genre or filters.language or filters.available),
        "empty_kind": empty_kind,
        "clear_filters_url": search_url(filters.q, source=filters.source),
    }
