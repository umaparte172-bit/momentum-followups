"""Autopilot the way the first live test runs it: through the person's own Chrome (the Momentum Bridge extension in a
normal browser, Momentum in one tab, the person working in another), not the tool's own always-on browser.
Against the fake Momentum; nothing reaches a real customer."""
import json
import threading
import time
from pathlib import Path

import pytest

from momentum.server import create_server
from momentum.service import Application
from momentum.settings import load_settings
from tests.test_always_on import TaskMomentum, wait
from tests.test_client_path import OLD_CONFIG, SITE, bridge_worker, serve


@pytest.fixture
def own_chrome(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps(OLD_CONFIG), encoding="utf-8")
    monkeypatch.setenv("MOMENTUM_HOME", str(home))
    crm = TaskMomentum()
    momentum = serve(crm)
    app = Application(load_settings())
    server = create_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    extension = Path(__file__).resolve().parent.parent / "momentum" / "extension"
    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(str(tmp_path / "profile"), channel="chromium", headless=True,
                                                            args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}",
                                                                  "--ignore-certificate-errors", f"--host-resolver-rules=MAP *.udccrm.com 127.0.0.1:{momentum.server_port}"])
        except Exception as exc:
            pytest.skip(f"Chromium cannot load extensions here: {exc}")
        worker = bridge_worker(context)
        worker.evaluate("base => chrome.storage.local.set({base})", f"http://127.0.0.1:{server.server_port}")
        app.bridge.open_pairing()  # as "Sign in to CRM" does
        momentum_tab = context.new_page()
        momentum_tab.goto(SITE + "/acrm/servlet/general?cmd=home")
        work_tab = context.new_page()  # the person's own work, in front
        work_tab.goto("about:blank")
        work_tab.bring_to_front()
        wait(lambda: app.bridge.connected() and app.bridge.status()["account"], 60, "Chrome did not connect")
        active = lambda: worker.evaluate("chrome.tabs.query({active: true}).then(t => t.map(x => x.url))")
        yield app, crm, context, momentum_tab, work_tab, active
        app.autopilot.stop()
        context.close()
    for running in (server, momentum):
        running.shutdown()
        running.server_close()
    app.ledger.close()


def test_watch_only_then_one_live_lead_through_the_persons_own_chrome(own_chrome):
    app, crm, context, momentum_tab, work_tab, active = own_chrome
    pilot = app.autopilot
    pilot.in_hours = lambda now=None: True
    assert app.bridge.status()["version"] == app.bridge.status()["expected_version"]
    pilot.save({"enabled": True, "mode": "watch", "text": {"template_id": "X1", "template_name": "Ace Text"},
                "email": {"template_id": "T1", "template_name": "Day 01"}, "task": {"type": "Phone Call", "note": "Call {customer_first_name}"}})
    pilot.tick()  # the starting list
    assert pilot.counts()["starting_list"] == len(crm.leads)
    assert active() == ["about:blank"], "a report check never brings Momentum (or anything) to the front"
    crm.add_lead("91", "Omar")
    pilot.tick()
    watched = {l["step"]: l["status"] for l in pilot.snapshot()["log"] if l["lead_id"] == "91" and l["step"] in ("text", "email", "task")}
    assert watched == {"text": "dry-run", "email": "dry-run", "task": "dry-run"}, pilot.snapshot()["log"][:6]
    assert crm.posted == [], "Watch only sends nothing"
    assert active() == ["about:blank"], "working on a lead does not take over the person's tab either"
    # The one-lead test, for real, with Momentum's tab still in the background.
    pilot.test_lead("91", "TEST ONE LEAD")
    wait(lambda: (pilot.testing or {}).get("done"), 120, "the live test did not finish")
    live = {l["step"]: l["status"] for l in pilot.snapshot()["log"] if l["lead_id"] == "91" and l["step"] in ("text", "email", "task") and l["status"] != "dry-run"}
    assert live == {"text": "sent", "email": "sent", "task": "sent"}, pilot.snapshot()["log"][:8]
    assert [(c, w) for c, w, *_ in crm.posted] == [("91", "text"), ("91", "email"), ("91", "task")]
    assert active() == ["about:blank"]
    # The dashboard still works the same right after (the session and the extension are fine).
    pilot.tick()
    assert pilot.state in ("watching", "working"), pilot.detail


def test_chrome_closed_means_waiting_never_another_browser(own_chrome):
    app, crm, context, momentum_tab, work_tab, active = own_chrome
    pilot = app.autopilot
    pilot.SIGN_IN_GRACE = 0
    pilot.alert = lambda title, body, link="": None
    pilot.tick()
    momentum_tab.close()  # the person closed the Momentum tab (or Chrome)
    deadline = time.time() + 60
    while time.time() < deadline and pilot.state != "signed_out":
        pilot.tick()
        time.sleep(1)
    assert pilot.state == "signed_out", (pilot.state, pilot.detail)
    assert "Chrome" in pilot.detail and "Executable" not in pilot.detail, "it says where to sign in, and never starts another browser"


def test_a_momentum_tab_reloaded_onto_the_sign_in_page_comes_back_by_itself(own_chrome):
    """Chrome reloads a crashed tab at the address Momentum was signed in from, which shows the sign-in page although
    the session is still alive (found live). Momentum's home page is opened again in that tab, in the background."""
    app, crm, context, momentum_tab, work_tab, active = own_chrome
    pilot = app.autopilot
    pilot.alert = lambda title, body, link="": None
    pilot.tick()
    momentum_tab.goto(SITE + "/acrm/servlet/login")  # the session is still alive
    pilot.tick()
    assert pilot.state == "watching", (pilot.state, pilot.detail)
    momentum_tab.wait_for_url("**/acrm/servlet/general?cmd=home", timeout=15000)  # Momentum's home page, in the same tab
    assert active() == ["about:blank"], "brought back without taking over the person's tab"


def test_a_person_typing_on_the_sign_in_page_is_never_navigated_away(own_chrome):
    app, crm, context, momentum_tab, work_tab, active = own_chrome
    pilot = app.autopilot
    pilot.alert = lambda title, body, link="": None
    pilot.tick()
    momentum_tab.goto(SITE + "/acrm/servlet/login")
    momentum_tab.fill("#login_user", "someone")  # a person is signing in on that tab
    pilot.tick()
    assert "/servlet/login" in momentum_tab.url, "never taken away from someone typing"
    assert momentum_tab.input_value("#login_user") == "someone"
    assert pilot.state == "signed_out", (pilot.state, pilot.detail)
