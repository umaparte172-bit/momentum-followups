"""Autopilot: keeps watching the "No Contact > 72 Hours" report and works every lead that newly enters it.

Every few minutes the report is read through the connected browser (the same Momentum Bridge path as the dashboard).
The first read only records the starting list. After that, a lead that was never seen before is new: it gets the
saved text, then the saved email, then a call task for the salesperson, each through the same checks as a batch
from the dashboard (opt-outs, do-not-call, 72-hour contact, the ledger that never does the same action twice).

It never signs in to Momentum. When Momentum's session ends, it stops working, keeps the new leads queued, and
alerts the user to sign in again in the always-on browser."""
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import threading
import time
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from .bridge import BridgeError

STEPS = ("text", "email", "task")
MAX_TRIES = 3  # a step that fails before anything is clicked is tried at this many checks
DEFAULTS = {
    "enabled": True,              # watching from the first start; it sends nothing until Live is chosen
    "mode": "watch",              # watch: show what would be done, do nothing; live: do it
    "interval_minutes": 5,
    "steps": {"text": True, "email": True, "task": True},
    "text": {"template_id": "", "template_name": "", "custom": None},
    "email": {"template_id": "", "template_name": "", "custom": None},
    "task": {"type": "", "due": "today", "note": "Call {customer_first_name}: new in No Contact > 72 Hours", "button_ids": ["call_back"], "fields": {}, "set_time": True},
    "hours": {"start": "08:00", "end": "20:00", "days": [0, 1, 2, 3, 4, 5, 6]},
    "daily_cap": 60,              # new leads worked per day at most (0 = no cap)
    "burst_limit": 25,            # more new leads than this in one read is held for review instead of worked
    "alerts": {"webhook_url": "", "email_to": "", "smtp_host": "", "smtp_port": 587, "smtp_user": "", "smtp_password": "", "smtp_from": "",
               "each_lead": False},       # alerts about each lead name the customer: only when asked for
    "remote": {"password_hash": ""},
    "paused": False,              # kept here, so a restart never undoes a pause
}
SIGNED_OUT_HINTS = ("No signed-in Momentum tab", "browser is not connected", "Open the Momentum home page", "did not answer in time")


def _merge(base, saved):
    out = copy.deepcopy(base)
    for key, value in (saved or {}).items():
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()
    return f"scrypt${salt}${digest}"


def check_password(password, stored):
    try:
        kind, salt, digest = (stored or "").split("$")
    except ValueError:
        return False
    return kind == "scrypt" and hmac.compare_digest(hash_password(password or "", salt), stored)


def _minutes(text):
    hours, minutes = str(text).split(":")
    value = int(hours) * 60 + int(minutes)
    if not 0 <= value <= 24 * 60:
        raise ValueError
    return value


def validate(settings):
    s = settings
    if type(s["enabled"]) is not bool:
        raise ValueError("enabled must be true or false")
    if s["mode"] not in ("watch", "live"):
        raise ValueError("Mode must be watch or live")
    if type(s["interval_minutes"]) not in (int, float) or not 1 <= s["interval_minutes"] <= 120:
        raise ValueError("Check the report every 1 to 120 minutes")
    for step in STEPS:
        if type(s["steps"].get(step)) is not bool:
            raise ValueError(f"steps.{step} must be true or false")
    for step in ("text", "email"):
        custom = s[step].get("custom")
        if custom is not None and (not isinstance(custom, dict) or not str(custom.get("body") or "").strip()):
            raise ValueError(f"The custom {step} message is empty")
        if step == "email" and custom is not None and not str(custom.get("subject") or "").strip():
            raise ValueError("The custom email has no subject")
    if not isinstance(s["task"].get("type"), str) or not isinstance(s["task"].get("note"), str):
        raise ValueError("The call task type and note must be text")
    if not isinstance(s["task"].get("button_ids"), list) or not isinstance(s["task"].get("fields"), dict):
        raise ValueError("Invalid call task screen settings")
    import re
    if not re.fullmatch(r"today|tomorrow|\d{1,3}\s*h(ours?)?", str(s["task"].get("due") or "").strip().lower()):
        raise ValueError("The call task is due today, tomorrow, or in a number of hours (for example 2h)")
    try:
        start, end = _minutes(s["hours"]["start"]), _minutes(s["hours"]["end"])
    except (ValueError, KeyError, AttributeError):
        raise ValueError("Sending hours look like 08:00 and 20:00")
    if start >= end:
        raise ValueError("Sending hours must start before they end")
    days = s["hours"].get("days")
    if not isinstance(days, list) or not days or any(d not in range(7) for d in days):
        raise ValueError("Pick at least one day for sending")
    for key in ("daily_cap", "burst_limit"):
        if type(s[key]) is not int or s[key] < 0:
            raise ValueError(f"{key} must be a whole number")
    if s["enabled"] and s["mode"] == "live":
        if not any(s["steps"][k] for k in STEPS):
            raise ValueError("Turn on at least one step")
        if s["steps"]["text"] and not (s["text"].get("template_id") or s["text"].get("custom")):
            raise ValueError("Choose the text message first")
        if s["steps"]["email"] and not (s["email"].get("template_id") or s["email"].get("custom")):
            raise ValueError("Choose the email first")
        if s["steps"]["task"] and not s["task"]["type"].strip():
            raise ValueError("Choose the call task type first")
    return s


