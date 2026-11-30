"""Always-on, end to end, with nothing reaching a real customer: the tool's own browser (Chromium with the real Momentum
Bridge extension, started by the tool), Autopilot reading a mock Momentum's report, and the password-protected
Autopilot page. Dry run is not used: the mock records exactly what Momentum would have received."""
import html
import http.cookiejar
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

from momentum.bridge import get_bridge
from momentum.browser_host import BrowserHost
from momentum.remote import create_remote_server
from momentum.server import create_server
from momentum.service import Application
from momentum.settings import load_settings
from tests.test_client_day import RealisticMomentum
from tests.test_client_path import LA, OLD_CONFIG, SENDER, serve


class TaskMomentum(RealisticMomentum):
    """Adds a Schedule Follow-up screen like Momentum's: a form in the activities panel, and the planned task listed in
    Contact History's Scheduled Follow-up part (rows with the sched_followup icon)."""
    def __init__(self):
        super().__init__()
        self.signed_out = False  # Momentum's session ended: its pages answer with the sign-in page
        for lead in self.leads.values():
            lead["scheduled"] = []

    def report(self):
        rows = super().report()
        for row in rows:  # a lead nobody ever contacted has no last contact date in the report
            if self.leads.get(str(row["personid"]), {}).get("never_contacted"):
                row["Last Contact Date"] = None
        return rows

    def add_lead(self, cid, first):
        template = dict(next(iter(self.leads.values())))
        self.leads[cid] = {**template, "first": first, "last": f"Test{cid}", "name": f"Test{cid}, {first}", "email": f"l{cid}@example.test",
                           "cell": f"(310)555-{int(cid):04d}", "rows": [], "scheduled": []}

    def page(self, request):
        from urllib.parse import parse_qs, urlparse
        url = urlparse(request.url)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        form = {k: v[0] for k, v in parse_qs(request.post_data or "", keep_blank_values=True).items()}
        cid = query.get("cid", "")
        lead = self.leads.get(cid)
        if url.path.endswith("/servlet/login"):
            # Momentum's sign-in address shows the sign-in form, also while the session is still alive.
            return "<!doctype html><form action='/acrm/servlet/login'><input name=username id=login_user><input type=password name=password></form>"
        if self.signed_out and (url.path.endswith("/customer") or "cmd=home_report_list" in url.query):
            return "<!doctype html><form action='/acrm/servlet/login'><input name=username><input type=password name=password></form>"
        if url.path.endswith("/customer") and lead.get("portal_password"):
            return super().page(request).replace("<iframe id=cap_tab_iframe", "<input type=password name=portal value=x><iframe id=cap_tab_iframe", 1)
        if url.path == "/customer_history_followup" and lead.get("never_contacted"):
            # Only what was done from now on (no earlier contact at all), plus the planned tasks.
            cells = "".join("<tr>" + "".join(f"<td class=cap_hist_col_{n}>{html.escape(v)}</td>" for n, v in zip((2, 3, 4, 5), row)) + "</tr>" for row in lead["rows"])
            planned = "".join(f"<tr><td><img src='/img/sched_followup.gif'></td><td class=cap_hist_col_2>{html.escape(d)}</td><td class=cap_hist_col_3>{html.escape(t)}</td>"
                              f"<td class=cap_hist_col_4>{SENDER}</td><td>{html.escape(n)}</td></tr>" for d, t, n in lead["scheduled"])
            return f"<!doctype html><table class=rowtable>{cells}{planned}</table>"
        if url.path == "/act":
            return (f"<button id=email onclick=\"top.openDialog('/mail?cid={cid}')\">e</button><button id=sms onclick=\"top.openDialog('/sms?cid={cid}')\">s</button>"
                    f"<button id=log_call onclick=\"activities_iframe.src='/call?cid={cid}'\">c</button>"
                    f"<button id=call_back onclick=\"activities_iframe.src='/task?cid={cid}'\">Schedule Call</button><iframe id=activities_iframe></iframe>")
        if url.path == "/customer_history_followup":
            page = super().page(request)
            planned = "".join(f"<tr><td><img src='/img/sched_followup.gif'></td><td class=cap_hist_col_2>{html.escape(d)}</td><td class=cap_hist_col_3>{html.escape(t)}</td>"
                              f"<td class=cap_hist_col_4>{SENDER}</td><td>{html.escape(n)}</td></tr>" for d, t, n in lead["scheduled"])
            return page.replace("</table>", planned + "</table>")
        said = ""
        if url.path == "/task" and request.method == "POST":
            time.sleep(0.8)
            if not form.get("fu.typeId") or not form.get("fu.dueDate"):
                said = "<p>Please fill out the form completely.</p>"
            else:
                kind = {"11": "Phone Call", "12": "Email"}[form["fu.typeId"]]
                lead["scheduled"].append((f"{form['fu.dueDate']} {form.get('fu.time', '')}", kind, form.get("fu.note", "")))
                self.record_body(cid, "task", kind, form.get("fu.note", ""))
                said = "<p>Follow-up scheduled.</p>"
        if url.path == "/task":
            today = datetime.now(LA).strftime("%m/%d/%Y")
            times = "".join(f"<option>{h}</option>" for h in ("8:00 AM", "10:00 AM", "12:00 PM", "2:00 PM", "4:00 PM", "6:00 PM", "8:00 PM", "10:00 PM", "11:30 PM"))
            return (f"{said}<form method=post action='/task?cid={cid}'><table>"
                    "<tr><td>Follow-up Type</td><td><select name=fu.typeId><option value=''>-</option><option value=11>Phone Call</option><option value=12>Email</option></select></td></tr>"
                    f"<tr><td>Due Date</td><td><input name=fu.dueDate value='{today}'></td></tr>"
                    f"<tr><td>Time</td><td><select name=fu.time>{times}</select></td></tr>"
                    f"<tr><td>Assigned To</td><td><select name=fu.user><option value=7 selected>{SENDER}</option><option value=8>Lee, Taylor</option></select></td></tr>"
                    "<tr><td>Notes</td><td><textarea name=fu.note></textarea></td></tr></table>"
                    "<button type=button onclick=\"document.title='added an attendee'\">Add</button><button type=submit>Save</button></form>")
        return super().page(request)


