"""AI review: the CRM timeline and what is (and is never) sent, the rules' safety checks on the AI's answer, the AI
platforms (Gemini, OpenRouter and the other chat-completions platforms, Anthropic), and the whole flow: review, edit, approve, Dry run and the live send of per-lead messages through Momentum Bridge."""
import json
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from momentum import ai
from momentum.settings import DEFAULTS
from momentum.service import Application
from tests.test_client_rules import LA, when
from tests.test_custom_and_calls import CustomBrowser, OWNER
from tests.test_channels import live_app, phone_lead
from tests.test_bridge import EXT

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=LA)


def parse(text):
    try:
        return datetime.strptime(text, "%m/%d/%Y %I:%M %p").replace(tzinfo=LA)
    except (TypeError, ValueError):
        return None


def row(days, method, text, by="Rivera, Alex Morgan"):
    stamp = (NOW - timedelta(days=days)).strftime("%m/%d/%Y %I:%M %p")
    return {"when": stamp, "method": method, "by": by, "text": f"{stamp} {method} {by} {text}"}


# --- privacy ----------------------------------------------------------------------------------------------------------
def test_contact_details_and_id_numbers_are_removed_but_dates_and_money_are_kept():
    text = ("Call me at (310) 555-0142 or 310.555.0142, mail ann.lee@gmail.com. SSN 123-45-6789, licence D1234567, "
            "acct 0012345678. Approved up to $28,000 on 2026-11-30, visit 11/30/2026, stock N12345, 2024 Altima.")
    out = ai.redact(text)
    for gone in ("555-0142", "555.0142", "ann.lee", "123-45-6789", "D1234567", "0012345678"):
        assert gone not in out
    for kept in ("$28,000", "2026-11-30", "11/30/2026", "N12345", "2024 Altima"):
        assert kept in out
    assert out.count("[phone]") >= 2 and "[email]" in out


def test_only_follow_up_fields_are_sent_never_personal_ones():
    fields = {"Sales Status": "Showroom Appear", "Vehicle of Interest": "2024 Altima SR", "Lead Source": "Walk-in", "Stage": "Negotiation",
              "Credit Status": "Approved - Capital One", "Mileage": "12,000", "First Name": "Ann", "Last Name": "Carter",
              "Address": "1 Main St", "Cell Phone": "(310) 555-0142", "Email": "a@b.com", "Date of Birth": "01/02/1990",
              "Driver License": "D1234567", "Employer": "Acme", "Monthly Income": "$5,000", "SSN": "123-45-6789", "VIN": "1N4BL4BV5PN000000"}
    out = ai.crm_fields(fields, {"status": "Active", "action": "Text Message (SMS)"})
    assert set(out) == {"Sales Status", "Last Action (report)", "Vehicle of Interest", "Lead Source", "Stage", "Credit Status", "Mileage"}
    assert out["Sales Status"] == "Showroom Appear"  # the lead page's own value is the current one


def test_the_timeline_is_dated_newest_first_and_leaves_out_documents_and_planned_rows():
    history = [row(30, "Email Outbound", "Template: Internet Lead Auto Response"),
               row(2, "Text Message (SMS) Inbound", "Is the blue Sentra still there? my cell 3105550142", by="Lee, Ann"),
               row(10, "Document Upload", "Pay stub.pdf"), row(9, "Attachment", "DL front.jpg"),
               row(-3, "Text Message (SMS) Outbound", "Scheduled text"),
               row(5, "Prospect Status", "Prospect Status changed to Showroom Appear"),
               row(4, "Remark", "Test drove the Sentra, left without numbers")]
    events = ai.timeline(history, parse, NOW)
    assert [e["type"] for e in events] == ["text", "note", "showroom", "email"]
    assert [e["from"] for e in events] == ["customer", "internal", "internal", "dealership"]
    assert events[0]["text"] == "Is the blue Sentra still there? my cell [phone]" and events[0]["days_ago"] == 2.0
    assert all("Pay stub" not in e["text"] and "DL front" not in e["text"] for e in events)


def test_facts_count_repeated_outreach_since_the_last_reply_and_see_conflicting_financing():
    events = ai.timeline([row(40, "Text Message (SMS) Inbound", "Maybe later", by="Kim, Dan"),
                          row(30, "Text Message (SMS) Outbound", "Template: Still in the market"),
                          row(20, "Email Outbound", "Template: Still intrested"),
                          row(10, "Text Message (SMS) Outbound", "Template: Still in the market"),
                          row(9, "Remark", "Capital One pre-approved up to $28,000"),
                          row(4, "Remark", "Westlake declined the credit app, needs a cosigner")], parse, NOW)
    f = ai.facts(events, {})
    assert f["dealership_messages_since_last_reply"] == 3
    assert f["same_template_repeated"] == {"still in the market": 2}
    assert f["last_customer_reply"]["days_ago"] == 40.0
    assert f["crm_mentions_approval"] and f["crm_mentions_financing_problem"] and f["approval_status_conflicting"]


# --- checks on the AI's answer ---------------------------------------------------------------------------------------
LEAD = {"id": "1", "name": "Ann Carter", "subject": "", "body": "Hi Ann, are you still looking? - Alex"}


def payload(**facts):
    base = {"crm_mentions_approval": False, "approval_status_conflicting": False}
    return {"facts": {**base, **facts}}


def answer(decision, message="", reason="Because of the 11/20 note", subject=""):
    return {"decision": decision, "reason": reason, "used": ["2026-11-20"], "subject": subject, "message": message}


def test_use_sends_the_chosen_message_itself_and_skip_sends_nothing():
    used = ai.check(answer("use", "something else entirely"), LEAD, "text", payload())
    assert used["decision"] == "use" and used["body"] == LEAD["body"]
    skipped = ai.check(answer("skip", "Hi"), LEAD, "text", payload())
    assert skipped["decision"] == "skip" and skipped["body"] == ""


@pytest.mark.parametrize("message,why", [
    ("Hi {customer_first_name}, still looking?", "placeholder"),
    ("Hi Ann, call me at (310) 555-0199", "phone number"),
    ("Hi Ann, see https://deals.example.com", "link"),
    ("Hi Ann, write to me at alex@dealer.com", "email address"),
    ("x" * 1351, "1350"),
    ("", "wrote no message"),
])
def test_a_rewrite_that_breaks_a_rule_is_flagged_not_sent(message, why):
    out = ai.check(answer("rewrite", message), LEAD, "text", payload())
    assert out["decision"] == "flag" and why in out["reason"]


def test_approval_wording_must_match_the_crm_record():
    claim = "Hi Ann, good news: you're preapproved! Want to come see the Sentra?"
    assert ai.check(answer("rewrite", claim), LEAD, "text", payload())["decision"] == "flag"
    assert "does not show an approval" in ai.check(answer("rewrite", claim), LEAD, "text", payload())["reason"]
    # Offering a preapproval is not saying the customer has one: that is the AI's call (rule 5), not a hard stop.
    offer = "Hi Ann, want me to check if you can get preapproved? It takes 2 minutes."
    assert ai.check(answer("rewrite", offer), LEAD, "text", payload())["decision"] == "rewrite"
    assert ai.check(answer("rewrite", offer), LEAD, "text", payload(crm_mentions_approval=True, approval_status_conflicting=True))["decision"] == "flag"
    conflicting = ai.check(answer("rewrite", claim), LEAD, "text", payload(crm_mentions_approval=True, approval_status_conflicting=True))
    assert conflicting["decision"] == "flag" and "conflicting" in conflicting["reason"]
    assert ai.check(answer("rewrite", claim), LEAD, "text", payload(crm_mentions_approval=True))["decision"] == "rewrite"
    # The chosen template itself is held to the same rule.
    template = {**LEAD, "body": "Hi Ann, you are pre-approved! Let's pick your car."}
    assert ai.check(answer("use"), template, "text", payload())["decision"] == "flag"


@pytest.mark.parametrize("bad", [None, "use", {"decision": "maybe", "reason": "x"}, {"decision": "use", "reason": ""}])
def test_an_unreadable_answer_is_flagged(bad):
    assert ai.check(bad, LEAD, "text", payload())["decision"] == "flag"


def test_an_email_rewrite_keeps_or_gets_a_subject():
    lead = {**LEAD, "subject": "Still looking?"}
    out = ai.check(answer("rewrite", "Hi Ann,\nFollowing up from your visit.", subject=""), lead, "email", payload())
    assert out["decision"] == "rewrite" and out["subject"] == "Still looking?"
    out = ai.check(answer("rewrite", "Hi Ann", subject="About the Sentra"), lead, "email", payload())
    assert out["subject"] == "About the Sentra"


# --- the Gemini client --------------------------------------------------------------------------------------------------
class FakeGemini:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self):
                size = int(self.headers.get("Content-Length") or 0)
                outer.requests.append({"path": self.path, "key": self.headers.get("x-goog-api-key"), "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": json.loads(self.rfile.read(size) or b"null") if size else None})
                status, body = outer.replies.pop(0) if outer.replies else (500, {"error": {"message": "no reply left"}})
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = reply

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()


def gemini_answer(obj):
    return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}, "finishReason": "STOP"}]}


def test_gemini_is_asked_for_json_with_the_rules_and_its_answer_is_read():
    fake = FakeGemini([gemini_answer(answer("rewrite", "Hey Ann, following up from your visit."))])
    try:
        client = ai.Gemini("K" * 39, "gemini-2.5-flash", fake.url, sleep=lambda s: None)
        out = client.ask({"customer_first_name": "Ann"})
        assert out["decision"] == "rewrite"
        sent = fake.requests[0]
        assert sent["path"] == "/v1beta/models/gemini-2.5-flash:generateContent" and sent["key"] == "K" * 39
        assert sent["body"]["generationConfig"]["responseMimeType"] == "application/json"
        assert "Never invent facts" in sent["body"]["systemInstruction"]["parts"][0]["text"]
        assert json.loads(sent["body"]["contents"][0]["parts"][0]["text"]) == {"customer_first_name": "Ann"}
    finally:
        fake.close()


