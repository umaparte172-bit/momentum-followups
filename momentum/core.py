import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


class LeadExcluded(RuntimeError):
    """One lead cannot be emailed (for example the composer marks its address as bad). The batch continues without it."""

    def __init__(self, reason, lead):
        super().__init__(reason)
        self.reason, self.lead = reason, lead


CHANNELS = ("email", "text", "call", "task")


def send_key(message):
    """Ledger identity of one action: emails keep the original lead/address key; texts and call logs get their own."""
    channel = message.get("channel", "email")
    if channel == "email":
        return message["id"], message["email"].strip().lower()
    if channel == "task":
        return f"{message['id']}:task", f"task:{message['id']}"  # one per person, even when relatives share a phone
    return f"{message['id']}:{channel}", f"{channel}:{message.get('to') or message['id']}"


# A note in Contact History, or the customer's own message, saying not to contact them, and for which kind of contact:
# "Don't contact. Not interested." (everything), "Do not call her cell, text only" (calls), "Don't call or text, email only"
# (calls and texts), "no me llamen" (calls), a customer's "STOP" or "Alto" (everything). Not "do not call before 10" or
# "don't call her at work" (when or where to call), "never called back" (what happened), "opted out of the warranty".
EVERY = frozenset(("email", "text", "call", "task"))
KIND = {"contact": EVERY, "reach out": EVERY, "solicit": EVERY, "bother": EVERY, "follow up": EVERY, "follow-up": EVERY,
        "message": frozenset(("email", "text")), "call": frozenset(("call", "task")), "phone": frozenset(("call", "task")),
        "text": frozenset(("text",)), "sms": frozenset(("text",)), "email": frozenset(("email",)), "mail": frozenset(("email",))}
CHANNEL = r"(?:contact|reach out|solicit|bother|follow[- ]?up|message|call|phone|text|sms|e-?mail)"
CHANNEL_LIST = CHANNEL + r"(?:\s*(?:,|/|or|and|&|nor)\s*" + CHANNEL + r")*"
# When or where, not whether: "do not call her at work", "don't call tomorrow", "not to call yet". (Which number: see ROUTING.)
NOT_A_NO = (r"(?!(?:\s+(?:her|him|them|me|the customer|customer|cust))?\s+(?:before|after|until|till|at work|at home|"
            r"on (?:the )?(?:weekends?|weekdays?|mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?)|"
            r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|between|during|in the (?:morning|evening|afternoon)|past|"
            r"later than|earlier than|for now|right now|now|today|tonight|tomorrow|this (?:week|weekend|morning|afternoon|evening)|yet|"
            r"so (?:often|much|early|late)|too (?:often|much|early|late)|more than)\b)")