def wait(check, seconds, what):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, what
        time.sleep(0.3)


@pytest.fixture
def always_on(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps(OLD_CONFIG), encoding="utf-8")
    monkeypatch.setenv("MOMENTUM_HOME", str(home))
    crm = TaskMomentum()
    momentum = serve(crm)
    config = load_settings()
    app = Application(config)
    server = create_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = BrowserHost(config, server.server_port, headless=os.environ.get("MOMENTUM_TEST_HEADED") != "1",
                       extra_args=["--ignore-certificate-errors", f"--host-resolver-rules=MAP *.udccrm.com 127.0.0.1:{momentum.server_port}"])
    app.browser_host = host
    host.start()
    try:
        wait(lambda: app.bridge.connected() and app.bridge.status()["account"], 90, f"the always-on browser did not connect ({host.error})")
    except AssertionError:
        if "Executable doesn't exist" in host.error or "extension" in host.error.lower():
            pytest.skip("Chromium cannot load extensions here: " + host.error)
        raise
    yield app, crm, host, server
    app.autopilot.stop()
    host.stop()
    for running in (server, momentum):
        running.shutdown()
        running.server_close()
    app.ledger.close()


def test_new_lead_gets_text_email_and_call_task_from_the_always_on_browser(always_on):
    app, crm, host, server = always_on
    pilot = app.autopilot
    pilot.in_hours = lambda now=None: True
    assert app.bridge.status()["version"] == app.bridge.status()["expected_version"], "the tool's browser runs this build's extension"
    pilot.save({"enabled": True, "mode": "live", "text": {"template_id": "X1", "template_name": "Ace Text"},
                "email": {"template_id": "T1", "template_name": "Day 01"},
                "task": {"type": "Phone Call", "due": "today", "note": "Call {customer_first_name} today"}})

    pilot.tick()  # the starting list
    assert crm.posted == [] and pilot.counts()["starting_list"] == len(crm.leads)
    crm.add_lead("31", "Marisol")
    crm.leads["31"]["portal_password"] = True  # this lead's page has a password field: it is still a lead page
    pilot.tick()
    done = [(cid, what) for cid, what, *_ in crm.posted]
    assert done == [("31", "text"), ("31", "email"), ("31", "task")], (done, pilot.snapshot()["log"][:6])
    task = next(p for p in crm.posted if p[1] == "task")
    assert task[2] == "Phone Call" and task[3] == "Call Marisol today"
    assert crm.leads["31"]["scheduled"][0][0].startswith(datetime.now(LA).strftime("%m/%d/%Y"))
    log = {(l["step"], l["status"]) for l in pilot.snapshot()["log"] if l["lead_id"] == "31"}
    assert {("text", "sent"), ("email", "sent"), ("task", "sent")} <= log
    pilot.tick()  # nothing twice
    assert len(crm.posted) == 3