def test_gemini_free_tier_limits_are_waited_out_and_a_bad_key_is_said_plainly():
    waits = []
    fake = FakeGemini([(429, {"error": {"code": 429, "message": "Quota exceeded", "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}}),
                       (503, {"error": {"message": "overloaded"}}),
                       gemini_answer(answer("skip"))])
    try:
        assert ai.Gemini("K" * 39, "m", fake.url, sleep=waits.append).ask({})["decision"] == "skip"
        assert waits[0] == 8  # Gemini's own retry delay, plus a second
    finally:
        fake.close()
    fake = FakeGemini([(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}})])
    try:
        with pytest.raises(ai.AIUnavailable, match="refused the API key"):
            ai.Gemini("K" * 39, "m", fake.url, sleep=lambda s: None).ask({})
    finally:
        fake.close()
    with pytest.raises(ai.AIUnavailable, match="Add an API key"):
        ai.Gemini("", "m")


def test_the_key_test_picks_a_stable_flash_model():
    fake = FakeGemini([(200, {"models": [{"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                                          {"name": "models/gemini-3-flash-preview", "supportedGenerationMethods": ["generateContent"]},
                                          {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                                          {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                                          {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
                                          {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]}]})])
    try:
        models = ai.Gemini("K" * 39, None, fake.url).models()
        assert models[0] == "gemini-2.5-flash" and "text-embedding-004" not in models
    finally:
        fake.close()


# --- the whole flow -----------------------------------------------------------------------------------------------------
class Scripted:
    """Stands in for Gemini: answers by first name, and keeps every request for the privacy checks."""

    def __init__(self, answers):
        self.answers, self.requests = answers, []

    def ask(self, request):
        self.requests.append(request)
        reply = self.answers[request["customer_first_name"]]
        if isinstance(reply, Exception):
            raise reply
        return reply


class HistoryBrowser(CustomBrowser):
    """The fake Momentum with each lead's Contact History and lead-page fields."""

    def handle(self, cmd):
        if cmd.get("fn") == "readLead":
            result = super().handle(cmd)
            return {**result, "fields": self.leads[cmd["args"][0]].get("fields", {})}
        return super().handle(cmd)


def start(tmp_path, leads):
    bridge = __import__("momentum.bridge", fromlist=["get_bridge"]).get_bridge(tmp_path)
    bridge.open_pairing()
    browser = HistoryBrowser(bridge, bridge.hello(EXT), leads)
    browser.start()
    time.sleep(0.1)
    return browser


def review(app, ids, channel="text", template="5430", custom=None):
    job = app.start_preview(OWNER, ids, template, channel, None, False, custom, True)
    for _ in range(600):
        result = app.preview_result(OWNER, job["job"])
        if result["done"]:
            return result["preview"]
        time.sleep(0.05)
    raise AssertionError("The AI review did not finish")


def hist(hours, method, text, by="Rivera, Alex Morgan"):
    stamp = when(hours)
    return {"when": stamp, "method": method, "by": by, "text": f"{stamp} {method} {by} {text}"}


def test_ai_review_end_to_end_with_edits_dry_run_and_a_live_send(tmp_path):
    leads = {
        "1": phone_lead("Maria Lopez", "maria.lopez@example.test", cell="(310)555-0101", first="Maria", last="Lopez",
                        history=[hist(100, "Email Outbound", "Template: Internet Lead Auto Response")],
                        fields={"Sales Status": "Active", "Vehicle of Interest": "2025 Rogue SV", "Home Address": "1 Main St", "Date of Birth": "01/02/1990"}),
        "2": phone_lead("Ann Carter", "ann@example.test", cell="(310)555-0102", first="Ann", last="Carter",
                        history=[hist(150, "Remark", "Test drove the Altima, left without numbers. Her cell is 310-555-0102"),
                                 hist(152, "Prospect Status", "Prospect Status changed to Showroom Appear")]),
        "3": phone_lead("Dan Kim", "dan@example.test", cell="(310)555-0103", first="Dan", last="Kim",
                        history=[hist(100 + 24 * i, "Text Message (SMS) Outbound", "Template: Still in the market") for i in range(4)]),
        "4": phone_lead("Sofia Ruiz", "sofia@example.test", cell="(310)555-0104", first="Sofia", last="Ruiz",
                        history=[hist(80, "Remark", "Pre-approved by Capital One"), hist(90, "Remark", "Westlake declined, needs cosigner")]),
        "5": phone_lead("No Texts", "nt@example.test", cell="(310)555-0105", first="No", last="Texts", text_flags="preferred text dont"),
    }
    browser = start(tmp_path, leads)
    scripted = Scripted({
        "Maria": answer("use", reason="First follow-up after the auto response"),
        "Ann": answer("rewrite", "Hey Ann, following up from your visit. Was there anything that held you back from moving forward with the car? - Alex",
                      reason="Showroom Appear 6 days ago; notes say she left without numbers"),
        "Dan": answer("skip", reason="4 texts since, no reply"),
        "Sofia": answer("flag", reason="Approved in one note, declined in a later one"),
    })
    app = Application(live_app(tmp_path).config, ai_factory=lambda s: scripted)
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        result = review(app, ["1", "2", "3", "4", "5"])
        shown = {m["name"]: m for m in result["messages"]}
        assert result["counts"] == {"use": 1, "rewrite": 1, "skip": 1, "flag": 1}
        assert "do-not-text" in shown["No Texts"]["exclusion"] and "ai" not in shown["No Texts"]
        asked = [r["customer_first_name"] for r in scripted.requests]
        # The first lead alone, then the rest three at a time (in any order); the opted-out lead never reached the AI.
        assert asked[0] == "Maria" and sorted(asked) == ["Ann", "Dan", "Maria", "Sofia"]
        assert app.previews.get(OWNER) is None  # a review is not an approval
        # Privacy: no last name, email address, phone number, address or birth date ever leaves the computer.
        sent = json.dumps(scripted.requests)
        for private in ("Lopez", "Carter", "maria.lopez@", "310-555-0102", "(310)555-01", "1 Main St", "01/02/1990"):
            assert private not in sent
        by_name = {r["customer_first_name"]: r for r in scripted.requests}
        assert by_name["Maria"]["crm_fields"] == {"Sales Status": "Active", "Last Action (report)": "Text Message (SMS)", "Vehicle of Interest": "2025 Rogue SV"}
        assert by_name["Ann"]["facts"]["showroom_visit"] is not None
        assert by_name["Dan"]["facts"]["dealership_messages_since_last_reply"] == 4
        assert by_name["Dan"]["facts"]["dealership_calls_since_last_reply"] == 1  # the fake history's call
        assert any(h["text"].endswith("Her cell is [phone]") for h in shown["Ann Carter"]["ai_seen"]["history"])

        # A flagged lead is included only when Alex says he checked it.
        items = [{"id": m["id"], "include": m["ai"]["decision"] in ("use", "rewrite"), "subject": "", "body": m["ai"]["body"]}
                 for m in result["messages"] if not m["exclusion"]]
        with pytest.raises(ValueError, match="flagged for your review"):
            app.ai_approve(OWNER, {"review_id": result["id"], "items": [dict(i, include=True) if i["id"] == "4" else i for i in items]})
        approved = app.ai_approve(OWNER, {"review_id": result["id"], "items": items})
        assert approved["ready"] == 2
        extra = app.previews[OWNER]["extra"]
        assert set(extra["custom_by_lead"]) == {"2"}  # Maria keeps the saved Momentum template itself

        dry = app.run(OWNER, {"preview_id": approved["id"], "dry_run": True})
        app.worker.join(30)
        rows = {r["name"]: r for r in app.ledger.results(dry["batch"])}
        assert rows["Maria Lopez"]["status"] == rows["Ann Carter"]["status"] == "dry-run"
        assert rows["Dan Kim"]["status"] == "skipped" and "Left out in the AI review (Skip)" in rows["Dan Kim"]["detail"]
        assert rows["Ann Carter"]["ai_decision"] == "rewrite" and rows["Ann Carter"]["body"].startswith("Hey Ann, following up from your visit")
        assert rows["Ann Carter"]["edited"] is False and rows["Maria Lopez"]["edited"] is False  # the AI's own rewrite is not an edit of Alex's
        assert browser.texts == []

        # The same reviewed messages, approved again, go out for real; Alex edited Ann's before sending.
        items = [dict(i, body="Hi Ann, thanks for coming in! Anything I can answer about the Altima? - Alex") if i["id"] == "2" else i for i in items]
        again = app.ai_approve(OWNER, {"review_id": result["id"], "items": items})
        live = app.run(OWNER, {"preview_id": again["id"], "dry_run": False, "authorization": "SEND APPROVED EMAILS"})
        app.worker.join(60)
        rows = {r["name"]: r for r in app.ledger.results(live["batch"])}
        assert rows["Maria Lopez"]["status"] == rows["Ann Carter"]["status"] == "sent", rows
        assert browser.texts == ["1", "2"]
        assert browser.filled["2"]["body"] == "Hi Ann, thanks for coming in! Anything I can answer about the Altima? - Alex"
        assert "Template:" not in rows["Ann Carter"]["detail"] and rows["Ann Carter"]["edited"] is True
        assert rows["Sofia Ruiz"]["status"] == "skipped" and rows["Sofia Ruiz"]["ai_decision"] == "flag"
    finally:
        browser.running = False
        app.ledger.close()


def test_when_gemini_cannot_be_used_every_lead_is_flagged_and_nothing_is_approved(tmp_path):
    browser = start(tmp_path, {str(i): phone_lead(f"Lead{i} Test", f"l{i}@example.test", cell=f"(310)555-01{i:02d}", first=f"Lead{i}", last="Test") for i in range(1, 4)})
    calls = []

    class Refused:
        def ask(self, request):
            calls.append(request)
            raise ai.AIUnavailable("Gemini refused the API key. Check the key in AI settings")

    app = Application(live_app(tmp_path).config, ai_factory=lambda s: Refused())
    try:
        with pytest.raises(ValueError, match="AI API key"):
            app.start_preview(OWNER, ["1"], "5430", "text", None, False, None, True)
        app.ai_save({"api_key": "A" * 39})
        app.load(OWNER)
        result = review(app, ["1", "2", "3"])
        assert all(m["ai"]["decision"] == "flag" and "refused the API key" in m["ai"]["reason"] for m in result["messages"])
        assert len(calls) == 1  # a refused key is not asked again for every lead
        with pytest.raises(ValueError, match="No lead is included"):
            app.ai_approve(OWNER, {"review_id": result["id"], "items": [{"id": "1", "include": False}]})
        with pytest.raises(ValueError, match="email and texts|emails and texts"):
            app.start_preview(OWNER, ["1"], None, "call", None, False, None, True)
    finally:
        browser.running = False
        app.ledger.close()


def test_the_key_is_kept_locally_and_never_shown(tmp_path):
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)})
    try:
        with pytest.raises(ValueError, match="does not look like"):
            app.ai_save({"api_key": "short"})
        view = app.ai_save({"api_key": "AIzaSy" + "x" * 33, "model": "gemini-2.5-flash"})
        assert view["key_set"] and view["key_hint"] == "…xxxx" and "api_key" not in view
        assert "AIzaSy" not in json.dumps(app.snapshot()["ai"])
        assert Application({**DEFAULTS, "data_dir": str(tmp_path)}).ai_settings["api_key"] == "AIzaSy" + "x" * 33
    finally:
        app.ledger.close()


def test_demo_mode_has_one_customer_for_each_case_with_a_real_looking_history(tmp_path):
    seen = []

    class Echo:
        def ask(self, request):
            seen.append(request)
            return answer("use", reason="ok")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Echo())
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        custom = {"name": "Check-in", "subject": "", "body": "Hi {customer_first_name}, are you still looking for a car? - {my_first_name}"}
        result = review(app, ["9001", "9002", "9003", "9004", "9005"], "text", "custom", custom)
        assert [m["exclusion"] for m in result["messages"]] == [None] * 5
        # The AI is asked three leads at a time, so the requests are told apart by what they say, not by their order.
        by_name = {r["customer_first_name"]: r for r in seen if r["customer_first_name"] != "Ann"}
        anns = [r for r in seen if r["customer_first_name"] == "Ann"]
        assert len(seen) == 5 and len(anns) == 2
        maria, daniel, sofia = by_name["Maria"], by_name["Daniel"], by_name["Sofia"]
        ann = next(r for r in anns if r["facts"]["showroom_visit"])
        rivera = next(r for r in anns if r is not ann)
        assert maria["facts"]["history_entries"] == 2 and maria["facts"]["last_customer_reply"] is None
        assert daniel["facts"]["dealership_messages_since_last_reply"] == 5 and daniel["facts"]["dealership_calls_since_last_reply"] == 1
        assert daniel["facts"]["same_template_repeated"] == {"still in the market": 2}
        assert ann["facts"]["showroom_visit"] and ann["crm_fields"]["Sales Status"] == "Showroom Appear"
        assert sofia["facts"]["approval_status_conflicting"]
        assert rivera["facts"]["crm_mentions_approval"] and not rivera["facts"]["approval_status_conflicting"]
        assert maria["chosen_message"] == {"template_name": "Check-in", "subject": "", "text": "Hi Maria, are you still looking for a car? - Demo"}
        assert by_name
    finally:
        app.ledger.close()