DNC_PHRASES = (
    re.compile(r"\b(?:do\s*not|don'?t|don’t|dont|no longer|not to|please don'?t|pls don'?t)\s+(?:ever\s+)?(?:be\s+)?(" + CHANNEL_LIST + r")\b" + NOT_A_NO, re.I),
    re.compile(r"\bnever\s+(?:ever\s+)?(" + CHANNEL_LIST + r")\s+(?:again|me|her|him|them|this)\b", re.I),  # not "never called back"
    re.compile(r"\b(?:stop|quit|cease)\s+(?:all\s+)?(contact|bother|call|phon|text|messag|e-?mail|follow[- ]?up)(?:ing|s)?\b", re.I),
    re.compile(r"\bremoved?\s+(?:\w+\s+)?from\s+(?:the\s+|our\s+|your\s+|all\s+)?(?:(mail|call|text)(?:ing)?\s+)?(?:list|contacts|database)\b", re.I),
    re.compile(r"\btaken?\s+(?:\w+\s+)?off\s+(?:of\s+)?(?:the\s+|our\s+|your\s+|all\s+)?(?:(mail|call|text)(?:ing)?\s+)?(?:list|contacts|database)\b", re.I),
    re.compile(r"\bopt(?:ed|s)?[- ]?out\b(?:\s+(?:of|from)\s+(?:all\s+|our\s+|the\s+)?(text|sms|e-?mail|call|contact|communication|"
               r"marketing|message)s?\b)?(?!\s+(?:of|from)\b)", re.I),
    re.compile(r"\bunsubscribe(?:d)?\s+(?:from\s+)?(?:all\s+)?(text|sms|e-?mail|call|contact|message)s?\b", re.I),
    re.compile(r"\bno\s+(?:more|further)\s+(contact|call|text|e-?mail|message|follow[- ]?up)s?\b", re.I),
    re.compile(r"\bno\s+(contact|calls|texts|e-?mails|messages|solicit\w*)\b(?:\s+(?:per|by request|requested|please|at all|ever))", re.I),
    re.compile(r"^\W*no\s+(calls|texts|e-?mails|contact)\W*$|\b(?:requested|wants|asked for)\s+no\s+(?:further\s+)?(contact|calls|texts|e-?mails)\b", re.I),
    re.compile(r"\bdo\s*not\s+(follow[- ]?up)\b", re.I),
    # Spanish: "no me llamen", "favor de no llamar", "ya no me contacten", "pidió que no lo contactemos", "no me manden mensajes".
    re.compile(r"\b(?:no|nunca)\s+(?:me|nos|le|lo|la|les)\s+(?:vuelvan?\s+a\s+)?(llam|contact|escrib|mand|textee?|marqu|busqu)\w*", re.I),
    re.compile(r"\b(?:favor|por favor)\s+de\s+no\s+(llam|contact|escrib|mand|marc|textear)\w*", re.I),
    re.compile(r"\bque\s+no\s+(?:lo|la|le|los|las|me)?\s*(llam|contact|escrib|mand|busqu)\w*", re.I),
)
SPANISH_KIND = {"llam": "call", "marqu": "call", "marc": "call", "contact": "contact", "busqu": "contact", "escrib": "message",
                "mand": "message", "textee": "text", "texte": "text", "textear": "text"}
DNC_WORD = re.compile(r"\b(?:DNC|DND|do not solicit)\b", re.I)
DNC_CLEARED = re.compile(r"\b(?:ok|okay|clear(?:ed)?|checked|scrubbed)\b[^.;]{0,20}\bDN[CD]\b|\bDN[CD]\b[^.;]{0,25}\b(?:checked|ok|okay|"
                         r"clear(?:ed)?|scrubbed)\b|\bnot\s+on\s+(?:the\s+)?DN[CD]\b", re.I)
# A customer's message that is an opt-out on its own, in English or Spanish ("STOP", "Stop please", "Alto", "Baja", "Para").
STOP_WORD = re.compile(r"^\W*(?:stop(?: all| it| please| texting| now)?(?: please)?|unsubscribe|cancel|end|quit|opt ?out|remove me|"
                       r"para|alto|baja|cancelar|detener|basta)\W*$", re.I)
INBOUND_NO = re.compile(r"\bleave me alone\b|\btake me off\b|\bremove me\b|\b(?:lose|delete) my (?:number|info|information|contact)\b|"
                        r"\bstop bothering me\b|\bdejen? de\s+molestar", re.I)
# "Wrong number": not this customer's phone, so no calls or texts to it (an email still reaches the customer).
WRONG_NUMBER = re.compile(r"\bwrong (?:number|person)\b|\bn[uú]mero equivocado\b|\bnot (?:my|the right) number\b", re.I)
# Which number or address, not whether: "Do not text the wife's number, use cell (310)…", "Don't email the old address, new one
# is …", "Do not call cell, call home". Such a note points elsewhere; it rules nothing out.
ROUTING = re.compile(r"\b(?:use|new (?:one|number|cell|email|address) is|instead|switch to)\b|\bcall\s+(?:her\s+|him\s+|them\s+)?(?:on\s+)?"
                     r"(?:the\s+)?(?:home|work|cell|other|office|\(?\d{3})|\btext\s+(?:her\s+|him\s+)?(?:at|the\s+)?(?:cell|home|work|\(?\d{3})|"
                     r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}|\S+@\S+\.\w+", re.I)