def test_never_contacted_lead_and_a_sign_out_in_between(always_on):
    app, crm, host, server = always_on
    pilot = app.autopilot
    pilot.in_hours = lambda now=None: True
    pilot.SIGN_IN_GRACE = 0
    pilot.alert = lambda title, body, link="": pilot.alerts.append(title)
    pilot.alerts = []
    pilot.save({"enabled": True, "mode": "live", "text": {"template_id": "X1", "template_name": "Ace Text"},
                "email": {"template_id": "T1", "template_name": "Day 01"}, "task": {"type": "Phone Call", "note": "Call {customer_first_name}"}})
    pilot.tick()
    crm.signed_out = True
    crm.add_lead("41", "Nadia")
    crm.leads["41"]["never_contacted"] = True
    pilot.tick()
    assert pilot.state == "signed_out" and crm.posted == [], pilot.detail
    assert "Momentum needs you to sign in again" in pilot.alerts
    crm.signed_out = False
    pilot.tick()
    done = [(cid, what) for cid, what, *_ in crm.posted]
    assert done == [("41", "text"), ("41", "email"), ("41", "task")], (done, pilot.snapshot()["log"][:6])
    log = {(l["step"], l["status"]) for l in pilot.snapshot()["log"] if l["lead_id"] == "41"}
    assert {("text", "sent"), ("email", "sent"), ("task", "sent")} <= log, log
    assert "Momentum is connected again" in pilot.alerts


def test_the_browser_keeps_the_momentum_session_going(always_on):
    app, crm, host, server = always_on
    page = lambda js: host._do(lambda: host._momentum_page().evaluate(js))
    # Momentum asks in a message box: "stay signed in" is answered Yes, "log out?" No.
    page("setTimeout(() => { window.__kept = confirm('Your session is about to expire. Do you want to stay signed in?'); }, 10)")
    wait(lambda: page("window.__kept") is not None, 10, "the question was not answered")
    assert page("window.__kept") is True
    page("setTimeout(() => { window.__left = confirm('Are you sure you want to log out?'); }, 10)")
    wait(lambda: page("window.__left") is not None, 10, "the question was not answered")
    assert page("window.__left") is False
    # Momentum's own box in the page, in a frame: its Continue button is clicked; a box about something else is left alone.
    page("""(() => {
      const add = (d, text, button, flag) => { const box = d.createElement('div'); box.className = 'modal'; box.innerText = text;
        const b = d.createElement('button'); b.innerText = button; b.onclick = () => { window.top[flag] = true; }; box.appendChild(b); d.body.appendChild(box); };
      add(document.getElementById('main_iframe').contentDocument, 'You will be signed out due to inactivity.', 'Continue', '__continued');
      add(document, 'Save changes to this lead?', 'Continue', '__other');
    })()""")
    host._do(host._keep_session)
    assert page("window.__continued") is True and page("window.__other") is None
    texts = [e["text"] for e in host.status()["events"]]
    # "Stay signed in?" is answered Yes by the extension itself (as in anyone's own Chrome); "log out?" reaches the browser's No.
    assert any("Answered No" in t for t in texts) and any("inactivity" in t for t in texts), texts
    page("setTimeout(() => { window.__kept2 = confirm('Are you still there?'); }, 10)")
    wait(lambda: page("window.__kept2") is not None, 10, "the question was not answered")
    assert page("window.__kept2") is True
    # The extension's own check, as Autopilot runs it: Momentum's session box in a frame is answered.
    page("""(() => { const d = document.getElementById('main_iframe').contentDocument; const box = d.createElement('div'); box.className = 'modal';
      box.innerText = 'Your session will expire soon.'; const b = d.createElement('button'); b.innerText = 'Stay signed in';
      b.onclick = () => { window.top.__stayed = true; }; box.appendChild(b); d.body.appendChild(box); })()""")
    assert app.bridge.agent("keepSession")
    assert page("window.__stayed") is True


def test_the_browser_does_not_say_it_is_headless(always_on):
    app, crm, host, server = always_on
    agent = host._do(lambda: host._momentum_page().evaluate("navigator.userAgent"))
    assert "Headless" not in agent and "Chrome/" in agent