def test_the_dashboard_review_edit_approve_and_dry_run(tmp_path):
    """In a real browser (Demo mode): switch AI review on, review the demo customers, edit one, approve, Dry run."""
    import os
    from playwright.sync_api import sync_playwright, expect
    from momentum.server import create_server

    answers = {"Maria": answer("use", reason="First follow-up after the auto response on day 1"),
               "Daniel": answer("skip", reason="6 messages over 39 days, no reply"),
               "Ann": answer("rewrite", "Hey Ann, following up from your visit. Was there anything that held you back from moving forward with the car? - Demo",
                             reason="Showroom Appear 6 days ago; left without numbers"),
               "Sofia": answer("flag", reason="Pre-approved on 11/12 but declined on 11/26")}
    scripted = Scripted(answers)
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: scripted)
    app.ai_save({"api_key": "A" * 39})
    server = create_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, channel=os.environ.get("MOMENTUM_TEST_CHANNEL"))
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.get_by_role("button", name="Sync report", exact=True).click()
            expect(page.locator(".lead[value='9001']")).to_have_count(1)
            for lead_id in ("9001", "9002", "9003", "9004"):
                page.locator(f".lead[value='{lead_id}']").check()
            page.select_option("#channel", "text")
            page.select_option("#template", "custom")
            page.fill("#custom-body", "Hi {customer_first_name}, are you still looking for a car? - {my_first_name}")
            page.check("#ai-on")
            expect(page.locator("#preview")).to_contain_text("Review with AI")
            expect(page.locator("#run")).to_be_disabled()  # nothing goes out before the review is approved
            page.click("#preview")
            expect(page.locator(".ai-card[data-id]")).to_have_count(4, timeout=30000)
            cards = {name: page.locator(".ai-card[data-id]", has_text=name) for name in ("Maria Lopez", "Daniel Kim", "Ann Carter", "Sofia Ramirez")}
            expect(cards["Maria Lopez"]).to_contain_text("Use template")
            expect(cards["Daniel Kim"]).to_contain_text("6 messages over 39 days")
            expect(cards["Ann Carter"].locator(".ai-body")).to_have_value(answers["Ann"]["message"])
            expect(cards["Sofia Ramirez"]).to_contain_text("Flag for review")
            assert cards["Maria Lopez"].locator(".ai-include").is_checked() and not cards["Daniel Kim"].locator(".ai-include").is_checked()
            assert not cards["Sofia Ramirez"].locator(".ai-include").is_checked()
            cards["Ann Carter"].locator("details summary").click()
            expect(cards["Ann Carter"]).to_contain_text("Prospect Status changed to Showroom Appear")
            cards["Ann Carter"].locator(".ai-body").fill("Hi Ann, thanks for coming in to see the Altima. Any questions I can answer? - Demo")
            page.click("#ai-approve")
            expect(page.locator("#metric-ready")).to_have_text("2")
            expect(page.locator("#run")).to_be_enabled()
            expect(page.locator("#run")).to_contain_text("Dry run: 2 texts")
            page.click("#run")
            # The Dry run's own result rows (the approval text was already there from Use these messages).
            expect(page.locator("#results .status-dry-run")).to_have_count(2, timeout=30000)
            expect(page.locator("#results")).to_contain_text("AI: Rewrite")
            expect(page.locator("#results")).to_contain_text("Hi Ann, thanks for coming in to see the Altima")
            expect(page.locator("#results")).to_contain_text("Edited by you")
            expect(page.locator("#results")).to_contain_text("AI: Skip")
            expect(page.locator("#ai-approve-state")).to_contain_text("Approved: 2 messages", timeout=15000)
            if app.worker:
                app.worker.join(30)
            batch = [b for b in app.ledger.batches() if not b["template"].startswith("autopilot")][0]
            rows = {r["name"]: r for r in app.ledger.results(batch["id"])}
            export = page.request.get(f"http://127.0.0.1:{server.server_port}/api/export?batch={batch['id']}").text()
            assert "AI decision,AI reason,Edited by you,Subject,Message" in export and "Hi Ann, thanks for coming in" in export
            assert rows["Ann Carter"]["status"] == "dry-run" and rows["Ann Carter"]["body"].startswith("Hi Ann, thanks for coming in")
            assert rows["Maria Lopez"]["status"] == "dry-run" and rows["Daniel Kim"]["status"] == "skipped"
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        app.ledger.close()


# --- found in review --------------------------------------------------------------------------------------------------
def test_what_the_dealership_sent_is_not_a_record_of_an_approval():
    events = ai.timeline([row(10, "Text Message (SMS) Outbound", "Template: Preapproval"),
                          row(8, "Email Outbound", "Template: You're Pre-Approved!"),
                          row(5, "Text Message (SMS) Inbound", "Did my approval go through?", by="Lee, Ann")], parse, NOW)
    f = ai.facts(events, {})
    assert not f["crm_mentions_approval"]
    claim = ai.check(answer("rewrite", "Hi Ann, you're approved! Come pick your car."), LEAD, "text", {"facts": f})
    assert claim["decision"] == "flag"
    waiting = ai.facts(ai.timeline([row(3, "Remark", "Credit app submitted, waiting on approval from Westlake")], parse, NOW), {})
    assert not waiting["crm_mentions_approval"] and waiting["crm_mentions_financing_problem"]
    record = ai.facts(ai.timeline([row(3, "Remark", "Approval received from Capital One, approved up to $24,000")], parse, NOW), {"Credit Status": "Approved"})
    assert record["crm_mentions_approval"] and not record["approval_status_conflicting"]
    assert ai.facts([], {"Credit Status": "Not approved"})["crm_mentions_approval"] is False


def test_a_dealership_phone_number_in_the_template_signature_is_put_back_not_held():
    lead = {**LEAD, "body": "Hi Ann, still looking? Call me at (310) 555-0100. - Alex"}
    out = ai.check(answer("rewrite", "Hey Ann, following up from your visit. Call me at [phone]. - Alex"), lead, "text", payload())
    assert out["decision"] == "rewrite" and out["body"] == "Hey Ann, following up from your visit. Call me at (310) 555-0100. - Alex"
    lead2 = {**LEAD, "body": "Call (310) 555-0100 or (310) 555-0199"}  # two numbers: which one is unclear
    assert ai.check(answer("rewrite", "Call me at [phone]"), lead2, "text", payload())["decision"] == "flag"
    named = {**LEAD, "first_name": "Ann", "last_name": "Carter"}
    assert ai.check(answer("rewrite", "Hi Ann [last name], following up."), named, "text", payload())["body"] == "Hi Ann Carter, following up."
    assert "marker" in ai.check(answer("rewrite", "Your account [number] is ready"), LEAD, "text", payload())["reason"]


def test_call_results_are_kept_and_alerts_and_reminders_left_out():
    events = ai.timeline([row(3, "Outbound Call (310)555-0142", "Left a voicemail", by="Rivera, Alex Morgan [ Left Message ]"),
                          row(2, "Prospect Alert", "Lead is aging"), row(1, "Reminder", "Follow up")], parse, NOW)
    assert len(events) == 1 and events[0]["text"] == "[Left Message] Left a voicemail" and events[0]["type"] == "call"


def test_employment_bank_and_credit_score_fields_are_never_sent():
    out = ai.crm_fields({"Credit Score": "712", "Bank Name": "Chase", "Years at Job": "3", "Time at Residence": "2 years",
                         "Job Title": "Nurse", "Credit Status": "Approved", "Trade-in Year": "2015"})
    assert out == {"Credit Status": "Approved", "Trade-in Year": "2015"}


