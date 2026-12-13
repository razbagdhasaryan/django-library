"""Run complete browser journeys against an isolated, temporary demo database."""

import argparse
from concurrent.futures import ThreadPoolExecutor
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


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path, help="Optional directory for desktop and mobile verification images.")
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="folio-browser-") as temporary:
        work = Path(temporary)
        os.environ.update({
            "DJANGO_SETTINGS_MODULE": "library.settings", "DJANGO_DEBUG": "True", "DEMO_MODE": "True",
            "DB_NAME": "", "DB_SQLITE_PATH": str(work / "browser.sqlite3"),
            "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost,testserver",
            "DJANGO_SECRET_KEY": "browser-tests-only-not-for-hosting-" + os.urandom(32).hex(),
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
        from django.utils import timezone
        from datetime import timedelta
        from core.membership import profile_for
        from core.models import Book, ContactMessage, Loan
        from playwright.sync_api import expect, sync_playwright

        with (work / "setup.log").open("w") as log:
            call_command("migrate", interactive=False, stdout=log)
            call_command("seed_demo", stdout=log)
            call_command("setup_roles", stdout=log)
        staff = User.objects.create_user("browser.desk@example.test", email="browser.desk@example.test", password="Desk!Maple#90841", first_name="Test", last_name="Librarian", is_staff=True)
        staff.groups.add(Group.objects.get(name="Folio · Manager"))
        profile_for(staff)
        book = Book.objects.get(title="Fahrenheit 451")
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

        checks = []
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
                reader_context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                page = reader_context.new_page()
                js_errors = []
                page.on("pageerror", lambda error: js_errors.append(str(error)))

                def visit(path):
                    response = page.goto(base + path, wait_until="networkidle")
                    assert response.status == 200, (path, response.status)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), f"Horizontal overflow: {path}"

                def screenshot(name):
                    if args.screenshots:
                        page.screenshot(path=str(args.screenshots / name), full_page=True)

                visit("/")
                assert page.locator("img").evaluate_all("images => images.filter(image => image.complete && image.naturalWidth === 0).length") == 0
                screenshot("home-desktop.png")
                checks.append("desktop home, local images, no horizontal overflow")
                visit("/explore/?source=local")
                expect(page.locator(".book-card")).to_have_count(24)
                page.locator("#searchInput").fill("Fahrenheit")
                expect(page.locator(".book-card")).to_have_count(1)
                expect(page.locator(".book-card h3")).to_have_text("Fahrenheit 451")
                page.locator('[data-catalogue-view="list"]').click()
                expect(page.locator("#catalogueGrid")).to_have_class(re.compile("list-view"))
                page.locator('[data-catalogue-view="grid"]').click()
                page.locator("#searchInput").fill("")
                expect(page.locator(".book-card")).to_have_count(24)
                page.locator("#loadMoreBtn").click()
                expect(page.locator(".book-card")).to_have_count(25)
                page.locator(".filter-options > summary").click()
                page.locator('select[name="language"]').select_option("Armenian")
                expect(page.locator(".book-card")).to_have_count(4)
                assert set(page.locator(".card-language").all_text_contents()) == {"HY"}
                screenshot("catalogue-desktop.png")
                checks.append("live search, grid/list, load more, Armenian language labels")

                failed_endpoint = re.compile(r"/explore/\?.*partial=1")
                page.route(failed_endpoint, lambda route: route.fulfill(status=503, body="Temporarily unavailable"))
                page.locator("#searchInput").fill("Անուշ")
                expect(page.locator("#catalogueError")).to_be_visible()
                expect(page.locator(".book-card")).to_have_count(4)
                page.unroute(failed_endpoint)
                page.locator("#catalogueRetry").click()
                expect(page.locator(".book-card")).to_have_count(1)
                expect(page.locator("#catalogueError")).to_be_hidden()
                checks.append("failed catalogue fetch retains results and can be retried")

                page.set_viewport_size({"width": 390, "height": 844})
                visit("/")
                page.locator("#navToggle").click()
                expect(page.locator("#navToggle")).to_have_attribute("aria-expanded", "true")
                page.keyboard.press("Escape")
                expect(page.locator("#navToggle")).to_have_attribute("aria-expanded", "false")
                screenshot("home-mobile.png")
                for width in (320, 390, 768):
                    page.set_viewport_size({"width": width, "height": 900})
                    for path in ("/", "/explore/", f"/book/{book.pk}/", "/register/"):
                        visit(path)
                checks.append("mobile menu and four public screens at 320/390/768px")

                page.set_viewport_size({"width": 1440, "height": 1000})
                visit("/register/")
                page.locator('[name="first_name"]').fill("Browser")
                page.locator('[name="last_name"]').fill("Reader")
                page.locator('[name="email"]').fill("browser.reader@example.test")
                page.locator('[name="password"]').fill("  Reader!Maple#76021  ")
                page.locator('form button[type="submit"], form button[data-pending]').last.click()
                expect(page).to_have_url(base + "/")
                visit("/account/?tab=profile")
                page.locator('[name="phone"]').fill("+374 91 123456")
                page.get_by_text("Change password", exact=True).click()
                page.locator('[name="current_password"]').fill("  Reader!Maple#76021  ")
                page.locator('[name="new_password"]').fill("  Birch!Chapter#60712  ")
                page.locator('[name="confirm_password"]').fill("  Birch!Chapter#60712  ")
                page.get_by_role("button", name="Save changes", exact=True).click()
                visit(f"/book/{book.pk}/")
                page.locator('.book-detail button[name="state"][value="save"]').click()
                expect(page.locator('.book-detail form[data-async-action="save"] button')).to_have_attribute("aria-pressed", "true")
                expect(page.locator('.borrow-form [name="phone"]')).to_have_value("+37491123456")
                page.locator(".reserve-confirm").click()
                expect(page.locator(".reservation-success")).to_be_visible()
                page.locator(".reservation-success").get_by_role("link", name="Open my slip", exact=True).click()
                expect(page).to_have_url(re.compile(r"/borrow/slip/[0-9a-f-]+/$"))
                slip_url = page.url
                reader = database(lambda: User.objects.get(username="browser.reader@example.test"))
                assert database(lambda: reader.check_password("  Birch!Chapter#60712  "))
                assert not database(lambda: reader.check_password("Birch!Chapter#60712"))
                loan = database(lambda: Loan.objects.get(member=reader))
                assert loan.is_pending and database(lambda: book.available_copies) == 2
                pdf = reader_context.request.get(slip_url + "download.pdf")
                assert pdf.status == 200 and pdf.headers.get("content-type") == "application/pdf"
                stranger = browser.new_context()
                assert stranger.request.get(slip_url).status == 404
                stranger.close()
                screenshot("reservation.png")
                checks.append("registration, password spaces preserved, saved phone/book, reservation, private PDF")

                staff_context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
                desk = staff_context.new_page()
                desk.on("pageerror", lambda error: js_errors.append(str(error)))
                desk.goto(base + "/login/")
                desk.locator('[name="username"]').fill(staff.username)
                desk.locator('[name="password"]').fill("Desk!Maple#90841")
                desk.locator('button[data-pending]').click()
                desk.goto(base + "/desk/?q=" + reader.email)
                desk.locator('button[name="operation"][value="pickup"]').click()
                database(loan.refresh_from_db)
                assert loan.is_on_loan
                page.goto(slip_url)
                page.locator('form[action$="/renew/change/"] button').click()
                database(loan.refresh_from_db)
                assert loan.renewed_at is not None
                database(lambda: Loan.objects.filter(pk=loan.pk).update(due_date=timezone.localdate() - timedelta(days=2), picked_up_at=timezone.now() - timedelta(days=16)))
                desk.goto(base + "/desk/?q=" + loan.transaction_code)
                desk.locator('button[name="operation"][value="return"]').click()
                database(loan.refresh_from_db)
                assert loan.is_returned and database(lambda: book.available_copies) == 3
                checks.append("restricted staff search, pickup, renewal and overdue return")

                desk.goto(base + f"/desk/readers/{reader.pk}/")
                settlement = desk.locator(f'form[action="/desk/loans/{loan.pk}/settle/"]')
                desk.locator("details.settlement").filter(has=settlement).locator("summary").click()
                settlement.locator('[name="amount"]').fill("0.50")
                settlement.locator('[name="kind"]').select_option("paid")
                settlement.locator('button[type="submit"], button.btn').last.click()
                database(loan.refresh_from_db)
                assert str(database(lambda: loan.outstanding)) == "0.50"
                settlement = desk.locator(f'form[action="/desk/loans/{loan.pk}/settle/"]')
                desk.locator("details.settlement").filter(has=settlement).locator("summary").click()
                settlement.locator('[name="amount"]').fill("0.50")
                settlement.locator('[name="kind"]').select_option("waived")
                settlement.locator('[name="note"]').fill("Approved courtesy waiver for the browser check.")
                settlement.locator('button[type="submit"], button.btn').last.click()
                database(loan.refresh_from_db)
                assert database(lambda: loan.outstanding) == 0 and database(lambda: loan.settlements.count()) == 2
                checks.append("staff payment and reasoned waiver, zero remaining balance")

                copy = database(lambda: book.copies.filter(status="available").first())
                desk.goto(base + "/desk/checkout/")
                desk.locator('[name="copy_code"]').fill(copy.barcode)
                desk.locator('[name="reader"]').fill(reader.email)
                desk.get_by_role("button", name="Confirm checkout", exact=True).click()
                expect(desk).to_have_url(re.compile(r"/borrow/slip/[0-9a-f-]+/$"))
                walkin = database(lambda: Loan.objects.active().get(copy=copy))
                assert walkin.is_on_loan and walkin.member_id == reader.pk
                desk.goto(base + f"/desk/copies/{copy.pk}/incident/")
                desk.locator('[name="action"]').select_option("damaged")
                desk.locator('[name="reason"]').fill("Loose binding discovered at the circulation desk.")
                desk.locator('[name="compensation_amount"]').fill("0.00")
                desk.get_by_role("button", name="Record condition", exact=True).click()
                database(copy.refresh_from_db)
                database(walkin.refresh_from_db)
                assert copy.status == "damaged" and walkin.return_date is not None
                desk.goto(base + f"/desk/copies/{copy.pk}/incident/")
                desk.locator('[name="action"]').select_option("restored")
                desk.locator('[name="reason"]').fill("Binding repaired and checked; ready for circulation.")
                desk.get_by_role("button", name="Record condition", exact=True).click()
                database(copy.refresh_from_db)
                assert copy.status == "available"
                checks.append("walk-in checkout, damaged-copy resolution and restoration")

                source = work / "browser-import.csv"
                source.write_text("title,author,publisher,isbn,edition,language,genre,copies,location\nBrowser Import,Test Writer,Folio Press,9780306406157,First,English,Science,2,Desk A\n", encoding="utf-8")
                desk.goto(base + "/desk/catalogue/")
                desk.locator('[name="file"]').set_input_files(source)
                desk.get_by_role("button", name="Review import", exact=True).click()
                expect(desk.get_by_text("Ready for your review", exact=True)).to_be_visible()
                assert not database(lambda: Book.objects.filter(isbn="9780306406157").exists())
                desk.get_by_role("button", name=re.compile("Import 1 title")).click()
                imported = database(lambda: Book.objects.get(isbn="9780306406157"))
                assert database(lambda: imported.copies.count()) == 2
                exported = staff_context.request.get(base + "/desk/catalogue/export/")
                assert exported.status == 200 and "Browser Import" in exported.text()
                checks.append("CSV upload, read-only preview, explicit import and export")

                visit("/contact/")
                page.locator('[name="first_name"]').fill("Browser")
                page.locator('[name="last_name"]').fill("Reader")
                page.locator('[name="email"]').fill(reader.email)
                page.locator('[name="subject"]').select_option("Book Borrowing")
                page.locator('[name="message"]').fill("Can I collect the reserved book tomorrow?")
                page.get_by_role("button", name="Send message", exact=True).click()
                inquiry = database(lambda: ContactMessage.objects.get(email=reader.email))
                desk.goto(base + f"/desk/messages/{inquiry.pk}/")
                expect(desk.get_by_role("link", name="Reply by email")).to_have_attribute("href", re.compile("^mailto:"))
                desk.locator('[name="status"]').select_option("resolved")
                desk.locator('[name="staff_note"]').fill("Collection window confirmed at the desk.")
                desk.get_by_role("button", name="Save follow-up", exact=True).click()
                database(inquiry.refresh_from_db)
                assert inquiry.status == "resolved" and inquiry.handled_by_id == staff.pk and inquiry.handled_at
                checks.append("public contact message and staff inbox resolution")

                for path in ("/desk/", "/desk/readers/", "/desk/checkout/", "/desk/inventory/", "/desk/activity/", "/desk/catalogue/", "/desk/operations/", "/desk/messages/"):
                    response = desk.goto(base + path, wait_until="networkidle")
                    assert response.status == 200, (path, response.status)
                    assert desk.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), path
                if args.screenshots:
                    desk.goto(base + "/desk/?tab=out")
                    desk.screenshot(path=str(args.screenshots / "desk-desktop.png"), full_page=True)
                    desk.goto(base + f"/desk/readers/{reader.pk}/")
                    desk.screenshot(path=str(args.screenshots / "reader-detail.png"), full_page=True)
                visit("/account/")
                screenshot("shelf-desktop.png")
                page.set_viewport_size({"width": 390, "height": 844})
                visit("/account/")
                screenshot("shelf-mobile.png")
                checks.append("all staff workspaces and responsive reader account")

                for width in (320, 390):
                    desk.set_viewport_size({"width": width, "height": 844})
                    for path in ("/desk/readers/", "/desk/messages/?status=all", f"/desk/readers/{reader.pk}/"):
                        response = desk.goto(base + path, wait_until="networkidle")
                        assert response.status == 200
                        assert desk.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (path, width)
                page.goto(base + "/")
                page.locator("#navToggle").click()
                page.locator('.lang-switch [name="language"]').click()
                expect(page.locator("html")).to_have_attribute("lang", "hy")
                for path in ("/", "/explore/", "/account/?tab=profile"):
                    visit(path)
                    assert not page.locator('body').inner_text().count("Membership expires on")
                visit("/")
                screenshot("home-armenian-mobile.png")
                checks.append("Armenian public/profile pages and staff mobile tables")

                plain_context = browser.new_context(java_script_enabled=False, viewport={"width": 390, "height": 844})
                plain = plain_context.new_page()
                plain.goto(base + "/explore/?source=local")
                plain.locator('[name="q"]').fill("Fahrenheit")
                plain.locator(".filter-submit").click()
                expect(plain.locator(".book-card")).to_have_count(1)
                checks.append("catalogue works without JavaScript")
                assert not js_errors, js_errors
                browser.close()
            print(json.dumps({"result": "PASS", "checks": checks}, indent=2))
        except Exception:
            server_log.flush()
            server_log.seek(0)
            print(server_log.read()[-5000:], file=sys.stderr)
            raise
        finally:
            database_worker.shutdown(wait=True)
            server.terminate()
            server.wait(timeout=15)
            server_log.close()


if __name__ == "__main__":
    main()