class Autopilot:
    def __init__(self, app):
        self.app = app
        self.path = Path(app.config["data_dir"]) / "autopilot.json"
        self.zone = ZoneInfo(app.config["timezone"])
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.quit = threading.Event()
        self.state = "off"
        self.detail = ""
        self.last_sync = self.next_sync = None
        self.signed_out_alerted = False
        self.signed_out_since = None
        self.session_since = None  # first good read of the current Momentum session
        self.rows = {}
        self.failures = 0
        self.thread = None
        self.working = threading.Lock()  # one lead at a time, whether from the schedule or a test
        self.checks = []  # the latest report checks: when, how many leads, how many new
        self.testing = None
        db = app.ledger.db
        with app.ledger.lock, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS seen (lead_id TEXT PRIMARY KEY, name TEXT, first_seen REAL, state TEXT, updated REAL, detail TEXT);
            CREATE TABLE IF NOT EXISTS autopilot_log (at REAL, lead_id TEXT, name TEXT, step TEXT, status TEXT, detail TEXT);
            CREATE INDEX IF NOT EXISTS autopilot_log_step ON autopilot_log (step, status, at);
            """)
        # A lead being worked when the tool stopped goes back to the queue; the ledger keeps any action from repeating.
        self._db("UPDATE seen SET state='new' WHERE state='working'")
        self.settings = self.load()

    @property
    def paused(self):
        return bool(self.settings.get("paused"))

    # --- settings -----------------------------------------------------------------------------
    def load(self):
        saved = {}
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                saved = {}
        return _merge(DEFAULTS, saved)

    def _write(self, settings):
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(settings, indent=1, ensure_ascii=False), encoding="utf-8")
        try:
            temp.chmod(0o600)
        except OSError:
            pass
        os.replace(temp, self.path)

    def save(self, changes):
        """Changes from the page. Secrets left empty keep their saved value."""
        if not isinstance(changes, dict):
            raise ValueError("Invalid settings")
        changes = copy.deepcopy(changes)
        changes.pop("remote", None)
        changes.pop("paused", None)  # only the Pause button changes this
        alerts = changes.get("alerts")
        if isinstance(alerts, dict) and not alerts.get("smtp_password"):
            alerts.pop("smtp_password", None)
        with self.lock:
            merged = validate(_merge(self.settings, changes))
            if merged["enabled"] and merged["mode"] == "live" and self.app.config.get("mode") != "live":
                raise ValueError("This copy of the tool is in demo mode and cannot send. Run the setup for your Momentum first.")
            self._write(merged)
            self.settings = merged
        self.wake.set()
        return self.public_settings()

    def ensure_alert_topic(self):
        """Phone alerts work from the first start: a private ntfy topic of its own (a long random name nobody can guess).
        The person subscribes to it once in the free ntfy app. Sign-out and problem alerts carry no customer details."""
        with self.lock:
            if self.settings["alerts"].get("webhook_url") or self.settings["alerts"].get("topic_made"):
                return
            self.settings["alerts"]["webhook_url"] = "https://ntfy.sh/momentum-" + secrets.token_urlsafe(18).replace("_", "x").replace("-", "y")
            self.settings["alerts"]["topic_made"] = True
            self._write(self.settings)

    def set_password(self, password):
        if len(password or "") < 10:
            raise ValueError("Use a password of at least 10 characters")
        with self.lock:
            self.settings["remote"]["password_hash"] = hash_password(password)
            self._write(self.settings)

    def public_settings(self):
        s = copy.deepcopy(self.settings)
        s["alerts"]["smtp_password"] = "" if not s["alerts"].get("smtp_password") else "(saved)"
        s["remote"] = {"password_set": bool(s["remote"].get("password_hash"))}
        return s

    # --- storage ------------------------------------------------------------------------------
    def _db(self, sql, args=()):
        ledger = self.app.ledger
        with ledger.lock, ledger.db:
            return ledger.db.execute(sql, args).fetchall()

    def log(self, lead_id, name, step, status, detail):
        self._db("INSERT INTO autopilot_log VALUES (?, ?, ?, ?, ?, ?)", (time.time(), lead_id, name, step, status, (detail or "")[:500]))

    def _set(self, lead_id, state, detail=""):
        self._db("UPDATE seen SET state=?, updated=?, detail=? WHERE lead_id=?", (state, time.time(), detail[:300], lead_id))

    def baseline_done(self):
        return bool(self.app.ledger.get_meta("autopilot:baseline_at"))

    def counts(self):
        rows = dict(self._db("SELECT state, COUNT(*) FROM seen GROUP BY state"))
        start = datetime.now(self.zone).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        today = self._db("SELECT COUNT(*) FROM seen WHERE state IN ('done', 'watched') AND updated>=?", (start,))[0][0]
        return {"starting_list": rows.get("baseline", 0), "queued": rows.get("new", 0) + rows.get("working", 0), "held": rows.get("held", 0),
                "done": rows.get("done", 0), "watched": rows.get("watched", 0), "today": today, "seen": sum(rows.values())}

    # --- the loop -----------------------------------------------------------------------------
    def start(self):
        if not self.thread:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="autopilot")
            self.thread.start()

    def stop(self):
        self.quit.set()
        self.wake.set()

    def _loop(self):
        while not self.quit.is_set():
            wait = 30
            try:
                if not self.settings["enabled"] or self.paused:
                    off = not self.settings["enabled"]
                    self.state = "off" if off else "paused"
                    self.detail = ("Autopilot is off" if off else "Paused") + ": nothing is sent"
                    wait = 3600
                    if getattr(self.app, "browser_host", None) or self.app.bridge.connected():
                        # Momentum's session is kept in use (a read only) whenever Momentum Bridge is there, so it never
                        # signs out for lack of use while Autopilot is off or paused.
                        wait = 600
                        self.keep_alive()
                else:
                    wait = self.tick()
            except Exception as exc:  # never let the loop die
                self.state, self.detail = "error", str(exc)[:300]
                wait = 60
            # Awake for the 15-minute warning, whatever the check interval (it can be up to 2 hours).
            try:
                forecast = self.session_forecast()
                warn_at = (forecast["ends_at"] or 0) - self.SESSION_WARNING
                if forecast["ends_at"] and warn_at > time.time() and self.app.ledger.get_meta("autopilot:end_warned") != str(forecast["since"]):
                    wait = min(wait, max(30, warn_at - time.time() + 5))
            except Exception:
                pass
            self.next_sync = time.time() + wait if self.settings["enabled"] and not self.paused else None
            self.wake.wait(wait)
            self.wake.clear()

    def _signed_out(self, exc):
        text = str(exc)
        return isinstance(exc, BridgeError) and any(h in text for h in SIGNED_OUT_HINTS) or any(h in text for h in SIGNED_OUT_HINTS)

    def tick(self):
        """One round: read the report, record what is new, work the queue. Returns seconds until the next round."""
        interval = int(self.settings["interval_minutes"] * 60)
        app = self.app
        self.answer_session_box()
        if app.operation.locked():
            self.state, self.detail = "waiting", "The dashboard is using Momentum; trying again shortly"
            return 30
        try:
            leads = self.read_report()
        except Exception as exc:
            if self._signed_out(exc):
                self.signed_out(str(exc))
                return 60
            self.failures += 1
            self.state, self.detail = "error", "Could not read the report: " + str(exc)[:240]
            if self.failures == 3:
                # Momentum's code or "session expired" page may not look like its sign-in page: say how to reconnect too.
                link = self.reconnect_link()
                self.alert("Autopilot cannot read the report",
                           self.detail + ". If Momentum is asking you to sign in again: " + (f"reconnect here: {link}" if link else self.where_to_sign_in() + "."),
                           link)
            return min(interval, 120)
        self.signed_in()
        self.failures = 0
        if self.state in ("signed_out", "error"):
            self.state = "watching"  # a good read: no longer signed out (a sign-out while working on a lead sets it again)
        if not self.last_sync or int(self.last_sync // 86400) != int(time.time() // 86400):
            self._db("DELETE FROM autopilot_log WHERE at < ?", (time.time() - 90 * 86400,))  # activity is kept 90 days
        self.last_sync = time.time()
        before, first = self.counts()["seen"], not self.baseline_done()
        self.record(leads)
        check = {"at": self.last_sync, "leads": len(leads), "new": self.counts()["seen"] - before}
        if first and self.baseline_done():
            check.update(new=0, baseline=True)  # the starting list: not new leads
        self.checks = (self.checks + [check])[-12:]
        self.work()
        if self.state not in ("signed_out", "error"):
            self.state = "watching"
        return interval

    def answer_session_box(self):
        """Momentum's own "your session is about to expire" box in the page: answered, so the session goes on."""
        try:
            for text in self.app.bridge.agent("keepSession", timeout=30) or []:
                self.log("", "", "session", "kept", "Answered Momentum's session box: " + text)
        except Exception:
            pass  # an older extension, or Momentum not reachable: the report read says which
        self.warn_session_end()

    SESSION_WARNING = 15 * 60  # seconds before the expected sign-out: the alert, and the dashboard's warning
    SESSION_LIMIT_MIN = 2.0  # hours: a shorter session ended for another reason (a sign-in elsewhere), not Momentum's limit

    def session_limit(self):
        """How long Momentum lets a session last, learned from the sessions that ended while kept active: the shortest of
        the last ten that lasted 2 hours or more (seen live: 4.0 and 3.6 hours), so the warning comes early rather than
        after the sign-out. None until one has been seen."""
        lengths = []
        for (detail,) in self._db("SELECT detail FROM autopilot_log WHERE step='session' AND status='ended' ORDER BY at DESC LIMIT 10"):
            found = re.search(r"after ([\d.]+) hours", detail or "")
            if found:
                lengths.append(float(found.group(1)))
        kept = self.app.ledger.get_meta("autopilot:last_session_hours")
        if kept:
            try:
                lengths.append(float(kept))
            except ValueError:
                pass
        long = [h for h in lengths if h >= self.SESSION_LIMIT_MIN]
        return min(long) if long else None

    def session_forecast(self):
        """When the current Momentum session is expected to end, for the dashboard and the alert."""
        since = self.session_since or float(self.app.ledger.get_meta("autopilot:session_since") or 0) or None
        limit = self.session_limit()
        # Hidden only after a sign-out that lasts (like the alert): not for the moment after a restart, before Momentum Bridge
        # is back, or one slow page.
        out = self.state == "signed_out" and self.signed_out_since and time.time() - self.signed_out_since >= self.SIGN_IN_GRACE
        unknown = bool(since) and self.app.ledger.get_meta("autopilot:session_start_unknown") == str(since)
        if not since or not limit or out or unknown:
            return {"since": since, "limit_hours": limit, "ends_at": None, "soon": False}
        ends = since + limit * 3600
        if time.time() > ends + 600 and self.state != "signed_out":
            # Still signed in well past the usual end: the session was renewed (a new sign-in between two checks) or the
            # limit is longer. Its start is no longer known, so no time is shown until a whole session has been seen.
            self.app.ledger.set_meta("autopilot:session_start_unknown", str(since))
            self.log("", "", "session", "longer", f"Momentum is still signed in after {limit:.1f} hours: the session was renewed "
                                                  "or lasts longer; the sign-out time is shown again after the next whole session")
            return {"since": since, "limit_hours": limit, "ends_at": None, "soon": False}
        return {"since": since, "limit_hours": limit, "ends_at": ends, "soon": time.time() >= ends - self.SESSION_WARNING}

    def warn_session_end(self):
        """Once per session, 15 minutes before Momentum's usual sign-out: an alert, so it never catches Alex mid-work."""
        try:
            forecast = self.session_forecast()
            if not forecast["soon"] or self.app.ledger.get_meta("autopilot:end_warned") == str(forecast["since"]):
                return
            if time.time() > forecast["ends_at"]:
                return  # too late to warn: the sign-out alert follows if it happened
            zone = ZoneInfo(self.app.config["timezone"])
            ends = datetime.fromtimestamp(forecast["ends_at"], zone).strftime("%I:%M %p %Z").lstrip("0")
            self.app.ledger.set_meta("autopilot:end_warned", str(forecast["since"]))
            self.log("", "", "session", "ending", f"Momentum usually signs out after {forecast['limit_hours']:.1f} hours: expected around {ends}")
            self.alert("Momentum will sign you out soon",
                       f"Momentum has ended sessions after about {forecast['limit_hours']:.1f} hours, so this one is expected to end "
                       f"around {ends}. Finish what you are doing in the dashboard; when it signs you out, "
                       f"{self.where_to_sign_in()[0].lower() + self.where_to_sign_in()[1:]}. Nothing is lost: queued leads wait.")
        except Exception:
            pass  # a warning must never stop Autopilot

    def keep_alive(self):
        self.answer_session_box()
        if self.app.operation.locked():
            return
        try:
            self.read_report()
            self.signed_in()  # also while paused or off: a later sign-out is alerted again
            if self.state == "signed_out":
                self.state = "off" if not self.settings["enabled"] else "paused"
                self.detail = "Autopilot is off" if not self.settings["enabled"] else "Paused"
            self.detail += "; Momentum session kept active"
        except Exception as exc:
            if self._signed_out(exc):
                self.signed_out(str(exc))
                self.state = "off" if not self.settings["enabled"] else "paused"
                self.detail = ("Autopilot is off" if not self.settings["enabled"] else "Paused") + ": nothing is sent; Momentum is signed out"

    SIGN_IN_GRACE = 180  # seconds: a browser restart or a slow page is not reported as a sign-out

    def signed_in(self):
        """A good read: Momentum is signed in. The start of a session is noted once; after a sign-out that was alerted,
        "connected again" is said once, and the next sign-out is alerted again."""
        if self.signed_out_alerted or self.app.ledger.get_meta("autopilot:signout_alerted"):
            self.alert("Momentum is connected again", "Autopilot can reach Momentum again.")
            self.app.ledger.set_meta("autopilot:signout_alerted", "")
        self.signed_out_alerted, self.signed_out_since = False, None
        now = time.time()
        previous = float(self.app.ledger.get_meta("autopilot:last_good_read") or 0)
        self.app.ledger.set_meta("autopilot:last_good_read", str(now))
        if self.session_since is None:
            # Kept across restarts of the tool: a restart does not end Momentum's session, so it is not a new one.
            kept = float(self.app.ledger.get_meta("autopilot:session_since") or 0)
            if kept:
                self.session_since = kept
                if previous and now - previous > self.SESSION_GAP:
                    # The tool was not checking for a while: Momentum may have signed out and in again meanwhile, so this
                    # session's start (and the sign-out time) are not known.
                    self.app.ledger.set_meta("autopilot:session_start_unknown", str(kept))
            else:
                self.session_since = now
                self.app.ledger.set_meta("autopilot:session_since", str(self.session_since))
                self.log("", "", "session", "started", "Momentum is signed in")

    SESSION_GAP = 30 * 60  # seconds without a good read: what happened to Momentum's session meanwhile is not known

    def where_to_sign_in(self):
        if getattr(self.app, "browser_host", None):
            return "Sign in again in the dashboard: Autopilot, Sign in to Momentum"
        return "Sign in to Momentum again in the Chrome window where Momentum Bridge runs, and leave that tab open"

    def signed_out(self, reason=""):
        """Momentum cannot be reached signed in. Alert once, and only when it lasts."""
        self.state, self.detail = "signed_out", f"Momentum is signed out. {self.where_to_sign_in()}; new leads wait in the queue."
        self.signed_out_since = self.signed_out_since or time.time()
        # The session counts as ended only when the sign-out lasts (as for the alert): a restart of the tool, the moment
        # before Momentum Bridge reconnects, or one slow page is not the end of Momentum's session. Nor is Chrome or Momentum
        # Bridge being closed: Momentum's session may well go on. Its length runs to the last good read, and is only kept
        # when the tool was checking all along (a tool closed for a day must not teach it a 24-hour limit).
        since = self.session_since or float(self.app.ledger.get_meta("autopilot:session_since") or 0) or None
        browser_gone = bool(re.search(r"browser is not connected|did not answer in time", reason or ""))
        if since is not None and not browser_gone and time.time() - self.signed_out_since >= self.SIGN_IN_GRACE:
            last_good = float(self.app.ledger.get_meta("autopilot:last_good_read") or 0) or since
            unknown = self.app.ledger.get_meta("autopilot:session_start_unknown") == str(since)
            if not unknown and self.signed_out_since - last_good <= self.SESSION_GAP and last_good >= since:
                hours = (last_good - since) / 3600
                self.log("", "", "session", "ended", f"Momentum's session ended after {hours:.1f} hours")
                self.app.ledger.set_meta("autopilot:last_session_hours", f"{hours:.1f}")
            else:
                self.log("", "", "session", "ended", "Momentum's session ended (its length is not known: the tool was not "
                                                    "checking all along, or the session was renewed)")
            self.app.ledger.set_meta("autopilot:session_since", "")
            self.app.ledger.set_meta("autopilot:session_start_unknown", "")
            self.session_since = None
        if not self.signed_out_alerted and self.app.ledger.get_meta("autopilot:signout_alerted"):
            self.signed_out_alerted = True  # already told before the tool restarted: once per sign-out is enough
        if not self.signed_out_alerted and time.time() - self.signed_out_since >= self.SIGN_IN_GRACE:
            self.signed_out_alerted = True
            self.app.ledger.set_meta("autopilot:signout_alerted", str(time.time()))
            link = self.reconnect_link()
            self.alert("Momentum needs you to sign in again",
                       "Autopilot could not reach a signed-in Momentum. " + (f"Reconnect here: {link} (sign in with your code). " if link else self.where_to_sign_in() + ". ")
                       + "Nothing is sent until then; new leads are kept in the queue and worked once you are back.",
                       link)

    def read_report(self):
        """This account's rows of the report (a light read: not the whole report). Their last-contact dates are kept for the steps."""
        app = self.app
        app._enter_operation()
        app.autopilot_using = True
        try:
            ai_step = getattr(app, "ai_busy", False)  # the AI review shows its own progress: left as it is
            if not ai_step:
                app.job = "Autopilot: reading the report"
            with app.factory(self.crm_config(no_focus=True, no_close=True)) as crm:
                try:
                    leads = crm.leads(light=True)
                except TypeError:
                    leads = crm.leads()  # an adapter without a light read
                rows = dict(getattr(crm, "report", None) or {})
            self.rows = {k: {f: v.get(f) for f in ("id", "name", "last", "action", "created", "status")} for k, v in rows.items() if isinstance(v, dict)}
            return [{"id": str(x["id"]), "name": x.get("name") or str(x["id"])} for x in leads]
        finally:
            if not app.busy and not getattr(app, "ai_busy", False):
                app.job = "Ready"
            app.autopilot_using = False
            app.operation.release()

    def record(self, leads):
        """The first read is the starting list; later, every lead never seen before is queued (or held, if too many at once)."""
        known = {row[0] for row in self._db("SELECT lead_id FROM seen")}
        fresh = [x for x in leads if x["id"] not in known]
        now = time.time()
        if not self.baseline_done():
            # Two reads: a report that was still filling cannot leave leads out of the starting list.
            try:
                again = self.read_report()
            except Exception:
                return  # the starting list waits for two good reads
            listed = {x["id"] for x in fresh}
            fresh += [x for x in again if x["id"] not in listed and x["id"] not in known]
            for x in fresh:
                self._db("INSERT OR IGNORE INTO seen VALUES (?, ?, ?, 'baseline', ?, '')", (x["id"], x["name"], now, now))
            self.app.ledger.set_meta("autopilot:baseline_at", str(now))
            self.log("", "", "sync", "baseline", f"Starting list recorded: {len(fresh)} leads. Only leads that enter the report from now on are worked.")
            self.detail = f"Starting list recorded ({len(fresh)} leads)"
            return
        limit = self.settings["burst_limit"]
        held = bool(limit) and len(fresh) > limit
        for x in fresh:
            self._db("INSERT OR IGNORE INTO seen VALUES (?, ?, ?, ?, ?, ?)", (x["id"], x["name"], now, "held" if held else "new", now,
                                                                            "Held: too many new leads at once" if held else ""))
            self._keep_row(x["id"])
            self.log(x["id"], x["name"], "sync", "held" if held else "new", "Entered the report")
        if held:
            self.alert("Autopilot held new leads for review",
                       f"{len(fresh)} leads entered the report at once (more than {limit}). They were not worked. "
                       "Check the report; release them in the dashboard (Autopilot) if this is expected.")
        self.detail = f"Report read: {len(leads)} leads, {len(fresh)} new"

    def _keep_row(self, lead_id):
        """The lead's report row as it was when Autopilot found it (its last contact date, empty for a lead never contacted).
        Its later steps can run after the lead has left the report (Autopilot's own text updates Momentum's last contact):
        they still need it, or a never-contacted lead would look like "no contact history could be read". Contact
        History is still read before every step, so any real contact since then still stops the rest."""
        key = "autopilot:row:" + lead_id
        if lead_id in self.rows and not self.app.ledger.get_meta(key):
            self.app.ledger.set_meta(key, json.dumps(self.rows[lead_id]))

    def release_held(self):
        self._db("UPDATE seen SET state='new', detail='' WHERE state='held'")
        self.wake.set()
        return self.counts()

    def in_hours(self, now=None):
        now = now or datetime.now(self.zone)
        hours = self.settings["hours"]
        minute = now.hour * 60 + now.minute
        return now.weekday() in hours["days"] and _minutes(hours["start"]) <= minute < _minutes(hours["end"])

    def work(self):
        queue = self._db("SELECT lead_id, name FROM seen WHERE state='new' ORDER BY first_seen, lead_id")
        live = self.settings["mode"] == "live"
        if queue:
            self.detail = f"{len(queue)} new lead(s) to work"
        for lead_id, name in queue:
            if self.quit.is_set() or self.paused or not self.settings["enabled"]:
                return
            self.warn_session_end()  # a long queue must not swallow the 15-minute warning
            if self.testing and not self.testing.get("done") and self.testing["lead_id"] == lead_id:
                continue  # the one-lead test is working on it
            if live and not self.in_hours():
                self.detail = f"{len(queue)} new leads wait for sending hours ({self.settings['hours']['start']}-{self.settings['hours']['end']})"
                return
            cap = self.settings["daily_cap"]
            if live and cap and self.counts()["today"] >= cap:
                self.detail = f"Today's limit of {cap} new leads is reached; the rest wait for tomorrow"
                return
            if self.app.operation.locked():
                return  # the dashboard is in use: next round
            if self.work_lead(lead_id, name, live) == "signed_out":
                self.signed_out()
                return
        if queue:
            self.detail = f"Checked: {len(queue)} new lead(s) handled; see Activity"

    def work_lead(self, lead_id, name, live, test=False):
        with self.working:
            return self._work_lead(lead_id, name, live, test)

    def _halt(self, live, test=False):
        """Why the next step of a lead must wait, checked right before every step (not only before each lead): a Pause, a
        switch to Watch only or Off, or the end of sending hours stops what is still pending for this lead at once."""
        if self.quit.is_set():
            return "The tool is stopping"
        if self.paused:
            return "Paused"
        if live and not test:
            if not self.settings["enabled"]:
                return "Autopilot was turned off"
            if self.settings["mode"] != "live":
                return "Switched to Watch only"
        if live and not self.in_hours():
            return "Outside sending hours"
        return None

    def _work_lead(self, lead_id, name, live, test=False):
        self._set(lead_id, "working")
        self.state, self.detail = "working", f"Working on {name}"
        # When this lead was first worked: what Autopilot itself did since then is not "recent contact" for its next steps.
        key = "autopilot:started:" + lead_id
        started = float(self.app.ledger.get_meta(key) or 0) or time.time()
        self.app.ledger.set_meta(key, str(started))
        self._keep_row(lead_id)
        # Steps already finished for this lead (sent, skipped for a reason, or unconfirmed) are never run again;
        # a step that failed before anything was clicked is tried again at the next check, up to MAX_TRIES times.
        # Watch-only results are kept apart: what was only shown is never taken for something done.
        mode = "live" if live else "watch"
        steps_key, tries_key = f"autopilot:steps:{mode}:{lead_id}", f"autopilot:tries:{mode}:{lead_id}"
        finished = json.loads(self.app.ledger.get_meta(steps_key) or "{}")
        outcome = [(s, st, d) for s, (st, d) in finished.items()]
        for step in STEPS:
            if not self.settings["steps"][step] or step in finished:
                continue
            contacted = next((d for s, st, d in outcome if st == "skipped" and d.startswith("Contacted within")), None)
            if contacted:
                # The customer replied or someone was in touch since this lead entered the report: the rest is stopped.
                reason = "Stopped: " + contacted
                outcome.append((step, "skipped", reason))
                self.log(lead_id, name, step, "skipped", reason)
                finished[step] = ("skipped", reason)
                self.app.ledger.set_meta(steps_key, json.dumps(finished))
                continue
            if not self.configured(step):
                outcome.append((step, "skipped", "Not set up yet: choose it in Settings"))
                self.log(lead_id, name, step, "skipped", "Not set up yet: choose it in Settings")
                continue
            halt = self._halt(live, test)
            if halt:
                # Nothing of this step was done. Steps already done stay done; the rest waits (the lead stays in the queue).
                self.log(lead_id, name, step, "waiting", f"{halt}: this step and the rest of this lead wait")
                self._set(lead_id, "new", halt)
                return
            try:
                own = [d for st, d in finished.values() if st == "sent"]  # the Contact History entries this lead's earlier steps made
                self.app.autopilot_using = True
                try:
                    row, error = self.app.run_single(lead_id, name, step, self.step_config(step, started, lead_id, own), dry=not live)
                finally:
                    self.app.autopilot_using = False
            except ValueError as exc:
                if "Another CRM operation" in str(exc):
                    self._set(lead_id, "new")  # the dashboard took over: this lead is worked next round
                    return
                row, error = {"status": "failed", "detail": str(exc)}, str(exc)
            status, detail = row.get("status", "failed"), row.get("detail") or error or ""
            if status == "skipped" and detail.startswith("Unresolved earlier attempt"):
                status = "uncertain"  # an earlier try was clicked and never confirmed (a timeout, a restart): never a plain skip
            if status == "skipped" and detail.startswith("Daily sending limit reached"):
                # The tool's own daily limit (only when limits are switched on): nothing was done; this step waits for tomorrow.
                self.log(lead_id, name, step, "waiting", "Daily sending limit reached; this lead waits for tomorrow")
                self._set(lead_id, "new", "Daily sending limit reached")
                return
            if status == "skipped" and detail.startswith("Stopped"):
                # Someone pressed Stop on the dashboard: nothing was done, and this lead is simply worked later.
                self.log(lead_id, name, step, "stopped", "Stopped from the dashboard; this lead is worked at the next check")
                self._set(lead_id, "new", "Stopped from the dashboard")
                return
            self.log(lead_id, name, step, status, detail)
            outcome.append((step, status, detail))
            if status == "uncertain":
                # Clicked, not confirmed: recorded at once and never tried again (the ledger blocks it until resolved).
                finished[step] = (status, detail)
                self.app.ledger.set_meta(steps_key, json.dumps(finished))
                self.alert("Autopilot could not confirm an action", f"{name}: {step} ({detail[:150]}). Check Contact History, then resolve it on the dashboard.")
                if self._signed_out_text(detail) or self._signed_out_text(error or ""):
                    self._set(lead_id, "new", "Waiting for Momentum sign-in")
                    return "signed_out"
                continue
            if status != "sent" and (self._signed_out_text(detail) or self._signed_out_text(error or "")):
                # Nothing more can be done without Momentum. Steps already done stay done (the ledger blocks repeats).
                self._set(lead_id, "new", "Waiting for Momentum sign-in")
                return "signed_out"
            if status != "failed":
                finished[step] = (status, detail)
                self.app.ledger.set_meta(steps_key, json.dumps(finished))
        failed = [(s, d) for s, st, d in outcome if st == "failed"]
        if failed:
            tries = int(self.app.ledger.get_meta(tries_key) or 0) + 1
            self.app.ledger.set_meta(tries_key, str(tries))
            if tries < MAX_TRIES:
                self._set(lead_id, "new", f"Try {tries} of {MAX_TRIES} failed ({', '.join(s for s, _ in failed)}); trying again at the next check")
                return
            self.alert("Autopilot gave up on a step", f"{name}: " + "; ".join(f"{s} failed {MAX_TRIES} times ({d[:150]})" for s, d in failed))
        done = "done" if live else "watched"
        summary = "; ".join(f"{s}: {st}" for s, st, _ in outcome) or "no steps turned on"
        self._set(lead_id, done, summary)
        if self.settings["alerts"].get("each_lead"):
            words = {"sent": "done", "dry-run": "ready (watch only)", "skipped": "skipped", "failed": "failed", "uncertain": "not confirmed"}
            lines = [f"{s.capitalize()}: {words.get(st, st)}" + (f" - {d}" if st in ("skipped", "failed", "uncertain") else "") for s, st, d in outcome]
            self.alert(("New lead worked: " if live else "New lead (watch only): ") + name, "\n".join(lines))

    @staticmethod
    def _signed_out_text(text):
        return any(h in (text or "") for h in SIGNED_OUT_HINTS)

    def bridge_only(self):
        """Autopilot only ever works through Momentum Bridge (the always-on browser, or the person's own Chrome). The
        dashboard's other way in, a separate automation browser, needs its own sign-in and could open a window: never
        for Autopilot. Without Bridge, Momentum simply counts as not reachable (signed out) until it is back."""
        return {"connection": "bridge"} if self.app.config.get("connection") in ("bridge", "both") else {}

    def crm_config(self, **extra):
        return {**self.app.config, **self.bridge_only(), **extra}

    def configured(self, step):
        s = self.settings
        if step == "task":
            return bool(s["task"]["type"].strip())
        return bool(s[step].get("template_id") or s[step].get("custom"))

    def step_config(self, step, started, lead_id=None, own=()):
        s = self.settings
        # Never brings Momentum's tab (or any other) to the front, also when it runs in someone's own Chrome.
        config = {"channel": step, "own_steps_since": started, "own_entries": list(own), "no_focus": True, **self.bridge_only()}
        if lead_id and lead_id in self.rows:
            config["report_rows"] = {lead_id: self.rows[lead_id]}
        elif lead_id and self.app.ledger.get_meta("autopilot:row:" + lead_id):
            config["report_rows"] = {lead_id: json.loads(self.app.ledger.get_meta("autopilot:row:" + lead_id))}
        if step in ("text", "email"):
            chosen = s[step]
            if chosen.get("custom"):
                custom = chosen["custom"]
                config.update(template_id="custom", template_name=None,
                              custom={"subject": " ".join(str(custom.get("subject") or "").split())[:300] if step == "email" else "", "body": str(custom["body"]).strip()[:20000]})
            else:
                config.update(template_id=chosen.get("template_id") or "", template_name=chosen.get("template_name") or "")
        else:
            config.update(template_id="task", template_name="Call task", task=s["task"])
        return config

    # --- alerts -------------------------------------------------------------------------------
    def reconnect_link(self):
        """The address of the Autopilot page's sign-in screen, when the server has a public address (the cloud setup)."""
        base = (self.app.config.get("public_url") or "").rstrip("/")
        return base + "/?view=autopilot#signin" if base else ""

    def alert(self, title, body, link=""):
        """Push (any webhook, for example an ntfy.sh topic) and/or email. Logged once, with what really happened:
        delivered, failed (with why), or not set up. A failed alert is never fatal.
        With a link, tapping the phone notification opens it (ntfy's Click header)."""
        a = self.settings["alerts"]
        push, mail = bool(a.get("webhook_url")), bool(a.get("email_to") and a.get("smtp_host"))
        if not push and not mail:
            self.log("", "", "alert", "not set up", f"{title}: {body}"[:500])
            return
        problems = []
        if push:
            try:
                headers = {"Title": title.encode("ascii", "ignore").decode(), "Content-Type": "text/plain; charset=utf-8"}
                if link:
                    headers.update({"Click": link, "Tags": "warning", "Priority": "high"})
                req = urllib.request.Request(a["webhook_url"], data=body.encode("utf-8"), method="POST", headers=headers)
                urllib.request.urlopen(req, timeout=15).read()
            except Exception as exc:
                problems.append("phone: " + str(exc)[:150])
        if mail:
            try:
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = "Momentum autopilot: " + title, a.get("smtp_from") or a.get("smtp_user") or a["email_to"], a["email_to"]
                msg.set_content(body)
                port = int(a.get("smtp_port") or 587)
                connect = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
                with connect(a["smtp_host"], port, timeout=20) as smtp:
                    if port != 465:
                        smtp.starttls()
                    if a.get("smtp_user"):
                        smtp.login(a["smtp_user"], a.get("smtp_password") or "")
                    smtp.send_message(msg)
            except Exception as exc:
                problems.append("email: " + str(exc)[:150])
        tried = int(push) + int(mail)
        status = "delivered" if not problems else "failed" if len(problems) == tried else "partly delivered"
        self.log("", "", "alert", status, f"{title}: {body}"[:400] + (" (" + "; ".join(problems) + ")" if problems else ""))

    # --- page ---------------------------------------------------------------------------------
    def snapshot(self):
        log = [{"at": r[0], "lead_id": r[1], "name": r[2], "step": r[3], "status": r[4], "detail": r[5]}
               for r in self._db("SELECT * FROM autopilot_log ORDER BY at DESC LIMIT 150")]
        queue = [{"lead_id": r[0], "name": r[1], "state": r[2], "detail": r[3]} for r in self._db("SELECT lead_id, name, state, detail FROM seen WHERE state IN ('new', 'working', 'held') ORDER BY first_seen LIMIT 100")]
        bridge = self.app.bridge.status()
        found = [{"lead_id": r[0], "name": r[1], "state": r[2], "detail": r[3], "at": r[4]} for r in self._db(
            "SELECT lead_id, name, state, detail, first_seen FROM seen WHERE state IN ('watched', 'new', 'held', 'done') ORDER BY first_seen DESC LIMIT 20")]
        return {"state": self.state, "detail": self.detail, "paused": self.paused, "baseline_done": self.baseline_done(),
                "checks": list(reversed(self.checks)), "found": found, "testing": self.testing,
                "session_since": self.session_since, "last_session_hours": self.app.ledger.get_meta("autopilot:last_session_hours"),
                "session_end": self.session_forecast(),
                "last_sync": self.last_sync, "next_sync": self.next_sync, "in_hours": self.in_hours(), "counts": self.counts(),
                "settings": self.public_settings(), "log": log, "queue": queue, "choices": self.choices(),
                "browser": {"connected": bridge["connected"], "account": bridge["account"], "outdated": bridge["outdated"]}}

    def choices(self):
        out = {}
        for key in ("sms_templates", "email_templates", "task_types"):
            raw = self.app.ledger.get_meta("choices:" + key)
            out[key] = json.loads(raw) if raw else []
        out["my_templates"] = self.app.my_templates()
        return out

    def _wait_for_momentum(self, seconds=180):
        """A button on the page waits its turn while a report check (or the dashboard) is using Momentum, instead of
        failing with "another operation is running"."""
        if not self.app.operation.acquire(timeout=seconds):
            raise ValueError("Momentum is busy with a long task right now; try again in a few minutes")

    def refresh_choices(self):
        """Reads the saved email and text templates and the call task types from Momentum. Nothing is saved there."""
        app = self.app
        self._wait_for_momentum()
        try:
            with app.factory(self.crm_config(no_focus=True)) as crm:
                leads = crm.leads()
                app.ledger.set_meta("choices:email_templates", json.dumps(crm.templates(leads)))
                options = crm.channel_options(leads) if hasattr(crm, "channel_options") else {}
                if options.get("sms_templates"):
                    app.ledger.set_meta("choices:sms_templates", json.dumps(options["sms_templates"]))
                if hasattr(crm, "task_types"):
                    types = crm.task_types(leads, self.settings["task"])
                    if types:
                        app.ledger.set_meta("choices:task_types", json.dumps(types))
        finally:
            app.operation.release()
        return self.choices()

    def test_lead(self, lead_id, confirmation):
        """The whole workflow, for real, on one lead the person picked (seen by Autopilot, never one of the starting
        list), whether Autopilot is live or not. Same checks as always, and only within sending hours (it texts a real
        customer); the daily limit does not apply."""
        if " ".join(str(confirmation or "").split()).upper() != "TEST ONE LEAD":
            raise ValueError('Type TEST ONE LEAD to confirm')
        if self.app.config.get("mode") != "live":
            raise ValueError("This copy of the tool is in demo mode and cannot send")
        missing = [k for k in STEPS if self.settings["steps"][k] and not self.configured(k)]
        if missing:
            raise ValueError("Choose the " + ", ".join(missing) + " in Settings first")
        if not self.in_hours():
            hours = self.settings["hours"]
            raise ValueError(f"It is {datetime.now(self.zone).strftime('%a %I:%M %p').replace(' 0', ' ')} at the dealership: outside sending hours "
                             f"({hours['start']}-{hours['end']}). The test texts a real customer, so it waits for sending hours.")
        rows = self._db("SELECT name, state FROM seen WHERE lead_id=?", (str(lead_id),))
        if not rows or rows[0][1] in ("baseline", "working", "done"):
            raise ValueError("Pick a lead Autopilot found new (watched, waiting or held), not one of the starting list or one already worked")
        if (self.testing and not self.testing.get("done")) or not self.working.acquire(False):
            raise ValueError("Autopilot is working on a lead right now; try again in a minute")
        self.working.release()
        name = rows[0][0]
        self.testing = {"lead_id": str(lead_id), "name": name, "started": time.time(), "done": False}

        def run():
            try:
                self.log(str(lead_id), name, "test", "started", "Test on one lead: text, email and call task, for real")
                for attempt in range(20):
                    # A report check (or the dashboard) may be using Momentum: wait for it, never skip the test.
                    deadline = time.time() + 300
                    while self.app.operation.locked() and time.time() < deadline and not self.quit.is_set():
                        time.sleep(1)
                    result = self.work_lead(str(lead_id), name, True, test=True)
                    state = self._db("SELECT state, detail FROM seen WHERE lead_id=?", (str(lead_id),))[0]
                    if result == "signed_out" or not (state[0] == "new" and not state[1]):
                        break  # done, or waiting for a sign-in; "new" with no reason means Momentum was busy: try again
                    time.sleep(2)
                if result == "signed_out":
                    self.signed_out()
            except Exception as exc:
                self.log(str(lead_id), name, "test", "failed", str(exc)[:300])
            finally:
                self.testing = {**self.testing, "done": True}
        threading.Thread(target=run, daemon=True, name="autopilot-test").start()
        return {"started": True, "name": name}

    def probe(self, lead_id, fill_type=""):
        """Read only, for checking a live Momentum: how long the light report read takes, the lead page's action buttons,
        the numbers Momentum's text window offers, and the task screen's fields. Nothing is sent or saved: the text
        window is closed unsent and the task screen is dropped by reloading the lead."""
        if not str(lead_id or "").isdigit():
            raise ValueError("Give a lead number")
        lead_id = str(lead_id)
        app, out = self.app, {}
        self._wait_for_momentum()
        try:
            with app.factory(self.crm_config(no_focus=True)) as crm:
                bridge = crm.bridge
                t = time.time()
                leads = crm.leads(light=True)
                out["report"] = {"seconds": round(time.time() - t, 1), "my_leads": len(leads)}
                raw = bridge.agent("readLead", lead_id)
                out["lead"] = {"name": raw.get("name"), "phones": raw.get("phones"), "scheduled": raw.get("scheduled")}
                out["actions"] = bridge.agent("describeActions")
                try:
                    bridge.agent("openSms")
                    state = bridge.agent("smsState")
                    out["text_window"] = {"to": state.get("to"), "toText": state.get("toText"), "choices": state.get("toChoices")}
                except Exception as exc:
                    out["text_window"] = {"error": str(exc)[:300]}
                finally:
                    bridge.agent("closeComposer")
                try:
                    opened = bridge.agent("openTask", self.settings["task"].get("button_ids") or [])
                    out["task_screen"] = {"button": opened.get("button"), "where": opened.get("where"), "fields": opened.get("fields"), "said": opened.get("said")}
                    if fill_type:  # (read only)
                        # Fill it in as Autopilot would, read it back, and drop it (never saved).
                        from . import tasks
                        values, expect, label = tasks.plan(opened["fields"], {**self.settings["task"], "type": fill_type}, app.config["account_name"],
                                                           self.zone, "Probe only - not saved")
                        state = bridge.agent("fillTask", values)
                        out["task_fill"] = {"filled": values, "wrong": tasks.check(state, expect), "read_back": {f["name"]: f["value"] for f in state["fields"]},
                                            "trace": state.get("trace")}
                except Exception as exc:
                    out["task_screen"] = {"error": str(exc)[:300]}
                finally:
                    bridge.agent("openLead", lead_id)  # drops anything unsaved
                    bridge.agent("closeComposer")
        finally:
            app.operation.release()
        return out

    def pause(self, on):
        with self.lock:
            self.settings["paused"] = bool(on)
            self._write(self.settings)
        self.wake.set()
        return {"paused": self.paused}

    def run_now(self):
        self.wake.set()
        return {"ok": True}
