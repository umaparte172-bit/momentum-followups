import copy
from importlib.resources import files
import hashlib
import json
import re
import secrets
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import VERSION
from .adapters import adapter, live_adapter, playwright_adapter, Momentum
from .bridge import get_bridge
from .bridge_adapter import MomentumRefused, NotSent
from .full_report import FullReport
from .core import CHANNELS, LeadExcluded, Ledger, eligible, required_owner, fingerprint, personalize, placeholders, send_key

# A step held back because an earlier attempt at it was clicked but never confirmed (or interrupted): not a plain skip.
UNRESOLVED_ATTEMPT = "Unresolved earlier attempt: check Contact History, then resolve it on the dashboard"


def short_error(exc):
    """One readable line: browser libraries append long launch logs that do not belong in the interface."""
    text = str(exc).strip() or exc.__class__.__name__
    text = text.split("Browser logs:")[0].strip()
    line = text.splitlines()[0].strip() if text else exc.__class__.__name__
    if "has been closed" in line:
        line = "The automation browser was closed before the sign-in finished. Click Connect automation browser and try again."
    if "showing error page" in line:
        line = "Momentum could not be opened. Check your internet connection and that Momentum is signed in, then try again."
    return line[:240]


MAX_FAILURES_IN_A_ROW = 3
OUTAGE_WAIT = 60
QUICK_READY, QUICK_LOOKED, QUICK_MINIMUM = 10, 40, 25  # quick start: read this many ready messages, look at most at this many people
SHOWN_ROWS = 500  # the dashboard shows this many of a very long preview or run; the rest is kept and counted
AI_PARALLEL = 3  # leads the AI reviews at the same time (free keys allow about 10 to 20 requests a minute)
AI_REVIEW_MAX = 200  # leads in one AI review (free keys allow from 50 to a few hundred requests a day)
AI_REVIEW_TTL = 4 * 3600  # an AI review stays usable for Dry run and then the live send for this long


def valid_id(lead_id):
    return bool(re.fullmatch(r"\d{1,12}", lead_id or ""))