def test_texts_go_to_the_home_or_work_number_when_there_is_no_cell(always_on):
    app, crm, host, server = always_on
    pilot = app.autopilot
    pilot.in_hours = lambda now=None: True
    pilot.save({"enabled": True, "mode": "live", "steps": {"text": True, "email": False, "task": False},
                "text": {"template_id": "X1", "template_name": "Ace Text"}})
    pilot.tick()
    ok = "preferred text off good"
    crm.add_lead("51", "Hana")  # no cell; the home number may be texted
    crm.leads["51"].update(cell="", home="(310)555-1051", home_text=ok)
    crm.add_lead("52", "Iker")  # the cell is do-not-text, the home number has no text permission, the work number may be texted
    crm.leads["52"].update(text="preferred text dont", home="(310)555-2052", work="(310)555-3052", work_text=ok)
    crm.add_lead("53", "Jon")  # no cell, and the home number is do-not-text: no text
    crm.leads["53"].update(cell="", home="(310)555-1053", home_text="preferred text dont")
    crm.add_lead("54", "Kim")  # a cell that may be texted comes first, even with a home number
    crm.leads["54"].update(home="(310)555-1054", home_text=ok)
    pilot.tick()
    sent = {cid: to for cid, what, to, _ in crm.posted if what == "text"}
    assert sent == {"51": "(310)555-1051", "52": "(310)555-3052", "54": crm.leads["54"]["cell"]}, (sent, pilot.snapshot()["log"][:8])
    skipped = {l["lead_id"]: l["detail"] for l in pilot.snapshot()["log"] if l["step"] == "text" and l["status"] == "skipped"}
    assert "do-not-text" in skipped["53"], skipped


def test_a_call_by_the_salesperson_after_the_text_stops_the_rest(always_on):
    app, crm, host, server = always_on
    pilot = app.autopilot
    pilot.in_hours = lambda now=None: True
    pilot.save({"enabled": True, "mode": "live", "text": {"template_id": "X1", "template_name": "Ace Text"},
                "email": {"template_id": "T1", "template_name": "Day 01"}, "task": {"type": "Phone Call", "note": "Call"}})
    pilot.tick()
    crm.add_lead("61", "Lia")
    record = crm.record_body

    def text_then_a_call(cid, what, subject, body):
        record(cid, what, subject, body)
        if cid == "61" and what == "text":
            # Right after Autopilot's text, the salesperson calls the customer himself (same account as Autopilot).
            crm.record(cid, "Outbound Call " + crm.leads[cid]["cell"], "Talked, coming in Saturday", SENDER + " [ Contacted ]")
    crm.record_body = text_then_a_call
    pilot.tick()
    assert [(c, w) for c, w, *_ in crm.posted] == [("61", "text")], crm.posted
    log = {l["step"]: (l["status"], l["detail"]) for l in pilot.snapshot()["log"] if l["lead_id"] == "61"}
    assert log["email"][0] == "skipped" and "Outbound Call" in log["email"][1], log
    assert log["task"][0] == "skipped", log


def test_live_does_exactly_what_watch_only_showed(always_on):
    """The worry with any rehearsal mode: it looks right, then the real thing behaves differently. The same lead is first
    worked in Watch only (every check, every screen filled, nothing clicked), then for real: Live must do the same three
    steps, with the same template, the same number and the same task, and Momentum must confirm each one."""
    app, crm, host, server = always_on
    pilot = app.autopilot
    pilot.in_hours = lambda now=None: True
    pilot.save({"enabled": True, "mode": "watch", "text": {"template_id": "X1", "template_name": "Ace Text"},
                "email": {"template_id": "T1", "template_name": "Day 01"}, "task": {"type": "Phone Call", "note": "Call {customer_first_name}"}})
    pilot.tick()
    crm.add_lead("81", "Rena")
    crm.leads["81"].update(cell="", home="(310)555-0881", home_text="preferred text off good")  # the home number, as in real life
    pilot.tick()
    watched = {l["step"]: l for l in pilot.snapshot()["log"] if l["lead_id"] == "81" and l["step"] in ("text", "email", "task")}
    assert {k: v["status"] for k, v in watched.items()} == {"text": "dry-run", "email": "dry-run", "task": "dry-run"}, watched
    assert crm.posted == [] and crm.leads["81"]["scheduled"] == [], "Watch only clicks nothing"
    pilot.test_lead("81", "TEST ONE LEAD")
    wait(lambda: (pilot.testing or {}).get("done"), 120, "the live run did not finish")
    live = {l["step"]: l for l in pilot.snapshot()["log"] if l["lead_id"] == "81" and l["step"] in ("text", "email", "task") and l["status"] != "dry-run"}
    assert {k: v["status"] for k, v in live.items()} == {"text": "sent", "email": "sent", "task": "sent"}, live
    sent = {what: (subject, body) for cid, what, subject, body in crm.posted if cid == "81"}
    assert sent["text"][0] == "(310)555-0881", "the same number Watch only picked"
    assert sent["email"][0] == "Hello" and "your saved template" in sent["email"][1]
    assert sent["task"] == ("Phone Call", "Call Rena")
    assert "Template: Ace Text" in live["text"]["detail"] and "Call task scheduled" in live["task"]["detail"], "Momentum confirmed each one"


