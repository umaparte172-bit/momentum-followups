"""Autopilot without a browser: the report is a list in memory, Momentum's screens are a fake adapter."""
import json
import tempfile
import time
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from momentum.autopilot import Autopilot, check_password, hash_password, validate, DEFAULTS as PILOT
from momentum.bridge import BridgeError
from momentum.service import Application
from momentum.settings import DEFAULTS
from momentum import tasks


class World:
    """What the fake Momentum knows: who is in the report, what was done, whether it is signed in."""
    def __init__(self):
        self.report = [str(i) for i in range(1, 6)]
        self.done = []          # (lead, channel)
        self.signed_in = True
        self.refuse = set()     # (lead, channel) Momentum refuses
        self.dnc = set()
        self.reads = 0
        self.broken = {}        # (lead, channel): how many more times that screen fails to open
        self.contacted = {}     # lead: {channel: what Contact History shows} when that step looks


def factory_for(world):
    class Fake:
        def __init__(self, config):
            self.config = config

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def _online(self):
            if not world.signed_in:
                raise BridgeError("No signed-in Momentum tab is open in this browser. Open Momentum and sign in, then try again.")

        def leads(self, light=False):
            assert light, "Autopilot's check reads only this account's rows"
            self._online()
            world.reads += 1
            return [{"id": i, "name": f"Lead {i}"} for i in world.report]

        def inspect(self, lead_id):
            self._online()
            channel = self.config["channel"]
            if world.broken.get((lead_id, channel), 0) > 0:
                world.broken[(lead_id, channel)] -= 1
                raise RuntimeError("Timed out waiting for the email window")  # before any click: nothing was sent
            lead = {"id": lead_id, "name": f"Lead {lead_id}", "email": f"l{lead_id}@example.test", "assigned_to": "Demo User", "opt_out": False,
                    "report_eligible": True, "recent_email": False, "recent_text": False, "history_read": True, "channel": channel,
                    "to": f"(310)555-{int(lead_id):04d}", "phone_opt_out": lead_id in world.dnc}
            # What Autopilot did in an earlier step must not count as "recent contact" for the next one.
            assert isinstance(self.config.get("own_entries"), list), "each step knows which entries earlier steps made"
            if lead_id in world.contacted and channel in world.contacted[lead_id]:
                lead["report_eligible"], lead["contact_note"] = False, world.contacted[lead_id][channel]
            if channel == "email":
                return {**lead, "subject": "Hello", "body": "Email body"}
            if channel == "text":
                return {**lead, "subject": "Text: T", "body": "Text body"}
            return {**lead, "subject": "Call task: Phone Call", "body": self.config["task"]["note"]}

        def send(self, message):
            self._online()
            if (message["id"], message["channel"]) in world.refuse:
                from momentum.bridge_adapter import MomentumRefused
                raise MomentumRefused("Not allowed")
            world.done.append((message["id"], message["channel"]))
            return f"{message['channel']} done for {message['id']}"
    return Fake


class AutopilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.world = World()
        config = {**DEFAULTS, "data_dir": self.temp.name, "delay_seconds": 0, "mode": "live"}
        self.app = Application(config, factory=factory_for(self.world))
        self.pilot = self.app.autopilot
        self.pilot.alerts = []
        self.pilot.alert = lambda title, body, link="": self.pilot.alerts.append((title, body, link))
        self.pilot.in_hours = lambda now=None: True
        self.pilot.SIGN_IN_GRACE = 0
        self.pilot.save({"enabled": True, "mode": "live", "steps": {"text": True, "email": True, "task": True},
                         "text": {"template_id": "X1", "template_name": "Ace Text"}, "email": {"template_id": "T1", "template_name": "Day 01"},
                         "task": {"type": "Phone Call", "note": "Call them"}, "alerts": {"each_lead": True}})

    def tearDown(self):
        self.app.ledger.close()
        self.temp.cleanup()

    def test_first_read_is_the_starting_list_and_only_new_leads_are_worked(self):
        self.pilot.tick()
        self.assertEqual(self.world.done, [], "the starting list is never worked")
        self.assertEqual(self.pilot.counts()["starting_list"], 5)
        self.world.report.append("6")
        self.pilot.tick()
        self.assertEqual(self.world.done, [("6", "text"), ("6", "email"), ("6", "task")])
        self.pilot.tick()  # seen leads are remembered: nothing is done twice
        self.world.report.remove("6")
        self.pilot.tick()
        self.world.report.append("6")  # back in the report later: already seen
        self.pilot.tick()
        self.assertEqual(len(self.world.done), 3)
        self.assertEqual(self.pilot.counts()["done"], 1)
        self.assertTrue(any("New lead worked: Lead 6" in a[0] for a in self.pilot.alerts))

    def test_watch_mode_sends_nothing_and_shows_what_would_happen(self):
        self.pilot.save({"mode": "watch"})
        self.pilot.tick()
        self.world.report.append("7")
        self.pilot.tick()
        self.assertEqual(self.world.done, [])
        log = [(l["step"], l["status"]) for l in self.pilot.snapshot()["log"] if l["lead_id"] == "7"]
        self.assertIn(("text", "dry-run"), log)
        self.assertIn(("task", "dry-run"), log)
        self.assertEqual(self.pilot.counts()["watched"], 1)

    def test_a_refused_or_do_not_call_step_is_skipped_and_the_rest_go_on(self):
        self.pilot.tick()
        self.world.report += ["8", "9"]
        self.world.refuse.add(("8", "text"))
        self.world.dnc.add("9")
        self.pilot.tick()
        self.assertIn(("8", "email"), self.world.done)
        self.assertIn(("8", "task"), self.world.done)
        self.assertNotIn(("8", "text"), self.world.done)
        self.assertEqual([d for d in self.world.done if d[0] == "9"], [("9", "email")], "do-not-call: no text and no call task")

    def test_signed_out_keeps_new_leads_waiting_and_alerts_once(self):
        self.pilot.tick()
        self.world.signed_in = False
        self.world.report.append("10")
        self.assertEqual(self.pilot.tick(), 60)
        self.assertEqual(self.pilot.state, "signed_out")
        self.pilot.tick()
        self.assertEqual(sum("sign in again" in a[0] for a in self.pilot.alerts), 1)
        self.world.signed_in = True
        self.pilot.tick()
        self.assertEqual(self.world.done, [("10", "text"), ("10", "email"), ("10", "task")])
        self.assertTrue(any("connected again" in a[0] for a in self.pilot.alerts))

    def test_sign_out_in_the_middle_of_a_lead_resumes_without_repeating(self):
        self.pilot.tick()
        self.world.report.append("11")
        original = self.app.factory

        class Flaky(original):
            def send(inner, message):
                done = super().send(message)
                if message["channel"] == "text":
                    self.world.signed_in = False  # Momentum signs out right after the text
                return done
        self.app.factory = Flaky
        self.pilot.tick()
        self.assertEqual(self.world.done, [("11", "text")])
        self.assertEqual(self.pilot.counts()["queued"], 1, "the lead waits for the sign-in")
        self.world.signed_in = True
        self.app.factory = original
        self.pilot.tick()
        self.assertEqual(self.world.done, [("11", "text"), ("11", "email"), ("11", "task")], "the text is not sent twice")

    def test_too_many_new_leads_at_once_are_held_for_review(self):
        self.pilot.save({"burst_limit": 3})
        self.pilot.tick()
        self.world.report += [str(i) for i in range(20, 25)]
        self.pilot.tick()
        self.assertEqual(self.world.done, [])
        self.assertEqual(self.pilot.counts()["held"], 5)
        self.assertTrue(any("held" in a[0] for a in self.pilot.alerts))
        self.pilot.release_held()
        self.pilot.tick()
        self.assertEqual(len(self.world.done), 15)

    def test_outside_sending_hours_and_over_the_daily_cap_leads_wait(self):
        self.pilot.tick()
        self.pilot.in_hours = lambda now=None: False
        self.world.report.append("30")
        self.pilot.tick()
        self.assertEqual(self.world.done, [])
        self.assertEqual(self.pilot.counts()["queued"], 1)
        self.pilot.in_hours = lambda now=None: True
        self.pilot.save({"daily_cap": 1})
        self.world.report.append("31")
        self.pilot.tick()
        self.assertEqual({d[0] for d in self.world.done}, {"30"})
        self.assertIn("limit", self.pilot.detail)

    def test_a_restart_keeps_the_starting_list_and_the_queue(self):
        self.pilot.tick()
        self.world.report.append("40")
        self.pilot.in_hours = lambda now=None: False
        self.pilot.tick()
        again = Autopilot(self.app)
        self.assertTrue(again.baseline_done())
        self.assertEqual(again.counts()["queued"], 1)
        self.assertEqual(again.settings["mode"], "live")

    def test_the_dashboard_in_use_is_never_interrupted(self):
        self.pilot.tick()
        self.app.operation.acquire()
        try:
            self.world.report.append("50")
            self.assertEqual(self.pilot.tick(), 30)
            self.assertEqual(self.world.reads, 2, "only the two reads of the starting list")
        finally:
            self.app.operation.release()

    def test_a_failed_step_is_tried_again_at_the_next_check_without_repeating_the_others(self):
        self.pilot.tick()
        self.world.report.append("60")
        self.world.broken[("60", "email")] = 4  # every try within the first check fails (each is retried inside the batch too); works at the next
        self.pilot.tick()
        self.assertEqual(self.world.done, [("60", "text"), ("60", "task")])
        self.assertEqual(self.pilot.counts()["queued"], 1, "the lead waits for the next check")
        self.pilot.tick()
        self.assertEqual(self.world.done, [("60", "text"), ("60", "task"), ("60", "email")], "only the failed step runs again")
        self.assertEqual(self.pilot.counts()["done"], 1)

    def test_a_step_that_keeps_failing_is_given_up_with_an_alert(self):
        self.pilot.tick()
        self.world.report.append("61")
        self.world.broken[("61", "task")] = 99
        for _ in range(4):
            self.pilot.tick()
        self.assertEqual(self.world.done, [("61", "text"), ("61", "email")])
        self.assertEqual(self.pilot.counts()["done"], 1)
        self.assertTrue(any("gave up" in a[0] for a in self.pilot.alerts))

    def test_a_short_sign_out_is_not_reported(self):
        self.pilot.SIGN_IN_GRACE = 180  # as shipped: a browser restart or one slow page is not a sign-out
        self.pilot.tick()
        self.world.signed_in = False
        self.pilot.tick()
        self.pilot.tick()
        self.assertEqual(self.pilot.state, "signed_out")
        self.assertFalse(any("sign in" in a[0] for a in self.pilot.alerts))
        self.pilot.signed_out_since -= 200
        self.pilot.tick()
        self.assertTrue(any("sign in again" in a[0] for a in self.pilot.alerts))

    def test_a_step_not_set_up_is_skipped_in_watch_mode_without_retries(self):
        self.pilot.save({"mode": "watch", "text": {"template_id": "", "custom": None}})
        self.pilot.tick()
        self.world.report.append("70")
        self.pilot.tick()
        log = {(l["step"], l["status"]) for l in self.pilot.snapshot()["log"] if l["lead_id"] == "70"}
        self.assertIn(("text", "skipped"), log)
        self.assertIn(("email", "dry-run"), log)
        self.assertEqual(self.pilot.counts()["watched"], 1)

    def test_the_starting_list_takes_two_reads(self):
        reads = iter([["1", "2"], ["1", "2", "3"]])  # the report was still filling the first time
        original = self.app.factory

        class Filling(original):
            def leads(inner, light=False):
                self.world.report = next(reads)
                return super().leads(light)
        self.app.factory = Filling
        self.pilot.tick()
        self.assertEqual(self.pilot.counts()["starting_list"], 3)

    def test_paused_keeps_the_momentum_session_in_use_but_sends_nothing(self):
        self.pilot.tick()
        self.world.report.append("80")
        self.pilot.pause(True)
        self.app.browser_host = object()  # the always-on browser is running
        waits = []
        self.pilot.wake.wait = lambda seconds: (waits.append(seconds), self.pilot.quit.set())
        reads = self.world.reads
        self.pilot._loop()
        self.assertEqual(waits, [600])
        self.assertEqual(self.world.reads, reads + 1, "one read keeps the session in use")
        self.assertEqual(self.world.done, [])
        self.assertIn("kept active", self.pilot.detail)

    def test_how_long_a_momentum_session_lasted_is_kept(self):
        self.pilot.tick()
        self.assertIsNotNone(self.pilot.session_since)
        self.pilot.session_since -= 5 * 3600
        self.world.signed_in = False
        self.pilot.tick()
        self.assertEqual(self.app.ledger.get_meta("autopilot:last_session_hours"), "5.0")
        self.assertIsNone(self.pilot.session_since)
        self.assertTrue(any(l["step"] == "session" and "5.0 hours" in l["detail"] for l in self.pilot.snapshot()["log"]))
        self.world.signed_in = True
        self.pilot.tick()
        self.assertIsNotNone(self.pilot.session_since)

    def test_a_reply_or_any_contact_stops_the_rest_of_the_outreach(self):
        self.pilot.tick()
        self.world.report.append("100")
        # The text goes out; when the email step looks, the customer has replied.
        self.world.contacted["100"] = {"email": "Text Message (SMS) Inbound, 0 h ago"}
        self.pilot.tick()
        self.assertEqual(self.world.done, [("100", "text")])
        log = {l["step"]: l["detail"] for l in self.pilot.snapshot()["log"] if l["lead_id"] == "100" and l["status"] == "skipped"}
        self.assertIn("Inbound", log["email"])
        self.assertTrue(log["task"].startswith("Stopped: Contacted"), "no call task either")

    def test_watch_only_results_never_count_as_done_steps(self):
        self.pilot.save({"mode": "watch"})
        self.pilot.tick()
        self.world.report.append("110")
        self.pilot.tick()
        self.assertEqual(self.pilot.counts()["watched"], 1)
        with self.assertRaises(ValueError):
            self.pilot.test_lead("110", "yes")  # the confirmation must be typed
        with self.assertRaises(ValueError):
            self.pilot.test_lead("1", "TEST ONE LEAD")  # one of the starting list
        self.assertTrue(self.pilot.test_lead("110", "TEST ONE LEAD")["started"])
        deadline = time.time() + 10
        while not (self.pilot.testing or {}).get("done") and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.world.done, [("110", "text"), ("110", "email"), ("110", "task")], "the test really does all three")
        self.assertEqual(self.pilot.counts()["done"], 1)
        self.assertEqual(self.pilot.settings["mode"], "watch", "the test does not switch automatic outreach on")
        with self.assertRaises(ValueError):
            self.pilot.test_lead("110", "TEST ONE LEAD")  # never twice on the same lead

    def test_the_one_lead_test_waits_for_sending_hours_and_for_a_busy_momentum(self):
        self.pilot.save({"mode": "watch"})
        self.pilot.tick()
        self.world.report.append("130")
        self.pilot.tick()
        self.pilot.in_hours = lambda now=None: False
        with self.assertRaises(ValueError) as night:
            self.pilot.test_lead("130", "TEST ONE LEAD")
        self.assertIn("outside sending hours", str(night.exception))
        self.pilot.in_hours = lambda now=None: True
        self.app.operation.acquire()  # a report check is reading Momentum right now
        self.pilot.test_lead("130", "TEST ONE LEAD")
        time.sleep(1.5)
        self.assertEqual(self.world.done, [], "it waits")
        self.app.operation.release()
        deadline = time.time() + 15
        while not (self.pilot.testing or {}).get("done") and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.world.done, [("130", "text"), ("130", "email"), ("130", "task")])

    def test_the_sign_out_message_says_where_to_sign_in(self):
        self.assertIn("Chrome", self.pilot.where_to_sign_in())
        self.app.browser_host = object()
        self.assertIn("dashboard: Autopilot, Sign in to Momentum", self.pilot.where_to_sign_in())

    def test_checks_are_listed_and_the_alert_has_a_reconnect_link(self):
        self.app.config["public_url"] = "https://autopilot.example.test"
        self.pilot.tick()
        self.world.report.append("120")
        self.pilot.save({"mode": "watch"})
        self.pilot.tick()
        checks = self.pilot.snapshot()["checks"]
        self.assertEqual([c["new"] for c in checks], [1, 5])
        self.world.signed_in = False
        self.pilot.tick()
        alert = next(a for a in self.pilot.alerts if "sign in again" in a[0])
        self.assertEqual(alert[2], "https://autopilot.example.test/?view=autopilot#signin")
        self.assertIn("https://autopilot.example.test/?view=autopilot#signin", alert[1])

    def test_momentum_is_kept_in_use_even_with_autopilot_off(self):
        self.pilot.save({"enabled": False})
        self.app.bridge.connected = lambda: True  # Momentum Bridge is there (the person's own Chrome)
        waits = []
        self.pilot.wake.wait = lambda seconds: (waits.append(seconds), self.pilot.quit.set())
        self.pilot._loop()
        self.assertEqual(waits, [600])
        self.assertEqual(self.world.reads, 1, "a read every 10 minutes keeps the session in use")
        self.assertEqual(self.world.done, [])

    def test_phone_alerts_get_a_private_topic_once(self):
        self.pilot.ensure_alert_topic()
        url = self.pilot.settings["alerts"]["webhook_url"]
        self.assertRegex(url, r"^https://ntfy\.sh/momentum-[A-Za-z0-9xy]{20,}$")
        self.pilot.ensure_alert_topic()
        self.assertEqual(Autopilot(self.app).settings["alerts"]["webhook_url"], url, "made once, kept")
        self.pilot.save({"alerts": {"webhook_url": ""}})
        self.pilot.ensure_alert_topic()
        self.assertEqual(self.pilot.settings["alerts"]["webhook_url"], "", "a person who removed it is not overruled")

    def test_one_sign_in_alert_per_sign_out_even_across_restarts(self):
        self.pilot.tick()
        self.world.signed_in = False
        self.pilot.tick()
        again = Autopilot(self.app)  # the tool restarted while Momentum is still signed out
        again.alerts = []
        again.alert = lambda title, body, link="": again.alerts.append(title)
        again.SIGN_IN_GRACE = 0
        again.tick(); again.tick()
        self.assertEqual(again.alerts, [], "no second 'sign in again' alert for the same sign-out")
        self.world.signed_in = True
        again.tick()
        self.assertEqual(again.alerts, ["Momentum is connected again"])
        self.world.signed_in = False
        again.tick()
        self.assertEqual(again.alerts[-1], "Momentum needs you to sign in again", "a new sign-out alerts again")

    def test_an_alert_is_logged_for_what_really_happened(self):
        pilot = Autopilot(self.app)  # the real alert, not the test's stand-in
        pilot.settings["alerts"]["webhook_url"] = ""
        pilot.alert("Something", "happened")
        self.assertEqual(pilot.snapshot()["log"][0]["status"], "not set up")
        pilot.settings["alerts"]["webhook_url"] = "http://127.0.0.1:9/nothing-listens-here"
        pilot.alert("Something", "happened")
        entry = pilot.snapshot()["log"][0]
        self.assertEqual(entry["status"], "failed")
        self.assertIn("phone:", entry["detail"])

    def test_a_pause_survives_a_restart(self):
        self.pilot.pause(True)
        self.assertTrue(Autopilot(self.app).paused, "a restarted tool stays paused")
        self.pilot.save({"interval_minutes": 7})  # saving settings never undoes the pause
        self.assertTrue(Autopilot(self.app).paused)
        self.pilot.pause(False)
        self.assertFalse(Autopilot(self.app).paused)

    def test_stop_on_the_dashboard_does_not_cost_a_step(self):
        self.pilot.tick()
        self.world.report.append("90")
        original = self.app.factory

        class Stopping(original):
            def inspect(inner, lead_id):
                if inner.config["channel"] == "email" and not self.world.__dict__.get("stopped_once"):
                    self.world.stopped_once = True
                    self.app.stop.set()  # someone presses Stop on the dashboard
                return super().inspect(lead_id)
        self.app.factory = Stopping
        self.pilot.tick()
        self.assertEqual(self.world.done, [("90", "text")])
        self.assertEqual(self.pilot.counts()["queued"], 1)
        self.pilot.tick()
        self.assertEqual(self.world.done, [("90", "text"), ("90", "email"), ("90", "task")])

    def test_a_custom_email_needs_a_subject(self):
        with self.assertRaises(ValueError):
            self.pilot.save({"email": {"template_id": "", "custom": {"subject": " ", "body": "Hi"}}})

    def test_autopilot_batches_stay_out_of_the_dashboard(self):
        self.pilot.tick()
        self.world.report.append("95")
        self.pilot.tick()
        snapshot = self.app.snapshot()
        self.assertEqual(snapshot["batches"], [])
        self.assertIsNone(snapshot["batch"])

    def test_live_needs_the_live_configuration(self):
        self.app.config["mode"] = "demo"
        with self.assertRaises(ValueError):
            self.pilot.save({"mode": "live"})

    def test_going_live_needs_every_chosen_step_configured(self):
        with self.assertRaises(ValueError):
            self.pilot.save({"text": {"template_id": "", "custom": None}})
        with self.assertRaises(ValueError):
            self.pilot.save({"task": {"type": ""}})
        with self.assertRaises(ValueError):
            self.pilot.save({"hours": {"start": "20:00", "end": "08:00"}})
        self.pilot.save({"steps": {"text": False, "email": True, "task": True}, "text": {"template_id": ""}})

    def test_settings_hide_secrets_and_password_check(self):
        self.pilot.save({"alerts": {"smtp_password": "app-secret"}})
        self.assertEqual(self.pilot.public_settings()["alerts"]["smtp_password"], "(saved)")
        self.pilot.save({"alerts": {"smtp_password": ""}})  # empty keeps the saved one
        self.assertEqual(self.pilot.settings["alerts"]["smtp_password"], "app-secret")
        self.assertNotIn("password_hash", json.dumps(self.pilot.public_settings()))
        stored = hash_password("correct horse battery")
        self.assertTrue(check_password("correct horse battery", stored))
        self.assertFalse(check_password("wrong", stored))
        with self.assertRaises(ValueError):
            self.pilot.set_password("short")