DETAIL = re.compile(r"^(?:\s+(?:her|his|him|the|their|my|wife'?s|husband'?s|old|other|work|home|cell))*\s+(?:number|cell|phone|line|"
                    r"address|email|e-mail|home|work)\b", re.I)
AUTO_REPLY = re.compile(r"\b(?:automatic reply|auto[- ]?reply|autoreply|out of (?:the )?office|undeliverable|delivery (?:status|failure)|"
                        r"mail delivery|respuesta autom[aá]tica|fuera de la oficina)\b", re.I)
# The dealership's own boilerplate ("Reply STOP to opt out", "To unsubscribe click here"): never the customer's wish.
BOILERPLATE = re.compile(r"\b(?:reply|text|send)\s+stop\b|\bto\s+(?:opt[- ]?out|unsubscribe)\b|\bclick here\b|\bunsubscribe\s+(?:here|link|at)\b", re.I)
# The customer asking to be reached a certain way: "just text me", "call me", "email me instead", "mándame un mensaje".
ASKED_FOR = re.compile(r"(?<!n't )(?<!not )(?<!no )\b(?:just\s+|please\s+|pls\s+|you can\s+|can you\s+)?(text|call|e-?mail|message)\s+me\b|"
                       r"\b(?:m[aá]nd[ae]me|env[ií]ame)\s+(?:un\s+)?(mensaje|texto|correo)", re.I)
# Staff lifting it: "OK to call again", "cleared to contact", "customer wants to be contacted", "resume texting".
LIFTED = re.compile(r"\b(?:ok(?:ay)?|cleared|fine|good|allowed|approved)\s+to\s+(?:be\s+)?(" + CHANNEL_LIST + r")\w*|"
                    r"\b(?:wants|asked|asks)\s+(?:us\s+)?to\s+(?:be\s+)?(" + CHANNEL_LIST + r")\w*\b(?!\s+(?:before|after|at))|"
                    r"\bresume\s+(contact|call|text|e-?mail)\w*", re.I)


def _kinds(span):
    """The kinds of contact named in "call or text", "call/text/email", "contact"."""
    found = set()
    for word in re.findall(r"contact|reach out|solicit|bother|follow[- ]?up|message|call|phon\w*|text|sms|e-?mail|mail", span or "contact", re.I):
        word = word.lower().replace("e-mail", "email")
        word = "phone" if word.startswith("phon") else word
        found |= KIND.get(word, EVERY)
    return found or set(EVERY)


def _blocked_channels(words, inbound):
    """Which kinds of contact a note or a customer's message rules out (empty: none)."""
    if BOILERPLATE.search(words):
        return frozenset()
    if inbound and (STOP_WORD.match(words) or INBOUND_NO.search(words)):
        return EVERY
    blocked = set()
    if inbound and WRONG_NUMBER.search(words):
        blocked |= {"call", "task", "text"}
    for pattern in DNC_PHRASES:
        for match in pattern.finditer(words):
            # Directions elsewhere in the note (not the "no" itself): "… use cell (310)…", "… call home".
            routing = ROUTING.search(words[:match.start()] + " " + words[match.end():])
            if routing and DETAIL.match(words[match.end():match.end() + 40]):
                continue  # "don't text the wife's number, use cell …": which number, not whether
            span = next((g for g in match.groups() if g), "contact") if match.groups() else "contact"
            # "Don't call or text, email only": the channel the customer wants is not part of the no.
            after = words[match.end():match.end() + 12].lower()
            if re.match(r"\s*(?:only|instead|is (?:fine|ok|okay|good))\b", after):
                span = re.sub(r"(?:\s*(?:,|/|or|and|&|nor)\s*)\w[\w-]*\s*$", "", span) or span
            stem = span.lower()
            if stem in SPANISH_KIND or any(stem.startswith(k) for k in SPANISH_KIND):
                key = next(k for k in sorted(SPANISH_KIND, key=len, reverse=True) if stem.startswith(k))
                kind = SPANISH_KIND[key]
                if key == "mand":  # "no me manden mensajes / textos": texts; "correos": emails
                    kind = "email" if re.search(r"correo", words, re.I) else "text"
                blocked |= KIND.get(kind, EVERY)
            else:
                blocked |= _kinds(span if not stem.startswith(("messag", "phon", "communication", "marketing")) else
                                  {"messag": "message", "phon": "phone"}.get(stem[:6], "contact"))
    if DNC_WORD.search(words) and not DNC_CLEARED.search(words):
        blocked |= EVERY
    return frozenset(blocked)


