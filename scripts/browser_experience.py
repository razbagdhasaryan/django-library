"""Exercise unified search, keyboard use, themes and motion in a real browser.

External metadata is a named fixture in the normal database cache. The server
cannot fetch the provider, and the browser blocks all nonlocal HTTP requests.
This script measures application behavior, not live Open Library availability.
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
from urllib.parse import parse_qs, quote, urlsplit
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
NIETZSCHE = "Friedrich Nietzsche"
AUSTEN = "Jane Austen"
NIETZSCHE_WORK = "OL90070001W"
AUSTEN_WORK = "OL90070003W"
PASSWORD = "Experience!Maple#147"  # Disposable test account in a temporary DB.

ANIMATION_OBSERVER = """(() => {
  const animate = Element.prototype.animate;
  window.__folioQaAnimations = [];
  Element.prototype.animate = function(frames, options) {
    window.__folioQaAnimations.push({
      tag: this.tagName, id: this.id, classes: String(this.className),
      duration: typeof options === 'number' ? options : Number(options?.duration || 0),
      time: performance.now()
    });
    return animate.call(this, frames, options);
  };
})();"""

CONTRAST_SAMPLES = """selectors => {
  const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1;
  const paint = canvas.getContext('2d', {willReadFrequently: true});
  function rgba(value) {
    paint.clearRect(0, 0, 1, 1); paint.fillStyle = value; paint.fillRect(0, 0, 1, 1);
    const p = Array.from(paint.getImageData(0, 0, 1, 1).data); p[3] /= 255; return p;
  }
  function over(front, back) { return [0, 1, 2].map(i => front[i] * front[3] + back[i] * (1-front[3])).concat(1); }
  function lum(c) { return c.slice(0,3).map(v => v/255).map(v => v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4).reduce((n,v,i) => n + v*[.2126,.7152,.0722][i], 0); }
  function contrast(a,b) { const x=lum(a), y=lum(b); return (Math.max(x,y)+.05)/(Math.min(x,y)+.05); }
  const samples=[];
  for (const selector of selectors) {
    for (const node of Array.from(document.querySelectorAll(selector)).slice(0,4)) {
      const r=node.getBoundingClientRect(), style=getComputedStyle(node);
      if (!r.width || !r.height || style.visibility === 'hidden' || !node.textContent.trim() && node.tagName !== 'INPUT') continue;
      let background=[255,255,255,1], opacity=1, image=false;
      const chain=[]; for (let n=node;n;n=n.parentElement) chain.unshift(n);
      for (const ancestor of chain) {
        const s=getComputedStyle(ancestor); background=over(rgba(s.backgroundColor),background);
        opacity*=Number(s.opacity); image ||= s.backgroundImage !== 'none';
      }
      if (image || opacity < .98) continue;
      const foreground=over(rgba(style.color),background);
      const font=Number.parseFloat(style.fontSize), weight=Number.parseInt(style.fontWeight)||400;
      const threshold=font>=24 || font>=18.66&&weight>=700 ? 3 : 4.5;
      samples.push({selector,text:node.textContent.trim().slice(0,70),ratio:Number(contrast(foreground,background).toFixed(2)),threshold,font,foreground:style.color,background:background.slice(0,3).map(Math.round)});
    }
  }
  return samples;
}"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    report = {
        "basis": "Real Django/browser journeys with deterministic cached metadata; no live provider access.",
        "live_provider_test": False,
        "checks": [], "contrast_samples": [], "javascript_errors": [], "blocked_external_requests": [],
    }
    checks = report["checks"]
    page = failure_target = server = worker = None
    with tempfile.TemporaryDirectory(prefix="folio-experience-browser-") as temporary:
        work = Path(temporary)
        os.environ.update({
            "DJANGO_SETTINGS_MODULE": "library.settings", "DJANGO_DEBUG": "True", "DEMO_MODE": "True",
            "DB_NAME": "", "DB_SQLITE_PATH": str(work / "browser.sqlite3"),
            "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost,testserver",
            "DJANGO_SECRET_KEY": "temporary-experience-check-" + os.urandom(32).hex(),
            "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            "HEALTH_REQUIRE_SCHEDULER": "False", "HEALTH_REQUIRE_SCHEMA": "True", "DISCOVERY_ENABLED": "False",
        })
        sys.path.insert(0, str(ROOT))
        import django
        django.setup()
        from django.contrib.auth.models import User
        from django.core.management import call_command
        from django.db import connections
        from django.test import override_settings
        from django.utils import timezone
        from core import discovery_cache, discovery_provider
        from core.discovery_user_models import ExternalSavedBook
        from core.models import Book, BookCopy, SavedBook
        from playwright.sync_api import Error as BrowserError
        from playwright.sync_api import expect, sync_playwright

        with (work / "setup.log").open("w") as output:
            call_command("migrate", interactive=False, stdout=output)
            call_command("seed_demo", stdout=output)
        baseline_stock = (Book.objects.count(), BookCopy.objects.count())
        local_book = Book.objects.get(title="Fahrenheit 451")
        reader = User.objects.create_user("experience.reader@example.test", email="experience.reader@example.test", password=PASSWORD)
        SavedBook.objects.create(member=reader, book=local_book)
        ExternalSavedBook.objects.create(member=reader, work_id=NIETZSCHE_WORK, title="Thus Spoke Zarathustra", authors=[NIETZSCHE], ebook_access="public")

        def metadata(number, title, author):
            return discovery_provider.normalize_book({
                "key": f"/works/OL9007000{number}W", "title": title, "author_name": [author],
                "first_publish_year": 1883 if number < 3 else 1813, "edition_count": 7,
                "ebook_access": "public", "language": ["eng", "ger"],
                "first_sentence": ["Deterministic browser fixture, not a live catalogue result."],
                "editions": {"docs": [{"key": f"/books/OL9007100{number}M", "ebook_access": "public", "language": ["eng"]}]},
            })

        nietzsche = [metadata(1, "Thus Spoke Zarathustra", NIETZSCHE), metadata(2, "Beyond Good and Evil", NIETZSCHE)]
        austen = [metadata(3, "Pride and Prejudice", AUSTEN)]
        fixture_time = timezone.now() - timedelta(minutes=2)
        for index, (query, books) in enumerate(((NIETZSCHE, nietzsche), (AUSTEN, austen))):
            payload = {"books": books, "total": len(books), "page": 1, "page_size": 24, "has_next": False, "max_page": 200, "truncated": False, "query": query, "language": "", "readable_only": False}
            with override_settings(DISCOVERY_ENABLED=True), mock.patch.object(discovery_cache.timezone, "now", return_value=fixture_time + timedelta(seconds=index * 2)), mock.patch.object(discovery_provider, "search_books", return_value=payload):
                seeded = discovery_cache.search(query)
            assert seeded["status"] in {"fresh", "cached"}, seeded

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        os.environ["PUBLIC_BASE_URL"] = base
        server_output = (work / "server.log").open("w+")
        server = subprocess.Popen([sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"], cwd=ROOT, env=os.environ.copy(), stdout=server_output, stderr=subprocess.STDOUT)
        worker = ThreadPoolExecutor(max_workers=1)
        try:
            for _ in range(100):
                try:
                    with urllib.request.urlopen(base + "/health/live/", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    if server.poll() is not None:
                        raise RuntimeError("Django exited before browser startup")
                    time.sleep(.1)
            else:
                raise RuntimeError("Django startup timeout")

            with sync_playwright() as playwright:
                options = {"headless": True}
                if executable := os.environ.get("FOLIO_BROWSER_EXECUTABLE"):
                    options["executable_path"] = executable
                if os.name != "nt":
                    options["args"] = ["--no-sandbox"]
                browser = playwright.chromium.launch(**options)

                def context(**kwargs):
                    created = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="no-preference", **kwargs)
                    created.add_init_script(ANIMATION_OBSERVER)
                    def local_only(route):
                        if route.request.url.startswith(base + "/"):
                            route.continue_()
                        else:
                            report["blocked_external_requests"].append(route.request.url.split("?", 1)[0])
                            route.abort()
                    created.route(re.compile(r"^https?://"), local_only)
                    created.on("page", lambda opened: opened.on("pageerror", lambda error: report["javascript_errors"].append(str(error))))
                    return created

                normal = context()
                page = normal.new_page()
                failure_target = page
                network = []
                page.on("request", lambda request: network.append(request.url))

                def visit(path):
                    response = page.goto(base + path, wait_until="networkidle")
                    assert response.status == 200, (path, response.status)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (path, page.viewport_size)

                def world_requests(urls):
                    return [url for url in urls if urlsplit(url).path == "/explore/" and parse_qs(urlsplit(url).query).get("source") == ["world"] and parse_qs(urlsplit(url).query).get("partial") == ["1"]]

                def submit(query):
                    page.locator("#searchInput").fill(query)
                    page.locator(".filter-submit").click()

                def shot(name):
                    if args.screenshots:
                        page.screenshot(path=str(args.screenshots / name), full_page=True)

                world_payload = normal.request.get(base + "/explore/?source=world&q=" + quote(NIETZSCHE) + "&partial=1")
                assert world_payload.status == 200
                home_pending = []
                def hold_home_world(route):
                    params = parse_qs(urlsplit(route.request.url).query)
                    if params.get("source") == ["world"] and params.get("q") == [NIETZSCHE] and params.get("partial") == ["1"]:
                        home_pending.append(route)
                    else:
                        route.continue_()
                home_pattern = re.compile(r"/explore/\?")
                page.route(home_pattern, hold_home_world)
                visit("/")
                home_start = len(network)
                page.locator('.home-search input[name="q"]').fill(NIETZSCHE)
                page.locator('.home-search button').click()
                expect(page.locator("#catalogueGrid")).to_be_visible()
                expect(page.locator("#catalogueGrid .book-card")).to_have_count(0)
                expect(page.locator("#externalLoading")).to_be_visible()
                expect(page.locator("#externalGrid .book-card")).to_have_count(0)
                for _ in range(100):
                    if home_pending:
                        break
                    page.wait_for_timeout(20)
                assert len(home_pending) == 1, home_pending
                assert any(parse_qs(urlsplit(url).query).get("progressive") == ["1"] for url in network[home_start:])
                canonical = parse_qs(urlsplit(page.url).query)
                assert canonical.get("source") == ["all"] and canonical.get("q") == [NIETZSCHE] and "progressive" not in canonical, page.url
                home_pending[0].fulfill(status=200, content_type="application/json", body=world_payload.text())
                expect(page.locator("#externalGrid .book-card")).to_have_count(2)
                expect(page.locator("#externalLoading")).to_be_hidden()
                assert len(world_requests(network[home_start:])) == 1, network[home_start:]
                page.unroute(home_pattern, hold_home_world)
                report["home_world_requests"] = 1
                report["home_local_visible_before_world_response"] = True
                nojs = context(java_script_enabled=False)
                plain = nojs.new_page()
                failure_target = plain
                plain.goto(base + "/", wait_until="networkidle")
                plain.locator('.home-search input[name="q"]').fill(NIETZSCHE)
                plain.locator('.home-search button').click()
                expect(plain.locator("#externalGrid .book-card")).to_have_count(2)
                assert "progressive" not in parse_qs(urlsplit(plain.url).query)
                plain.goto(base + "/explore/?source=all&q=" + quote(NIETZSCHE) + "&progressive=1", wait_until="networkidle")
                fallback = plain.locator("#externalResults noscript a")
                expect(fallback).to_be_visible()
                assert "progressive" not in parse_qs(urlsplit(fallback.get_attribute("href")).query)
                fallback.click()
                expect(plain.locator("#externalGrid .book-card")).to_have_count(2)
                assert "progressive" not in parse_qs(urlsplit(plain.url).query)
                nojs.close()
                failure_target = page
                checks.append("home search shows local content while one world response is pending, cleans its URL, and preserves complete no-JavaScript search plus copied-flag fallback")

                visit("/explore/")
                expect(page.locator('[data-search-scope="all"]')).to_have_attribute("aria-current", "page")
                expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                expect(page.locator("#externalResults")).to_be_hidden()
                start = len(network)
                page.locator("#searchInput").press_sequentially(NIETZSCHE, delay=25)
                page.wait_for_timeout(450)
                assert not world_requests(network[start:]), network[start:]
                expect(page.locator("#externalResults")).to_be_hidden()
                page.locator("#searchInput").press("Enter")
                expect(page.locator("#externalGrid .book-card")).to_have_count(2)
                expect(page.locator("#catalogueGrid .book-card")).to_have_count(0)
                expect(page.locator("#externalGrid")).to_contain_text(NIETZSCHE)
                assert len(world_requests(network[start:])) == 1, network[start:]
                report["world_requests_for_explicit_query"] = 1
                shot("unified-nietzsche-dark.png")
                checks.append("default all scope: typing does not search the provider; one explicit Nietzsche query displays two external fixture works with no local copies")

                visit("/explore/?source=local&q=" + quote(NIETZSCHE))
                expect(page.locator("#catalogueGrid .book-card")).to_have_count(0)
                continuation = page.locator('#catalogueGrid a[href*="source=all"], #catalogueGrid a[href*="source=world"]').first
                expect(continuation).to_be_visible()
                assert parse_qs(urlsplit(continuation.get_attribute("href")).query).get("q") == [NIETZSCHE]
                continuation.click()
                expect(page.locator(f'.book-card[data-work-id="{NIETZSCHE_WORK}"]')).to_be_visible()
                checks.append("an empty local search offers a working broader-search link that preserves the reader's query")

                visit("/explore/")
                query = page.locator("#searchInput")
                query.fill("the")
                suggestions = page.locator("#searchSuggestions")
                expect(suggestions).to_be_visible()
                options_list = suggestions.locator('[role="option"]')
                expect(options_list.first).to_be_visible()
                assert 2 <= options_list.count() <= 6
                expect(query).to_have_attribute("role", "combobox")
                query.press("ArrowUp")
                assert query.get_attribute("aria-activedescendant") == options_list.last.get_attribute("id")
                query.press("Escape")
                query.fill("Fahren")
                expect(suggestions).to_be_visible()
                query.press("ArrowDown")
                assert query.get_attribute("aria-activedescendant") == options_list.first.get_attribute("id")
                query.press("Escape")
                expect(suggestions).to_be_hidden()
                expect(query).to_have_value("Fahren")
                query.fill("Fahrenheit")
                expect(suggestions).to_be_visible()
                query.press("ArrowDown")
                query.press("Enter")
                dialog = page.locator("#bookPreview")
                expect(dialog.locator(".preview-title")).to_have_text("Fahrenheit 451")
                expect(dialog).to_be_visible()
                assert page.evaluate("document.querySelector('#bookPreview').contains(document.activeElement)")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                expect(query).to_be_focused()
                checks.append("bounded local autocomplete exposes combobox/listbox semantics, supports Arrow/Escape/Enter, opens the real local preview and restores input focus")

                def stale_response(kind):
                    visit("/explore/")
                    path = "/explore/?source=" + ("all" if kind == "local" else "world") + "&q=" + quote(NIETZSCHE) + "&partial=1"
                    old = normal.request.get(base + path)
                    assert old.status == 200
                    old_body = old.text()
                    pending = []
                    def hold(route):
                        params = parse_qs(urlsplit(route.request.url).query)
                        source = "all" if kind == "local" else "world"
                        if params.get("source") == [source] and params.get("q") == [NIETZSCHE] and params.get("partial") == ["1"]:
                            pending.append(route)
                        else:
                            route.continue_()
                    pattern = re.compile(r"/explore/\?")
                    page.route(pattern, hold)
                    submit(NIETZSCHE)
                    for _ in range(100):
                        if pending:
                            break
                        page.wait_for_timeout(20)
                    assert pending, kind
                    submit(AUSTEN)
                    expect(page.locator("#externalGrid .book-card")).to_have_count(1)
                    expect(page.locator(f'#externalGrid [data-work-id="{AUSTEN_WORK}"]')).to_be_visible()
                    for route in pending:
                        try:
                            route.fulfill(status=200, content_type="application/json", body=old_body)
                        except BrowserError as error:
                            assert any(word in str(error).lower() for word in ("closed", "cancel", "abort", "handled")), str(error)
                    page.wait_for_timeout(120)
                    expect(page.locator("#searchInput")).to_have_value(AUSTEN)
                    expect(page.locator("#externalGrid .book-card")).to_have_count(1)
                    expect(page.locator(f'#externalGrid [data-work-id="{AUSTEN_WORK}"]')).to_be_visible()
                    expect(page.locator(f'#externalGrid [data-work-id="{NIETZSCHE_WORK}"]')).to_have_count(0)
                    page.unroute(pattern, hold)

                stale_response("local")
                stale_response("world")
                checks.append("delayed old local and world responses cannot replace the newer query or mislabel external results")

                visit("/explore/?source=local")
                old = normal.request.get(base + "/explore/?source=local&q=Fahrenheit&partial=1")
                assert old.status == 200
                delayed = []
                def delayed_local(route):
                    params = parse_qs(urlsplit(route.request.url).query)
                    if params.get("source") == ["local"] and params.get("q") == ["Fahrenheit"] and params.get("partial") == ["1"]:
                        delayed.append(route)
                    else:
                        route.continue_()
                partial_pattern = re.compile(r"/explore/\?")
                page.route(partial_pattern, delayed_local)
                page.locator("#searchInput").fill("Fahrenheit")
                for _ in range(100):
                    if delayed:
                        break
                    page.wait_for_timeout(20)
                assert delayed
                expect(page.locator("#catalogueGrid .book-card")).to_have_count(24)
                page.locator(f'[data-book-id="{local_book.pk}"] a.book-card-main').click()
                expect(dialog.locator(".preview-title")).to_have_text("Fahrenheit 451")
                for route in delayed:
                    try:
                        route.fulfill(status=200, content_type="application/json", body=old.text())
                    except BrowserError as error:
                        assert any(word in str(error).lower() for word in ("closed", "cancel", "abort", "handled")), str(error)
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                page.wait_for_timeout(160)
                expect(dialog).not_to_be_visible()
                assert page.evaluate("!history.state?.folioPreview")
                expect(page.locator("#catalogueGrid .book-card")).to_have_count(24)
                page.unroute(partial_pattern, delayed_local)
                page.go_back()
                expect(dialog).not_to_be_visible()
                assert page.evaluate("!history.state?.folioPreview")
                checks.append("opening a local preview cancels an in-flight live-filter response; one close and subsequent Back cannot reopen the modal")

                visit("/explore/?source=local")
                start = len(network)
                page.locator("#searchInput").focus()
                # Select at the first suggestion paint to exercise the window
                # between the suggestion delay and the local live-filter delay.
                selected_at = page.evaluate("""() => new Promise(resolve => {
                  const input=document.querySelector('#searchInput'), list=document.querySelector('#searchSuggestions'), start=performance.now();
                  const observer=new MutationObserver(() => {
                    if (list.hidden || !list.querySelector('[role=option]')) return;
                    observer.disconnect();
                    input.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true,cancelable:true}));
                    input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));
                    resolve(performance.now()-start);
                  });
                  observer.observe(list,{attributes:true,childList:true,subtree:true});
                  input.value='Fahrenheit'; input.dispatchEvent(new Event('input',{bubbles:true}));
                })""")
                expect(dialog.locator(".preview-title")).to_have_text("Fahrenheit 451")
                page.wait_for_timeout(340)
                local_partials = [url for url in network[start:] if parse_qs(urlsplit(url).query).get("source") == ["local"] and parse_qs(urlsplit(url).query).get("partial") == ["1"]]
                assert not local_partials, local_partials
                report["early_suggestion_selection_ms"] = round(selected_at, 1)
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                checks.append("selecting an available local suggestion cancels the pending live-filter timer before it sends a catalogue request")

                visit("/explore/")
                submit(NIETZSCHE)
                expect(page.locator("#externalGrid .book-card")).to_have_count(2)
                submit(AUSTEN)
                expect(page.locator("#externalGrid .book-card")).to_have_count(1)
                page.go_back()
                expect(page.locator("#searchInput")).to_have_value(NIETZSCHE)
                expect(page.locator("#externalGrid .book-card")).to_have_count(2)
                opener = page.locator(f'[data-work-id="{NIETZSCHE_WORK}"] a.book-card-main')
                opener.click()
                expect(dialog).to_be_visible()
                page.go_back()
                expect(dialog).not_to_be_visible()
                expect(opener).to_be_focused()
                expect(page.locator("#searchInput")).to_have_value(NIETZSCHE)
                page.locator('[data-search-scope="local"]').click()
                expect(page.locator('[data-search-scope="local"]')).to_have_attribute("aria-current", "page")
                page.go_back()
                expect(page.locator('[data-search-scope="all"]')).to_have_attribute("aria-current", "page")
                expect(page.locator("#searchInput")).to_have_value(NIETZSCHE)
                expect(page.locator("#externalGrid .book-card")).to_have_count(2)
                checks.append("browser Back restores query and scope; modal Back restores the same results and opener focus")

                page.evaluate("window.__folioQaAnimations = []")
                page.locator(f'[data-work-id="{NIETZSCHE_WORK}"] a.book-card-main').click()
                expect(dialog).to_be_visible()
                page.wait_for_function("window.__folioQaAnimations.some(item => item.duration > 0)")
                report["normal_motion_calls"] = page.evaluate("window.__folioQaAnimations")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                page.locator("#themeToggle").click()
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                assert page.evaluate("localStorage.getItem('folio-theme')") == "light"
                page.reload(wait_until="networkidle")
                expect(page.locator("html")).to_have_attribute("data-theme", "light")
                checks.append("real preview interaction invokes finite Web Animations; dark default and explicit light preference persist across reload")

                selectors = [".catalogue-heading h1", ".catalogue-heading p", ".scope-tab", ".filter-submit", ".result-section-title", ".book-card h3", ".book-card p", ".card-primary", "#searchInput", ".empty-state h3", ".empty-state p", ".footer-brand", ".footer-brand span", ".footer nav a", ".demo-banner"]
                for theme in ("light", "dark"):
                    if page.locator("html").get_attribute("data-theme") != theme:
                        page.locator("#themeToggle").click()
                    page.wait_for_function("!document.documentElement.classList.contains('theme-changing')")
                    samples = page.evaluate(CONTRAST_SAMPLES, selectors)
                    assert samples, theme
                    report["contrast_samples"].append({"theme": theme, "samples": samples})
                    poor = [item for item in samples if item["ratio"] + .05 < item["threshold"]]
                    assert not poor, (theme, poor)
                    page.locator("#searchInput").focus()
                    page.keyboard.press("Tab")
                    focus = page.evaluate("""() => {const e=document.activeElement,s=getComputedStyle(e);return {tag:e.tagName,outline:s.outlineStyle,width:parseFloat(s.outlineWidth),shadow:s.boxShadow};}""")
                    assert focus["width"] > 0 and focus["outline"] != "none" or focus["shadow"] != "none", focus
                    shot("unified-nietzsche-" + theme + ".png")
                checks.append("sampled normal/large text meets 4.5:1 / 3:1 contrast in both themes and keyboard focus has a visible indicator")

                for width in (320, 390, 768, 1440):
                    page.set_viewport_size({"width": width, "height": 900})
                    for path in ("/", "/explore/?source=all&q=" + quote(NIETZSCHE), "/explore/?source=local&q=" + quote(NIETZSCHE)):
                        visit(path)
                    if width == 390:
                        visit("/explore/?source=all&q=" + quote(NIETZSCHE))
                        shot("unified-nietzsche-mobile.png")
                checks.append("homepage, combined results and empty-local continuation fit 320/390/768/1440px without horizontal overflow")

                reduced = context()
                reduced_page = reduced.new_page()
                reduced_page.emulate_media(reduced_motion="reduce")
                reduced_page.goto(base + "/explore/?source=local", wait_until="networkidle")
                reduced_page.locator(f'[data-book-id="{local_book.pk}"] a.book-card-main').click()
                expect(reduced_page.locator("#bookPreview .preview-title")).to_have_text("Fahrenheit 451")
                reduced_page.keyboard.press("Escape")
                expect(reduced_page.locator("#bookPreview")).not_to_be_visible()
                report["reduced_motion_calls"] = reduced_page.evaluate("window.__folioQaAnimations")
                assert not [item for item in report["reduced_motion_calls"] if item["duration"] > 0], report["reduced_motion_calls"]
                checks.append("prefers-reduced-motion keeps the preview usable while bypassing nonzero Web Animations")

                member_context = context()
                member_page = member_context.new_page()
                failure_target = member_page
                member_page.goto(base + "/login/", wait_until="networkidle")
                member_page.locator('[name="username"]').fill(reader.username)
                member_page.locator('[name="password"]').fill(PASSWORD)
                member_page.locator('form button[data-pending]').click()
                expect(member_page).to_have_url(base + "/")
                member_page.goto(base + "/account/?tab=saved", wait_until="networkidle")
                expect(member_page.locator('[data-saved-item]')).to_have_count(2)
                expect(member_page.locator('[data-saved-count]')).to_have_text("2")
                for index, book_path in enumerate((f"/book/{local_book.pk}/", f"/discover/books/{NIETZSCHE_WORK}/")):
                    row = member_page.locator(f'[data-saved-item]:has(a.row-book[href="{book_path}"])')
                    row.locator("a.row-book").click()
                    saved_dialog = member_page.locator("#bookPreview")
                    save_button = saved_dialog.locator('form[data-async-action="save"] button')
                    expect(save_button).to_have_attribute("aria-pressed", "true")
                    save_button.click()
                    expect(row).to_have_count(0)
                    expect(save_button).to_have_attribute("aria-pressed", "false")
                    expect(member_page.locator('[data-saved-count]')).to_have_text(str(1-index))
                    save_button.click()
                    expect(save_button).to_have_attribute("aria-pressed", "true")
                    expect(row).to_have_count(1)
                    expect(member_page.locator('[data-saved-count]')).to_have_text(str(2-index))
                    restored_count = worker.submit(lambda: SavedBook.objects.filter(member=reader).count() + ExternalSavedBook.objects.filter(member=reader).count()).result()
                    assert restored_count == 2-index
                    member_page.keyboard.press("Escape")
                    expect(saved_dialog).not_to_be_visible()
                    expect(row.locator("a.row-book")).to_be_focused()
                    row.locator("a.row-book").click()
                    expect(save_button).to_have_attribute("aria-pressed", "true")
                    save_button.click()
                    expect(row).to_have_count(0)
                    expect(member_page.locator('[data-saved-count]')).to_have_text(str(1-index))
                    member_page.keyboard.press("Escape")
                    expect(saved_dialog).not_to_be_visible()
                    expect(member_page.locator('.library-nav [aria-current="page"]')).to_be_focused()
                    expect(member_page.locator('[data-saved-item]')).to_have_count(1-index)
                member_page.reload(wait_until="networkidle")
                expect(member_page.locator('[data-saved-item]')).to_have_count(0)
                expect(member_page.locator('[data-saved-count]')).to_have_text("0")
                saved_records = worker.submit(lambda: (SavedBook.objects.filter(member=reader).count(), ExternalSavedBook.objects.filter(member=reader).count())).result()
                assert saved_records == (0, 0), saved_records
                checks.append("local/external saved previews remove and restore underlying rows on unsave/undo with one count change; final removal persists and focuses active navigation")

                stock = worker.submit(lambda: (Book.objects.count(), BookCopy.objects.count())).result()
                assert stock == baseline_stock, (stock, baseline_stock)
                assert not report["javascript_errors"], report["javascript_errors"]
                assert not report["blocked_external_requests"], report["blocked_external_requests"]
                report["stock_unchanged"] = True
                report["result"] = "PASS"
                browser.close()
        except Exception as error:
            report["result"] = "FAIL"
            report["failure"] = str(error)
            if failure_target:
                try:
                    report["failure_state"] = failure_target.evaluate("""() => ({url:location.href, activeTag:document.activeElement?.tagName, activeId:document.activeElement?.id, activeText:document.activeElement?.textContent?.trim().slice(0,120), previewOpen:document.querySelector('#bookPreview')?.open, historyPreview:Boolean(history.state?.folioPreview)})""")
                except Exception:
                    pass
            if args.screenshots and failure_target:
                try:
                    failure_target.screenshot(path=str(args.screenshots / "experience-failure.png"), full_page=True)
                except Exception:
                    pass
            server_output.flush()
            server_output.seek(0)
            print(server_output.read()[-7000:], file=sys.stderr)
            raise
        finally:
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            if worker:
                worker.submit(connections.close_all).result()
                worker.shutdown(wait=True)
            if server:
                server.terminate()
                server.wait(timeout=15)
            server_output.close()
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
