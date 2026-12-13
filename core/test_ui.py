import pathlib
import re
from datetime import date
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from .tests import make_book

PAGES = ("home", "explore", "about", "services", "contact", "login", "register")
STATIC = pathlib.Path(__file__).parent / "static" / "core"


class MobileNavigationTests(TestCase):
    def test_every_page_has_a_menu_button_wired_to_the_navigation(self):
        for name in PAGES:
            with self.subTest(page=name):
                html = self.client.get(reverse(name)).content.decode()
                self.assertIn('id="navToggle"', html)
                self.assertIn('aria-controls="siteNav"', html)
                self.assertIn('aria-expanded="false"', html)
                self.assertIn('<nav id="siteNav"', html)
                self.assertIn("core/nav.js", html)
                self.assertIn("classList.add('js')", html)

    def test_no_stylesheet_hides_the_navigation_unconditionally(self):
        # The catalogue's phone stylesheet used to contain a bare `nav { display: none; }`, which left
        # phones with no navigation at all.
        for css in STATIC.glob("*.css"):
            with self.subTest(css=css.name):
                self.assertIsNone(re.search(r"(?m)^\s*nav\s*\{\s*display:\s*none", css.read_text()))

    def test_menu_script_toggles_state_and_closes_on_escape(self):
        js = (STATIC / "nav.js").read_text()
        for needle in ("aria-expanded", "nav-open", "Escape"):
            self.assertIn(needle, js)

    def test_the_mobile_menu_styles_exist_and_keep_links_visible_without_javascript(self):
        css = (STATIC / "global.css").read_text()
        self.assertIn(".js .main-header nav", css)  # collapsing is scoped to pages where JavaScript runs
        self.assertNotRegex(css, r"(?m)^nav\s*\{\s*display:\s*none")


class DemoLabellingTests(TestCase):
    def test_every_page_says_it_is_a_demo(self):
        for name in PAGES:
            with self.subTest(page=name):
                page = self.client.get(reverse(name))
                self.assertContains(page, 'class="demo-banner"')
                self.assertContains(page, "not an official site of the National Library of Armenia")

    @override_settings(DEMO_MODE=False)
    def test_demo_notices_can_be_switched_off(self):
        for name in PAGES:
            with self.subTest(page=name):
                page = self.client.get(reverse(name))
                self.assertNotContains(page, 'class="demo-banner"')
                self.assertNotContains(page, "not an official site")

    def test_no_claims_about_a_real_institution_remain(self):
        claims = ("6M+", "6 Million", "Six Million", "million titles", "180K", "Est. 1893", "24/7",
                  "library.am", "Teryan", "Registered readers", "digitised", "Digital Collections")
        for name in PAGES:
            html = self.client.get(reverse(name)).content.decode()
            for claim in claims:
                with self.subTest(page=name, claim=claim):
                    self.assertNotIn(claim, html)

    def test_numbers_come_from_the_database(self):
        for n in range(3):
            make_book(f"Counted {n}", copies=2)
        home = self.client.get(reverse("home"))
        self.assertEqual(home.context["stats"], {"titles": 3, "genres": 1, "copies": 6, "available": 6})
        self.assertContains(home, "3 titles in this library")
        self.assertContains(self.client.get(reverse("explore")), "Showing 3 books")
        self.assertEqual(self.client.get(reverse("about")).context["stats"]["titles"], 3)

    def test_the_numbers_follow_holds(self):
        from .tests import borrow
        book = make_book("Held", copies=2)
        borrow(self.client, book)
        stats = self.client.get(reverse("home")).context["stats"]
        self.assertEqual((stats["copies"], stats["available"]), (2, 1))

    def test_contact_details_are_marked_as_placeholders(self):
        page = self.client.get(reverse("contact"))
        self.assertContains(page, "placeholders")
        self.assertContains(page, "demo@example.com")
        self.assertNotContains(page, "openstreetmap")

    def test_services_marks_today_and_says_the_hours_are_samples(self):
        monday = date(2026, 11, 9)
        with mock.patch("core.site_models.timezone.localdate", return_value=monday):
            page = self.client.get(reverse("services"))
        flagged = [row["day"] for row in page.context["hours"] if row["today"]]
        self.assertEqual(flagged, ["Monday"])
        self.assertContains(page, "Sample hours")
        with mock.patch("core.site_models.timezone.localdate", return_value=date(2026, 11, 14)):
            self.assertEqual([r["day"] for r in self.client.get(reverse("services")).context["hours"] if r["today"]], ["Saturday"])

    def test_the_services_button_goes_somewhere(self):
        page = self.client.get(reverse("services"))
        self.assertContains(page, f'href="{reverse("register")}"')
        self.assertNotContains(page, '<button class="btn-primary">')

    def test_the_registration_form_has_no_dead_fields(self):
        page = self.client.get(reverse("register"))
        self.assertNotContains(page, 'name="member_type"')
        self.assertNotContains(page, 'name="phone"')