def _lifted_channels(words):
    """What a staff note allows again ("OK to call again": calls)."""
    lifted = set()
    for match in LIFTED.finditer(words):
        span = next((g for g in match.groups() if g), "contact")
        lifted |= _kinds(span)
    return frozenset(lifted)


def do_not_contact(history, parse_when):
    """What notes and customer messages in Contact History rule out now, as {action: "<date> <words>"} for the actions
    they block (email, text, call, task). A note stops counting when the customer has written in since (a real message, not
    an opt-out or an automatic reply), or when a later staff note allows that contact again. The dealership's own texts and
    emails never count; its call rows do (they carry the salesperson's notes). None when nothing is ruled out."""
    events = []
    for row in history or []:
        if not isinstance(row, dict):
            continue
        method, text = str(row.get("method") or ""), str(row.get("text") or "")
        try:
            when = parse_when(row.get("when")) if row.get("when") else None
        except Exception:
            when = None
        inbound = bool(re.search(r"inbound", method, re.I))
        if re.search(r"outbound", method, re.I) and not re.search(r"call", method, re.I):
            continue  # what the dealership sent: its own words, never the customer's wish
        words = text
        for part in (row.get("when"), method, row.get("by")):
            if part:
                words = words.replace(str(part), " ")
        words = " ".join(words.split())
        blocked = _blocked_channels(words, inbound)
        # The customer asking for a way to reach them ("please don't call, just text me"): that way is open again.
        asked = {c for m in ASKED_FOR.finditer(words)
                 for c in _kinds(m.group(1) or {"mensaje": "text", "texto": "text", "correo": "email"}[m.group(2).lower()])} if inbound else set()
        if asked and when:
            events.append((when, "asked", frozenset(asked), ""))
        if blocked:
            events.append((when, "block", blocked - asked, f"{row.get('when') or ''} {words}".strip()[:160]))
        elif inbound and not AUTO_REPLY.search(words) and len(words) >= 2:
            events.append((when, "reply", EVERY, ""))
        elif not inbound and _lifted_channels(words):
            events.append((when, "lift", _lifted_channels(words), ""))
    out = {}
    # Oldest first; an event without a readable date is taken as the oldest, and only a dated reply or lift lifts a dated note.
    for when, kind, channels, note in sorted(events, key=lambda e: e[0].timestamp() if e[0] else float("-inf")):
        if kind == "block":
            for channel in channels:
                out[channel] = (note, when)
        else:
            for channel in channels:
                if channel in out and when and out[channel][1] and when > out[channel][1]:
                    del out[channel]
    return {channel: note for channel, (note, _) in out.items()} or None


def required_owner(config):
    """Who a lead must be assigned to: the account itself, or None when everyone in the report may be worked."""
    return None if config.get("lead_scope") == "all" else config["account_name"]