def test_the_browser_restarts_and_reconnects_by_itself(always_on):
    app, crm, host, server = always_on
    host._do(lambda: host.context.close())  # as if the browser crashed or someone closed its window
    wait(lambda: host.restarts >= 1 and app.bridge.connected() and host.status()["running"], 90, f"the browser did not come back ({host.error})")
    assert host.status()["running"]


def test_password_protected_page_shows_the_browser_for_signing_in(always_on):
    app, crm, host, server = always_on
    app.autopilot.set_password("a long test password")
    remote = create_remote_server(app, 0, secure_cookie=False, local_port=server.server_port)
    threading.Thread(target=remote.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{remote.server_port}"
    try:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        # Signed out: the page and the screen are refused.
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.build_opener(NoRedirect).open(base + "/api/autopilot/screen")
        with pytest.raises(urllib.error.HTTPError) as wrong:
            opener.open(base + "/login", data=b"password=wrong")
        assert wrong.value.code == 401
        page = opener.open(base + "/login", data=b"password=a+long+test+password").read().decode()
        assert 'id="autopilot"' in page and "Follow-up campaigns" in page and "__TOKEN__" not in page, "one page: the dashboard with Autopilot in it"
        image = opener.open(base + "/api/autopilot/screen").read()
        assert image[:3] == b"\xff\xd8\xff", "a JPEG of the Momentum tab"
        post = lambda path, body, headers: opener.open(urllib.request.Request(base + path, data=json.dumps(body).encode(), headers=headers))
        with pytest.raises(urllib.error.HTTPError) as forged:
            post("/api/autopilot/pause", {"on": True}, {"Content-Type": "application/json"})
        assert forged.value.code == 403, "a request another site could make is refused"
        state = json.loads(post("/api/autopilot/state", {}, {"X-Requested-With": "momentum"}).read())
        assert state["browser"]["connected"] and state["host"]["running"]
        assert json.loads(post("/api/autopilot/browser/click", {"x": 10, "y": 10}, {"X-Requested-With": "momentum"}).read())["ok"]
        assert "password_hash" not in json.dumps(state)
    finally:
        remote.shutdown()
        remote.server_close()


def test_the_whole_dashboard_is_behind_the_same_password(always_on):
    app, crm, host, server = always_on
    app.autopilot.set_password("a long test password")
    remote = create_remote_server(app, 0, secure_cookie=False, local_port=server.server_port)
    threading.Thread(target=remote.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{remote.server_port}"
    try:
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.build_opener(NoRedirect).open(base + "/")  # signed out: only the password page
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        dashboard = opener.open(base + "/login", data=b"password=a+long+test+password").read().decode()
        assert "Follow-up campaigns" in dashboard and app.token in dashboard and 'href="#autopilot"' in dashboard and 'id="autopilot"' in dashboard
        # An old /autopilot link (or the alert's link) lands on the same page, at Autopilot.
        old = opener.open(base + "/autopilot")
        assert old.geturl().endswith("/?view=autopilot") and 'id="autopilot"' in old.read().decode()
        state = json.loads(opener.open(base + "/api/state").read())
        assert state["version"]
        post = lambda path, headers: opener.open(urllib.request.Request(base + path, data=b"{}", headers={"Content-Type": "application/json", **headers}))
        templates = json.loads(post("/api/my-templates", {"X-Session-Token": app.token, "X-Tab-Id": "remote-dashboard-000001"}).read())
        assert templates == {"templates": []}
        with pytest.raises(urllib.error.HTTPError) as no_token:
            post("/api/my-templates", {"X-Tab-Id": "remote-dashboard-000001"})
        assert no_token.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as wrong:
            post("/api/my-templates", {"X-Session-Token": "guess", "X-Tab-Id": "remote-dashboard-000001"})
        assert wrong.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as bridge:
            opener.open(base + "/bridge/poll?token=x")
        assert bridge.value.code == 404, "the extension's own address is never reachable from outside"
    finally:
        remote.shutdown()
        remote.server_close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