class Application:
    def __init__(self, config, factory=adapter, ai_factory=None):
        self.config = copy.deepcopy(config)
        self.factory = factory
        from . import ai
        self.ai_factory = ai_factory  # tests give a stand-in for the AI platform
        self.ai_settings = ai.load_settings(config["data_dir"])
        self.ai_reviews = {}
        self.ai_busy = False  # the AI step of a review (after Momentum was read): the dashboard shows it as busy
        self.ledger = Ledger(Path(config["data_dir"]) / "sends.sqlite", config.get("repeat_after_hours", 0))
        self.ledger.recover()
        self.operation = threading.Lock()
        self.guard = threading.RLock()
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.login_finished = threading.Event()
        self.login_pending = False
        self.worker = None
        self.previews = {}
        self.preview_jobs = {}
        self.reports = {}
        self.full = None
        self.full_at, self.full_current = None, False
        self.busy = False
        self.autopilot_using = False  # Autopilot holds Momentum for a short step (see _enter_operation)
        self.job = "Ready"
        self.error = None
        self.active_batch = None
        self.token = secrets.token_urlsafe(32)
        self.bridge = get_bridge(config["data_dir"])
        # What the single test proves: this account, on this Momentum, through these screens. A new build keeps it.
        proven = {k: config.get(k) for k in ("account_name", "allowed_origin", "crm_profile", "report_id", "selectors")}
        self.verification_key = "test:v2:" + hashlib.sha256(json.dumps(proven, sort_keys=True).encode()).hexdigest()
        if config.get("crm_profile") == "udc" and config["mode"] == "live":
            self._keep_earlier_tests()
        from .autopilot import Autopilot
        self.autopilot = Autopilot(self)

    def _keep_earlier_tests(self):
        """Tests passed under an earlier build count if their Contact History entry is by this account."""
        words = self.config["account_name"].split()
        sender = f"{words[-1]}, {' '.join(words[:-1])}" if len(words) > 1 else self.config["account_name"]
        for key, value in self.ledger.meta("test:"):
            found = re.fullmatch(r"test:[0-9a-f]{64}(:text|:call)?", key)
            if found and re.search(r"(?<!\w)" + re.escape(sender) + r"(?!\w)", value or ""):
                channel = (found.group(1) or ":email")[1:]
                if not self.ledger.get_meta(self.verification(channel)):
                    self.ledger.set_meta(self.verification(channel), value)

    def _enter_operation(self):
        if self.operation.acquire(False):
            return
        # Autopilot's own use of Momentum (a report check, one lead's steps) is short: a button pressed meanwhile waits for
        # it instead of failing. A batch or preview started from the dashboard still blocks a second one at once.
        if self.autopilot_using and self.operation.acquire(timeout=240):
            return
        raise ValueError("Another CRM operation is running")

    def load(self, owner):
        self._enter_operation()
        try:
            if self.ai_busy:
                raise ValueError("Another CRM operation is running: the AI review is still working")
            self.previews.pop(owner, None)
            self.ai_reviews.pop(owner, None)
            self.reports.pop(owner, None)
            self.full_current = False  # until this sync succeeds, the full report on screen is from an earlier one
            with self.factory(self.config) as crm:
                leads = crm.leads()
                templates = crm.templates(leads)
                everyone = getattr(crm, "full_rows", None)
                # People in the full report with a phone, for reading the text and Log Call choices.
                phoned = [r[0] for r in everyone or [] if len(r) > 8 and ("c" in r[8] or "p" in r[8]) and valid_id(r[0])][:12]
                options = (crm.channel_options(leads, phoned) if phoned else crm.channel_options(leads)) if hasattr(crm, "channel_options") else {}
                counts = getattr(crm, "report_counts", None)
                meta = getattr(crm, "full_meta", None)
            # An older extension sends only the account's own rows: no full view is better than an out-of-date one.
            self.full = FullReport(everyone, self.config["account_name"], self.config["timezone"], meta, self.config.get("source_column", "")) if everyone else None
            self.full_current, self.full_at = True, time.time()
            if self.full and counts is not None:
                counts = {**counts, "report_people": len(self.full.people)}
            if len(self.reports) >= 50:
                self.reports.clear()
                self.previews.clear()
            options = {"sms_templates": options.get("sms_templates", []), "call_options": options.get("call_options", {})}
            # The Log Call and text choices are the same for every lead: keep the last ones read, in case none could be read now.
            for key in ("sms_templates", "call_options"):
                if options[key]:
                    self.ledger.set_meta("choices:" + key, json.dumps(options[key]))
                elif self.ledger.get_meta("choices:" + key):
                    options[key] = json.loads(self.ledger.get_meta("choices:" + key))
            if templates:
                self.ledger.set_meta("choices:email_templates", json.dumps(templates))  # Autopilot's email list, kept current
            names = {x["id"]: x["name"] for x in leads}
            if self.full and required_owner(self.config) is None:
                names.update((p["id"], p["name"]) for p in self.full.people if valid_id(p["id"]))
            # Each lead's report status and last action, for the AI review (the report is the current CRM view).
            rows = {p["id"]: {"status": p.get("status"), "action": p.get("action")} for p in (self.full.people if self.full else [])}
            rows.update({x["id"]: {"status": x.get("status"), "action": x.get("action")} for x in leads})
            self.reports[owner] = {"ids": set(names), "names": names, "templates": templates, "rows": rows, **options}
            return {"leads": leads, "templates": templates, **options, "counts": counts, "my_templates": self.my_templates()}
        finally:
            self.operation.release()

    def full_report(self, data):
        """View and search the whole report. Who may be selected from it follows lead_scope."""
        report = self.full
        if report is None:
            return {"ready": False}
        if data.get("ids_only") is True:
            found = report.search(data.get("query", ""), data.get("salesperson", ""), data.get("status", ""), data.get("min_days", 0),
                                  data.get("sort", "created"), 1, 1, data.get("sources") or [], ids_only=True, reach=data.get("reach", ""))
            return {"ready": True, "ids": [i for i in found if valid_id(i)] if required_owner(self.config) is None else []}
        return {"ready": True, "can_select": required_owner(self.config) is None, "synced_at": self.full_at, "current": self.full_current, **report.search(data.get("query", ""), data.get("salesperson", ""), data.get("status", ""), data.get("min_days", 0),
                                               data.get("sort", "created"), data.get("page", 1), data.get("size", 50), data.get("sources") or [], reach=data.get("reach", ""))}

    def _inspect(self, crm, lead_id):
        """Momentum sometimes takes too long to open a page: try once more. Nothing has been sent or saved at this point."""
        try:
            return crm.inspect(lead_id)
        except LeadExcluded:
            raise
        except Exception as exc:
            if self.stop.is_set() or "Timed out waiting" not in str(exc):
                raise
            return crm.inspect(lead_id)

    def verification(self, channel):
        """The single authorized test is required once per channel (email, text, call log)."""
        return self.verification_key if channel == "email" else f"{self.verification_key}:{channel}"

    def _prepare(self, owner, ids, template, channel, call, custom):
        """Checks the request itself (who, which action, which message) before any lead is opened."""
        report = self.reports.get(owner)
        if not report:
            raise ValueError("Load the report in this tab first")
        if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
            raise ValueError("Invalid lead selection")
        ids = list(dict.fromkeys(ids))
        if not ids or (self.config["max_batch"] and len(ids) > self.config["max_batch"]):
            raise ValueError(f"Select 1–{self.config['max_batch']} leads" if ids else "Select at least one lead")
        if not set(ids).issubset(report["ids"]):
            raise ValueError("Selection contains leads outside the loaded report")
        channel = channel or "email"
        if channel not in CHANNELS:
            raise ValueError("Choose email, text, call log or call task")
        extra = {}
        if channel == "task":
            task = self.config.get("task") or {}
            if not (task.get("type") or "").strip():
                raise ValueError("Choose the call task type in Autopilot settings first")
            template, name = "task", "Call task: " + task["type"].strip()
            return report, ids, template, name, channel, extra
        if channel == "call":
            call = call if isinstance(call, dict) else {}
            options = report.get("call_options") or {}
            types = {t["id"]: t["name"] for t in options.get("types", [])}
            results = {r["id"]: r["name"] for r in options.get("results", [])}
            if not types or not results:
                raise ValueError("Momentum's Log Call choices could not be read. Sync the report again")
            if call.get("type") not in types or call.get("result") not in results:
                raise ValueError("Choose a call type and a call result")
            note = (call.get("note") if isinstance(call.get("note"), str) else "").strip()
            if not note:
                # Momentum's Log Call panel requires Call Notes: without one it saves nothing ("Please fill out the form completely").
                raise ValueError("Type a call note first: Momentum requires Call notes and saves nothing without them")
            template, name = "call:" + call["result"], "Call log: " + results[call["result"]]
            extra = {"call_type_id": call["type"], "call_result_id": call["result"], "call_result_name": results[call["result"]], "call_note": note[:2000]}
        elif template == "custom" or custom:
            custom = custom if isinstance(custom, dict) else {}
            subject = custom.get("subject") if isinstance(custom.get("subject"), str) else ""
            body = custom.get("body") if isinstance(custom.get("body"), str) else ""
            body = body.replace("\r\n", "\n").strip()
            if not body:
                raise ValueError("Write the message first")
            if channel == "email" and not subject.strip():
                raise ValueError("Write a subject for the email")
            if channel == "text" and len(body) > 1350:
                raise ValueError("A text can be at most 1350 characters")
            placeholders(subject + " " + body)
            label = custom.get("name") if isinstance(custom.get("name"), str) and custom.get("name").strip() else "Custom message"
            template, name = "custom", label.strip()[:80]
            extra = {"custom": {"subject": " ".join(subject.split())[:300] if channel == "email" else "", "body": body[:20000]}, "template_name": None}
        else:
            choices = report["templates"] if channel == "email" else report.get("sms_templates", [])
            if template not in {t["id"] for t in choices}:
                raise ValueError("Select a saved template from the loaded report")
            name = next(t["name"] for t in choices if t["id"] == template)
        return report, ids, template, name, channel, extra

    def preview(self, owner, ids, template, channel="email", call=None, quick=False, custom=None, contexts=None):
        """contexts: a dict to fill with each ready lead's CRM history and fields (for the AI review)."""
        self._enter_operation()
        try:
            # A failed request must invalidate the previous approval, too.
            self.previews.pop(owner, None)
            report, ids, template, name, channel, extra = self._prepare(owner, ids, template, channel, call, custom)
            messages = []
            # Quick start: a sample is previewed, and everyone else is checked once, right before their own send.
            quick = quick is True and len(ids) > QUICK_MINIMUM
            missing = self.full.unreachable(channel) if self.full and len(ids) > QUICK_MINIMUM else set()
            looked = ready = 0
            config = {**self.config, "template_id": template, "template_name": name, "channel": channel, **extra}
            self.stop.clear()
            checked = 0
            self.job = f"Checking lead 1 of {len(ids)}"
            with self.factory(config) as crm:
                failures, ended = 0, ""
                for number, lead_id in enumerate(ids, 1):
                    if self.stop.is_set() or ended:
                        if not ended and (len(ids) <= 15 or not any(not m["exclusion"] for m in messages)):
                            raise ValueError("Preview stopped")
                        # A long preview keeps what it has checked; the rest is simply not part of this approval.
                        messages.append({"id": lead_id, "name": report["names"].get(lead_id, lead_id), "email": "", "channel": channel,
                                         "exclusion": "Not checked: " + (ended or "the preview was stopped")})
                        continue
                    if lead_id in missing:
                        what = {"text": "phone number", "call": "phone number", "task": "phone number", "email": "email"}[channel]
                        messages.append({"id": lead_id, "name": report["names"].get(lead_id, lead_id), "email": "", "channel": channel,
                                         "exclusion": f"The report shows no {what} for this person"})
                        continue
                    if quick and ready >= QUICK_READY:
                        messages.append({"id": lead_id, "name": report["names"].get(lead_id, lead_id), "email": "", "channel": channel,
                                         "exclusion": None, "deferred": True})
                        continue
                    if quick and looked >= QUICK_LOOKED and not ready:
                        raise ValueError(f"None of the first {looked} people can be contacted this way; narrow the list with the filters")
                    if quick and looked >= QUICK_LOOKED:
                        ready = QUICK_READY  # enough to read: the rest are checked as they are sent
                        messages.append({"id": lead_id, "name": report["names"].get(lead_id, lead_id), "email": "", "channel": channel,
                                         "exclusion": None, "deferred": True})
                        continue
                    looked += 1
                    self.job = f"Checking a sample: {looked} looked at, {ready} ready" if quick else f"Checking lead {number} of {len(ids)}"
                    try:
                        lead = self._inspect(crm, lead_id)
                        lead["exclusion"] = eligible(lead, required_owner(config))
                        failures, checked = 0, checked + 1
                    except LeadExcluded as exc:
                        lead = {**exc.lead, "exclusion": exc.reason}
                        failures, checked = 0, checked + 1
                    except Exception as exc:
                        # One lead that will not load must not throw away the preview; several in a row means
                        # Momentum itself is not answering (signed out, closed tab), so stop and say so.
                        failures += 1
                        if failures >= MAX_FAILURES_IN_A_ROW and checked and (len(ids) > 15 or failures >= 2 * MAX_FAILURES_IN_A_ROW):
                            ended = "Momentum stopped answering"
                        elif failures >= MAX_FAILURES_IN_A_ROW and not checked:
                            raise ValueError(f"Momentum did not answer for {failures} leads in a row ({short_error(exc)}); check that Momentum is open and signed in")
                        lead = {"id": str(lead_id), "name": report.get("names", {}).get(lead_id) or str(lead_id), "email": "", "channel": channel,
                                "exclusion": "Could not be checked this time: " + short_error(exc)}
                    if not lead["exclusion"] and self.ledger.blocked(lead):
                        lead["exclusion"] = "Duplicate or unresolved send attempt"
                    if not lead["exclusion"] and channel == "email" and (not lead.get("subject", "").strip() or not lead.get("body", "").strip()):
                        raise ValueError("The email has an empty subject or body")
                    if not lead["exclusion"] and channel == "text" and not lead.get("body", "").strip():
                        raise ValueError("The text message is empty")
                    lead["channel"] = channel
                    ready += not lead["exclusion"]
                    if contexts is not None and not lead["exclusion"] and hasattr(crm, "ai_context"):
                        contexts[lead["id"]] = crm.ai_context(lead_id)
                    messages.append(lead)
            # A long list takes long to read through, and every lead is rechecked before its send anyway.
            ttl = max(config["preview_ttl_seconds"], 60 * len(ids)) if len(ids) > 15 else config["preview_ttl_seconds"]
            result = {"id": secrets.token_urlsafe(32), "expires": time.time()+ttl, "template": template, "template_name": name,
                      "channel": channel, "extra": extra, "messages": messages}
            self.previews[owner] = result
            return result
        finally:
            if not self.busy:
                self.job = "Ready"
            self.operation.release()

    def start_preview(self, owner, ids, template, channel="email", call=None, quick=False, custom=None, ai_review=False):
        """Previews in the background: the full list takes over an hour, longer than a browser keeps one request open.
        With ai_review, each lead that passes the tool's own checks is also read by the AI (see review_with_ai)."""
        if (self.operation.locked() and not self.autopilot_using) or self.ai_busy:
            raise ValueError("Another CRM operation is running")
        # A new preview replaces an earlier AI review: only the latest one can be approved. (Stop is cleared by preview()
        # itself once it holds Momentum, never here: a Stop pressed for an Autopilot step still holds.)
        self.ai_reviews.pop(owner, None)
        if ai_review:
            if channel not in ("email", "text"):
                raise ValueError("The AI review is for emails and texts")
            if not self.ai_settings.get("api_key"):
                raise ValueError("Add an AI API key in AI settings first")
            if isinstance(ids, list) and len(ids) > AI_REVIEW_MAX:
                raise ValueError(f"Review at most {AI_REVIEW_MAX} leads at a time with the AI")
            self.ai_reviews.pop(owner, None)
        job = {"id": secrets.token_urlsafe(16), "done": False, "result": None, "error": None}
        if len(self.preview_jobs) >= 50:
            self.preview_jobs.clear()
        self.preview_jobs[owner] = job

        def work():
            try:
                if ai_review:
                    contexts = {}
                    # Busy from the start, so nothing slips in between reading Momentum and asking the AI.
                    self.ai_busy = True
                    try:
                        result = self.preview(owner, ids, template, channel, call, False, custom, contexts)
                        # The AI's proposals are not an approval: Alex reviews them, then approves (ai_approve).
                        if self.previews.get(owner) is result:
                            self.previews.pop(owner, None)
                        job["result"] = self.review_with_ai(owner, result, contexts)
                    finally:
                        self.ai_busy = False
                else:
                    job["result"] = self.preview(owner, ids, template, channel, call, quick, custom)
            except Exception as exc:
                job["error"] = short_error(exc)
            finally:
                job["done"] = True

        threading.Thread(target=work, daemon=True).start()
        return {"job": job["id"]}

    # --- AI review ----------------------------------------------------------------------------
    def review_with_ai(self, owner, result, contexts):
        """Asks the AI about every lead the tool's own checks let through. Leads the tool skipped never reach the AI.
        Returns the review the dashboard shows; nothing in it is sent until Alex approves it (ai_approve)."""
        from . import ai
        from zoneinfo import ZoneInfo
        provider = self.ai_provider()
        ready = [m for m in result["messages"] if not m["exclusion"] and not m.get("deferred")]
        state = {"stopped": None, "done": 0, "slow": 0}
        lock = threading.Lock()
        self.job = f"AI review: 0 of {len(ready)} leads"
        template_name = result.get("template_name") if result["template"] != "custom" else (result.get("extra", {}).get("custom") or {}).get("name") or result.get("template_name")
        report_rows = (self.reports.get(owner) or {}).get("rows", {})
        fatal = re.compile(r"refused the API key|no model named|limit for this key|could not be reached|no credit left|privacy settings|"
                           r"model is chosen|could not be recognized|Add an API key|not answering right now|the review was stopped|"
                           r"is busy right now")

        def pause(seconds):  # the AI client's waits between tries end at once when Stop is pressed
            if self.stop.wait(seconds):
                raise ai.AIUnavailable("the review was stopped")

        if hasattr(provider, "sleep"):
            provider.sleep = pause

        def ask(message):
            with lock:
                if self.stop.is_set() and not state["stopped"]:
                    state["stopped"] = "the review was stopped"
                stopped = state["stopped"]
            context = contexts.get(message["id"])
            if stopped:
                message["ai"] = {**ai._flagged(f"Not reviewed by the AI: {stopped}", message, result["channel"]), "unreviewed": True}
                return
            if not context:
                message["ai"] = ai._flagged("No CRM history could be read for this lead", message, result["channel"])
                return
            now = datetime.now(ZoneInfo(self.config["timezone"]))
            context = {**context, "report_row": context.get("report_row") or report_rows.get(message["id"]), "template_name": template_name}
            verdict, payload = ai.review(provider, message, context, result["channel"], self.config["account_name"], context["parse_when"], now)
            message["ai"] = verdict
            # What the AI was shown (already stripped of anything personal), so the reason can be checked against it.
            message["ai_seen"] = {"fields": payload["crm_fields"], "facts": payload["facts"], "history": payload["history_newest_first"]}
            if verdict.get("unavailable"):
                verdict["unreviewed"] = True
                with lock:  # the leads not asked yet are not sent to a platform that cannot answer
                    state["slow"] += "did not answer within" in verdict["reason"]
                    if fatal.search(verdict["reason"]) or state["slow"] >= 2:
                        state["stopped"] = state["stopped"] or verdict["reason"].replace("AI not available: ", "")

        def one(message):
            try:
                ask(message)
            except Exception as exc:  # one lead the tool could not prepare must not lose the whole review
                message["ai"] = ai._flagged("The AI review failed for this lead: " + short_error(exc), message, result["channel"])
            with lock:
                state["done"] += 1
                self.job = f"AI review: {state['done']} of {len(ready)} leads"

        # The first lead that can be asked goes on its own, so a refused key, a limit or a missing model is found with one
        # request; then a few leads at a time (a free model takes about 20 seconds a lead). Each answer stays with its lead.
        first = next((i for i, m in enumerate(ready) if contexts.get(m["id"])), len(ready))
        for message in ready[:first + 1]:
            one(message)
        with ThreadPoolExecutor(max_workers=AI_PARALLEL) as pool:
            list(pool.map(one, ready[first + 1:]))
        if not self.busy:
            self.job = "Ready"
        review = {"id": secrets.token_urlsafe(24), "expires": time.time() + AI_REVIEW_TTL, "template": result["template"],
                  "template_name": result.get("template_name"), "channel": result["channel"], "extra": result.get("extra", {}),
                  "messages": result["messages"]}
        self.ai_reviews[owner] = review
        # Leads the AI never answered for (a limit, Stop, a platform problem) are counted apart from its own "flag" decisions.
        counts = Counter("not_reviewed" if m["ai"].get("unreviewed") else m["ai"]["decision"] for m in result["messages"] if m.get("ai"))
        return {**review, "review": True, "counts": dict(counts), "total": len(result["messages"]),
                "ready": sum(not m["exclusion"] for m in result["messages"]), "stopped": state["stopped"]}

    def ai_provider(self):
        from . import ai
        return self.ai_factory(self.ai_settings) if self.ai_factory else ai.provider(self.ai_settings)

    def ai_approve(self, owner, data):
        """Turns the reviewed list, as Alex edited it, into the approval the Send flow uses (Dry run or live).
        Every included lead is checked again right before its own send, with the approved message."""
        from . import ai
        review = self.ai_reviews.get(owner)
        if not review or review["id"] != data.get("review_id") or review["expires"] < time.time():
            raise ValueError("This AI review is no longer available; review again")
        items = data.get("items")
        if not isinstance(items, list) or any(not isinstance(i, dict) for i in items):
            raise ValueError("Invalid review")
        chosen = {str(i.get("id")): i for i in items}
        channel, messages, by_lead = review["channel"], [], {}
        for m in review["messages"]:
            base = {"id": m["id"], "name": m["name"], "email": m.get("email", ""), "channel": channel, "to": m.get("to")}
            verdict = m.get("ai") or {}
            if m["exclusion"]:
                messages.append({**base, "exclusion": m["exclusion"]})
                continue
            item = chosen.get(m["id"]) or {}
            if item.get("include") is not True:
                messages.append({**base, "exclusion": f"Left out in the AI review ({verdict.get('label', 'not reviewed')}): {verdict.get('reason', '')}".strip(": ")[:500],
                                 "ai_decision": verdict.get("decision"), "ai_reason": verdict.get("reason")})
                continue
            if verdict.get("decision") == "flag" and item.get("confirmed") is not True:
                raise ValueError(f"{m['name']} is flagged for your review: confirm it before including it")
            subject = " ".join(str(item.get("subject") or "").split())[:300] if channel == "email" else ""
            body = str(item.get("body") or "").replace("\r\n", "\n").strip()
            if not body:
                raise ValueError(f"The message for {m['name']} is empty")
            if channel == "email" and not subject:
                raise ValueError(f"The email for {m['name']} has no subject")
            if channel == "text" and len(body) > 1350:
                raise ValueError(f"The text for {m['name']} is longer than 1350 characters")
            if len(body) > 20000:
                raise ValueError(f"The message for {m['name']} is longer than 20,000 characters")
            try:
                placeholders(subject + " " + body)
            except ValueError as exc:
                raise ValueError(f"{m['name']}: {exc}") from exc
            try:  # a {placeholder} typed into a card is filled in for this lead now: what is approved is what goes out
                subject, body = personalize(subject, m, self.config["account_name"]), personalize(body, m, self.config["account_name"])
            except LeadExcluded as exc:
                raise ValueError(f"{m['name']}: {exc.reason}") from exc
            if ai.REMOVED_MARKER.search(subject + " " + body):
                raise ValueError(f"The message for {m['name']} still has a [removed detail] marker: write it in or take it out")
            unchanged = body == (m.get("body") or "").replace("\r\n", "\n").strip() and (channel != "email" or subject == " ".join((m.get("subject") or "").split()))
            if not unchanged and ai.PLACEHOLDER_LIKE.search(subject + " " + body):  # "[Customer Name]", "<first_name>": sent as typed
                raise ValueError(f"The message for {m['name']} still has a placeholder such as [Customer Name]: write it in or take it out")
            # Edited by Alex: different from what the AI proposed (a rewrite the AI wrote is not an edit of his).
            proposed_body, proposed_subject = (verdict.get("body") or "").replace("\r\n", "\n").strip(), " ".join((verdict.get("subject") or "").split())
            if proposed_body:
                edited = body != proposed_body or (channel == "email" and subject != proposed_subject)
            else:  # skipped, not reviewed, or flagged without a draft: Alex's message against his own template
                edited = not unchanged
            if not (unchanged and review["template"] != "custom"):
                by_lead[m["id"]] = {"subject": subject, "body": body}  # this lead's own message
            messages.append({**base, "exclusion": None, "deferred": True, "subject": subject, "body": body,
                             "ai_decision": verdict.get("decision"), "ai_reason": verdict.get("reason"), "edited": edited})
        ready = sum(not m["exclusion"] for m in messages)
        if not ready:
            raise ValueError("No lead is included: switch Include on for the messages to send")
        preview = {"id": secrets.token_urlsafe(32), "expires": time.time() + max(self.config["preview_ttl_seconds"], AI_REVIEW_TTL),
                   "template": review["template"], "template_name": review.get("template_name"), "channel": channel,
                   "extra": {**review.get("extra", {}), "custom_by_lead": by_lead}, "messages": messages}
        self.previews[owner] = preview
        return {"id": preview["id"], "expires": preview["expires"], "ready": ready, "total": len(messages), "deferred": 0,
                "channel": channel, "messages": [{k: v for k, v in x.items() if k != "deferred"} for x in messages]}

    def ai_settings_view(self):
        from . import ai
        return ai.public(self.ai_settings)

    def ai_save(self, data):
        """Platform, key, model and (for another platform) its API address. A new key or platform clears the model unless
        one is given, so the test picks one that this key may use. With "test": the new settings are tested first and kept
        only if the platform accepts them (a mistyped new key never replaces a working one)."""
        from . import ai
        with self.guard:
            settings = self._ai_candidate(data)
        if data.get("test") is True:
            wanted = settings.get("model") or ""
            platform, model, models = ai.test_key(settings, self.ai_factory)
            settings = {**settings, "model": model, "tested_at": time.time()}
            if settings.get("provider", "auto") == "auto" and platform != ai.platform_of(settings):
                settings["provider"] = platform  # an ambiguous key: keep the platform that accepted it
            with self.guard:
                ai.save_settings(self.config["data_dir"], settings)
                self.ai_settings = settings
            note = f"The model {wanted} did not answer with this key, so {model} is used instead" if wanted and wanted != model else ""
            return {**self.ai_settings_view(), "models": models[:40], "note": note}
        with self.guard:
            ai.save_settings(self.config["data_dir"], settings)
            self.ai_settings = settings
        return self.ai_settings_view()

    def _ai_candidate(self, data):
        """The AI settings with this change, checked (nothing is saved here)."""
        from . import ai
        settings = dict(self.ai_settings)
        before = ai.platform_of(settings)
        new_key = isinstance(data.get("api_key"), str) and bool(data["api_key"].strip())
        if isinstance(data.get("provider"), str):
            chosen = data["provider"].strip() or "auto"
            if chosen != "auto" and chosen not in ai.PROVIDERS:
                raise ValueError("Unknown AI platform")
            settings["provider"] = chosen
        if isinstance(data.get("api_key"), str) and data["api_key"].strip():
            key = data["api_key"].strip()
            if not re.fullmatch(r"[A-Za-z0-9_\-.]{16,400}", key):
                raise ValueError("That does not look like an API key")
            settings["api_key"] = key
            if not isinstance(data.get("model"), str):
                settings["model"] = ""
        if data.get("clear_key") is True:
            settings["api_key"] = ""
        platform = ai.platform_of(settings)
        if isinstance(data.get("base_url"), str):
            address = data["base_url"].strip().rstrip("/")
            if address and not re.fullmatch(r"https://[^\s/?#@]+(/[^\s?#@]*)?|http://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/[^\s?#@]*)?", address):
                raise ValueError("The API address must start with https:// (or http://localhost for a model on this computer), without a name or password in it")
            settings["base_url"] = address
        if platform != "custom":
            settings["base_url"] = ""  # a platform's own address: the key is never sent anywhere else
        elif not settings.get("base_url"):
            raise ValueError("Type the platform's API address (it usually ends in /v1)")
        # Another platform, or another address for "Other platform", with the old key: the key is pasted again unless it is
        # recognizably this platform's own, so a key is never sent somewhere it was not meant for.
        known = ai.detect(settings.get("api_key"))
        moved = platform != before or (platform == "custom" and settings.get("base_url") != self.ai_settings.get("base_url"))
        if moved and not new_key and settings.get("api_key") and platform not in known:
            label = ai.PROVIDERS.get(platform, {}).get("label", "this platform") if platform != "custom" else "this platform"
            label = "this address" if platform == "custom" else label
            raise ValueError(f"Paste the API key for {label} as well: the saved key is not sent to a new platform or address")
        if platform != before and not isinstance(data.get("model"), str):
            settings["model"] = ""
        if isinstance(data.get("model"), str):
            model = data["model"].strip()
            if model and not re.fullmatch(r"[A-Za-z0-9_\-.:/@]{2,120}", model):
                raise ValueError("Invalid model name")
            settings["model"] = model
        if settings != self.ai_settings:
            settings["tested_at"] = None
        return settings

    def ai_test(self):
        """Checks the key with its platform, finds the models it may use and keeps one that really answers
        (the chosen one if it does)."""
        from . import ai
        tested = dict(self.ai_settings)
        platform, model, models = ai.test_key(tested, self.ai_factory)
        with self.guard:
            if any(self.ai_settings.get(k) != tested.get(k) for k in ("api_key", "provider", "base_url", "model")):
                raise ValueError("The AI settings changed during the test; click Save & test key again")
            settings = dict(self.ai_settings)
            settings["model"] = model
            if settings.get("provider", "auto") == "auto" and platform != ai.platform_of(settings):
                settings["provider"] = platform  # an ambiguous key: keep the platform that accepted it
            settings["tested_at"] = time.time()
            ai.save_settings(self.config["data_dir"], settings)
            self.ai_settings = settings
        return {**self.ai_settings_view(), "models": models[:40]}

    def preview_result(self, owner, job_id):
        job = self.preview_jobs.get(owner)
        if not job or job["id"] != job_id:
            raise ValueError("This preview is no longer available; preview again")
        if not job["done"]:
            return {"done": False, "job": self.job}
        del self.preview_jobs[owner]
        if job["error"]:
            raise ValueError(job["error"])
        whole = job["result"]
        # The first page of a very long preview: ready ones first, so there is something to read.
        shown = [m for m in whole["messages"] if not m.get("deferred")]
        shown = sorted(shown, key=lambda m: bool(m["exclusion"]))[:SHOWN_ROWS] if len(shown) > SHOWN_ROWS else shown
        deferred = sum(bool(m.get("deferred")) for m in whole["messages"])
        return {"done": True, "preview": {**whole, "messages": shown, "total": len(whole["messages"]),
                                          "ready": sum(not m["exclusion"] for m in whole["messages"]), "deferred": deferred}}

    def run(self, owner, data):
        self._enter_operation()
        handed_off = False
        try:
            if self.ai_busy:
                raise ValueError("Another CRM operation is running: the AI review is still working")
            status = self.bridge.status()
            if not data.get("dry_run") and self.config.get("connection") in ("bridge", "both") and status["outdated"]:
                # An old extension next to a new tool is how a client ended up with the old, slow call log that stopped batches.
                raise ValueError(f"Chrome is still running an old Momentum Bridge ({status['version'] or 'older than 1.8.0'}); "
                                 f"this build needs {status['expected_version']}. Click Reload extension at the top of the page "
                                 f"(or the reload arrow on Momentum Bridge in chrome://extensions), then try again. Nothing was sent.")
            if data.get("direct") is True:
                # Send without a preview: every person is checked once, right before their own action, and skipped if anything is wrong.
                preview = self._direct(owner, data)
            else:
                preview = self.previews.get(owner)
                if not preview or preview["id"] != data.get("preview_id") or preview["expires"] < time.time():
                    raise ValueError("Preview is missing, expired, or belongs to another tab; preview again")
            dry = data.get("dry_run") is not False
            test = data.get("test") is True
            messages = copy.deepcopy(preview["messages"])
            selected = [m for m in messages if not m["exclusion"]]
            if not selected:
                raise ValueError("No eligible leads in this preview")
            if not dry:
                if self.config["mode"] != "live":
                    raise ValueError("Live sending needs live mode; run setup-macos.sh to create the live configuration")
                if " ".join(str(data.get("authorization") or "").split()).upper() != "SEND APPROVED EMAILS":
                    raise ValueError("Explicit live-send approval is required: type SEND APPROVED EMAILS in the approval box")
                if test and (len(selected) != 1 or selected[0].get("deferred")):
                    raise ValueError("Select exactly one eligible lead for the authorized test")
                if self.ledger.quota(self.config)["day_remaining"] < len(selected):
                    raise ValueError("Batch exceeds today's remaining allowance; select fewer leads or prepare the rest for tomorrow")
            batch = self.ledger.create_batch(messages, preview["template"], dry)
            self.previews.pop(owner, None)  # Consume approval before starting the worker.
            self.stop.clear()
            self.pause.clear()
            self.busy, self.error, self.active_batch = True, None, batch
            self.job = "Running batch"
            config = {**self.config, "template_id": preview["template"], "template_name": preview.get("template_name"),
                      "channel": preview.get("channel", "email"), **preview.get("extra", {})}
            if config["channel"] == "call":
                config["delay_seconds"] = 0  # a call log contacts nobody: no gap is needed between them
            self.worker = threading.Thread(target=self._run, args=(batch, messages, config, dry, test), daemon=True)
            self.worker.start()
            handed_off = True
            return {"batch": batch}
        finally:
            if not handed_off:
                if self.busy:
                    self.busy = False
                    self.worker = None
                    self.job = "Ready"
                    if self.active_batch:
                        self.ledger.recover()
                self.operation.release()

    def run_single(self, lead_id, name, channel, extra, dry):
        """One action for one lead, here and now (Autopilot): the same checks and ledger as a dashboard batch.
        Returns that lead's result row and the batch error, if any."""
        self._enter_operation()
        handed_off = False
        try:
            if self.ai_busy:  # the AI step shares Stop and the busy state: Autopilot works this lead at its next round
                raise ValueError("Another CRM operation is running: the AI review is still working")
            status = self.bridge.status()
            if not dry and self.config.get("connection") in ("bridge", "both") and status["outdated"]:
                raise ValueError(f"The always-on browser runs an old Momentum Bridge ({status['version'] or 'unknown'}); this build needs {status['expected_version']}")
            if not dry and self.config["mode"] != "live":
                raise ValueError("Live sending needs live mode")
            messages = [{"id": str(lead_id), "name": name, "email": "", "channel": channel, "exclusion": None, "deferred": True}]
            batch = self.ledger.create_batch(messages, "autopilot:" + channel, dry)
            self.stop.clear()
            self.busy, self.error = True, None  # the dashboard keeps showing its own last batch
            self.job = f"Autopilot: {channel} for {name}"
            config = {**self.config, **extra, "channel": channel, "autopilot_step": True}
            if channel in ("call", "task"):
                config["delay_seconds"] = 0
            handed_off = True
            self._run(batch, messages, config, dry, False)  # releases the operation lock
            rows = self.ledger.results(batch)
            return (rows[0] if rows else {"status": "failed", "detail": self.error or "No result"}), self.error
        finally:
            if not handed_off:
                self.operation.release()

    def _direct(self, owner, data):
        report, ids, template, name, channel, extra = self._prepare(owner, data.get("ids"), data.get("template"), data.get("channel") or "email",
                                                                    data.get("call"), data.get("custom"))
        missing = self.full.unreachable(channel) if self.full else set()
        what = {"text": "phone number", "call": "phone number", "task": "phone number", "email": "email"}[channel]
        messages = [{"id": i, "name": report["names"].get(i, i), "email": "", "channel": channel,
                     "exclusion": f"The report shows no {what} for this person" if i in missing else None, "deferred": i not in missing} for i in ids]
        return {"id": "direct", "template": template, "template_name": name, "channel": channel, "extra": extra, "messages": messages}

    def _run(self, batch, messages, config, dry, test):
        # The dashboard's Pause holds the dashboard's own batches. An Autopilot step is never held by it: a Pause left over
        # from an earlier batch (or pressed during a step) would otherwise keep Autopilot waiting, holding Momentum, for good.
        pause = threading.Event() if config.get("autopilot_step") else self.pause
        try:
            with self.factory(config) as crm:
                failures = waits = unsure = 0
                queue, retried, attempts = list(messages), set(), {}
                while queue:
                    original = queue.pop(0)
                    while pause.is_set() and not self.stop.wait(.1):
                        pass
                    if self.stop.is_set():
                        self.ledger.outcome(batch, original["id"], "skipped", "Stopped; eligible for a fresh preview")
                        continue
                    if original["exclusion"]:
                        self.ledger.outcome(batch, original["id"], "skipped", original["exclusion"])
                        continue
                    reserved = False
                    try:
                        if not dry:
                            if self.ledger.quota(config)["day_remaining"] <= 0:
                                self.ledger.outcome(batch, original["id"], "skipped", "Daily sending limit reached; prepare a retry for the next day")
                                continue
                            while not self.stop.is_set():
                                wait = max(self.ledger.hourly_wait_seconds(config), self.ledger.wait_seconds(config))
                                if wait <= 0:
                                    break
                                self.job = f"Waiting for the sending allowance ({int(wait // 60)} min {int(wait % 60)} s)" if wait > 5 else "Running batch"
                                self.stop.wait(min(wait, 5))
                            self.job = "Running batch"
                            if self.stop.is_set():
                                self.ledger.outcome(batch, original["id"], "skipped", "Stopped before sending")
                                continue
                        while pause.is_set() and not self.stop.wait(.1):
                            pass
                        if self.stop.is_set():
                            self.ledger.outcome(batch, original["id"], "skipped", "Stopped before recheck")
                            continue
                        while True:
                            try:
                                current = self._inspect(crm, original["id"])
                            except LeadExcluded as exc:
                                self.ledger.outcome(batch, original["id"], "skipped", exc.reason)
                                current = None
                                break
                            if not pause.is_set() or self.stop.is_set():
                                break
                            while pause.is_set() and not self.stop.wait(.1):
                                pass
                            if self.stop.is_set():
                                break
                        if current is None:
                            continue
                        reason = eligible(current, required_owner(config))
                        if not reason and self.ledger.blocked(current):
                            reason = (UNRESOLVED_ATTEMPT if self.ledger.unresolved({**current, "channel": config["channel"]})
                                      else "Duplicate or unresolved send attempt")
                        current["channel"] = config["channel"]
                        if original.get("deferred"):
                            # Not previewed on its own: the recipient and opt-outs were just checked; the message must not be empty.
                            if not reason and config["channel"] not in ("call", "task") and not (current.get("body") or "").strip():
                                reason = "The message came out empty for this person"
                            if not reason and config["channel"] == "email" and not (current.get("subject") or "").strip():
                                reason = "The email came out without a subject for this person"
                            if not reason and original.get("ai_decision") and original.get("body") is not None:
                                # An AI review approved this exact message for this lead: anything else (a connection that
                                # cannot send a lead's own message, a template changed in Momentum since) is not sent.
                                same = " ".join((current.get("body") or "").split()) == " ".join((original.get("body") or "").split())
                                if config["channel"] == "email":
                                    same = same and " ".join((current.get("subject") or "").split()) == " ".join((original.get("subject") or "").split())
                                if not same:
                                    reason = "The message is not the one approved in the AI review (the template may have changed); review this lead again"
                            # (an AI review's decision and reason stay with the lead's result)
                            self.ledger.describe(batch, original["id"], {**current, **{k: original[k] for k in ("ai_decision", "ai_reason", "edited") if k in original}})
                        elif not reason and fingerprint(current) != fingerprint(original):
                            reason = "Recipient or content changed after preview"
                        if self.stop.is_set():
                            reason = "Stopped during recheck; create a fresh preview for this lead"
                        if reason:
                            self.ledger.outcome(batch, original["id"], "skipped", reason)
                        elif dry:
                            self.ledger.outcome(batch, original["id"], "dry-run", "Dry run: lead rechecked and ready, nothing sent. Turn off Dry run to do it for real.")
                        elif self.ledger.reserve(current, batch, config):
                            reserved = True
                            try:
                                detail = crm.send(current)
                            except (NotSent, LeadExcluded):
                                # Nothing was clicked: withdraw the reservation, so the lead is free to be done again.
                                self.ledger.release(send_key(current)[0])
                                reserved = False
                                raise
                            self.ledger.finish(send_key(current)[0], "sent", detail)
                            self.ledger.outcome(batch, original["id"], "sent", detail)
                            if test:
                                self.ledger.set_meta(self.verification(config["channel"]), detail)
                        else:
                            self.ledger.outcome(batch, original["id"], "skipped", "Duplicate reservation blocked")
                    except LeadExcluded as exc:
                        self.ledger.outcome(batch, original["id"], "skipped", exc.reason)
                    except MomentumRefused as exc:
                        # Momentum answered with a message and nothing appeared in Contact History: skip this one, go on.
                        self.ledger.release(send_key(current)[0])
                        self.ledger.outcome(batch, original["id"], "skipped", "Momentum did not allow it: " + str(exc))
                        failures = 0
                    except Exception as exc:
                        if reserved:
                            # Clicked, but no Contact History entry could be confirmed yet. That lead stays blocked (never
                            # done twice) and is looked at again at the end; the batch goes on with the others.
                            self.ledger.outcome(batch, original["id"], "uncertain", str(exc))
                            if test:
                                # If a person confirms this one in Contact History, it counts as the authorized test.
                                self.ledger.set_meta("test-of:" + send_key(current)[0], self.verification(config["channel"]))
                            if getattr(crm, "last_attempt", None):
                                attempts[original["id"]] = (send_key(current)[0], crm.last_attempt, short_error(exc))
                            unsure, failures = unsure + 1, 0
                            if unsure >= MAX_FAILURES_IN_A_ROW:
                                # Several in a row means Momentum itself is not saving: stop rather than keep clicking.
                                self.error = "Momentum did not confirm several actions in a row; check Contact History. " + short_error(exc)
                                self.stop.set()
                            continue
                        # Nothing was clicked for this lead. It gets one more try at the end of the batch.
                        if original["id"] not in retried and not self.stop.is_set():
                            retried.add(original["id"])
                            queue.append(original)
                            self.ledger.outcome(batch, original["id"], "pending", "Will try again at the end: " + short_error(exc))
                        else:
                            self.ledger.outcome(batch, original["id"], "failed", str(exc))
                        failures += 1
                        if failures >= MAX_FAILURES_IN_A_ROW and waits < 10 and not self.stop.is_set():
                            # Momentum (or the connection to it) stopped answering: wait, then go on. Nothing is lost.
                            waits, failures = waits + 1, 0
                            self.job = f"Momentum is not answering; trying again in {OUTAGE_WAIT} seconds ({waits} of 10)"
                            self.stop.wait(OUTAGE_WAIT)
                            self.job = "Running batch"
                        elif failures >= MAX_FAILURES_IN_A_ROW:
                            self.error = short_error(exc)
                            self.stop.set()
                    else:
                        failures = waits = unsure = 0
                # A click that could not be confirmed at the time is looked up once more, now that Momentum had time.
                for lead_id, (key, attempt, first) in attempts.items():
                    try:
                        found = crm.recheck(attempt)
                    except Exception:
                        found = None
                    if found:
                        self.ledger.finish(key, "sent", found)
                        self.ledger.outcome(batch, lead_id, "sent", found)
                    else:
                        self.ledger.outcome(batch, lead_id, "uncertain", "Saved or not could not be confirmed, even when checked again at the end. "
                                            "Look at this lead's Contact History, then use Resolve an uncertain send. What happened: " + first)
        except Exception as exc:
            self.error = short_error(exc)
            for row in self.ledger.results(batch):
                if row["status"] == "pending":
                    self.ledger.outcome(batch, row["id"], "failed", str(exc))
        finally:
            self.ledger.complete(batch, "failed" if self.error else "stopped" if self.stop.is_set() else "complete")
            self.job, self.busy = "Ready", False
            self.operation.release()

    # --- my own templates ---------------------------------------------------------------------
    def _templates_file(self):
        return Path(self.config["data_dir"]) / "my-templates.json"

    def my_templates(self):
        try:
            items = json.loads(self._templates_file().read_text(encoding="utf-8"))
            return [t for t in items if isinstance(t, dict) and t.get("id") and t.get("channel") in ("email", "text")]
        except (OSError, ValueError):
            return []

    def save_template(self, data):
        name = " ".join(str(data.get("name") or "").split())[:80]
        channel, subject, body = data.get("channel"), str(data.get("subject") or ""), str(data.get("body") or "").replace("\r\n", "\n").strip()
        if not name:
            raise ValueError("Give the template a name")
        if channel not in ("email", "text"):
            raise ValueError("A template is for an email or a text")
        if not body or (channel == "email" and not subject.strip()):
            raise ValueError("Write the subject and the message first" if channel == "email" else "Write the message first")
        if channel == "text" and len(body) > 1350:
            raise ValueError("A text can be at most 1350 characters")
        placeholders(subject + " " + body)
        with self.guard:
            items = self.my_templates()
            found = next((t for t in items if t["id"] == data.get("id")), None) or next((t for t in items if t["name"].lower() == name.lower() and t["channel"] == channel), None)
            item = {"id": found["id"] if found else "my-" + secrets.token_hex(6), "name": name, "channel": channel,
                    "subject": " ".join(subject.split())[:300] if channel == "email" else "", "body": body[:20000]}
            items = [item if t is found else t for t in items] if found else items + [item]
            path = self._templates_file()
            path.with_suffix(".tmp").write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
            path.with_suffix(".tmp").replace(path)
        return {"template": item, "templates": items}

    def delete_template(self, data):
        with self.guard:
            items = [t for t in self.my_templates() if t["id"] != data.get("id")]
            path = self._templates_file()
            path.with_suffix(".tmp").write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
            path.with_suffix(".tmp").replace(path)
        return {"templates": items}

    def crm_entry(self):
        # Let the CRM handle its own authenticated-session redirects in the user's tab.
        url = self.config.get("dashboard_url") or self.config.get("login_url")
        if not url:
            raise ValueError("Configure the CRM login URL before opening CRM")
        Momentum(self.config).check_url(url)
        use_bridge = self.config.get("connection") in ("bridge", "both")
        if use_bridge:
            # Allow the Momentum Bridge extension in this browser to pair while the CRM tab opens.
            self.bridge.open_pairing()
        return {"url": url, "bridge": use_bridge}

    def login(self):
        if self.config.get("connection") == "bridge":
            raise ValueError("This workspace connects through your own browser: click Sign in to CRM")
        if self.config["mode"] == "demo" and not self.config.get("login_url"):
            raise ValueError("Set login_url and allowed_origin in configuration to connect your CRM; demo mode does not authenticate")
        self._enter_operation()
        self.busy, self.job, self.error = True, "Waiting for CRM sign-in", None
        self.stop.clear()
        self.login_finished.clear()
        self.login_pending = True
        def work():
            try:
                login_config = {**self.config, "headless": False}
                login_factory = (playwright_adapter if self.config.get("crm_profile") == "udc" else Momentum) if self.config.get("login_url") else self.factory
                with login_factory(login_config) as crm:
                    verified = crm.login(self.stop, self.login_finished) if self.config.get("login_url") else crm.login(self.stop)
                self.job = ("Signed in as " + self.config["account_name"]) if verified else "Browser session saved; CRM account verification still required"
            except Exception as exc:
                self.error, self.job = short_error(exc), "Sign-in failed"
            finally:
                self.busy = False
                self.login_pending = False
                self.operation.release()
        self.worker = threading.Thread(target=work, daemon=True)
        try:
            self.worker.start()
        except Exception:
            self.busy = self.login_pending = False
            self.worker = None
            self.job = "Ready"
            self.operation.release()
            raise
        return {"ok": True}

    def finish_login(self):
        if not self.login_pending:
            raise ValueError("No CRM sign-in is in progress")
        self.login_finished.set()
        return {"ok": True}

    def reload_extension(self):
        """Ask the Momentum Bridge extension to reload itself so it picks up updated files."""
        self._enter_operation()  # never in the middle of a run
        try:
            self.bridge.reload_extension()
        finally:
            self.operation.release()
        return {"ok": True}

    def crm_stats(self):
        """Today's counts from the CRM dashboard (for example Outbound Emails / SMS), when connected through the browser."""
        self._enter_operation()
        try:
            with self.factory(self.config) as crm:
                if not hasattr(crm, "dashboard"):
                    raise ValueError("The CRM counts are available when connected through your own browser")
                return {"counts": crm.dashboard()}
        finally:
            self.operation.release()

    def reconcile(self, data):
        self._enter_operation()
        try:
            if data.get("confirmation") != "I CHECKED CRM HISTORY":
                raise ValueError("Confirm that you checked CRM history")
            self.ledger.reconcile(data["lead_id"], data["resolution"], data["evidence"])
            test_of = self.ledger.get_meta("test-of:" + str(data["lead_id"]))
            if test_of and data["resolution"] == "sent":
                self.ledger.set_meta(test_of, data["evidence"])
            self.previews.clear()
            return {"ok": True}
        finally:
            self.operation.release()

    def snapshot(self):
        batches = [b for b in self.ledger.batches() if not str(b.get("template") or "").startswith("autopilot:")][:300]
        batch = self.active_batch or (batches[0]["id"] if batches else None)
        return {"version": VERSION, "busy": self.busy or self.operation.locked() or self.ai_busy, "login_pending": self.login_pending, "paused": self.pause.is_set(), "job": self.job, "error": self.error,
                "mode": self.config["mode"], "results": self.ledger.results(batch, SHOWN_ROWS), "result_counts": self.ledger.counts(batch), "batches": batches,
                "ledger": self.ledger.rows(SHOWN_ROWS), "quota": self.ledger.quota(self.config), "batch": batch,
                "test_verified": bool(self.ledger.get_meta(self.verification_key)),
                "tests_done": {c: bool(self.ledger.get_meta(self.verification(c))) for c in ("email", "text", "call")},
                "pacing": {"delay_seconds": self.config["delay_seconds"], "hourly_limit": self.config["hourly_limit"], "daily_limit": self.config["daily_limit"]},
                "connection": self.config.get("connection", "playwright"), "ai": self.ai_settings_view(),
                "active_connection": "bridge" if self.config.get("connection") in ("bridge", "both") and self.bridge.connected() else "automation",
                "session": self.autopilot.session_forecast() if getattr(self, "autopilot", None) else None,
                "bridge": {**self.bridge.status(), "extension_path": str(files("momentum").joinpath("extension"))}}
