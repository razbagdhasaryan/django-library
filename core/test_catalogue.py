"""Server-side catalogue: filtering, sorting, pagination and the JSON batches used by "Load more"."""
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import Book, Publisher
from .views import _catalogue_summary

GENRES = ["Fiction", "Classic", "Fantasy"]


def add_book(title, author="Some Author", genre="Fiction", year=None, publisher=None):
    publisher = publisher or Publisher.objects.get_or_create(name="Test Publisher")[0]
    return Book.objects.create(title=title, author=author, genre=genre, publication_year=year, publisher=publisher)


def titles(response):
    return [b.title for b in response.context["books"]]


class CatalogueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # 30 books: genres cycle through 3 values (10 each), authors through 5 (6 each).
        for i in range(30):
            add_book(f"Book {i:02d}", author=f"Author {i % 5}", genre=GENRES[i % 3], year=1900 + i)

    def get(self, **params):
        return self.client.get(reverse("explore"), params)

    # ---- paging

    def test_first_page_holds_24_cards(self):
        response = self.get()
        self.assertEqual(len(response.context["books"]), 24)
        self.assertContains(response, 'class="book-card"', count=24)
        self.assertContains(response, "Showing 24 of 30 books")
        self.assertEqual(response.context["next_url"], reverse("explore") + "?source=all&page=2")
        self.assertEqual(response.context["prev_url"], "")

    def test_second_page_holds_the_rest_and_links_back(self):
        response = self.get(page=2)
        self.assertEqual(len(response.context["books"]), 6)
        self.assertContains(response, "Showing 25–30 of 30 books")
        self.assertEqual(response.context["next_url"], "")
        self.assertEqual(response.context["prev_url"], reverse("explore") + "?source=all")
        self.assertContains(response, 'id="prevPageLink"')

    def test_junk_and_out_of_range_page_numbers_do_not_crash(self):
        for page in ("abc", "-3", "0", "999", "1.5", ""):
            with self.subTest(page=page):
                self.assertEqual(self.get(page=page).status_code, 200)
        self.assertEqual(len(self.get(page=999).context["books"]), 6)  # last page

    def test_pages_do_not_overlap(self):
        first = {b.pk for b in self.get().context["books"]}
        second = {b.pk for b in self.get(page=2).context["books"]}
        self.assertFalse(first & second)
        self.assertEqual(len(first | second), 30)

    # ---- filtering

    def test_genre_filter(self):
        response = self.get(genre="Classic")
        self.assertEqual(response.context["total"], 10)
        self.assertTrue(all(b.genre == "Classic" for b in response.context["books"]))
        active = [p["label"] for p in response.context["pills"] if p["active"]]
        self.assertEqual(active, ["Classic"])

    def test_unknown_genre_is_ignored(self):
        response = self.get(genre="Nope")
        self.assertEqual(response.context["total"], 30)
        self.assertEqual([p["label"] for p in response.context["pills"] if p["active"]], ["All"])

    def test_pills_list_only_genres_that_exist_in_catalogue_order(self):
        labels = [p["label"] for p in self.get().context["pills"]]
        self.assertEqual(labels, ["All", "Fiction", "Fantasy", "Classic"])

    def test_search_matches_title_or_author_ignoring_case(self):
        self.assertEqual(self.get(q="book 07").context["total"], 1)
        self.assertEqual(self.get(q="AUTHOR 3").context["total"], 6)

    def test_every_search_word_must_match(self):
        # "Book 08" has author "Author 3"; "Book 07" has "Author 2".
        self.assertEqual(titles(self.get(q="author 3 book 08")), ["Book 08"])
        self.assertEqual(self.get(q="author 3 book 07").context["total"], 0)

    def test_search_wildcards_are_literal(self):
        self.assertEqual(self.get(q="%").context["total"], 0)
        self.assertEqual(self.get(q="_").context["total"], 0)

    def test_search_input_is_bounded(self):
        response = self.get(q="x " * 500)
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.context["q"]), 100)

    def test_filters_combine(self):
        # Book 15 is a Fiction title (15 % 3 == 0): found with its own genre, not under another one.
        self.assertEqual(titles(self.get(genre="Fiction", q="book 15")), ["Book 15"])
        self.assertEqual(self.get(genre="Classic", q="book 15").context["total"], 0)

    def test_filters_are_carried_into_the_paging_and_pill_links(self):
        with mock.patch("core.views.CATALOGUE_PAGE_SIZE", 4):
            response = self.get(q="book", genre="Classic", sort="title")
        self.assertEqual(response.context["total"], 10)
        nxt = urlsplit(response.context["next_url"])
        self.assertEqual(nxt.path, reverse("explore"))
        self.assertEqual(parse_qs(nxt.query), {"source": ["all"], "q": ["book"], "genre": ["Classic"], "sort": ["title"], "page": ["2"]})
        fantasy = next(p for p in response.context["pills"] if p["label"] == "Fantasy")
        self.assertEqual(parse_qs(urlsplit(fantasy["url"]).query), {"source": ["all"], "q": ["book"], "genre": ["Fantasy"], "sort": ["title"]})

    # ---- JSON batches

    def test_partial_returns_json_with_cards_and_the_next_link(self):
        data = self.get(partial=1).json()
        self.assertEqual(data["html"].count('class="book-card"'), 24)
        self.assertEqual((data["total"], data["first"], data["last"]), (30, 1, 24))
        self.assertEqual(data["next"], reverse("explore") + "?source=all&page=2")

        last = self.get(partial=1, page=2).json()
        self.assertEqual(last["html"].count('class="book-card"'), 6)
        self.assertEqual((last["first"], last["last"]), (25, 30))
        self.assertIsNone(last["next"])

    def test_partial_is_only_the_cards_not_a_page(self):
        html = self.get(partial=1).json()["html"]
        self.assertNotIn("<html", html)
        self.assertNotIn("filter-bar", html)

    def test_titles_are_escaped_in_the_html_that_javascript_inserts(self):
        add_book('<script>alert("x")</script>', author="<img src=x onerror=alert(1)>")
        html = self.get(partial=1, q="script").json()["html"]
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;", html)

    # ---- cost

    def test_query_count_does_not_grow_with_the_collection(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.get().status_code, 200)
            return len(ctx)

        count()  # warm-up
        before = count()
        for i in range(40):
            add_book(f"Extra {i}", genre=GENRES[i % 3])
        self.assertEqual(count(), before)


class CatalogueSortTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        add_book("Zeta", year=None)
        add_book("alpha", year=2000)
        add_book("Beta", year=1990)

    def order(self, sort):
        return titles(self.client.get(reverse("explore"), {"sort": sort}))

    def test_featured_keeps_insertion_order(self):
        self.assertEqual(self.order("default"), ["Zeta", "alpha", "Beta"])

    def test_title_sort_ignores_case(self):
        self.assertEqual(self.order("title"), ["alpha", "Beta", "Zeta"])

    def test_newest_first_puts_unknown_years_last(self):
        self.assertEqual(self.order("year-new"), ["alpha", "Beta", "Zeta"])

    def test_oldest_first_puts_unknown_years_last(self):
        self.assertEqual(self.order("year-old"), ["Beta", "alpha", "Zeta"])

    def test_unknown_sort_falls_back_to_featured(self):
        self.assertEqual(self.order("bogus"), ["Zeta", "alpha", "Beta"])
        self.assertEqual(self.client.get(reverse("explore"), {"sort": "bogus"}).context["sort"], "default")


class CatalogueMarkupTests(TestCase):
    def test_empty_catalogue_message(self):
        response = self.client.get(reverse("explore"))
        self.assertEqual(response.context["empty_kind"], "empty")
        self.assertContains(response, 'data-empty-kind="empty"')

    def test_no_match_message(self):
        add_book("Something")
        response = self.client.get(reverse("explore"), {"source": "local", "q": "zzz"})
        self.assertContains(response, "No matching copy in this library.")
        self.assertContains(response, 'id="globalSearchLink"')

    def test_page_works_without_javascript(self):
        add_book("Dune", genre="Fantasy")
        add_book("Emma", genre="Classic")
        page = self.client.get(reverse("explore"), {"source": "local", "q": "dune"})
        self.assertContains(page, '<form class="filter-bar"')
        self.assertContains(page, 'name="q" value="dune"')
        self.assertContains(page, "q=dune&amp;genre=Classic")  # pills are plain links that keep the search
        self.assertContains(page, 'method="get"')
        self.assertContains(page, 'class="btn btn-dark filter-submit"')

    def test_summary_wording(self):
        cases = {
            (0, 0, 0): "Showing 0 books",
            (1, 1, 1): "Showing 1 book",
            (5, 1, 5): "Showing 5 books",
            (100, 1, 24): "Showing 24 of 100 books",
            (100, 25, 48): "Showing 25–48 of 100 books",
        }
        for args, expected in cases.items():
            with self.subTest(args=args):
                self.assertEqual(_catalogue_summary(*args), expected)
