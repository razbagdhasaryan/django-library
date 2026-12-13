"""Repeatable discovery/preview journeys against a temporary real Django server.

Provider metadata is an explicit fixture, inserted through discovery_cache.search
outside transactions. The child server disables external discovery HTTP. These
checks verify application behavior, not Open Library uptime or live book counts.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORK_ID = "OL66554W"
READ_URL = "https://openlibrary.org/books/OL26394550M"
PASSWORD = "Discovery!Birch#68142"  # Isolated, disposable test users only.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--report", type=Path, help="Optional JSON verification report.")
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    checks, blocked_external, javascript_errors = [], [], []
    report = {
        "basis": "Deterministic normalized provider fixtures; real Django views, database, CSRF and browser interactions.",
        "live_provider_test": False,
        "child_server_discovery_enabled": False,
        "fixture_search_pages": [24, 6],
        "checks": checks,
    }
    with tempfile.TemporaryDirectory(prefix="folio-discovery-browser-") as temporary:
        work = Path(temporary)
        os.environ.update({
            "DJANGO_SETTINGS_MODULE": "library.settings", "DJANGO_DEBUG": "True", "DEMO_MODE": "True",
            "DB_NAME": "", "DB_SQLITE_PATH": str(work / "browser.sqlite3"),
            "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost,testserver",
            "DJANGO_SECRET_KEY": "temporary-browser-check-" + os.urandom(32).hex(),
            "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            "REQUIRE_VERIFIED_MEMBERSHIP": "False", "BLOCK_BORROWING_ON_OVERDUE": "False",
            "BLOCK_BORROWING_ON_OUTSTANDING": "False", "ALLOW_GUEST_BORROWING": "True",
            "HEALTH_REQUIRE_SCHEDULER": "False", "HEALTH_REQUIRE_SCHEMA": "True",
            "DISCOVERY_ENABLED": "False",
        })
        sys.path.insert(0, str(ROOT))
        import django
        django.setup()
        from django.contrib.auth.models import Group, User
        from django.core.management import call_command
        from django.db import connections
        from django.test import override_settings
        from django.utils import timezone
        from core import discovery_cache, discovery_provider
        from core.discovery_user_models import AcquisitionRequest, ExternalSavedBook
        from core.membership import profile_for
        from core.models import Book, Loan
        from playwright.sync_api import expect, sync_playwright

        with (work / "setup.log").open("w") as setup_log:
            call_command("migrate", interactive=False, stdout=setup_log)
            call_command("seed_demo", stdout=setup_log)
            call_command("setup_roles", stdout=setup_log)
        reader = User.objects.create_user("discovery.reader@example.test", email="discovery.reader@example.test", password=PASSWORD, first_name="Discovery", last_name="Reader")
        other = User.objects.create_user("discovery.other@example.test", email="discovery.other@example.test", password=PASSWORD, first_name="Other", last_name="Reader")
        manager = User.objects.create_user("discovery.manager@example.test", email="discovery.manager@example.test", password=PASSWORD, first_name="Discovery", last_name="Manager", is_staff=True)
        manager.groups.add(Group.objects.get(name="Folio · Manager"))
        for index, member in enumerate((reader, other, manager)):
            profile = profile_for(member)
            profile.phone = f"+3749112300{index}"
            profile.verified_at = timezone.now()
            profile.save(update_fields=["phone", "verified_at"])
        local_book = Book.objects.get(title="Fahrenheit 451")
        matched_book = Book.objects.get(title="Pride and Prejudice")
        ExternalSavedBook.objects.create(member=other, work_id="OL99900001W", title="Private other reader saved title", authors=["Private fixture author"])
        AcquisitionRequest.objects.create(member=other, work_id="OL99900002W", title="Private other reader acquisition", authors=["Private fixture author"], staff_note="Private other reader staff note")

        def metadata(index):
            first = index == 0
            return discovery_provider.normalize_book({
                "key": "/works/" + (WORK_ID if first else f"OL90000{index:03d}W"),
                "title": "Pride and Prejudice" if first else f"Discovery fixture title {index:02d}",
                "author_name": ["Jane Austen" if first else "Fixture Author"],
                "first_publish_year": 1813 if first else 1900 + index,
                "edition_count": 12, "ebook_access": "public" if first else "no_ebook",
                "language": ["eng", "arm"],
                "first_sentence": ["Controlled browser fixture, not a live catalogue result."],
                "editions": {"docs": [{"key": "/books/OL26394550M" if first else f"/books/OL91000{index:03d}M", "ebook_access": "public" if first else "no_ebook", "language": ["eng"]}]},
            })

        books = [metadata(index) for index in range(30)]
        fixture_clock = [timezone.now() - timedelta(minutes=1)]

        def seed_search(query, selected, page=1, total=None, readable=False):
            fixture_clock[0] = max(fixture_clock[0] + timedelta(seconds=2), timezone.now() - timedelta(seconds=30))
            payload = {
                "books": selected, "total": len(selected) if total is None else total,
                "page": page, "page_size": 24, "has_next": total is not None and page * 24 < total,
                "max_page": 200, "truncated": False, "query": query, "language": "", "readable_only": readable,
            }
            with override_settings(DISCOVERY_ENABLED=True), mock.patch.object(discovery_cache.timezone, "now", return_value=fixture_clock[0]), mock.patch.object(discovery_provider, "search_books", return_value=payload):
                result = discovery_cache.search(query, page=page, readable_only=readable)
            assert result["status"] in {"fresh", "cached"}, result

        seed_search("classics", books[:24], total=30)
        seed_search("classics", books[24:], page=2, total=30)
        seed_search("classics", books[:1], readable=True)
        seed_search("Pride and Prejudice", books[:1])

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        os.environ["PUBLIC_BASE_URL"] = base
        server_log = (work / "server.log").open("w+")
        server = subprocess.Popen([sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"], cwd=ROOT, env=os.environ.copy(), stdout=server_log, stderr=subprocess.STDOUT)
        database_worker = ThreadPoolExecutor(max_workers=1)

        def database(action):
            return database_worker.submit(action).result()

        page = None
        try:
            for _ in range(100):
                try:
                    with urllib.request.urlopen(base + "/health/live/", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    if server.poll() is not None:
                        raise RuntimeError("Django server exited before becoming ready")
                    time.sleep(.1)
            else:
                raise RuntimeError("Django server did not become ready")

            with sync_playwright() as playwright:
                options = {"headless": True}
                if executable := os.environ.get("FOLIO_BROWSER_EXECUTABLE"):
                    options["executable_path"] = executable
                if os.name != "nt":
                    options["args"] = ["--no-sandbox"]
                browser = playwright.chromium.launch(**options)

                def new_context(**kwargs):
                    context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce", **kwargs)
                    def local_requests_only(route):
                        if route.request.url.startswith(base + "/"):
                            route.continue_()
                        else:
                            blocked_external.append(route.request.url.split("?", 1)[0])
                            route.abort()
                    context.route(re.compile(r"^https?://"), local_requests_only)
                    context.on("page", lambda opened: opened.on("pageerror", lambda error: javascript_errors.append(str(error))))
                    return context

                reader_context = new_context()
                page = reader_context.new_page()
                dialog = page.locator("#bookPreview")
                grid = page.locator("#catalogueGrid .book-card")

                def visit(target, path, status=200):
                    response = target.goto(base + path, wait_until="networkidle")
                    assert response.status == status, (path, response.status)
                    if not target.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"):
                        wide = target.locator("body *").evaluate_all("nodes => nodes.filter(n => {const r=n.getBoundingClientRect();return r.width>0&&(r.right>innerWidth+1||r.left< -1)}).slice(0, 8).map(n => ({tag:n.tagName, classes:n.className, width:n.getBoundingClientRect().width, left:n.getBoundingClientRect().left, right:n.getBoundingClientRect().right}))")
                        if args.screenshots:
                            target.screenshot(path=str(args.screenshots / "discovery-overflow.png"), full_page=True)
                        raise AssertionError(f"Horizontal overflow: {path} at {target.viewport_size}: {wide}")

                def login(target, member):
                    visit(target, "/login/")
                    target.locator('[name="username"]').fill(member.username)
                    target.locator('[name="password"]').fill(PASSWORD)
                    target.locator('form button[data-pending]').click()
                    expect(target).to_have_url(base + "/")

                def screenshot(name):
                    if args.screenshots:
                        page.screenshot(path=str(args.screenshots / name), full_page=True)

                # The initial world screen is deliberately idle, so it need not
                # issue a broad, expensive search before a reader asks for one.
                visit(page, "/explore/?source=world")
                expect(page.locator("#searchInput")).to_have_value("")
                expect(grid).to_have_count(0)
                page.locator("#searchInput").fill("classics")
                page.locator(".filter-submit").click()
                expect(grid).to_have_count(24)
                public_card = page.locator(f'.book-card[data-work-id="{WORK_ID}"]')
                expect(public_card.locator(".card-primary")).to_have_attribute("href", READ_URL)
                public_card.locator("a.book-card-main").click()
                expect(dialog).to_be_visible()
                expect(dialog.locator(".preview-title")).to_have_text("Pride and Prejudice")
                expect(dialog.locator(".online-access a")).to_have_attribute("href", READ_URL)
                if args.screenshots:
                    page.screenshot(path=str(args.screenshots / "world-preview-viewport.png"))
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                page.locator("#loadMoreBtn").click()
                expect(grid).to_have_count(30)
                screenshot("discovery-desktop.png")
                checks.append("idle world screen, explicit cached search, 24+6 pagination, public edition modal/source link")

                login(page, reader)
                visit(page, "/explore/?source=world&q=classics")
                public_card = page.locator(f'.book-card[data-work-id="{WORK_ID}"]')
                public_card.locator('form[data-async-action="save"] button').click()
                expect(public_card.locator('form[data-async-action="save"] button')).to_have_attribute("aria-pressed", "true")
                assert database(lambda: ExternalSavedBook.objects.filter(member=reader, work_id=WORK_ID).count()) == 1
                public_card.locator("a.book-card-main").click()
                expect(dialog.locator('form[data-async-action="save"] button')).to_have_attribute("aria-pressed", "true")
                dialog.locator('form[data-async-action="request"] button').click()
                expect(dialog.locator('form[data-async-action="request"] button')).to_have_text("Requested")
                expect(dialog.locator('form[data-async-action="request"] button')).to_be_disabled()
                acquisition = database(lambda: AcquisitionRequest.objects.get(member=reader, work_id=WORK_ID))
                assert acquisition.status == "pending"
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                visit(page, "/account/?tab=saved")
                expect(page.locator('[data-saved-item] .row-book')).to_contain_text("Pride and Prejudice")
                checks.append("card/modal save state synchronizes and persists; title request creates one durable record")

                staff_context = new_context()
                desk = staff_context.new_page()
                login(desk, manager)
                visit(desk, "/desk/requests/?q=" + reader.email)
                if args.screenshots:
                    desk.screenshot(path=str(args.screenshots / "acquisition-queue-viewport.png"))
                decision = desk.locator(f'form[action="/desk/requests/{acquisition.pk}/"]')
                decision.locator("xpath=..").locator("summary").click()
                decision.locator('[name="status"]').select_option("fulfilled")
                decision.locator('[name="matched_book_id"]').select_option(str(matched_book.pk))
                decision.locator('[name="staff_note"]').fill("Confidential acquisition review fixture")
                decision.locator("button[data-pending]").click()
                database(acquisition.refresh_from_db)
                assert acquisition.status == "fulfilled" and acquisition.matched_book_id == matched_book.pk
                visit(page, "/account/?tab=requests")
                expect(page.locator(".reader-request .request-status")).to_have_text("Added to the catalogue")
                expect(page.locator('.reader-request a[href="/book/' + str(matched_book.pk) + '/"]')).to_be_visible()
                assert "Confidential acquisition review fixture" not in page.locator("body").inner_text()
                assert "Private other reader" not in page.locator("body").inner_text()
                checks.append("manager fulfills request against an existing local book; reader sees public status without staff notes")

                other_context = new_context()
                other_page = other_context.new_page()
                login(other_page, other)
                visit(other_page, f"/account/?tab=saved&member={reader.pk}")
                expect(other_page.locator('[data-saved-item] .row-book')).to_contain_text("Private other reader saved title")
                assert "Pride and Prejudice" not in other_page.locator("body").inner_text()
                visit(other_page, f"/account/?tab=requests&member={reader.pk}")
                assert "Private other reader acquisition" in other_page.locator("body").inner_text()
                assert "Pride and Prejudice" not in other_page.locator("body").inner_text()
                assert "Private other reader staff note" not in other_page.locator("body").inner_text()
                csrf = reader_context.request.post(base + "/discover/books/OL90000002W/save/", form={"action": "save"}, headers={"Accept": "application/json"})
                assert csrf.status == 403
                assert database(lambda: ExternalSavedBook.objects.filter(member=reader).count()) == 1
                forbidden = reader_context.request.get(base + "/desk/requests/", max_redirects=0)
                assert forbidden.status in {302, 403}
                checks.append("reader isolation ignores forged account member query; real server rejects missing CSRF and staff access")

                visit(page, "/explore/?source=world&q=classics")
                original_summary = page.locator("#filterCount").inner_text()
                partial = re.compile(r"/explore/\?.*partial=1")
                # An explicit HTTP200 busy fixture checks the status envelope as
                # well as transport status; no provider requests are simulated.
                def busy_response(route):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "provider_status": "busy", "message": "Fixture provider is busy; try again.",
                        "html": '<p id="unexpected-replacement">Should never replace existing cards</p>',
                        "total": 0, "summary": "Incorrect replacement", "next": None, "retry_after": 1,
                    }))
                page.route(partial, busy_response)
                page.locator("#loadMoreBtn").click()
                expect(page.locator("#catalogueError")).to_be_visible()
                expect(grid).to_have_count(24)
                expect(page.locator("#filterCount")).to_have_text(original_summary)
                expect(page.locator("#unexpected-replacement")).to_have_count(0)
                page.unroute(partial, busy_response)
                page.locator("#catalogueRetry").click()
                expect(grid).to_have_count(30)
                expect(page.locator("#catalogueError")).to_be_hidden()
                visit(page, "/explore/?source=world&q=classics")
                page.locator("#searchInput").fill("retry fixture")
                page.wait_for_timeout(400)
                expect(grid).to_have_count(24)
                expect(page.locator("#catalogueError")).to_be_hidden()
                page.locator(".filter-submit").click()
                expect(page.locator("#catalogueError")).to_be_visible()
                expect(grid).to_have_count(24)
                assert "partial=" not in page.locator("#catalogueFallback").get_attribute("href")
                database(lambda: seed_search("retry fixture", books[:1]))
                page.locator("#catalogueRetry").click()
                expect(grid).to_have_count(1)
                expect(page.locator("#catalogueError")).to_be_hidden()
                unavailable = reader_context.request.get(base + "/discover/books/OL999999999W/?preview=1")
                assert unavailable.status == 503
                checks.append("busy append and real disabled/cold-source errors retain cards; explicit retry recovers; absent preview returns503")

                visit(page, "/explore/?source=local")
                trigger = page.locator(".book-card[data-book-id]").nth(18).locator("a.book-card-main")
                trigger.scroll_into_view_if_needed()
                trigger.focus()
                scroll_before = page.evaluate("scrollY")
                trigger.click()
                expect(dialog.locator(".preview-title")).to_be_visible()
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                expect(trigger).to_be_focused()
                assert abs(page.evaluate("scrollY") - scroll_before) <= 3
                trigger.click()
                expect(dialog.locator(".preview-title")).to_be_visible()
                page.go_back()
                expect(dialog).not_to_be_visible()
                expect(trigger).to_be_focused()
                assert abs(page.evaluate("scrollY") - scroll_before) <= 3
                reserve_card = page.locator(f'.book-card[data-book-id="{local_book.pk}"]')
                reserve_card.locator(".card-primary").click()
                expect(dialog.locator(".reserve-confirm")).to_be_focused()
                expect(dialog.locator('[name="phone"]')).to_have_value("+37491123000")
                dialog.locator(".reserve-confirm").click()
                expect(dialog.locator(".reservation-success")).to_be_visible()
                assert database(lambda: Loan.objects.filter(member=reader, copy__book=local_book, return_date__isnull=True).count()) == 1
                expect(dialog.locator('.reservation-success a[href*="/borrow/slip/"]')).to_be_visible()
                screenshot("local-reservation-modal.png")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                checks.append("local preview Escape/Back restore focus and scroll; complete member confirms reservation inline")

                for width in (320, 390, 768):
                    page.set_viewport_size({"width": width, "height": 900})
                    for path in ("/explore/?source=world&q=classics", f"/discover/books/{WORK_ID}/", "/account/?tab=saved", "/account/?tab=requests"):
                        visit(page, path)
                    visit(page, "/explore/?source=world&q=classics")
                    page.locator(f'.book-card[data-work-id="{WORK_ID}"] a.book-card-main').click()
                    expect(dialog.locator(".preview-title")).to_be_visible()
                    assert dialog.evaluate("node => node.getBoundingClientRect().width <= innerWidth + 1")
                    page.keyboard.press("Escape")
                    expect(dialog).not_to_be_visible()
                screenshot("discovery-mobile.png")
                checks.append("world catalogue, online detail, saved/request account and modal fit320/390/768px")

                page.set_viewport_size({"width": 320, "height": 900})
                reader_context.add_cookies([{"name": "django_language", "value": "hy", "url": base}])
                for path in ("/explore/?source=world&q=classics", f"/discover/books/{WORK_ID}/", "/account/?tab=requests"):
                    visit(page, path)
                    expect(page.locator("html")).to_have_attribute("lang", "hy")
                    expect(page.locator("body")).to_contain_text("Ձեր գրքերի հայտերը" if "/account/" in path else "Համաշխարհային գրացուցակ")
                screenshot("discovery-armenian-mobile.png")
                checks.append("Armenian world/detail/account pages fit a320px viewport")

                plain_context = new_context(java_script_enabled=False)
                plain = plain_context.new_page()
                plain.set_viewport_size({"width": 390, "height": 844})
                login(plain, other)
                visit(plain, "/explore/?source=world")
                plain.locator('[name="q"]').fill("classics")
                plain.locator(".filter-submit").click()
                expect(plain.locator(".book-card")).to_have_count(24)
                plain_card = plain.locator(f'.book-card[data-work-id="{WORK_ID}"]')
                plain_card.locator('form[data-async-action="save"] button').click()
                expect(plain).to_have_url(re.compile(r"/explore/\?.*q=classics"))
                assert "partial=" not in plain.url
                assert database(lambda: ExternalSavedBook.objects.filter(member=other, work_id=WORK_ID).count()) == 1
                plain.locator(f'.book-card[data-work-id="{WORK_ID}"] a.book-card-main').click()
                expect(plain).to_have_url(base + f"/discover/books/{WORK_ID}/")
                expect(plain.locator(".online-access a")).to_have_attribute("href", READ_URL)
                visit(plain, f"/book/{local_book.pk}/")
                plain.locator(".reserve-confirm").click()
                expect(plain).to_have_url(re.compile(r"/borrow/slip/[0-9a-f-]+/$"))
                assert database(lambda: Loan.objects.filter(member=other, copy__book=local_book, return_date__isnull=True).count()) == 1
                checks.append("without JavaScript: world search, save POST redirect, full detail and local reservation all persist")

                assert not javascript_errors, javascript_errors
                assert not blocked_external, blocked_external
                report.update(result="PASS", browser_external_requests=len(blocked_external), javascript_errors=javascript_errors)
                browser.close()
            print(json.dumps(report, indent=2))
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        except Exception:
            server_log.flush()
            server_log.seek(0)
            print(server_log.read()[-7000:], file=sys.stderr)
            if args.screenshots and page:
                try:
                    page.screenshot(path=str(args.screenshots / "discovery-failure.png"), full_page=True)
                except Exception:
                    pass
            raise
        finally:
            database(connections.close_all)
            database_worker.shutdown(wait=True)
            server.terminate()
            server.wait(timeout=15)
            server_log.close()


if __name__ == "__main__":
    main()