def test_a_daily_gemini_limit_is_said_at_once():
    waits = []
    fake = FakeGemini([(429, {"error": {"code": 429, "message": "Quota exceeded for GenerateRequestsPerDay",
                                        "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "52000s"}]}})])
    try:
        with pytest.raises(ai.AIUnavailable, match="daily limit"):
            ai.Gemini("K" * 39, "m", fake.url, sleep=waits.append).ask({})
        assert waits == []
    finally:
        fake.close()


def test_save_and_test_key_proves_a_model_really_answers(tmp_path):
    models = {"models": [{"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]}
                         for n in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-pro")]}
    fake = FakeGemini([(200, models),
                       (429, {"error": {"code": 429, "message": "limit: 0 for this model", "details": [{"retryDelay": "40s"}]}}),
                       (200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})])
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: ai.Client(ai.platform_of(s), s["api_key"], s.get("model") or None, fake.url))
    try:
        app.ai_save({"provider": "gemini", "api_key": "A" * 39})
        view = app.ai_test()
        assert view["model"] == "gemini-2.0-flash" and view["tested_at"]  # the first one would not answer on this key
        assert [r["path"] for r in fake.requests][1:] == ["/v1beta/models/gemini-2.5-flash:generateContent", "/v1beta/models/gemini-2.0-flash:generateContent"]
    finally:
        fake.close()
        app.ledger.close()


def test_one_lead_that_cannot_be_prepared_does_not_lose_the_review(tmp_path):
    class Boom:
        def ask(self, request):
            if request["customer_first_name"] == "Daniel":
                raise KeyError("unexpected")
            return answer("use")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Boom())
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        custom = {"name": "", "subject": "", "body": "Hi {customer_first_name}, still looking? - {my_first_name}"}
        result = review(app, ["9001", "9002"], "text", "custom", custom)
        decisions = {m["name"]: m["ai"]["decision"] for m in result["messages"]}
        assert decisions == {"Maria Lopez": "use", "Daniel Kim": "flag"}
        with pytest.raises(ValueError, match="removed detail"):
            app.ai_approve(OWNER, {"review_id": result["id"], "items": [{"id": "9001", "include": True, "body": "Hi Maria [last name]"}]})
    finally:
        app.ledger.close()


def test_stop_during_the_ai_step_flags_the_rest_and_the_dashboard_shows_it_busy(tmp_path):
    holder = {}

    class Slow:
        def __init__(self):
            self.asked = []

        def ask(self, request):
            self.asked.append(request["customer_first_name"])
            assert holder["app"].snapshot()["busy"] is True  # buttons stay off while the AI works
            holder["app"].stop.set()  # Stop pressed while the first lead is with the AI
            return answer("use")

    slow = Slow()
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: slow)
    holder["app"] = app
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        custom = {"name": "", "subject": "", "body": "Hi {customer_first_name}, still looking? - {my_first_name}"}
        result = review(app, ["9001", "9002", "9003"], "text", "custom", custom)
        assert slow.asked == ["Maria"]
        assert [m["ai"]["decision"] for m in result["messages"]] == ["use", "flag", "flag"]
        assert "the review was stopped" in result["messages"][2]["ai"]["reason"]
        assert app.snapshot()["busy"] is False and app.ai_busy is False
    finally:
        app.ledger.close()


# --- the other AI platforms --------------------------------------------------------------------------------------------
def chat_answer(obj, fenced=False):
    text = json.dumps(obj)
    return 200, {"choices": [{"message": {"role": "assistant", "content": f"```json\n{text}\n```" if fenced else text}, "finish_reason": "stop"}]}


def test_keys_are_recognized_by_their_platform():
    assert ai.detect("sk-or-v1-" + "a" * 64) == ["openrouter"]
    assert ai.detect("sk-ant-api03-" + "a" * 90) == ["anthropic"]
    assert ai.detect("AIzaSy" + "a" * 33) == ["gemini"]
    assert ai.detect("gsk_" + "a" * 52) == ["groq"] and ai.detect("xai-" + "a" * 70) == ["xai"]
    assert ai.detect("sk-proj-" + "a" * 120) == ["openai"]  # one company per key: never tried on another
    assert ai.detect("sk-" + "0123456789abcdef" * 2) == ["deepseek"]
    assert ai.detect("A" * 39) == []
    view = ai.public({"provider": "auto", "api_key": "sk-or-v1-" + "a" * 60 + "beef"})
    assert view["platform"] == "openrouter" and view["model"] == "openrouter/free" and view["key_hint"] == "…beef"
    assert "sk-or" not in json.dumps(view)


def test_openrouter_and_other_chat_platforms_are_asked_for_json_with_the_rules():
    fake = FakeGemini([chat_answer(answer("rewrite", "Hey Ann, following up from your visit."), fenced=True)])
    try:
        client = ai.Client("openrouter", "sk-or-v1-" + "k" * 64, "openrouter/free", fake.url, sleep=lambda s: None)
        assert client.ask({"customer_first_name": "Ann"})["decision"] == "rewrite"
        sent = fake.requests[0]
        assert sent["path"] == "/chat/completions" and sent["headers"]["authorization"] == "Bearer sk-or-v1-" + "k" * 64
        body = sent["body"]
        assert body["model"] == "openrouter/free" and body["response_format"]["type"] == "json_schema"
        assert body["messages"][0]["role"] == "system" and "Never invent facts" in body["messages"][0]["content"]
        assert json.loads(body["messages"][1]["content"]) == {"customer_first_name": "Ann"}
    finally:
        fake.close()


def test_a_model_that_refuses_a_setting_is_asked_again_without_it():
    fake = FakeGemini([(400, {"error": {"message": "response_format json_schema is not supported by this model"}}),
                       (400, {"error": {"message": "Unsupported parameter: response_format"}}),
                       chat_answer(answer("skip"))])
    try:
        assert ai.Client("groq", "gsk_" + "k" * 52, "llama-3.3-70b-versatile", fake.url).ask({})["decision"] == "skip"
        forms = [r["body"] for r in fake.requests]
        assert forms[0]["response_format"]["type"] == "json_schema" and forms[1]["response_format"]["type"] == "json_object"
        assert "response_format" not in forms[2] and "temperature" not in forms[2]
    finally:
        fake.close()
    fake = FakeGemini([(404, {"error": {"message": "No endpoints found for nope/model"}})])
    try:
        with pytest.raises(ai.AIUnavailable, match="OpenRouter has no model named nope/model"):
            ai.Client("openrouter", "sk-or-v1-" + "k" * 64, "nope/model", fake.url).ask({})
    finally:
        fake.close()


def test_openrouter_limits_credit_and_privacy_settings_are_said_plainly_without_waiting_for_nothing():
    waits = []
    cases = [((429, {"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day"}}), "daily limit"),
             ((402, {"error": {"code": 402, "message": "Insufficient credits"}}), "no credit left"),
             ((404, {"error": {"code": 404, "message": "No endpoints found matching your data policy (Free model publication)"}}), "privacy settings"),
             ((401, {"error": {"code": 401, "message": "No auth credentials found"}}), "OpenRouter refused the API key")]
    for reply, said in cases:
        fake = FakeGemini([reply])
        try:
            with pytest.raises(ai.AIUnavailable, match=said):
                ai.Client("openrouter", "sk-or-v1-" + "k" * 64, "openrouter/free", fake.url, sleep=waits.append).ask({})
        finally:
            fake.close()
    assert waits == []
    fake = FakeGemini([(429, {"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-min"}}), chat_answer(answer("use", "Hi"))])
    try:
        assert ai.Client("openrouter", "sk-or-v1-" + "k" * 64, "openrouter/free", fake.url, sleep=waits.append).ask({})["decision"] == "use"
        assert len(waits) == 1
    finally:
        fake.close()


def test_claude_is_asked_through_the_messages_api():
    reply = {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": json.dumps(answer("flag", reason="Approved on 11/2, declined on 11/20"))}],
             "stop_reason": "end_turn"}
    fake = FakeGemini([(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "fallbacks: Extra inputs are not permitted"}}),
                       (200, reply), (200, {"content": [], "stop_reason": "refusal"})])
    try:
        client = ai.Client("anthropic", "sk-ant-api03-" + "k" * 90, None, fake.url)
        assert client.model == "claude-opus-5-5"
        assert client.ask({"customer_first_name": "Sofia"})["decision"] == "flag"
        first, second = fake.requests[0], fake.requests[1]
        assert first["path"] == "/v1/messages" and first["headers"]["x-api-key"] == "sk-ant-api03-" + "k" * 90
        assert first["headers"]["anthropic-version"] == "2023-06-01" and first["body"]["fallbacks"] == "default"
        assert first["body"]["output_config"]["format"]["schema"]["additionalProperties"] is False
        assert "Never invent facts" in first["body"]["system"] and "temperature" not in first["body"]
        assert "fallbacks" not in second["body"] and second["body"]["output_config"]["format"]["type"] == "json_schema"
        with pytest.raises(ai.AIUnavailable, match="declined to review"):
            client.ask({})
    finally:
        fake.close()


def test_save_and_test_key_finds_the_platform_and_a_free_openrouter_model_that_answers(tmp_path):
    listing = {"data": [{"id": "openai/gpt-5", "pricing": {"prompt": "0.000001", "completion": "0.00001"}, "architecture": {"output_modalities": ["text"]},
                         "supported_parameters": ["response_format", "structured_outputs"]},
                        {"id": "google/gemma-4-31b-it:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"output_modalities": ["text"]},
                         "supported_parameters": ["response_format"]},
                        {"id": "google/lyria-3-pro-preview", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"output_modalities": ["text", "audio"]}},
                        {"id": "openrouter/free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"output_modalities": ["text"]},
                         "supported_parameters": ["response_format", "structured_outputs"]},
                        {"id": "liquid/lfm-3-1.7b:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"output_modalities": ["text"]},
                         "supported_parameters": ["response_format", "structured_outputs"]}]}
    fake = FakeGemini([(200, listing), (429, {"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-min"}}),
                       chat_answer({"ok": True})])
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: ai.Client(ai.platform_of(s), s["api_key"], s.get("model") or None, fake.url))
    try:
        view = app.ai_save({"provider": "auto", "api_key": "sk-or-v1-" + "k" * 64})
        assert view["platform"] == "openrouter" and view["platform_label"] == "OpenRouter"
        view = app.ai_test()
        assert view["model"] == "openrouter/free" and view["tested_at"]  # the large free model was busy; the free router answered
        assert view["models"][:3] == ["google/gemma-4-31b-it:free", "openrouter/free", "liquid/lfm-3-1.7b:free"]
        assert "google/lyria-3-pro-preview" not in view["models"] and view["models"][-1] == "openai/gpt-5"
        assert [r["body"]["model"] for r in fake.requests[1:]] == ["google/gemma-4-31b-it:free", "openrouter/free"]
    finally:
        fake.close()
        app.ledger.close()


def test_a_refused_key_is_never_tried_on_another_company():
    fake = FakeGemini([(401, {"error": {"message": "Incorrect API key provided"}}),
                       (200, {"object": "list", "data": [{"id": "deepseek-chat"}]}), chat_answer({"ok": True})])
    try:
        with pytest.raises(ai.AIUnavailable, match="OpenAI refused the API key"):
            ai.test_key({"provider": "auto", "api_key": "sk-proj-" + "k" * 40},
                        lambda s: ai.Client(s["provider"], s["api_key"], s.get("model") or None, fake.url))
        assert len(fake.requests) == 1
    finally:
        fake.close()