class BridgeOnlyTests(unittest.TestCase):
    def test_autopilot_never_falls_back_to_a_separate_automation_browser(self):
        """With Chrome away (closed, restarting), the dashboard may fall back to its automation browser; Autopilot never:
        Momentum then counts as not reachable, and Autopilot waits for it."""
        from momentum.adapters import live_adapter
        from momentum.bridge_adapter import MomentumBridge
        with tempfile.TemporaryDirectory() as home:
            config = {**DEFAULTS, "data_dir": home, "mode": "live", "crm_profile": "udc", "connection": "both",
                      "allowed_origin": "https://demo.udccrm.com", "login_url": "https://demo.udccrm.com/acrm/servlet/login"}
            app = Application(config)
            try:
                pilot = app.autopilot
                self.assertNotIsInstance(live_adapter(app.config), MomentumBridge, "the dashboard alone may fall back")
                self.assertIsInstance(live_adapter(pilot.crm_config()), MomentumBridge)
                self.assertEqual(pilot.step_config("text", time.time(), "1")["connection"], "bridge")
                # Nothing is ever brought to the front (not Momentum's tab, not the tool's), even in someone's own Chrome.
                self.assertTrue(pilot.step_config("email", time.time(), "1")["no_focus"])
                self.assertTrue(pilot.crm_config(no_focus=True)["no_focus"])
                with self.assertRaises(BridgeError) as away:
                    pilot.read_report()
                self.assertTrue(pilot._signed_out(away.exception), "it counts as signed out, so new leads wait")
            finally:
                app.ledger.close()