def eligible(lead, account):
    if account is not None and lead.get("assigned_to") != account:
        return "Lead is not assigned to the current user"
    channel = lead.get("channel", "email")
    rule_out = lead.get("do_not_contact")
    # A note for this kind of contact (or for all contact). Momentum's own opt-out flags are checked below too.
    note = rule_out.get(channel) if isinstance(rule_out, dict) else rule_out
    if note:
        what = {"email": "emailed", "text": "texted", "call": "called", "task": "called"}.get(channel, "contacted")
        return f"Contact History says this customer is not to be {what}: {note}"
    if channel == "task":
        # A call task plans a call for the salesperson; it contacts nobody, but a do-not-call customer gets none.
        if lead.get("history_read") is False:
            return "No contact history could be read for this lead"
        if lead.get("report_eligible") is not True:
            # The customer replied, or someone at the dealership was in touch: no call task is planned on top of that.
            note = lead.get("contact_note")
            return f"Contacted within the last 72 hours ({note})" if note else "No contact history could be read for this lead"
        if not lead.get("to"):
            return lead.get("no_phone_reason") or "No phone number on file to call"
        if lead.get("phone_opt_out") is True:
            return "The CRM marks this phone number as do-not-call"
        if lead.get("phone_opt_out") is not False:
            return "The do-not-call status could not be read"
        return None
    if channel == "call":
        # A call log records a call that was made, so recent contact does not hold it back. Do-not-call still does.
        if lead.get("history_read") is False:
            return "No contact history could be read for this lead"
        if not lead.get("to"):
            return lead.get("no_phone_reason") or "No phone number on file"
        if lead.get("phone_opt_out") is True:
            return "The CRM marks this phone number as do-not-call"
        if lead.get("phone_opt_out") is not False:
            return "The do-not-call status could not be read"
        return None
    if channel != "email":
        if lead.get("report_eligible") is not True:
            note = lead.get("contact_note")
            return f"Contacted within the last 72 hours ({note})" if note else "No contact history could be read for this lead"
        if not lead.get("to"):
            return "No phone number on file to text" if channel == "text" else "No phone number on file"
        if lead.get("phone_opt_out") is True:
            return "The CRM marks this phone number as do-not-" + ("text" if channel == "text" else "call")
        if lead.get("phone_opt_out") is not False:
            return "The do-not-text or do-not-call status could not be read"
        if channel == "text" and lead.get("recent_text") is not False:
            return "A text was already sent in the last 72 hours"
        return None
    if lead.get("opt_out") is True:
        return "The CRM marks this email address as opted out or bad"
    if lead.get("opt_out") is not False:
        return "The email opt-out status could not be read"
    if lead.get("report_eligible") is not True:
        note = lead.get("contact_note")
        return f"Contacted within the last 72 hours ({note})" if note else "No contact history could be read for this lead"
    if not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+", lead.get("email", "")):
        return "Missing or invalid email"
    if lead.get("recent_email") is not False:
        return "Recent email activity or unknown contact history"
    return None


PLACEHOLDERS = ("customer_first_name", "customer_last_name", "customer_name", "my_name", "my_first_name")


def placeholders(text):
    """Placeholder names used in a custom message; an unknown one is refused before anything is sent."""
    found = re.findall(r"\{([^{}]*)\}", text or "")
    unknown = [f for f in found if f.strip().lower() not in PLACEHOLDERS]
    if unknown:
        raise ValueError("Unknown placeholder {" + unknown[0] + "}. Use " + ", ".join("{" + p + "}" for p in PLACEHOLDERS))
    return {f.strip().lower() for f in found}


def _proper(word):
    return word.title() if word.isupper() or word.islower() else word