def test_ai_settings_never_send_a_key_to_an_address_of_its_own_choosing(tmp_path):
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)})
    try:
        app.ai_save({"provider": "custom", "api_key": "k" * 40, "base_url": "http://localhost:11434/v1", "model": "llama3.3"})
        assert app.ai_settings["base_url"] == "http://localhost:11434/v1" and app.ai_settings["model"] == "llama3.3"
        with pytest.raises(ValueError, match="must start with https"):
            app.ai_save({"provider": "custom", "base_url": "http://example.com/v1"})
        view = app.ai_save({"provider": "auto", "api_key": "sk-or-v1-" + "k" * 64})
        assert app.ai_settings["base_url"] == "" and app.ai_settings["model"] == "" and view["model"] == "openrouter/free"
        app.ai_save({"model": "google/gemma-4-31b-it:free"})
        assert app.ai_settings["model"] == "google/gemma-4-31b-it:free"
        with pytest.raises(ValueError, match="Paste the API key for Anthropic"):
            app.ai_save({"provider": "anthropic"})  # the saved key is OpenRouter's: it is not sent to Anthropic
        app.ai_save({"provider": "anthropic", "api_key": "sk-ant-api03-" + "k" * 90})
        assert app.ai_settings["model"] == ""  # another platform: its model is chosen again when the key is tested
        # Only "Other platform" has an address of its own: a known platform's key goes to that platform, whatever ai.json says.
        assert ai.provider({"provider": "auto", "api_key": "sk-ant-api03-" + "k" * 90, "base_url": "https://elsewhere.example/v1"}).base == "https://api.anthropic.com"
        with pytest.raises(ValueError, match="without a name or password"):
            app.ai_save({"provider": "custom", "api_key": "k" * 40, "base_url": "https://user:secret@host.example/v1"})
        with pytest.raises(ValueError, match="API address"):
            app.ai_save({"provider": "custom", "base_url": ""})
    finally:
        app.ledger.close()


def test_the_ai_settings_take_any_platforms_key_in_the_dashboard(tmp_path):
    """In a real browser: the platform list, the API address only for another platform, and Save & test key."""
    import os
    from playwright.sync_api import sync_playwright, expect
    from momentum.server import create_server

    class Platform:
        def models(self):
            return ["openrouter/free", "google/gemma-4-31b-it:free"]

        def ping(self, model):
            pass

    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Platform())
    server = create_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    key = "sk-or-v1-" + "k" * 60 + "beef"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, channel=os.environ.get("MOMENTUM_TEST_CHANNEL"))
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.select_option("#channel", "text")
            page.click("#ai-settings summary")
            expect(page.locator("#ai-key-state")).to_contain_text("no key yet")
            expect(page.locator("#ai-platform option")).to_have_count(len(ai.PROVIDERS) + 1)
            expect(page.locator("#ai-base-col")).to_be_hidden()
            page.select_option("#ai-platform", "custom")
            expect(page.locator("#ai-base-col")).to_be_visible()
            page.select_option("#ai-platform", "auto")
            expect(page.locator("#ai-base-col")).to_be_hidden()
            page.fill("#ai-key", key)
            page.click("#ai-save")
            expect(page.locator("#ai-key-state")).to_contain_text("OpenRouter key …beef · openrouter/free · tested", timeout=15000)
            expect(page.locator("body")).to_contain_text("OpenRouter accepted the key. Model: openrouter/free")
            assert page.input_value("#ai-key") == "" and key not in page.content()
            assert app.ai_settings["api_key"] == key and app.ai_settings["model"] == "openrouter/free"
            page.fill("#ai-model", "google/gemma-4-31b-it:free")
            page.click("#ai-save")
            expect(page.locator("#ai-key-state")).to_contain_text("google/gemma-4-31b-it:free · tested", timeout=15000)
            assert app.ai_settings["api_key"] == key  # saving without a new key keeps the saved one
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        app.ledger.close()


def test_a_rewrite_may_not_say_a_car_is_available_or_quote_an_amount_the_crm_does_not_show():
    seen = {"facts": {"crm_mentions_approval": True, "approval_status_conflicting": False},
            "history_newest_first": [{"from": "customer", "text": "Is the blue 2023 Nissan Sentra SV still available?"},
                                     {"from": "internal", "text": "Capital One approval received: approved up to $24,000."}],
            "crm_fields": {"Credit Status": "Approved"}, "chosen_message": {"subject": "", "text": "Hi Ann, still looking? - Alex"}}
    lead = {"id": "1", "name": "Ann Rivera", "subject": "", "body": "Hi Ann, still looking? - Alex"}

    def judged(message, decision="rewrite", facts=seen):
        return ai.check(answer(decision, message), lead, "text", facts)

    assert "car is available" in judged("Hi Ann, the blue Sentra SV is still here. Want to come see it?")["reason"]
    assert judged("Hi Ann, good news: it\u2019s available!")["decision"] == "flag"
    assert judged("Hi Ann, let me check whether the blue Sentra is still available and get back to you.")["decision"] == "rewrite"
    assert judged("Hi Ann, your approval up to $24k is in place. Want to set up a time?")["decision"] == "rewrite"
    held = judged("Hi Ann, I can get you into it for $299 a month at 3.9%.")
    assert held["decision"] == "flag" and "299" in held["reason"] and "3.9%" in held["reason"]
    stocked = {**seen, "history_newest_first": seen["history_newest_first"] + [{"from": "dealership", "text": "Yes, the blue Sentra is in stock."}]}
    assert judged("Hi Ann, the blue Sentra is still available. Want to drive it?", facts=stocked)["decision"] == "rewrite"
    draft = judged("Hi Ann, it's still here for $19,999.", decision="flag")
    assert draft["decision"] == "flag" and any("available" in n for n in draft["notes"])


def test_the_ai_reviews_a_few_leads_at_a_time_and_each_answer_stays_with_its_lead(tmp_path):
    from momentum.service import AI_PARALLEL
    lock, state = threading.Lock(), {"now": 0, "most": 0, "order": []}

    class Slow:
        def ask(self, request):
            with lock:
                state["now"] += 1
                state["most"] = max(state["most"], state["now"])
                state["order"].append(request["customer_first_name"])
            time.sleep(0.3)
            with lock:
                state["now"] -= 1
            return answer("rewrite", f"Hi {request['customer_first_name']}, following up. - Demo")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Slow())
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        custom = {"name": "", "subject": "", "body": "Hi {customer_first_name}, still looking? - {my_first_name}"}
        started = time.time()
        result = review(app, ["9001", "9002", "9003", "9004", "9005"], "text", "custom", custom)
        assert state["most"] == AI_PARALLEL == 3 and state["order"][0] == "Maria"  # the first lead alone, then three at a time
        assert time.time() - started < 5 * 0.3
        for m in result["messages"]:
            assert m["ai"]["body"] == f"Hi {m['name'].split()[0]}, following up. - Demo"
    finally:
        app.ledger.close()


# --- found in the second review ---------------------------------------------------------------------------------------
def test_addresses_zip_codes_vins_and_longer_last_names_never_reach_the_ai():
    assert ai.redact("Lives at 1234 Elm St, Pasadena CA 91101") == "Lives at [address], Pasadena [address]"
    assert ai.redact("VIN 1HGCM82633A004352 on file, acct12345678") == "VIN [VIN] on file, [number]"
    assert ai.redact("Ref 12-34-5678; visit on 11-27-2026 and 2026-11-27") == "Ref [number]; visit on 11-27-2026 and 2026-11-27"
    kept = "2024 Altima SR, 45,000 miles, $24,000. I'll be there at 10 on the way home"
    assert ai.redact(kept) == kept
    assert ai.without_last_name("Ann Rivera called. Will check. Ann Marie Rivera-Lopez", "Marie Rivera-Lopez") == \
        "Ann [last name] called. Will check. Ann [last name]"
    assert ai.crm_fields({}, {"status": "Active", "action": "Call (310) 555-0142"})["Last Action (report)"] == "Call [phone]"


def test_a_field_or_note_that_says_not_approved_is_not_a_record_of_an_approval():
    def approved(fields=None, notes=()):
        events = [{"from": "internal", "text": n, "type": "note", "_at": None, "when": "", "days_ago": 0} for n in notes]
        return ai.facts(events, fields or {})["crm_mentions_approval"]

    assert not approved({"Credit Approved": "No"}) and not approved({"Credit Approved": ""}) and not approved({"Approval": "Pending"})
    assert not approved(notes=["Credit app not yet approved"]) and not approved(notes=["Approval pending from Westlake"])
    assert approved({"Credit Approved": "Yes"}) and approved({"Credit Status": "Approved - Capital One"})
    assert approved(notes=["Capital One approval received: approved up to $24,000."])


def test_more_ways_of_saying_approved_available_a_price_a_link_or_a_phone_are_held_back():
    seen = {"facts": {"crm_mentions_approval": False, "approval_status_conflicting": False},
            "history_newest_first": [{"from": "dealership", "text": "Let me know when you're available to come in."},
                                     {"from": "customer", "text": "Is the blue Sentra still available?"}],
            "crm_fields": {}, "chosen_message": {"subject": "", "text": "Hi Ann, still looking? - Alex"}}
    lead = {"id": "1", "name": "Ann Rivera", "subject": "", "body": "Hi Ann, still looking? - Alex"}

    def decided(message):
        return ai.check(answer("rewrite", message), lead, "text", seen)["decision"]

    held = ["Hi Ann, the Sentra is still available.", "Good news, it's still available - check it out this weekend!",
            "you're pre approved!", "your loan is approved", "you are fully approved", "congrats on getting approved",
            "Capital One approved you", "Hi Ann, let me look into your approval.", "payments around 299 a month at 3.9 APR",
            "the $500 kicker is back", "visit nissanofla.com/specials", "call 555-0199"]
    fine = ["Hi Ann, I'm still here if you have any questions.", "Our team is here to help whenever you're ready.",
            "If Saturday is available, come by!", "Hi Ann, let me check whether the Sentra is still available.",
            "Hi Ann, I'm 100% sure you'll love it.", "Hi Ann, we have a great selection."]
    assert [m for m in held if decided(m) != "flag"] == []
    assert [m for m in fine if decided(m) != "rewrite"] == []


def test_a_platform_answer_in_the_wrong_shape_is_said_plainly_and_a_failing_platform_is_not_waited_on_for_minutes():
    waits = []
    for reply in [(200, ["not", "an", "object"]), (200, {"error": {"code": 502}}), (200, {"choices": []})]:
        fake = FakeGemini([reply])
        try:
            with pytest.raises(ai.AIUnavailable):
                ai.Client("openrouter", "sk-or-v1-" + "k" * 64, "openrouter/free", fake.url, sleep=waits.append).ask({})
        finally:
            fake.close()
    fake = FakeGemini([(503, {"error": {"message": "overloaded"}})] * 6)
    try:
        with pytest.raises(ai.AIUnavailable, match="not answering right now"):
            ai.Client("groq", "gsk_" + "k" * 52, "m", fake.url, sleep=waits.append).ask({})
        assert len(fake.requests) == 3 and sum(waits) <= 90  # two more tries, not four
    finally:
        fake.close()
    fake = FakeGemini([(404, {"error": {"message": "No endpoints found that support the requested parameters: response_format"}}),
                       chat_answer(answer("use", "Hi"))])
    try:
        assert ai.Client("openrouter", "sk-or-v1-" + "k" * 64, "some/model:free", fake.url).ask({})["decision"] == "use"
        assert "response_format" in fake.requests[0]["body"] and fake.requests[1]["body"]["response_format"]["type"] == "json_object"
    finally:
        fake.close()