class NeverContactedTests(unittest.TestCase):
    def test_a_lead_never_contacted_is_eligible_when_the_report_just_listed_it(self):
        from momentum.udc import MomentumUDC
        raw = {"email": "a@example.test", "opt_out": False, "assigned": "Demo User", "history": [], "phones": []}
        fresh = MomentumUDC({**DEFAULTS, "report_rows": {"5": {"id": "5", "name": "A", "last": ""}}})
        self.assertTrue(fresh._assemble("5", raw)["report_eligible"])
        unknown = MomentumUDC({**DEFAULTS})  # the dashboard without a fresh report row stays careful
        self.assertFalse(unknown._assemble("5", raw)["report_eligible"])
        recent = dict(raw, history=[{"when": datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%m/%d/%Y %I:%M %p"), "method": "Outbound Call", "by": "x", "text": "t"}])
        self.assertFalse(fresh._assemble("5", recent)["report_eligible"])


class PairingTests(unittest.TestCase):
    def test_the_always_on_browser_keeps_its_pairing(self):
        from momentum.bridge import Bridge
        with tempfile.TemporaryDirectory() as home:
            bridge = Bridge(home)
            token = bridge.pair("chrome-extension://always-on")
            bridge.open_pairing()
            with self.assertRaises(PermissionError):
                bridge.hello("chrome-extension://someone-elses-chrome")
            self.assertEqual(bridge.hello("chrome-extension://always-on"), token)


class TaskNoteTests(unittest.TestCase):
    def test_a_missing_first_name_never_costs_the_call_task(self):
        from momentum.bridge_adapter import MomentumBridge
        with tempfile.TemporaryDirectory() as home:
            crm = MomentumBridge({**DEFAULTS, "data_dir": home, "task": {"note": "Call {customer_first_name} today"}})
            self.assertEqual(crm._task_note({"name": "Garcia, Ana", "first_name": "Ana"}), "Call Ana today")
            self.assertEqual(crm._task_note({"name": "", "first_name": ""}), "Call this customer today")


class TaskScreenTests(unittest.TestCase):
    zone = ZoneInfo("America/Los_Angeles")
    fields = [
        {"name": "fu.typeId", "tag": "select", "type": "select-one", "label": "Follow-up Type", "value": "", "text": "",
         "options": [{"id": "", "name": "-"}, {"id": "11", "name": "Phone Call"}, {"id": "12", "name": "Email"}]},
        {"name": "fu.date", "tag": "input", "type": "text", "label": "Due Date", "value": "11/27/2026", "text": ""},
        {"name": "fu.time", "tag": "select", "type": "select-one", "label": "Time", "value": "", "text": "",
         "options": [{"id": "9:00 AM", "name": "9:00 AM"}, {"id": "2:00 PM", "name": "2:00 PM"}, {"id": "5:00 PM", "name": "5:00 PM"}]},
        {"name": "fu.user", "tag": "select", "type": "select-one", "label": "Assigned To", "value": "7", "text": "Rivera, Alex Morgan",
         "options": [{"id": "7", "name": "Rivera, Alex Morgan"}, {"id": "8", "name": "Lee, Taylor"}]},
        {"name": "fu.note", "tag": "textarea", "type": "textarea", "label": "Notes", "value": "", "text": ""},
    ]

    def test_fields_are_found_by_label_and_filled(self):
        now = datetime(2026, 11, 27, 13, 10, tzinfo=self.zone)
        values, expect, label = tasks.plan(self.fields, {"type": "phone call", "due": "today"}, "Alex Morgan Rivera", self.zone, "Call Maria", now)
        self.assertEqual(values, {"fu.typeId": "11", "fu.date": "11/27/2026", "fu.time": "2:00 PM", "fu.user": "7", "fu.note": "Call Maria"})
        self.assertEqual(label, "Phone Call")
        self.assertEqual(tasks.check({"fields": [{**f, "value": values.get(f["name"], f["value"])} for f in self.fields]}, expect), [])
        self.assertEqual(tasks.check({"fields": self.fields}, expect), ["fu.typeId", "fu.time", "fu.note"])

    def test_the_real_schedule_call_screen(self):
        """Momentum's Schedule Call screen as seen live (names made up): split time lists, a group list and a people list."""
        v = "scheduleCallBackView."
        sel = lambda name, label, value, options: {"name": v + name, "tag": "select", "type": "select-one", "label": label, "value": value, "text": "",
                                                    "options": [{"id": i, "name": n} for i, n in options]}
        fields = [
            {"name": v + "followupTime.date", "tag": "input", "type": "text", "label": "Call Back Date", "value": "", "text": ""},
            sel("followupTime.hour", "Call Back Time", "10", [("", "--")] + [(str(h), str(h)) for h in range(1, 13)]),
            sel("followupTime.minute", "Call Back Time", "00", [("", "--"), ("00", "00"), ("15", "15"), ("30", "30"), ("45", "45")]),
            sel("followupTime.amPm", "Call Back Time", "AM", [("AM", "AM"), ("PM", "PM")]),
            sel("employeeGroupID", "Group Assignment", "", [("", "--"), ("1", "BDC"), ("2", "Sales People")]),
            sel("callBackPersonID", "Employee Assignment", "7", [("", "--"), ("7", "Rivera, Alex Morgan"), ("8", "Lee, Taylor")]),
            sel("callTypeID", "Call Type", "", [("", "--"), ("1074", "Owner Follow Up"), ("1075", "Prospecting"), ("1076", "Retention")]),
            {"name": v + "popupAlarm", "tag": "input", "type": "checkbox", "label": "Popup Alert", "value": "", "text": ""},
            {"name": v + "note", "tag": "textarea", "type": "textarea", "label": "Call Notes", "value": "", "text": ""},
        ]
        now = datetime(2026, 11, 29, 13, 7, tzinfo=self.zone)
        values, _, label = tasks.plan(fields, {"type": "Prospecting", "due": "today"}, "Alex Morgan Rivera", self.zone, "Call Ana", now)
        short = {k[len(v):]: x for k, x in values.items()}
        self.assertEqual(short, {"callTypeID": "1075", "followupTime.date": "11/29/2026", "followupTime.hour": "1", "followupTime.minute": "15",
                                 "followupTime.amPm": "PM", "note": "Call Ana", "callBackPersonID": "7"})
        self.assertNotIn(v + "employeeGroupID", values, "the group list is left alone")
        late = tasks.plan(fields, {"type": "Prospecting"}, "Alex Morgan Rivera", self.zone, "x", datetime(2026, 11, 29, 23, 55, tzinfo=self.zone))[0]
        self.assertEqual((late[v + "followupTime.date"], late[v + "followupTime.hour"], late[v + "followupTime.amPm"]), ("11/30/2026", "12", "AM"))

    def test_tomorrow_and_hours(self):
        now = datetime(2026, 11, 27, 18, 0, tzinfo=self.zone)
        values, _, _ = tasks.plan(self.fields, {"type": "Phone Call", "due": "tomorrow"}, "Alex Morgan Rivera", self.zone, "", now)
        self.assertEqual(values["fu.date"], "11/28/2026")
        self.assertNotIn("fu.note", values)

    def test_a_screen_that_does_not_fit_is_refused(self):
        with self.assertRaises(ValueError):
            tasks.plan(self.fields, {"type": "Appointment"}, "Alex Morgan Rivera", self.zone, "x")
        other = [dict(f, value="8", text="Lee, Taylor", options=[{"id": "8", "name": "Lee, Taylor"}]) if f["name"] == "fu.user" else f for f in self.fields]
        with self.assertRaises(ValueError):
            tasks.plan(other, {"type": "Phone Call"}, "Alex Morgan Rivera", self.zone, "x")
        with self.assertRaises(ValueError):
            tasks.plan(self.fields, {"type": "Phone Call", "fields": {"date": "nope"}}, "Alex Morgan Rivera", self.zone, "x")

    def test_new_scheduled_row(self):
        before = ["11/20/2026 Old task"]
        self.assertIsNone(tasks.new_task_row(before, before, "Phone Call"))
        self.assertEqual(tasks.new_task_row(before, before + ["11/27/2026 Phone Call Call Maria"], "Phone Call"), "11/27/2026 Phone Call Call Maria")
        self.assertIsNone(tasks.new_task_row(before, before + ["a Phone Call", "b Phone Call"], "Phone Call"))


if __name__ == "__main__":
    unittest.main()