def name_parts(lead):
    """First and last name: from Momentum's own name fields, else from the name as Momentum shows it."""
    first, last = (lead.get("first_name") or "").strip(), (lead.get("last_name") or "").strip()
    if not first:
        name = re.sub(r"\s+", " ", lead.get("name") or "").strip()
        if name.count(",") == 1:
            last, first = (p.strip() for p in name.split(","))
        elif name and "@" not in name and len(re.sub(r"\D", "", name)) < 5:  # not a phone number or an email address
            words = name.split(" ")
            first, last = words[0], " ".join(words[1:]) if not last else last
        first = first.split(" ")[0] if first else ""
    return _proper(first), _proper(last)


def personalize(text, lead, account):
    """Fills in the placeholders for one person. A name that is needed but unknown is that person's skip reason."""
    first, last = name_parts(lead)
    values = {"customer_first_name": first, "customer_last_name": last, "customer_name": " ".join(x for x in (first, last) if x),
              "my_name": account, "my_first_name": (account or "").split(" ")[0]}

    def fill(match):
        key = match.group(1).strip().lower()
        if not values.get(key):
            raise LeadExcluded("Momentum has no " + key.replace("customer_", "").replace("_", " ") + " for {" + key + "}", lead)
        return values[key]
    return re.sub(r"\{([^{}]*)\}", fill, text or "")


def fingerprint(message):
    parts = [message[k] for k in ("id", "email", "subject", "body")] + [message.get("channel", "email"), message.get("to")]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


