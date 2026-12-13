"""Capture Folio 5.0's real pages and compositor frames in isolated fixtures.

This browser regression script never enables discovery HTTP or real email.
A passing machine report still requires direct image review. Set
FOLIO_BROWSER_EXECUTABLE only when using an existing Chromium installation.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TRACE_SCRIPT = """() => {
  const feature = document.querySelector('.desk-feature');
  const books = Array.from(feature.querySelectorAll('.desk-book'));
  const sample = () => ({
    time: performance.now(),
    active: books.findIndex(book => book.classList.contains('is-active')),
    caption: feature.querySelector('[data-desk-caption]:not([hidden])')?.textContent.trim(),
    books: books.map(book => {
      const box=book.getBoundingClientRect(), style=getComputedStyle(book);
      return {transform:style.transform,opacity:style.opacity,x:box.x,y:box.y,width:box.width,height:box.height};
    })
  });
  window.__folioQaMotionTrace = {running:true, samples:[sample()]};
  function tick() {
    if (!window.__folioQaMotionTrace.running) return;
    window.__folioQaMotionTrace.samples.push(sample());
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
}"""


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def settled(page, selector="body"):
    page.evaluate("""async selector => {
      await document.fonts.ready;
      const root=document.querySelector(selector);
      const deadline=performance.now()+2200;
      let quiet=0;
      while (performance.now()<deadline && quiet<2) {
        await new Promise(requestAnimationFrame);
        const finite=root?.getAnimations({subtree:true}).filter(a => (a.playState==='running'||a.pending)&&Number.isFinite(a.effect?.getComputedTiming().endTime)) || [];
        if (!finite.length) { quiet++; continue; }
        quiet=0;
        await Promise.race([Promise.allSettled(finite.map(a=>a.finished)),new Promise(r=>setTimeout(r,Math.max(0,deadline-performance.now())))]);
      }
    }""", selector)


def active_index(page):
    return page.locator(".desk-feature").evaluate("node => Array.from(node.querySelectorAll('.desk-book')).findIndex(book => book.classList.contains('is-active'))")


def capture_page(page, path, name, base, artifacts, report, status=200):
    response = page.goto(base + path, wait_until="networkidle")
    if response.status != status:
        raise AssertionError((name, "HTTP status", response.status))
    settled(page)
    geometry = page.evaluate("""() => ({
      width:innerWidth,height:innerHeight,documentWidth:document.documentElement.scrollWidth,
      overflow:Array.from(document.body.querySelectorAll('*')).filter(n=>{const r=n.getBoundingClientRect(),s=getComputedStyle(n);return r.width>0&&s.visibility!=='hidden'&&s.position!=='fixed'&&(r.left < -2||r.right>innerWidth+2)}).slice(0,10).map(n=>({tag:n.tagName,classes:String(n.className),width:n.getBoundingClientRect().width})),
      brokenImages:Array.from(document.images).filter(n=>n.complete&&n.naturalWidth===0&&!n.hidden).map(n=>n.getAttribute('src'))
    })""")
    viewport = artifacts / (name + ".png")
    full = artifacts / (name + "-full.png")
    page.screenshot(path=str(viewport), full_page=False, animations="allow")
    page.screenshot(path=str(full), full_page=True, animations="allow")
    report["screens"].append({"name": name, "path": path, "status": response.status, "viewport_image": str(viewport), "full_image": str(full), **geometry})
    if geometry["documentWidth"] > geometry["width"] + 1:
        raise AssertionError((name, "horizontal overflow", geometry))
    if geometry["brokenImages"]:
        raise AssertionError((name, "broken images", geometry["brokenImages"]))


def capture_hero_motion(page, context, name, artifacts, report):
    feature = page.locator(".desk-feature")
    if feature.locator(".desk-book").count() != 3:
        raise AssertionError("The hero must contain three real book elements")
    selector = feature.locator('[data-desk-select="0"]')
    if active_index(page) != 0:
        selector.click()
    settled(page, ".desk-feature")
    if active_index(page) != 0:
        raise AssertionError("Hero selector0 did not activate its book")
    original_caption = feature.locator("[data-desk-caption]:not([hidden])").inner_text()
    motion_dir = artifacts / (name + "-frames")
    motion_dir.mkdir(exist_ok=True)
    start = motion_dir / "start.png"
    page.screenshot(path=str(start), full_page=False, animations="allow")

    frames = []
    cdp = context.new_cdp_session(page)
    def on_frame(event):
        if len(frames) < 90:
            frames.append({"data": event["data"], "metadata": event.get("metadata", {}), "received": time.monotonic()})
        cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
    cdp.on("Page.screencastFrame", on_frame)
    cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": page.viewport_size["width"], "maxHeight": page.viewport_size["height"], "everyNthFrame": 1})
    page.wait_for_timeout(60)
    page.evaluate(TRACE_SCRIPT)
    clicked = time.monotonic()
    feature.locator('[data-desk-select="1"]').click()
    page.wait_for_timeout(1150)
    samples = page.evaluate("() => {window.__folioQaMotionTrace.running=false;return window.__folioQaMotionTrace.samples}")
    cdp.send("Page.stopScreencast")
    cdp.detach()
    settled(page, ".desk-feature")
    if active_index(page) != 1:
        raise AssertionError("Hero selector1 did not remain selected")
    changed_caption = feature.locator("[data-desk-caption]:not([hidden])").inner_text()
    if changed_caption == original_caption:
        raise AssertionError("Hero caption did not change with its selected book")

    unique = []
    seen = set()
    for frame in frames:
        raw = base64.b64decode(frame.pop("data"))
        digest = hashlib.sha256(raw).hexdigest()
        frame["sha256"] = digest
        frame["relative_seconds"] = round(frame["received"] - clicked, 4)
        if digest not in seen:
            seen.add(digest)
            frame_path = motion_dir / f"frame-{len(unique):03d}.jpg"
            frame_path.write_bytes(raw)
            frame["path"] = str(frame_path)
            unique.append(frame)
    matrices = {tuple(item["transform"] for item in sample["books"]) for sample in samples}
    if len(unique) < 3 or len(matrices) < 3:
        raise AssertionError((name, "No visible intermediate hero motion", len(unique), len(matrices)))
    middle = min(unique, key=lambda frame: abs(frame["relative_seconds"] - .35))["path"]
    end = motion_dir / "end.png"
    page.screenshot(path=str(end), full_page=False, animations="allow")

    video = None
    if shutil.which("ffmpeg") and len(unique) > 2:
        concat = motion_dir / "frames.txt"
        lines = []
        for index, frame in enumerate(unique):
            lines.append(f"file '{Path(frame['path']).name}'")
            if index + 1 < len(unique):
                duration = max(.01, min(.3, unique[index + 1]["received"] - frame["received"]))
                lines.append(f"duration {duration:.5f}")
        lines += [f"file '{Path(unique[-1]['path']).name}'"]
        concat.write_text("\n".join(lines) + "\n")
        target = motion_dir / "hero-selection.mp4"
        result = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-fps_mode", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(target)], check=False, capture_output=True, text=True, timeout=30)
        if result.returncode == 0:
            video = str(target)
        else:
            report["notes"].append("Video encoding unavailable: " + result.stderr[-300:])

    pressed = feature.locator('[data-desk-select="2"]')
    if pressed.evaluate("node=>node.tagName") != "BUTTON":
        raise AssertionError("Book selection must have native keyboard semantics")
    pressed.focus()
    page.keyboard.press("Enter")
    page.wait_for_function("Array.from(document.querySelectorAll('.desk-feature .desk-book')).findIndex(n=>n.classList.contains('is-active'))===2")
    feature.locator('[data-desk-step="1"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_function("Array.from(document.querySelectorAll('.desk-feature .desk-book')).findIndex(n=>n.classList.contains('is-active'))===0")
    feature.locator('[data-desk-step="-1"]').focus()
    page.keyboard.press("Space")
    page.wait_for_function("Array.from(document.querySelectorAll('.desk-feature .desk-book')).findIndex(n=>n.classList.contains('is-active'))===2")
    settled(page, ".desk-feature")
    active_cover = feature.locator('.desk-book.is-active')
    if active_cover.get_attribute("aria-haspopup") != "dialog":
        raise AssertionError("The selected cover must announce its preview action")
    active_cover.click()
    dialog = page.locator("#bookPreview")
    dialog.locator(".preview-title").wait_for(state="visible")
    settled(page, "#bookPreview")
    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden")
    if not active_cover.evaluate("node=>node===document.activeElement"):
        raise AssertionError("Closing the hero preview did not restore active-cover focus")
    report["motions"].append({"name": name, "basis": "Unmodified browser compositor frames plus requestAnimationFrame geometry; no animation-call spy or synthetic interpolation.", "start": str(start), "middle": middle, "end": str(end), "video": video, "unique_compositor_frames": len(unique), "unique_transform_samples": len(matrices), "frames": unique, "trace": samples, "caption_before": original_caption, "caption_after": changed_caption, "keyboard_selection_and_wrap": True, "active_cover_preview_and_focus": True})


def functional_groups(project, artifacts, env):
    expected = {"browser_smoke.py": 13, "browser_discovery.py": 9, "browser_experience.py": 13}
    def run(item):
        script, minimum = item
        log = artifacts / (script.removesuffix(".py") + ".log")
        screenshots = artifacts / script.removesuffix(".py")
        command = [sys.executable, str(project / "scripts" / script), "--screenshots", str(screenshots)]
        if script != "browser_smoke.py":
            command += ["--report", str(artifacts / (script.removesuffix(".py") + ".json"))]
        started = time.monotonic()
        with log.open("w") as stream:
            result = subprocess.run(command, check=False, cwd=project, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=600)
        data = {}
        if result.returncode == 0:
            text = log.read_text()
            data = json.loads(text[text.index("{"):])
        count = len(data.get("checks", []))
        return {"script": script, "exit_code": result.returncode, "groups": count, "expected_minimum": minimum, "passed": result.returncode == 0 and data.get("result") == "PASS" and count >= minimum, "seconds": round(time.monotonic() - started, 2), "log": str(log), "script_sha256": hashlib.sha256((project / "scripts" / script).read_bytes()).hexdigest()}
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(run, expected.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, help="Capture directory; defaults to a new temporary directory.")
    parser.add_argument("--functional", action="store_true", help="Also run the 35 existing functional browser groups.")
    args = parser.parse_args()
    project = PROJECT_ROOT
    artifacts = args.artifacts.resolve() if args.artifacts else Path(tempfile.mkdtemp(prefix="folio-design-artifacts-"))
    if not (project / "manage.py").exists():
        parser.error("Project is not ready: " + str(project))
    artifacts.mkdir(parents=True, exist_ok=True)
    report = {"basis": "Isolated real Django and Chromium; sample physical books and reader activity; external discovery disabled.", "screens": [], "motions": [], "checks": [], "notes": [], "page_errors": [], "blocked_external_requests": [], "visual_review": "Pending direct review of the captured images; machine checks do not approve the design."}
    server = None
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="folio50-visual-") as temporary:
            work = Path(temporary)
            password = secrets.token_urlsafe(22)
            os.environ.update({"DJANGO_SETTINGS_MODULE": "library.settings", "DJANGO_DEBUG": "True", "DEMO_MODE": "True", "DB_NAME": "", "DB_SQLITE_PATH": str(work / "visual.sqlite3"), "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost,testserver", "DJANGO_SECRET_KEY": secrets.token_urlsafe(64), "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend", "EMAIL_HOST": "", "DISCOVERY_ENABLED": "False", "HEALTH_REQUIRE_SCHEMA": "True", "HEALTH_REQUIRE_SCHEDULER": "False", "REQUIRE_VERIFIED_MEMBERSHIP": "False", "FOLIO_DEMO_PASSWORD": password})
            sys.path.insert(0, str(project))
            os.chdir(project)
            import django
            django.setup()
            from core.models import Book
            from django.core.management import call_command
            from playwright.sync_api import expect, sync_playwright
            output = io.StringIO()
            call_command("migrate", interactive=False, stdout=output)
            call_command("seed_demo", stdout=output)
            call_command("demo_accounts", with_activity=True, stdout=output)
            book = Book.objects.get(title="Fahrenheit 451")
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            os.environ["PUBLIC_BASE_URL"] = base
            executable = os.environ.get("FOLIO_BROWSER_EXECUTABLE", "")
            if executable:
                os.environ["FOLIO_BROWSER_EXECUTABLE"] = executable
            env = os.environ.copy()
            with (artifacts / "server.log").open("w") as stream:
                server = subprocess.Popen([sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"], cwd=project, env=env, stdout=stream, stderr=subprocess.STDOUT)
                for _ in range(100):
                    try:
                        with urllib.request.urlopen(base + "/health/live/", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        if server.poll() is not None:
                            raise RuntimeError("Django exited; see server.log")
                        time.sleep(.1)
                else:
                    raise RuntimeError("Django startup timeout")

                with sync_playwright() as playwright:
                    options = {"headless": True}
                    if executable:
                        options["executable_path"] = executable
                    if os.name != "nt":
                        options["args"] = ["--no-sandbox"]
                    browser = playwright.chromium.launch(**options)
                    def context(width, height, **extra):
                        ctx = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="no-preference", **extra)
                        def local_only(route):
                            if route.request.url.startswith(base + "/"):
                                route.continue_()
                            else:
                                report["blocked_external_requests"].append(route.request.url.split("?", 1)[0])
                                route.abort()
                        ctx.route("**/*", local_only)
                        ctx.on("page", lambda opened: opened.on("pageerror", lambda error: report["page_errors"].append(str(error))))
                        return ctx

                    for name, width, height in (("desktop", 1440, 1000), ("mobile", 390, 844)):
                        ctx = context(width, height, is_mobile=width == 390, has_touch=width == 390)
                        page = ctx.new_page()
                        capture_page(page, "/", "home-" + name, base, artifacts, report)
                        expect(page.locator(".desk-hero")).to_be_visible()
                        capture_hero_motion(page, ctx, "hero-" + name, artifacts, report)
                        capture_page(page, "/explore/", "catalogue-" + name, base, artifacts, report)
                        if "list-view" not in (page.locator("#catalogueGrid").get_attribute("class") or ""):
                            raise AssertionError("Catalogue did not open in its default list layout")
                        capture_page(page, f"/book/{book.pk}/", "book-" + name, base, artifacts, report)
                        page.goto(base + "/login/", wait_until="networkidle")
                        page.locator('[name="username"]').fill("reader@folio.test")
                        page.locator('[name="password"]').fill(password)
                        page.locator('form button[data-pending]').click()
                        expect(page).to_have_url(base + "/")
                        capture_page(page, "/account/", "account-" + name, base, artifacts, report)
                        page.goto(base + "/explore/?source=local", wait_until="networkidle")
                        trigger = page.locator(f'[data-book-id="{book.pk}"] a.book-card-main')
                        trigger.click()
                        dialog = page.locator("#bookPreview")
                        expect(dialog.locator(".preview-title")).to_have_text("Fahrenheit 451")
                        settled(page, "#bookPreview")
                        expect(dialog.locator("[data-cover-ghost]")).to_have_count(0)
                        if float(dialog.locator(".preview-jacket img").evaluate("node=>getComputedStyle(node).opacity")) < .99:
                            raise AssertionError((name, "Preview cover remained hidden after motion"))
                        box = dialog.bounding_box()
                        if not box or box["width"] > width + 1 or box["height"] > height + 1 or box["x"] < -1 or box["y"] < -1:
                            raise AssertionError((name, "Preview outside viewport", box))
                        preview = artifacts / ("preview-" + name + ".png")
                        page.screenshot(path=str(preview), full_page=False, animations="allow")
                        report["screens"].append({"name": "preview-" + name, "viewport_image": str(preview), "width": width, "height": height, "dialog_box": box})
                        page.keyboard.press("Escape")
                        expect(dialog).not_to_be_visible()
                        expect(trigger).to_be_focused()
                        ctx.close()

                    narrow = context(320, 900, is_mobile=True, has_touch=True)
                    page = narrow.new_page()
                    capture_page(page, "/", "home-narrow", base, artifacts, report)
                    narrow_states = []
                    for index in range(3):
                        if active_index(page) != index:
                            page.locator(f'.desk-feature [data-desk-select="{index}"]').click()
                        settled(page, ".desk-feature")
                        geometry = page.locator(".desk-stage").evaluate("""node => ({
                          width:innerWidth,documentWidth:document.documentElement.scrollWidth,
                          books:Array.from(node.querySelectorAll('.desk-book,.desk-volume,.desk-cover,.desk-pages')).map(book=>{
                            const box=book.getBoundingClientRect();
                            return {classes:book.className,left:box.left,right:box.right,width:box.width};
                          })
                        })""")
                        if geometry["documentWidth"] > 321 or any(item["left"] < -1 or item["right"] > 321 for item in geometry["books"]):
                            raise AssertionError(("Narrow hero selection overflows", index, geometry))
                        shot = artifacts / f"hero-narrow-selection-{index}.png"
                        page.screenshot(path=str(shot), animations="allow")
                        narrow_states.append({"selected": index, "image": str(shot), **geometry})
                    report["narrow_scene"] = narrow_states
                    report["checks"].append("All three hero selection positions keep the actual books and page geometry inside a 320px viewport.")
                    narrow.close()

                    reduced = context(1440, 1000)
                    page = reduced.new_page()
                    page.emulate_media(reduced_motion="reduce")
                    capture_page(page, "/", "home-reduced-motion", base, artifacts, report)
                    page.locator('.desk-feature [data-desk-select="1"]').click()
                    page.wait_for_timeout(80)
                    if active_index(page) != 1:
                        raise AssertionError("Reduced-motion hero selection is not usable")
                    running = page.locator(".desk-feature").evaluate("node => node.getAnimations({subtree:true}).filter(a=>a.playState==='running'&&a.effect?.getComputedTiming().duration>1).map(a=>({type:a.constructor.name,duration:a.effect.getComputedTiming().duration}))")
                    if running:
                        raise AssertionError(("Reduced motion still animates the hero", running))
                    reduced_image = artifacts / "hero-reduced-selected.png"
                    page.screenshot(path=str(reduced_image), full_page=False, animations="allow")
                    report["checks"].append("Actual three-book selection, captions, native keyboard prev/next wrap, desktop/touch motion and reduced-motion selection are verified.")
                    report["checks"].append("Home/catalogue/book/account and preview screenshots captured at 1440 and 390 with local covers and meaningful reader activity.")
                    report["reduced_motion_selected_image"] = str(reduced_image)
                    toggle = page.locator("#navToggle")
                    navigation = page.locator("#siteNav")
                    navigation_states = []
                    for width in (880, 900):
                        page.set_viewport_size({"width": width, "height": 1000})
                        expect(toggle).to_be_visible()
                        expect(navigation).to_be_hidden()
                        toggle.click()
                        expect(navigation).to_be_visible()
                        expect(toggle).to_have_attribute("aria-expanded", "true")
                        page.keyboard.press("Escape")
                        expect(navigation).to_be_hidden()
                        expect(toggle).to_be_focused()
                        if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
                            raise AssertionError(("Navigation boundary overflow", width))
                        navigation_states.append({"width": width, "mobile_open_close_and_focus": True})
                    toggle.click()
                    page.set_viewport_size({"width": 901, "height": 1000})
                    expect(toggle).to_be_hidden()
                    expect(navigation).to_be_visible()
                    expect(toggle).to_have_attribute("aria-expanded", "false")
                    if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
                        raise AssertionError(("Navigation boundary overflow", 901))
                    navigation_states.append({"width": 901, "desktop_visible_mobile_state_reset": True})
                    page.set_viewport_size({"width": 900, "height": 1000})
                    expect(navigation).to_be_hidden()
                    report["navigation_breakpoints"] = navigation_states
                    report["checks"].append("Navigation opens/closes with Escape and focus at 880/900px; crossing 901px exposes desktop navigation and resets mobile state.")
                    browser.close()
                if report["page_errors"] or report["blocked_external_requests"]:
                    raise AssertionError((report["page_errors"], report["blocked_external_requests"]))
                server.terminate()
                server.wait(timeout=15)
                server = None
            if args.functional:
                report["functional"] = functional_groups(project, artifacts, env)
                if not all(result["passed"] for result in report["functional"]):
                    raise AssertionError("At least one existing browser group failed; inspect functional logs")
            report["machine_result"] = "PASS"
    except Exception:  # noqa: BLE001 - Preserve any gate failure in the review artifact.
        report["machine_result"] = "FAIL"
        report["failure"] = traceback.format_exc()
    finally:
        if server and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        report["seconds"] = round(time.monotonic() - started, 2)
        write_json(artifacts / "report.json", report)
    print(json.dumps({"machine_result": report["machine_result"], "screens": len(report["screens"]), "motion_sequences": len(report["motions"]), "seconds": report["seconds"], "report": str(artifacts / "report.json"), "failure": report.get("failure")}, indent=2))
    return 0 if report["machine_result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