def test_a_new_key_that_fails_the_test_does_not_replace_the_working_one(tmp_path):
    class Refuses:
        def models(self):
            raise ai.AIUnavailable("OpenRouter refused the API key. Check the key in AI settings")

    class Works:
        def models(self):
            return ["openrouter/free"]

        def ping(self, model):
            pass

    good, bad = "sk-or-v1-" + "g" * 64, "sk-or-v1-" + "b" * 64
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Works() if s["api_key"] == good else Refuses())
    try:
        assert app.ai_save({"api_key": good, "test": True})["tested_at"]
        with pytest.raises(ai.AIUnavailable, match="refused the API key"):
            app.ai_save({"api_key": bad, "test": True})
        assert app.ai_settings["api_key"] == good and app.ai_settings["tested_at"]
        assert Application({**DEFAULTS, "data_dir": str(tmp_path)}).ai_settings["api_key"] == good
    finally:
        app.ledger.close()


def test_a_send_never_goes_out_with_another_message_than_the_one_approved_and_nothing_else_runs_during_the_ai_step(tmp_path):
    started, release = threading.Event(), threading.Event()

    class Waits:
        def ask(self, request):
            if request["customer_first_name"] == "Daniel":
                started.set()
                release.wait(10)
            return answer("rewrite", f"Hi {request['customer_first_name']}, following up. - Demo")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path), "delay_seconds": 0}, ai_factory=lambda s: Waits())
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        custom = {"name": "", "subject": "", "body": "Hi {customer_first_name}, still looking? - {my_first_name}"}
        job = app.start_preview(OWNER, ["9001", "9002"], "custom", "text", None, False, custom, True)
        assert started.wait(10)
        with pytest.raises(ValueError, match="AI review is still working"):
            app.load(OWNER)
        with pytest.raises(ValueError, match="AI review is still working"):
            app.run_single("9003", "Ann Carter", "text", {}, dry=True)
        release.set()
        for _ in range(200):
            result = app.preview_result(OWNER, job["job"])
            if result["done"]:
                break
            time.sleep(0.05)
        p = result["preview"]
        items = [{"id": m["id"], "include": True, "body": m["ai"]["body"]} for m in p["messages"]]
        approved = app.ai_approve(OWNER, {"review_id": p["id"], "items": items})
        # A connection that types the template instead of a lead's own message: that lead is not sent anything.
        del app.previews[OWNER]["extra"]["custom_by_lead"]["9002"]
        dry = app.run(OWNER, {"preview_id": approved["id"], "dry_run": True})
        app.worker.join(30)
        rows = {r["name"]: r for r in app.ledger.results(dry["batch"])}
        assert rows["Maria Lopez"]["status"] == "dry-run" and rows["Maria Lopez"]["edited"] is False
        assert rows["Daniel Kim"]["status"] == "skipped" and "not the one approved" in rows["Daniel Kim"]["detail"]
    finally:
        release.set()
        app.ledger.close()


def test_stop_ends_the_waits_between_tries_at_once(tmp_path):
    fake = FakeGemini([(429, {"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-min"}})] * 8)
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)},
                      ai_factory=lambda s: ai.Client("openrouter", s["api_key"], "openrouter/free", fake.url))
    app.ai_save({"api_key": "sk-or-v1-" + "k" * 64})
    try:
        app.load(OWNER)
        custom = {"name": "", "subject": "", "body": "Hi {customer_first_name}, still looking? - {my_first_name}"}
        job = app.start_preview(OWNER, ["9001", "9002", "9003"], "custom", "text", None, False, custom, True)
        for _ in range(100):
            if fake.requests:
                break
            time.sleep(0.05)
        started = time.time()
        app.stop.set()
        for _ in range(200):
            result = app.preview_result(OWNER, job["job"])
            if result["done"]:
                break
            time.sleep(0.05)
        assert time.time() - started < 5
        assert all(m["ai"]["decision"] == "flag" and "stopped" in m["ai"]["reason"] for m in result["preview"]["messages"])
        assert len(fake.requests) == 1
    finally:
        fake.close()
        app.ledger.close()


def test_the_dashboard_never_approves_a_card_edited_while_it_was_being_approved_or_a_review_that_came_back_too_late(tmp_path):
    """In a real browser: the races found in review. Nothing stale can be approved or sent."""
    import os
    from playwright.sync_api import sync_playwright, expect
    from momentum.server import create_server

    class Slow:
        def ask(self, request):
            time.sleep(1.0)
            return answer("rewrite", f"Hi {request['customer_first_name']}, following up. - Demo")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Slow())
    app.ai_save({"api_key": "A" * 39})
    server = create_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, channel=os.environ.get("MOMENTUM_TEST_CHANNEL"))
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.get_by_role("button", name="Sync report", exact=True).click()
            expect(page.locator(".lead[value='9001']")).to_have_count(1)
            page.locator(".lead[value='9001']").check()
            page.select_option("#channel", "text")
            page.select_option("#template", "custom")
            page.fill("#custom-body", "Hi {customer_first_name}, still looking? - {my_first_name}")
            page.check("#ai-on")
            # A review that comes back after AI review was switched off is not shown.
            page.click("#preview")
            page.wait_for_timeout(300)
            page.uncheck("#ai-on")
            page.wait_for_timeout(2500)
            expect(page.locator(".ai-card[data-id]")).to_have_count(0)
            # A card edited while Use these messages is on its way: not approved, Send stays off.
            page.check("#ai-on")
            page.click("#preview")
            expect(page.locator(".ai-card[data-id]")).to_have_count(1, timeout=15000)
            page.evaluate("""() => {const f = window.fetch; window.fetch = (u, o) => String(u).includes('ai-approve')
                ? new Promise(r => setTimeout(() => r(f(u, o)), 1200)) : f(u, o)}""")
            page.click("#ai-approve")
            page.locator(".ai-card[data-id] .ai-body").fill("Hi Maria, EDITED AFTER THE CLICK - Demo")
            page.wait_for_timeout(2000)
            expect(page.locator("#ai-approve-state")).to_contain_text("Not approved yet")
            expect(page.locator("#run")).to_be_disabled()
            page.evaluate("() => {}")
            page.click("#ai-approve")
            expect(page.locator("#ai-approve-state")).to_contain_text("Approved: 1 message", timeout=10000)
            assert [p["messages"][0]["body"] for p in app.previews.values()] == ["Hi Maria, EDITED AFTER THE CLICK - Demo"]
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        app.ledger.close()


# --- found in the third review ----------------------------------------------------------------------------------------
def test_an_email_with_its_own_approved_message_is_confirmed_although_it_names_no_template():
    from momentum.udc import MomentumUDC
    crm = MomentumUDC.__new__(MomentumUDC)
    crm.zone = LA
    crm.config = {"channel": "email", "template_name": "Day 01 Follow-Up", "custom_by_lead": {"7": {"subject": "S", "body": "B"}}}
    crm.send_started = datetime.now(LA)
    stamp = crm.send_started.strftime("%m/%d/%Y %I:%M %p")

    def row(text):
        return {"when": stamp, "method": "Email Outbound", "by": "Rivera, Alex Morgan", "text": f"{stamp} Email Outbound {text}"}

    sender = "Rivera, Alex Morgan"
    # Its own message goes out without the template: Momentum's row says "Template: -".
    assert crm._is_this_send(row("Subject: About the Sentra Template: -"), sender, {"id": "7", "channel": "email"})
    # A lead without its own message is still held to the batch's template.
    assert crm._is_this_send(row("Subject: Following up Template: Day 01 Follow-Up"), sender, {"id": "8", "channel": "email"})
    assert not crm._is_this_send(row("Subject: Other Template: Price Drop"), sender, {"id": "8", "channel": "email"})


def test_a_placeholder_typed_into_a_card_is_filled_in_for_that_lead_when_approved(tmp_path):
    class Rewrites:
        def ask(self, request):
            return answer("rewrite", f"Hi {request['customer_first_name']}, following up. - Demo")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path), "delay_seconds": 0}, ai_factory=lambda s: Rewrites())
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        custom = {"name": "", "subject": "", "body": "Hi {customer_first_name}, still looking? - {my_first_name}"}
        p = review(app, ["9001"], "text", "custom", custom)
        approved = app.ai_approve(OWNER, {"review_id": p["id"], "items": [{"id": "9001", "include": True, "body": "Hi {customer_first_name}, any questions? - {my_first_name}"}]})
        assert approved["messages"][0]["body"] == "Hi Maria, any questions? - Demo"
        dry = app.run(OWNER, {"preview_id": approved["id"], "dry_run": True})
        app.worker.join(30)
        assert [r["status"] for r in app.ledger.results(dry["batch"])] == ["dry-run"]
    finally:
        app.ledger.close()


def test_the_number_dialled_in_a_call_rows_type_column_and_personal_fields_never_reach_the_ai():
    payload = ai.build_request({"id": "1", "name": "Ann Rivera", "first_name": "Ann", "last_name": "Rivera", "subject": "", "body": "Hi Ann"},
                               {"history": [row(3, "Outbound Call (310)555-0142", "[ Left Message ] Called her cell")],
                                "fields": {"Marital Status": "Married", "Deal Notes": "cosigner Jane Smith", "Lead Source": "Referral - Bob Jones",
                                           "Sales Status": "Active", "Vehicle of Interest": "2023 Sentra SV"}},
                               "text", "Alex Morgan Rivera", parse, NOW)
    sent = json.dumps(payload)
    for private in ("555-0142", "Married", "Jane Smith", "Bob Jones"):
        assert private not in sent
    assert payload["crm_fields"] == {"Lead Source": "Referral", "Sales Status": "Active", "Vehicle of Interest": "2023 Sentra SV"}


def test_redaction_keeps_vehicles_times_and_prices_and_removes_what_identifies_someone():
    kept = ["2024 Ford Explorer ST", "2018 Honda Civic 4 Dr Sedan", "Rogue gets 30 City / 37 Hwy", "Wants 2024 Pathfinder Platinum Loop",
            "Interested in 2024 Rogue SV Way better than Kicks", "Payments 389 399 409 quoted", "Price 18995-19500", "Budget 25000-30000",
            "Appt 2026-11-27 14:30", "Offer 18995 18500 18000 final", "Customer wants 3 Rogue SV Dr side mirrors", "Customer said she can do 2 Ct appts",
            "Trade: 2015 Altima 145,000 miles", "2023 Sentra SR 12,000 miles, asking $18,995"]
    assert [t for t in kept if ai.redact(t) != t] == []
    gone = {"Customer at 1234 Elm St, Springfield IL 62704": "1234 Elm", "Lives 55 N. Grand Ave Apt 4": "Grand", "PO Box 1234": "1234",
            "DL D123456": "D123456", "SSN 123 45 6789": "6789", "Acct 0012-3456-7890": "7890", "VIN: 1N4BL4BV5PN123456": "1N4BL",
            "+1 213 555 0100": "0100", "Tel 213" + chr(0x2011) + "555" + chr(0x2011) + "0100": "0100", "+44 20 7946 0958": "7946"}
    assert {t: ai.redact(t) for t, part in gone.items() if part in ai.redact(t)} == {}
    assert ai.without_last_name("Customer said the price is too high; Price family", "Price") == "Customer said the price is too high; [last name] family"
    assert ai.without_last_name("Will come in Saturday, she will call", "Will") == "[last name] come in Saturday, she will call"
    assert ai.without_last_name("Ann O" + chr(0x2019) + "Brien called; Ann Pena too", "O'Brien") == "Ann [last name] called; Ann Pena too"
    assert ai.without_last_name("Ann Pena called", "Pe" + chr(0xF1) + "a") == "Ann [last name] called"