class Ledger:
    def __init__(self, path, repeat_hours=0):
        self.repeat_hours = repeat_hours
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS sends (lead_id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, batch TEXT, status TEXT, detail TEXT, updated TEXT);
        CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, lead_id TEXT, email TEXT, at REAL, status TEXT);
        CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, template TEXT, dry INTEGER, status TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS items (batch TEXT, lead_id TEXT, message TEXT, status TEXT, detail TEXT, PRIMARY KEY(batch, lead_id));
        CREATE TABLE IF NOT EXISTS audit (at REAL, lead_id TEXT, action TEXT, evidence TEXT);
        CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);
        ''')
        self.db.commit()

    def close(self):
        self.db.close()

    def recover(self):
        with self.lock, self.db:
            self.db.execute("UPDATE items SET status='sent', detail=(SELECT detail FROM sends WHERE (sends.lead_id=items.lead_id OR sends.lead_id LIKE items.lead_id||':%') AND sends.batch=items.batch) WHERE status='sending' AND EXISTS (SELECT 1 FROM sends WHERE (sends.lead_id=items.lead_id OR sends.lead_id LIKE items.lead_id||':%') AND sends.batch=items.batch AND sends.status='sent')")
            self.db.execute("UPDATE items SET status='uncertain', detail='Interrupted after reservation; reconcile CRM history' WHERE status='sending'")
            self.db.execute("UPDATE items SET status='interrupted', detail='Interrupted before sending; create a fresh preview' WHERE status='pending'")
            self.db.execute("UPDATE batches SET status='interrupted' WHERE status='running'")

    def blocked(self, lead, now=None):
        """An uncertain action always blocks. A completed one blocks for good, or for repeat_hours when that is set."""
        with self.lock:
            rows = self.db.execute("SELECT status, updated FROM sends WHERE lead_id=? OR email=?", send_key(lead)).fetchall()
        return any(not self._may_repeat(row, now) for row in rows)

    def unresolved(self, lead):
        """An earlier attempt at this same action whose outcome is not known (clicked, never confirmed, or interrupted)."""
        with self.lock:
            rows = self.db.execute("SELECT status FROM sends WHERE lead_id=? OR email=?", send_key(lead)).fetchall()
        return any(row["status"] != "sent" for row in rows)

    def _may_repeat(self, row, now=None):
        if not self.repeat_hours or row["status"] != "sent":
            return False
        try:
            done = datetime.fromisoformat(row["updated"])
            return (time.time() if now is None else now) - done.timestamp() >= self.repeat_hours * 3600
        except (TypeError, ValueError):
            return False  # an unreadable date is never "long ago"

    def reserve(self, lead, batch, config=None, now=None):
        now = time.time() if now is None else now
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.blocked(lead, now):
                return False
            if config:
                counts = self.quota(config, now)
                if counts["hour_remaining"] <= 0 or counts["day_remaining"] <= 0:
                    raise ValueError("Configured sending quota reached")
                latest = self.db.execute("SELECT MAX(at) FROM attempts").fetchone()[0]
                if latest is not None and now - latest < config["delay_seconds"]:
                    raise ValueError("Minimum send interval has not elapsed")
            key, address = send_key(lead)
            for row in self.db.execute("SELECT * FROM sends WHERE lead_id=? OR email=?", (key, address)).fetchall():
                # An earlier follow-up, old enough to repeat: kept in the audit trail, replaced as the current one.
                self.db.execute("INSERT INTO audit VALUES (?, ?, 'earlier-follow-up', ?)", (now, row["lead_id"], f"{row['updated']} {row['detail']}"))
                self.db.execute("DELETE FROM sends WHERE lead_id=?", (row["lead_id"],))
            self.db.execute("INSERT INTO sends VALUES (?, ?, ?, 'uncertain', 'Reserved; verify CRM before retry', ?)", (key, address, batch, datetime.fromtimestamp(now, timezone.utc).isoformat()))
            self.db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?, 'uncertain')", (str(uuid.uuid4()), key, address, now))
            self.db.execute("UPDATE items SET status='sending' WHERE batch=? AND lead_id=?", (batch, lead["id"]))
            return True

    def quota(self, config, now=None):
        now = time.time() if now is None else now
        local = datetime.fromtimestamp(now, ZoneInfo(config["timezone"]))
        start = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.lock:
            hour = self.db.execute("SELECT COUNT(*) FROM attempts WHERE at>?", (now-3600,)).fetchone()[0]
            day = self.db.execute("SELECT COUNT(*) FROM attempts WHERE at>=?", (start,)).fetchone()[0]
        free = 10 ** 9  # a limit of 0 means no limit
        return {"hour_remaining": max(0, config["hourly_limit"]-hour) if config["hourly_limit"] else free,
                "day_remaining": max(0, config["daily_limit"]-config["external_daily_reserve"]-day) if config["daily_limit"] else free}

    def hourly_wait_seconds(self, config, now=None):
        """Seconds until the rolling hourly allowance has room again (0 when it already has)."""
        now = time.time() if now is None else now
        with self.lock:
            rows = [r[0] for r in self.db.execute("SELECT at FROM attempts WHERE at>? ORDER BY at", (now - 3600,))]
        if not config["hourly_limit"] or len(rows) < config["hourly_limit"]:
            return 0
        # The allowance frees up when the attempt that is `hourly_limit` places back leaves the window.
        return max(0, rows[len(rows) - config["hourly_limit"]] + 3600 - now)

    def wait_seconds(self, config):
        with self.lock:
            latest = self.db.execute("SELECT MAX(at) FROM attempts").fetchone()[0]
        return max(0, config["delay_seconds"] - (time.time()-latest)) if latest else 0

    def finish(self, lead_id, status, detail):
        with self.lock, self.db:
            self.db.execute("UPDATE sends SET status=?, detail=?, updated=? WHERE lead_id=?", (status, detail, datetime.now(timezone.utc).isoformat(), lead_id))
            self.db.execute("UPDATE attempts SET status=? WHERE lead_id=? AND status='uncertain'", (status, lead_id))

    def release(self, key):
        """Momentum refused the action and nothing was saved: the reservation is withdrawn, so it can be done later."""
        with self.lock, self.db:
            self.db.execute("INSERT INTO audit VALUES (?, ?, 'refused-by-crm', '')", (time.time(), key))
            self.db.execute("UPDATE attempts SET status='not-sent' WHERE lead_id=? AND status='uncertain'", (key,))
            self.db.execute("DELETE FROM sends WHERE lead_id=? AND status='uncertain'", (key,))

    def rows(self, limit=-1):
        with self.lock:
            # Uncertain ones always come first, so a cut list never hides one that needs a person.
            order = "(status='uncertain') DESC, updated DESC" if limit > 0 else "updated DESC"
            return [dict(row) for row in self.db.execute(f"SELECT * FROM sends ORDER BY {order} LIMIT ?", (limit,))]

    def create_batch(self, messages, template, dry):
        batch = str(uuid.uuid4())
        with self.lock, self.db:
            self.db.execute("INSERT INTO batches VALUES (?, ?, ?, 'running', ?)", (batch, template, dry, time.time()))
            self.db.executemany("INSERT INTO items VALUES (?, ?, ?, 'pending', '')", [(batch, m["id"], json.dumps(m)) for m in messages])
        return batch

    def outcome(self, batch, lead_id, status, detail):
        with self.lock, self.db:
            self.db.execute("UPDATE items SET status=?, detail=? WHERE batch=? AND lead_id=?", (status, detail, batch, lead_id))

    def describe(self, batch, lead_id, message):
        """Replace what is stored about a lead that was only checked when its turn came."""
        with self.lock, self.db:
            self.db.execute("UPDATE items SET message=? WHERE batch=? AND lead_id=?", (json.dumps(message), batch, lead_id))

    def complete(self, batch, status="complete"):
        with self.lock, self.db:
            self.db.execute("UPDATE batches SET status=? WHERE id=?", (status, batch))

    def counts(self, batch):
        with self.lock:
            return dict(self.db.execute("SELECT status, COUNT(*) FROM items WHERE batch=? GROUP BY status", (batch,)).fetchall())

    def results(self, batch, limit=None):
        with self.lock:
            if limit and sum(self.counts(batch).values()) > limit:  # the latest ones that have an outcome, newest first
                rows = self.db.execute("SELECT * FROM items WHERE batch=? ORDER BY (status='pending'), rowid DESC LIMIT ?", (batch, limit)).fetchall()
            else:
                rows = self.db.execute("SELECT * FROM items WHERE batch=? ORDER BY rowid", (batch,)).fetchall()
        return [{**json.loads(r["message"]), "status": r["status"], "detail": r["detail"]} for r in rows]

    def batches(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM batches ORDER BY created DESC")]

    def reconcile(self, lead_id, resolution, evidence):
        if resolution not in ("sent", "not-sent") or len(evidence.strip()) < 15:
            raise ValueError("Provide a resolution and CRM evidence of at least 15 characters")
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM sends WHERE lead_id=? AND status='uncertain'", (lead_id,)).fetchone()
            if row is None:
                raise ValueError("Only uncertain attempts can be reconciled")
            self.db.execute("INSERT INTO audit VALUES (?, ?, ?, ?)", (time.time(), lead_id, resolution, evidence))
            self.db.execute("UPDATE items SET status=?, detail=? WHERE batch=? AND lead_id=?", ("sent" if resolution == "sent" else "not-sent", evidence, row["batch"], lead_id.split(":")[0]))
            if resolution == "sent":
                self.db.execute("UPDATE sends SET status='sent', detail=? WHERE lead_id=?", (evidence, lead_id))
                self.db.execute("UPDATE attempts SET status='sent' WHERE lead_id=? AND status='uncertain'", (lead_id,))
            else:
                self.db.execute("UPDATE attempts SET status='not-sent' WHERE lead_id=? AND status='uncertain'", (lead_id,))
                self.db.execute("DELETE FROM sends WHERE lead_id=?", (lead_id,))

    def set_meta(self, key, value):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?)", (key, value))

    def meta(self, prefix):
        with self.lock:
            return [tuple(r) for r in self.db.execute("SELECT key, value FROM metadata WHERE substr(key, 1, ?)=?", (len(prefix), prefix))]

    def get_meta(self, key):
        with self.lock:
            row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
