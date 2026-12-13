"""Mobile navigation, the demo labelling, and pages that must not promise more than the database holds."""
import re
from pathlib import Path

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .tests import STRONG_PASSWORD, make_book

PUBLIC = ("home", "explore", "about", "services", "contact", "login", "register")
FALSE_CLAIMS = ("6 million", "6M+", "180K", "Six Million", "Est. 1893", "Est.&nbsp;1893", "info@library.am",
                "Teryan", "All Rights Reserved", "24/7")


class MobileNavigationTests(TestCase):
    def test_every_page_has_a_menu_button_wired_to_the_navigation(self):
        for name in PUBLIC:
            with self.subTest(page=name):
                page = self.client.get(reverse(name))
                self.assertContains(page, 'id="navToggle"')
                self.assertContains(page, 'aria-controls="siteNav"')
                self.assertContains(page, 'aria-expanded="false"')
                self.assertContains(page, '<nav id="siteNav"')
                self.assertContains(page, "core/nav.js")
                self.assertContains(page, "classList.add('js')")  # the menu only collapses when the script can open it

    def test_the_catalogue_no_longer_hides_the_navigation_on_phones(self):
        css = Path(settings.BASE_DIR, "core/static/core/explore.css").read_text()
        self.assertIsNone(re.search(r"(^|[}\s])nav\s*\{\s*display\s*:\s*none", css),
                          "explore.css must not hide <nav> on small screens")

    def test_collapsing_is_progressive_enhancement(self):
        css = Path(settings.BASE_DIR, "core/static/core/global.css").read_text()
        block = css[css.index("@media (max-width: 900px)"):]
        for selector in (".js .main-header nav", ".js .nav-toggle", ".main-header.nav-open"):
            self.assertIn(selector, block)
        # without the `js` class (no JavaScript) the button stays hidden and the links stay visible
        self.assertRegex(css, r"\.nav-toggle\s*\{\s*display:\s*none;")

    def test_navigation_script_handles_keyboard_and_outside_clicks(self):
        js = Path(settings.BASE_DIR, "core/static/core/nav.js").read_text()
        for needle in ("aria-expanded", "Escape", "nav-open", "document.addEventListener('click'"):
            self.assertIn(needle, js)


class DemoLabellingTests(TestCase):
    def test_every_page_carries_the_demo_banner_and_footer(self):
        for name in PUBLIC:
            with self.subTest(page=name):
                page = self.client.get(reverse(name))
                self.assertContains(page, 'class="demo-banner"')
                self.assertContains(page, "not an official site of the National Library of Armenia")

    @override_settings(DEMO_MODE=False)
    def test_demo_notices_can_be_switched_off_for_a_real_deployment(self):
        page = self.client.get(reverse("home"))
        self.assertNotContains(page, 'class="demo-banner"')
        self.assertNotContains(page, "not an official site")

    def test_no_page_makes_claims_the_demo_cannot_back_up(self):
        make_book("One")
        for name in PUBLIC:
            with self.subTest(page=name):
                html = self.client.get(reverse(name)).content.decode()
                for claim in FALSE_CLAIMS:
                    self.assertNotIn(claim, html)

    def test_numbers_come_from_the_database(self):
        for n in range(3):
            make_book(f"Counted {n}", copies=2)
        home = self.client.get(reverse("home"))
        self.assertEqual(home.context["stats"], {"titles": 3, "genres": 1, "copies": 6, "available": 6})
        self.assertContains(home, "3 titles in this library")
        self.assertContains(self.client.get(reverse("explore")), "Showing 3 books")
        about = self.client.get(reverse("about"))
        self.assertEqual(about.context["stats"]["titles"], 3)

    def test_the_count_follows_the_catalogue_not_a_slogan(self):
        make_book("Solo", copies=1)
        self.assertContains(self.client.get(reverse("home")), "1 title in this library")
        self.assertContains(self.client.get(reverse("explore")), "Showing 1 book")

    def test_contact_details_are_placeholders(self):
        page = self.client.get(reverse("contact"))
        self.assertContains(page, "demo@example.com")
        self.assertContains(page, "(sample)")
        self.assertNotContains(page, "openstreetmap")

    def test_desk_hours_mark_today(self):
        page = self.client.get(reverse("services"))
        weekday = timezone.localdate().strftime("%A")
        self.assertContains(page, f'{weekday} <span class="today-badge">Today</span>', count=1)
        self.assertContains(page, "Sample hours")

    def test_services_only_describe_what_the_demo_does(self):
        html = self.client.get(reverse("services")).content.decode()
        for promise in ("Rare manuscripts", "Digital library access", "Printing"):
            self.assertNotIn(promise, html)
        self.assertIn('href="%s"' % reverse("register"), html)  # the Register button is a real link now

    def test_register_page_has_no_dead_fields_or_inflated_benefits(self):
        html = self.client.get(reverse("register")).content.decode()
        self.assertNotIn('name="member_type"', html)
        self.assertNotIn('name="phone"', html)
        self.assertNotIn("Digital Access", html)

    def test_remember_me_is_honoured(self):
        from django.contrib.auth.models import User
        User.objects.create_user("r@example.com", "r@example.com", STRONG_PASSWORD)
        session_cookie = settings.SESSION_COOKIE_NAME
        short = self.client.post(reverse("login"), {"username": "r@example.com", "password": STRONG_PASSWORD})
        self.assertEqual(short.cookies[session_cookie]["max-age"], "")  # browser-session cookie
        self.client.post(reverse("logout"))
        kept = self.client_class().post(reverse("login"), {"username": "r@example.com", "password": STRONG_PASSWORD, "remember": "on"})
        self.assertTrue(int(kept.cookies[session_cookie]["max-age"]) > 3600)
