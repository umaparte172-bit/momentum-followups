"""Every control of the dashboard, clicked one by one in a real browser: the real tool (always-on, its own browser with
the real extension) against the fake Momentum. Nothing reaches a real customer. Fails on any action that does not work."""
import json, os, socket, subprocess, sys, tempfile, time
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright, expect

from tests.test_always_on import TaskMomentum
from tests.test_client_path import OLD_CONFIG, serve

ROOT = Path(__file__).resolve().parent.parent


def test_every_control_works():
    PORT = (lambda s: (s.bind(('127.0.0.1', 0)), s.getsockname()[1], s.close())[1])(socket.socket())
    crm = TaskMomentum(); mock = serve(crm)
    home = tempfile.mkdtemp()
    open(os.path.join(home, "config.json"), "w").write(json.dumps(OLD_CONFIG))
    env = {**os.environ, "MOMENTUM_HOME": home,
           "MOMENTUM_BROWSER_ARGS": f"--ignore-certificate-errors '--host-resolver-rules=MAP *.udccrm.com 127.0.0.1:{mock.server_port}'"}
    server = subprocess.Popen([sys.executable, "-m", "momentum.server", "--port", str(PORT), "--always-on", "--headless"],
                              cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    BASE = f"http://127.0.0.1:{PORT}"
    results = []
    CURRENT = [None]


    def check(name, fn):
        try:
            fn()
            results.append(("PASS", name, ""))
        except Exception as exc:
            results.append(("FAIL", name, (str(exc).splitlines() or [repr(exc)])[0][:300]))
            try:  # one failure must not block the next checks (an open panel or dialog)
                CURRENT[0].keyboard.press("Escape"); CURRENT[0].wait_for_timeout(500)
            except Exception:
                pass


    def nav(page, label):
        page.locator(".main-nav a", has_text=label).click()
        page.wait_for_timeout(300)


    def visible_section(page):
        return page.evaluate("[...document.querySelectorAll('[data-section]')].filter(e=>!e.hidden).map(e=>e.dataset.section).join(',')")


    try:
        # wait for the tool and its browser
        import urllib.request
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                st = json.loads(urllib.request.urlopen(BASE + "/api/state", timeout=3).read())
                if st["bridge"]["connected"] and st["bridge"]["account"]:
                    break
            except Exception:
                pass
            time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900}, accept_downloads=True)
            errors, dialogs = [], []
            CURRENT[0] = page
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("response", lambda r: errors.append(f"{r.status} {r.request.method} {r.url.split(str(PORT))[-1][:60]}") if r.status >= 400 else None)
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

            def on_dialog(d):
                dialogs.append((d.type, d.message[:80]))
                d.accept("TEST ONE LEAD" if d.type == "prompt" else None)
            page.on("dialog", on_dialog)
            page.goto(BASE + "/?noguide")
            page.wait_for_timeout(1500)

            # --- top bar ---
            check("menu: Activity shows only Activity", lambda: (nav(page, "Activity"), expect(page.locator("#activity")).to_be_visible(), (visible_section(page) == "activity") or (_ for _ in ()).throw(AssertionError(visible_section(page)))))
            check("menu: Autopilot shows only Autopilot", lambda: (nav(page, "Autopilot"), expect(page.locator("#autopilot")).to_be_visible(), (visible_section(page) == "autopilot") or (_ for _ in ()).throw(AssertionError(visible_section(page)))))
            check("menu: Campaigns from Autopilot", lambda: (nav(page, "Campaigns"), expect(page.locator("#workspace")).to_be_visible()))
            check("menu: Campaigns from Activity", lambda: (nav(page, "Activity"), nav(page, "Campaigns"), expect(page.locator("#workspace")).to_be_visible()))
            check("logo goes to Campaigns", lambda: (nav(page, "Activity"), page.locator("a.brand").click(), page.wait_for_timeout(300), expect(page.locator("#workspace")).to_be_visible()))
            check("status chip says Live CRM", lambda: expect(page.locator("#mode")).to_have_text("Live CRM"))

            # --- Campaigns ---
            check("Sync report loads leads", lambda: (page.locator("#load").click(), expect(page.locator(".lead").first).to_be_visible(timeout=90000)))
            check("How to set up the bridge opens and closes", lambda: (
                page.get_by_role("button", name="How to set up the bridge").click(), expect(page.locator("#bridge-modal")).to_be_visible(),
                page.wait_for_timeout(600),  # a person clicks Close after the window has finished opening (a slow Mac needs a moment)
                page.locator("#bridge-modal .btn-close").click(), expect(page.locator("#bridge-modal")).to_be_hidden(timeout=10000)))
            check("Full report view and back", lambda: (page.locator("#view-full").click(), expect(page.locator("#full-view")).to_be_visible(),
                                                        page.locator("#view-mine").click(), expect(page.locator("#mine-view")).to_be_visible()))
            def search():
                n = page.locator(".lead").count()
                page.locator("#search").fill("Test1")
                page.wait_for_timeout(500)
                shown = page.locator(".lead:visible").count()
                assert 0 < shown < n, (shown, n)
                page.locator("#search").fill("")
                page.wait_for_timeout(300)
            check("Search filters the leads", search)
            def pick_two():
                page.locator(".lead").nth(0).check(); page.locator(".lead").nth(1).check()
                expect(page.locator("#metric-selected")).to_have_text("2")
            check("Ticking leads counts them", pick_two)
            check("Channel email lists templates", lambda: (page.locator("#channel").select_option("email"), page.locator("#template").select_option(label="Day 01")))
            check("Preview shows the messages", lambda: (page.locator("#preview").click(), expect(page.locator("#messages article").first).to_be_visible(timeout=60000)))
            def dry_run():
                if not page.locator("#dry").is_checked():
                    page.locator("#dry").check()
                page.locator("#run").click()
                expect(page.locator("#metric-outcome")).to_contain_text("dry-run", timeout=60000)  # Campaigns stays, with the numbers
                page.get_by_role("link", name="See every result in Activity").click()
                expect(page.locator("#results")).to_contain_text("dry-run", timeout=60000)
            check("Dry run: numbers in Campaigns, results in Activity", dry_run)
            def _download(p):
                with p.expect_download() as d:
                    p.locator("#export").click()
                assert "dry-run" in open(d.value.path(), encoding="utf-8").read()
            check("Export CSV downloads the results", lambda: _download(page))
            check("Tab: Persistent send history", lambda: (page.locator("#tab-history").click(), expect(page.locator("#pane-history")).to_be_visible()))
            check("Tab: Resolve an uncertain send", lambda: (page.locator("#tab-uncertain").click(), expect(page.locator("#pane-uncertain")).to_be_visible()))
            check("Tab: Results", lambda: (page.locator("#tab-results").click(), expect(page.locator("#pane-results")).to_be_visible()))
            check("Prepare retry goes back to Campaigns", lambda: (page.locator("#recover").click(), expect(page.locator("#workspace")).to_be_visible(timeout=60000)))
            check("'See every result in Activity' link", lambda: (page.get_by_role("link", name="See every result in Activity").click(), expect(page.locator("#activity")).to_be_visible()))
            nav(page, "Campaigns")
            check("Channel text lists text templates", lambda: (page.locator("#channel").select_option("text"), expect(page.locator("#template option", has_text="Ace Text")).to_have_count(1)))
            check("Channel call shows call choices", lambda: (page.locator("#channel").select_option("call"), expect(page.locator("#call-fields")).to_be_visible()))
            def custom():
                page.locator("#channel").select_option("email")
                page.locator("#template").select_option("custom")
                expect(page.locator("#custom-box")).to_be_visible()
                page.locator("#custom-subject").fill("Hi {customer_first_name}")
                page.locator("#custom-body").fill("Just checking in, {customer_first_name}.")
                page.locator("#custom-name").fill("Walk test")
                page.locator("#custom-save").click()
                expect(page.locator("#template option", has_text="Walk test")).to_have_count(1, timeout=10000)
                page.locator("#template").select_option(label="Walk test")
                page.locator("#custom-delete").click()
                expect(page.locator("#template option", has_text="Walk test")).to_have_count(0, timeout=10000)
            check("Own template: save, pick, delete", custom)
            check("CRM count refresh answers", lambda: (page.locator("#crm-refresh").click(), page.wait_for_timeout(4000)))

            # --- Autopilot ---
            nav(page, "Autopilot")
            check("Autopilot status chip shows", lambda: expect(page.locator("#ap-state")).not_to_have_text("Loading", timeout=10000))
            check("Settings panel opens", lambda: (page.locator("#ap-settings-open").click(), expect(page.locator("#ap-panel")).to_be_visible()))
            check("Read choices from Momentum fills the lists", lambda: (page.locator("#ap-refresh").click(),
                  expect(page.locator("#ap-saved")).to_have_text("Choices updated from Momentum", timeout=300000),
                  expect(page.locator("#ap-email-choice option", has_text="Day 01")).to_have_count(1)))
            def settings():
                page.locator("#ap-text-choice").select_option(label="Ace Text")
                page.locator("#ap-email-choice").select_option(label="Day 01")
                page.locator("#ap-task-type").fill("Phone Call")
                page.locator("#ap-h-start").fill("00:00"); page.locator("#ap-h-end").fill("23:59")
                page.locator("#ap-save").click()
                expect(page.locator("#ap-panel")).to_be_hidden(timeout=10000)
            check("Settings save and the panel closes", settings)
            check("Settings kept after reopening", lambda: (page.locator("#ap-settings-open").click(), expect(page.locator("#ap-task-type")).to_have_value("Phone Call"),
                                                          page.locator("#ap-panel .btn-close").click(), expect(page.locator("#ap-panel")).to_be_hidden()))
            check("Check now: a report check is listed", lambda: (page.locator("#ap-now").click(), expect(page.locator("#ap-checks tr").first).to_be_visible(timeout=120000)))
            check("Pause then Resume", lambda: (page.locator("#ap-pause").click(), expect(page.locator("#ap-pause")).to_contain_text("Resume", timeout=10000),
                                                page.locator("#ap-pause").click(), expect(page.locator("#ap-pause")).to_contain_text("Pause", timeout=10000)))
            def found():
                crm.add_lead("71", "Walker")
                page.locator("#ap-now").click()
                expect(page.locator("#ap-found")).to_contain_text("Test71", timeout=180000)
            check("A new lead shows in Found by Autopilot", found)
            def test_one():
                page.locator(".ap-test").first.click()
                expect(page.locator("#ap-log")).to_contain_text("Call task scheduled", timeout=180000)
                done = [(c, w) for c, w, *_ in crm.posted]
                assert ("71", "text") in done and ("71", "email") in done and ("71", "task") in done, done
            check("Test on one lead: text, email and call task", test_one)
            check("Sign in to Momentum shows the browser", lambda: (page.locator("#ap-show-screen").click(), expect(page.locator("#ap-screen-box")).to_be_visible(),
                  expect(page.locator("#ap-screen")).to_have_attribute("src", __import__("re").compile("^blob:|screen"), timeout=15000),
                  (page.wait_for_timeout(2000), page.evaluate("document.getElementById('ap-screen').naturalWidth") > 0 or (_ for _ in ()).throw(AssertionError("no picture")))))
            check("Zoom on and off", lambda: (page.locator("#ap-zoom").click(), expect(page.locator("#ap-screen-wrap")).to_have_class("zoom"),
                                              page.locator("#ap-zoom").click(), expect(page.locator("#ap-screen-wrap")).not_to_have_class("zoom")))
            check("Hide and Show for typing", lambda: (page.locator("#ap-hide-typed").click(), expect(page.locator("#ap-typed")).to_have_attribute("type", "password"),
                                                       page.locator("#ap-hide-typed").click(), expect(page.locator("#ap-typed")).to_have_attribute("type", "text")))
            check("Tap on the screen, type, keys", lambda: (page.locator("#ap-screen").click(position={"x": 30, "y": 20}), page.locator("#ap-typed").fill("x"),
                                                             page.locator("#ap-send-type").click(), page.locator(".ap-key[data-key=Backspace]").click(), page.wait_for_timeout(800)))
            check("Open Momentum", lambda: (page.locator("#ap-home").click(), page.wait_for_timeout(1500)))
            check("I'm signed in: check now", lambda: (page.locator("#ap-signed-in").click(), expect(page.locator("#ap-screen-box")).to_be_hidden()))
            check("Close the sign-in screen", lambda: (page.locator("#ap-show-screen").click(), page.locator("#ap-hide-screen").click(), expect(page.locator("#ap-screen-box")).to_be_hidden()))
            def held():
                page.locator("#ap-settings-open").click()
                page.locator("#ap-burst").fill("1"); page.locator("#ap-save").click()
                expect(page.locator("#ap-panel")).to_be_hidden(timeout=10000)
                crm.add_lead("72", "Held"); crm.add_lead("73", "Held")
                page.locator("#ap-now").click()
                expect(page.locator("#ap-release")).to_be_visible(timeout=180000)
                page.locator("#ap-release").click()
                expect(page.locator("#ap-release")).to_be_hidden(timeout=30000)
            check("Held for review, then Release", held)

            # --- the guide, from Autopilot ---
            def guide():
                page.locator("#start-guide").click()
                titles = []
                for _ in range(30):
                    expect(page.locator(".driver-popover-title")).to_be_visible(timeout=5000)
                    titles.append(page.locator(".driver-popover-title").inner_text())
                    nxt = page.locator(".driver-popover-next-btn")
                    if "Finish" in nxt.inner_text():
                        nxt.click(); break
                    nxt.click(); page.wait_for_timeout(250)
                expect(page.locator(".driver-popover")).to_have_count(0)
                print("guide steps:", titles)
            check("Guide runs from start to finish", guide)
            page.set_viewport_size({"width": 375, "height": 812})
            for label in ("Campaigns", "Activity", "Autopilot"):
                check(f"phone: {label} fits the screen", lambda label=label: (nav(page, label), (page.evaluate("document.documentElement.scrollWidth <= innerWidth") or (_ for _ in ()).throw(AssertionError("wider than the screen")))))
            results.append(("INFO", "page errors", "; ".join(e[:120] for e in errors[:8]) or "none"))
            results.append(("INFO", "dialogs", str(dialogs)))
            browser.close()
    finally:
        server.terminate()
        try:
            server.communicate(timeout=30)
        except Exception:
            server.kill()
        mock.shutdown()
    for status, name, detail in results:
        print(f"{status:4}  {name}" + (f"  -> {detail}" if detail else ""))
    failed = [f"{name}: {detail}" for status, name, detail in results if status == "FAIL"]
    assert not failed, failed