def test_only_a_credit_approval_is_a_record_of_one():
    assert [t for t in ("Sent to Ally, approved", "Credit approved 11/20", "Pre-approved letter on file", "Approval letter received")
            if not ai._approval_entry(t)] == []
    assert [t for t in ("Manager approved the trade value", "GM approved discount", "Customer approved the price", "Approved for test drive",
                        "Customer asked if he was approved", "approved?", "Approved: no", "Unapproved") if ai._approval_entry(t)] == []
    assert ai._approval_entry("Yes", "Credit Approved") and not ai._approval_entry("Approved by manager", "Trade Appraisal")
    assert not ai._approval_entry("Approved by desk", "Deal Status") and ai._approval_entry("Approved", "Financing")


def test_ordinary_follow_ups_pass_and_claims_in_other_words_are_held_back():
    seen = {"facts": {"crm_mentions_approval": False, "approval_status_conflicting": False},
            "history_newest_first": [{"from": "customer", "text": "Is the 2023 Sentra with 12,000 miles still there? Saturday at 2?"},
                                     {"from": "dealership", "text": "Hi Ann, Saturday is available for a visit. - Alex"},
                                     {"from": "internal", "text": "Lead received from Cars.com. Sales manager is available after 5. Called 3x."}],
            "crm_fields": {"Vehicle of Interest": "2024 Nissan Rogue SV"}, "chosen_message": {"subject": "", "text": "Hi Ann, still looking? - Alex"}}
    lead = {"id": "1", "name": "Ann Carter", "subject": "", "body": "Hi Ann, still looking? - Alex, Nissan of Downtown LA"}

    def decided(message):
        return ai.check(answer("rewrite", message), lead, "text", seen)["decision"]

    fine = ["Hi Ann, several financing options are available, happy to go over them.", "Hi Ann, the Rogue SV has heated seats, and AWD is available.",
            "Hi Ann, we have the paperwork ready whenever you are.", "Hi Ann, we have the best service team in town!",
            "Hi Ann, we have one more question about your trade.", "Hi Ann, are you still there?", "Hi Ann, still there? Let me know.",
            "Hi Ann, are you still around this week? Would love to show you the Rogue.", "Hi Ann, Mr. Smith in finance is available Saturday.",
            "Hi Ann, take the I-10 off ramp at Alameda.", "Hi Ann, I'll be in 2 a week from now.", "Hi Ann, I'll give you 110% effort!",
            "Hi Ann, thanks for finding us on Cars.com!", "Hi Ann, the 2023 Sentra with 12,000 miles is a great pick.",
            "Hi Ann, see you Saturday at 2! - Alex, Nissan of Downtown LA", "Hi Ann, we're open 9am-8pm Mon-Sat.",
            "Hi Ann, I'll check if the Sentra is still available.", "Hi Ann, want me to see if you qualify for a lower rate?"]
    held = ["Hi Ann, the bank said yes!", "Hi Ann, the lender approved your application.", "Hi Ann, you qualify for our best rate.",
            "Hi Ann, we got you approved!", "Hi Ann, approved!! Come in Saturday.", "Hi Ann, you are good to go with financing.",
            "Hi Ann, the Sentra is ready for you to pick up.", "Hi Ann, we're holding the Sentra for you.", "Hi Ann, the Sentra hasn't sold yet!",
            "Hi Ann, the Sentra is still for sale.", "Hi Ann, I have the Sentra right here.", "Hi Ann, we've still got the Sentra.",
            "Hi Ann, the Sentra is still available.", "Hi Ann, we can do 389/month.", "Hi Ann, it's priced at 18,995.",
            "Hi Ann, rates as low as 2.9.", "Hi Ann, rate is 4.9pct.", "Hi Ann, it's USD 18995.", "Hi Ann, 2,000 rebate this weekend!",
            "Hi Ann, we can do 3% APR and $2 down.", "Hi Ann, call 1-800-NISSAN-1.", "Hi Ann, call +44 20 7946 0958.", "Hi Ann, visit nissan.la/rogue.",
            "Hi Ann, visit nissanofdtla dot com.", "Hi Ann, email alex@nissan.", "Hi Ann, email me alex at nissan dot com.",
            "Hi [first name], still looking?", "Hi <first_name>, still looking?", "Hi %FIRST_NAME%, still looking?", "Hi Ann [last  name]"]
    assert [m for m in fine if decided(m) != "rewrite"] == []
    assert [m for m in held if decided(m) != "flag"] == []
    assert ai.check(answer("rewrite", "1," * 3000), lead, "text", seen)["decision"] == "flag"  # far too long: held, and fast


def test_odd_input_is_flagged_never_raised():
    lead = {"id": "1", "name": "Ann Carter", "subject": None, "body": "Hi Ann"}
    for payload in ({}, {"history_newest_first": [None]}, {"facts": None}, None):
        assert ai.check(answer("rewrite", "Hi Ann, any questions?", subject="Hi"), lead, "email", payload)["decision"] in ("rewrite", "flag")
    assert ai.check(answer("rewrite", "$" + "9" * 400), lead, "text", {})["decision"] == "flag"
    assert ai.redact(12345678) == "[number]" and ai.crm_fields(["x"], "y") == {}
    assert ai.facts([{"from": "internal", "text": None, "type": "note", "_at": None, "when": "", "days_ago": 0}], None)["crm_mentions_approval"] is False


# --- found in the fourth review ---------------------------------------------------------------------------------------
def test_geminis_ordinary_rate_limit_is_waited_out_not_called_no_credit_and_its_daily_limit_is_said_plainly():
    quota = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                       "message": "You exceeded your current quota, please check your plan and billing details.",
                       "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                    "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
                                   {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "12s"}]}}
    waits = []
    fake = FakeGemini([(429, quota), gemini_answer(answer("use"))])
    try:
        assert ai.Gemini("K" * 39, "m", fake.url, sleep=waits.append).ask({})["decision"] == "use" and waits == [13]
    finally:
        fake.close()
    daily = json.loads(json.dumps(quota).replace("PerMinute", "PerDay"))
    fake = FakeGemini([(429, daily)])
    try:
        with pytest.raises(ai.AIUnavailable, match="daily limit"):
            ai.Gemini("K" * 39, "m", fake.url, sleep=waits.append).ask({})
    finally:
        fake.close()
    fake = FakeGemini([(429, {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota, please check your plan and billing details."}})])
    try:
        with pytest.raises(ai.AIUnavailable, match="no credit left"):  # OpenAI's real "no credit"
            ai.Client("openai", "sk-proj-" + "k" * 40, "gpt-5-mini", fake.url, sleep=waits.append).ask({})
    finally:
        fake.close()


def test_a_busy_free_model_is_not_blamed_on_the_key():
    busy = (429, {"error": {"code": 429, "message": "google/gemma-4-31b-it:free is temporarily rate-limited upstream. Please retry shortly."}})
    fake = FakeGemini([busy, busy, busy])
    try:
        with pytest.raises(ai.AIUnavailable, match="is busy right now") as caught:
            ai.Client("openrouter", "sk-or-v1-" + "k" * 64, "google/gemma-4-31b-it:free", fake.url, sleep=lambda s: None).ask({})
        assert "key" not in str(caught.value).split("busy")[0].lower()
    finally:
        fake.close()


def test_a_review_cut_short_says_so_and_counts_the_leads_not_reviewed_apart(tmp_path):
    calls = []

    class Limited:
        def ask(self, request):
            calls.append(request["customer_first_name"])
            if len(calls) > 1:
                raise ai.AIUnavailable("OpenRouter's daily limit for this key was reached; review again tomorrow, or use a paid key or model")
            return answer("use")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Limited())
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        custom = {"name": "", "subject": "", "body": "Hi {customer_first_name}, still looking? - {my_first_name}"}
        result = review(app, ["9001", "9002", "9003", "9004", "9005"], "text", "custom", custom)
        assert "daily limit" in result["stopped"]
        assert result["counts"]["use"] == 1 and result["counts"]["not_reviewed"] == 4 and "flag" not in result["counts"]
        assert len(calls) <= 4  # not asked again for every lead
        # A lead the AI never answered for, sent with Alex's own message: not "edited by you".
        unreviewed = next(m for m in result["messages"] if m["ai"].get("unreviewed"))
        approved = app.ai_approve(OWNER, {"review_id": result["id"], "items": [
            {"id": unreviewed["id"], "include": True, "confirmed": True, "body": unreviewed["body"]}]})
        assert approved["messages"][[m["id"] for m in approved["messages"]].index(unreviewed["id"])]["edited"] is False
    finally:
        app.ledger.close()


def test_a_saved_key_is_never_sent_to_a_new_platform_or_address_and_a_typed_model_that_fails_is_said(tmp_path):
    class Works:
        def models(self):
            return ["model-a", "model-b"]

        def ping(self, model):
            if model == "typo-model":
                raise ai.AIUnavailable("The AI platform has no model named typo-model. Click Save & test key to pick one")

    app = Application({**DEFAULTS, "data_dir": str(tmp_path)}, ai_factory=lambda s: Works())
    try:
        app.ai_save({"provider": "custom", "api_key": "k" * 40, "base_url": "https://one.example/v1"})
        with pytest.raises(ValueError, match="Paste the API key for this address"):
            app.ai_save({"provider": "custom", "base_url": "https://two.example/v1"})
        with pytest.raises(ValueError, match="Paste the API key for Groq"):
            app.ai_save({"provider": "groq"})
        view = app.ai_save({"provider": "custom", "model": "typo-model", "test": True})
        assert view["model"] == "model-a" and "typo-model did not answer" in view["note"]
    finally:
        app.ledger.close()


def test_credit_scores_and_income_in_notes_never_reach_the_ai():
    assert ai.redact("FICO 640, makes $4,200 a month, income 52k/yr") == "FICO [number], makes [amount], income [amount]"
    assert ai.redact("Credit score of 712; 2024 Rogue SV, 12,000 miles, $24,995") == "Credit score of [number]; 2024 Rogue SV, 12,000 miles, $24,995"


# --- after the live test ----------------------------------------------------------------------------------------------
def test_a_dont_contact_note_or_a_stop_reply_makes_the_tool_itself_skip_the_lead_for_every_action(tmp_path):
    from momentum.core import do_not_contact, eligible
    leads = {
        "1": phone_lead("Ella Gomez", "ella@example.test", cell="(310)555-0111", first="Ella", last="Gomez",
                        history=[hist(160, "Email Inbound", "Re: Loan Approval", by="Gomez, Ella"),
                                 hist(150, "Remark", "Don't contact. Not interested.")]),
        "2": phone_lead("Back Again", "back@example.test", cell="(310)555-0112", first="Back", last="Again",
                        history=[hist(400, "Remark", "Customer asked us to stop calling"),
                                 hist(100, "Text Message (SMS) Inbound", "Hi, is the Rogue still available?", by="Again, Back")]),
        "3": phone_lead("Stop Texter", "stop@example.test", cell="(310)555-0113", first="Stop", last="Texter",
                        history=[hist(100, "Text Message (SMS) Inbound", "STOP", by="Texter, Stop")]),
        "4": phone_lead("Morning Caller", "morning@example.test", cell="(310)555-0114", first="Morning", last="Caller",
                        history=[hist(100, "Remark", "Prefers texts. Do not call before 10am"),
                                 hist(110, "Text Message (SMS) Outbound", "Hi! Reply STOP to opt out")]),
    }
    browser = start(tmp_path, leads)
    calls = []

    class Asked:
        def ask(self, request):
            calls.append(request["customer_first_name"])
            return answer("use")

    app = Application(live_app(tmp_path).config, ai_factory=lambda s: Asked())
    app.ai_save({"api_key": "A" * 39})
    try:
        app.load(OWNER)
        result = review(app, ["1", "2", "3", "4"])
        reasons = {m["name"]: m["exclusion"] for m in result["messages"]}
        assert "is not to be texted" in reasons["Ella Gomez"] and "Don't contact" in reasons["Ella Gomez"]
        assert "is not to be texted" in reasons["Stop Texter"] and "STOP" in reasons["Stop Texter"]
        assert reasons["Back Again"] is None and reasons["Morning Caller"] is None  # wrote in since; a time to call is not a no
        assert sorted(calls) == ["Back", "Morning"]  # the others never reached the AI
        # Each action by the notes for it, decided once for all of them.
        whole = do_not_contact([hist(5, "Remark", "Don't contact. Not interested.")], parse)
        calls_only = do_not_contact([hist(5, "Remark", "Do not call her cell, text only")], parse)
        base = {"assigned_to": "x", "to": "(310)555-0111", "phone_opt_out": False, "report_eligible": True, "recent_text": False,
                "opt_out": False, "recent_email": False, "email": "a@example.test"}
        for channel in ("email", "text", "call", "task"):
            assert "is not to be" in eligible({**base, "do_not_contact": whole, "channel": channel}, None)
        assert eligible({**base, "do_not_contact": calls_only, "channel": "text"}, None) is None
        assert "not to be called" in eligible({**base, "do_not_contact": calls_only, "channel": "call"}, None)
        assert do_not_contact([], parse) is None
        for note in ("Customer opted out of the extended warranty", "Asked how to unsubscribe from the newsletter",
                     "DNC list checked - OK to call", "Don't contact for now, call back in January", "Never contact after 8pm",
                     "Customer said stop by Saturday", "Not interested right now, follow up in March"):
            assert do_not_contact([hist(5, "Remark", note)], parse) is None, note
        assert sorted(do_not_contact([hist(5, "Remark", "Dont text, prefers email")], parse)) == ["text"]
        assert sorted(do_not_contact([hist(5, "Remark", "Remove from mailing list")], parse)) == ["email"]
    finally:
        browser.running = False
        app.ledger.close()


def test_the_dashboard_and_an_alert_say_when_momentum_will_sign_out(tmp_path):
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)})
    sent = []
    try:
        pilot = app.autopilot
        pilot.alert = lambda title, body, link="": sent.append((title, body))
        assert pilot.session_forecast()["ends_at"] is None  # nothing learned yet: no guess
        pilot.log("", "", "session", "ended", "Momentum's session ended after 0.9 hours")  # signed in elsewhere: not the limit
        pilot.log("", "", "session", "ended", "Momentum's session ended after 4.0 hours")
        assert pilot.session_limit() == 4.0
        started = time.time() - 3.5 * 3600
        pilot.session_since = started
        forecast = app.snapshot()["session"]
        assert abs(forecast["ends_at"] - (started + 4 * 3600)) < 1 and forecast["soon"] is False
        pilot.warn_session_end()
        assert sent == []
        pilot.session_since = time.time() - 3.8 * 3600  # 12 minutes left
        pilot.warn_session_end()
        pilot.warn_session_end()  # once per session
        assert len(sent) == 1 and sent[0][0] == "Momentum will sign you out soon" and "4.0 hours" in sent[0][1]
        assert app.snapshot()["session"]["soon"] is True
        # Seen live: one session lasted 4.0 hours, the next 3.6. The shortest is used, so the warning comes early.
        pilot.log("", "", "session", "ended", "Momentum's session ended after 3.6 hours")
        assert pilot.session_limit() == 3.6
    finally:
        app.ledger.close()


def test_the_sign_out_time_is_learned_only_from_sessions_the_tool_watched_and_never_from_a_gap_or_a_renewal(tmp_path, monkeypatch):
    import momentum.autopilot as apm
    clock = [1_800_000_000.0]
    monkeypatch.setattr(apm.time, "time", lambda: clock[0])
    H = 3600
    app = Application({**DEFAULTS, "data_dir": str(tmp_path)})
    sent = []
    pilot = app.autopilot
    pilot.alert = lambda title, body, link="": sent.append(title)
    pilot.state = "watching"

    def watched(hours):  # a session read every 5 minutes, then a lasting sign-out
        pilot.signed_in()
        for _ in range(int(hours * 12)):
            clock[0] += 300
            pilot.signed_in()
        clock[0] += 300
        pilot.signed_out("No signed-in Momentum tab is open")
        clock[0] += 200
        pilot.signed_out("No signed-in Momentum tab is open")
        pilot.state = "watching"
        clock[0] += 600

    try:
        watched(4)
        assert 3.9 <= pilot.session_limit() <= 4.0
        # The tool closed for 20 hours: the session's end was not seen, so nothing is learned from it.
        pilot.signed_in()
        clock[0] += 20 * H
        pilot.signed_out("No signed-in Momentum tab is open")
        clock[0] += 200
        pilot.signed_out("No signed-in Momentum tab is open")
        assert pilot.session_limit() <= 4.0
        # Chrome closed for a while: not the end of Momentum's session.
        pilot.state = "watching"
        clock[0] += 600
        pilot.signed_in()
        started = pilot.session_since
        clock[0] += 300
        pilot.signed_out("Momentum Bridge: the browser is not connected")
        clock[0] += 400
        pilot.signed_out("Momentum Bridge: the browser is not connected")
        clock[0] += 300
        pilot.signed_in()
        pilot.state = "watching"
        assert pilot.session_since == started
        # Renewed between two checks: still signed in long after the usual end, so no sign-out time is shown.
        for _ in range(12 * 5):
            clock[0] += 300
            pilot.signed_in()
        forecast = pilot.session_forecast()
        assert forecast["ends_at"] is None and forecast["soon"] is False
        # ...and when it ends, its length (unknown) is not learned either.
        clock[0] += 300
        pilot.signed_out("No signed-in Momentum tab is open")
        clock[0] += 200
        pilot.signed_out("No signed-in Momentum tab is open")
        assert pilot.session_limit() <= 4.0
        # A new session: the warning comes 15 minutes before, never after the expected end.
        pilot.state = "watching"
        clock[0] += 600
        pilot.signed_in()
        start = pilot.session_since
        clock[0] = start + pilot.session_limit() * H + 60  # first check only after the expected end
        pilot.warn_session_end()
        assert "Momentum will sign you out soon" not in sent
        app.ledger.set_meta("autopilot:end_warned", "")
        pilot.session_since, clock[0] = start, start + pilot.session_limit() * H - 600
        pilot.warn_session_end()
        assert sent.count("Momentum will sign you out soon") == 1
    finally:
        app.ledger.close()


def test_dont_contact_notes_in_spanish_in_lists_and_in_order():
    from momentum.core import do_not_contact

    def ruled(*rows):
        found = do_not_contact(list(rows), parse)
        return sorted(found) if found else []

    staff, sms_in, email_in, call_out = "Remark", "Text Message (SMS) Inbound", "Email Inbound", "Outbound Call (310)555-0142"
    every = ["call", "email", "task", "text"]
    # A customer's own "no" never lifts a staff note; an automatic reply does not either. A real message does.
    assert ruled(hist(30, staff, "Do not contact. Customer upset."), hist(20, sms_in, "Stop please", by="Lee, Ann")) == every
    assert ruled(hist(30, staff, "Do not contact. Customer upset."), hist(20, sms_in, "ya no me contacten por favor", by="Lee, Ann")) == every
    assert ruled(hist(30, staff, "DO NOT CONTACT - atty"), hist(20, email_in, "Automatic reply: Out of office", by="Lee, Ann")) == every
    assert ruled(hist(30, staff, "Do not contact"), hist(20, sms_in, "Hi, do you still have the Rogue?", by="Lee, Ann")) == []
    # Staff lifting it; the customer asking for a way to be reached.
    assert ruled(hist(30, staff, "Do not call"), hist(20, staff, "OK to call again per customer")) == []
    assert ruled(hist(30, staff, "Do not text"), hist(20, sms_in, "Please don't call, just text me", by="Lee, Ann")) == ["call", "task"]
    # Spanish, lists of channels, notes on call rows.
    assert ruled(hist(5, sms_in, "Alto", by="Lee, Ann")) == every
    assert ruled(hist(5, staff, "Cliente pidió que no lo contactemos")) == every
    assert ruled(hist(5, sms_in, "no me llamen", by="Lee, Ann")) == ["call", "task"]
    assert ruled(hist(5, staff, "Don't call or text, email only")) == ["call", "task", "text"]
    assert ruled(hist(5, staff, "Do not call, text or email. Atty involved")) == every
    assert ruled(hist(5, call_out, "[ Contacted ] Customer said stop calling me")) == ["call", "task"]
    # Not a "no": what happened, when, which number, the dealership's own wording.
    for note in ("Customer never called back", "Lead never contacted, reassigning", "Do not call her at work, call cell after 5",
                 "Don't call tomorrow, call Monday", "Do not call cell, call home (310)555-0199", "Do not text the wife's number, use cell (310)555-0101"):
        assert ruled(hist(5, staff, note)) == [], note
    assert ruled(hist(5, "Text Message (SMS) Outbound", "Reply STOP to opt out")) == []
