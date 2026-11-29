"""Call tasks: which field of Momentum's task screen is which, and what goes into it.

The screen is described by the extension as a list of fields (name, tag, type, label, value, options). The task type,
the due date, the note and (when there is one) the assignee are found by their labels and names; any of them can be
pinned to a field name with config["task"]["fields"] once the live screen has been mapped."""
import re
from datetime import datetime, timedelta

from .udc import name_to_last_first, squash

ROLES = ("type", "date", "time", "hour", "minute", "ampm", "note", "assigned")


def _words(field):
    return f"{field.get('label', '')} {field.get('name', '')}".lower()


def _option(field, wanted):
    """The option of a select whose text (or value) is `wanted`; an exact match first, then one that contains it."""
    wanted = squash(wanted)
    if not wanted:
        return None
    options = field.get("options") or []
    exact = [o for o in options if squash(o["name"]) == wanted or squash(o["id"]) == wanted]
    if exact:
        return exact[0]
    partial = [o for o in options if o["id"] and wanted in squash(o["name"])]
    return partial[0] if len(partial) == 1 else None


def map_fields(fields, task, account):
    """{role: field} for the task screen. A role pinned in task["fields"] must exist; the others are found by label."""
    by_name = {f["name"]: f for f in fields}
    pinned = task.get("fields") or {}
    found = {}
    for role, name in pinned.items():
        if role in ROLES and name:
            if name not in by_name:
                raise ValueError(f"The task screen has no field {name} (set for {role})")
            found[role] = by_name[name]
    free = [f for f in fields if f not in found.values()]
    selects = [f for f in free if f["tag"] == "select"]
    if "type" not in found:
        typed = [f for f in selects if re.search(r"type|action|activity|category|purpose|reason", _words(f)) and _option(f, task.get("type", ""))]
        typed = typed or [f for f in selects if _option(f, task.get("type", ""))]
        if typed:
            found["type"] = typed[0]
    if "date" not in found:
        # By its label: Momentum's date box is named "...followupTime.date" but labelled "Call Back Date".
        dated = [f for f in free if f["tag"] == "input" and (f["type"] == "date" or re.search(r"date|due|when|day", _words(f)))
                 and not re.search(r"time|hour", (f.get("label") or "").lower() if f.get("label") else _words(f))]
        if dated:
            found["date"] = dated[0]
    # Momentum's Schedule Call screen (seen live) splits the time into hour (1-12), minute (00/15/30/45) and AM/PM lists.
    for role, pattern in (("hour", r"hour$"), ("minute", r"minute$"), ("ampm", r"am_?pm$")):
        if role not in found:
            split = [f for f in selects if re.search(pattern, f["name"], re.I)]
            if split:
                found[role] = split[0]
    if "time" not in found and not ("hour" in found and "minute" in found):
        timed = [f for f in free if f is not found.get("date") and f not in found.values() and re.search(r"time|hour", _words(f))]
        if timed:
            found["time"] = timed[0]
    if "note" not in found:
        notes = [f for f in free if f["tag"] == "textarea"] or [f for f in free if f["tag"] == "input" and re.search(r"note|comment|desc|subject|detail|memo", _words(f))]
        if notes:
            found["note"] = notes[0]
    if "assigned" not in found:
        # The list of people that has this account in it ("Employee Assignment"), not a list of groups.
        people = [f for f in selects if f not in found.values() and re.search(r"assign|sales ?person|salesperson|user|owner|employee|person|rep\b", _words(f))]
        mine = [f for f in people if _option(f, account) or _option(f, name_to_last_first(account))]
        listed = [f for f in people if not re.search(r"group|team|department", _words(f))]
        if mine or listed:
            found["assigned"] = (mine or listed)[0]
    return found


def due(task, zone, now=None):
    """When the task is due: today (the default), tomorrow, or in N hours."""
    now = now or datetime.now(zone)
    when = str(task.get("due") or "today").strip().lower()
    if when == "tomorrow":
        return now + timedelta(days=1)
    hours = re.fullmatch(r"(\d{1,3})\s*h(ours?)?", when)
    if hours:
        return now + timedelta(hours=int(hours.group(1)))
    return now


def quarter(moment):
    """The next quarter hour (a call is never planned in the past): 1:07 PM becomes 1:15 PM."""
    extra = (-moment.minute) % 15
    return (moment + timedelta(minutes=extra)).replace(second=0, microsecond=0) if extra or moment.second or moment.microsecond else moment


def date_text(field, moment):
    """The date as this field wants it: ISO for a date input or a field already holding one, else MM/DD/YYYY."""
    value = field.get("value") or ""
    if field.get("type") == "date" or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return moment.strftime("%Y-%m-%d")
    return moment.strftime("%m/%d/%Y")


def time_value(field, moment):
    """For a time select: the first option at or after `moment` (Momentum lists times like '9:00 AM'); for an input, h:mm AM."""
    if field["tag"] != "select":
        return moment.strftime("%I:%M %p").lstrip("0")
    best = None
    for option in field.get("options") or []:
        try:
            t = datetime.strptime(option["name"].strip().upper(), "%I:%M %p")
        except ValueError:
            continue
        at = moment.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        if at >= moment and (best is None or at < best[0]):
            best = (at, option["id"])
    return best[1] if best else None


def plan(fields, task, account, zone, note, now=None):
    """{field name: value} to fill in, and what it must read back as. Raises ValueError when the screen does not fit."""
    roles = map_fields(fields, task, account)
    if "type" not in roles:
        raise ValueError(f"The task screen has no choice called \"{task.get('type') or '(no task type set)'}\"")
    if "date" not in roles:
        raise ValueError("The task screen's due date field was not found")
    values, expect = {}, {}
    option = _option(roles["type"], task.get("type", ""))
    values[roles["type"]["name"]] = option["id"]
    expect[roles["type"]["name"]] = option["id"]
    moment = due(task, zone, now)
    split = "hour" in roles and "minute" in roles
    if split and task.get("set_time", True):
        moment = quarter(moment + timedelta(minutes=1))
    values[roles["date"]["name"]] = expect[roles["date"]["name"]] = date_text(roles["date"], moment)
    if split and task.get("set_time", True):
        wanted = {"hour": str(moment.hour % 12 or 12), "minute": f"{moment.minute:02d}", "ampm": "AM" if moment.hour < 12 else "PM"}
        for role, text in wanted.items():
            if role not in roles:
                continue
            chosen = _option(roles[role], text)
            if not chosen:
                raise ValueError(f"The task screen's time list has no {text}")
            values[roles[role]["name"]] = expect[roles[role]["name"]] = chosen["id"]
    elif "time" in roles and task.get("set_time", True):
        chosen = time_value(roles["time"], moment)
        if chosen:
            values[roles["time"]["name"]] = expect[roles["time"]["name"]] = chosen
    if "note" in roles and note:
        values[roles["note"]["name"]] = expect[roles["note"]["name"]] = note
    if "assigned" in roles:
        mine = _option(roles["assigned"], account) or _option(roles["assigned"], name_to_last_first(account))
        if mine:
            values[roles["assigned"]["name"]] = expect[roles["assigned"]["name"]] = mine["id"]
        elif roles["assigned"].get("text") and squash(roles["assigned"]["text"]) not in (squash(account), squash(name_to_last_first(account))):
            raise ValueError("The task screen would assign the task to someone else")
    label = option["name"]
    return values, expect, label


def check(state, expect):
    """Every value read back from the screen is the one that was filled in."""
    have = {f["name"]: f.get("value", "") for f in state.get("fields", [])}
    wrong = [name for name, value in expect.items() if squash(have.get(name)) != squash(value)]
    return wrong


def new_task_row(before, after, label, note=""):
    """The single new Scheduled Follow-up row for this task, or None while it is not (yet) unique."""
    from collections import Counter
    added = Counter(after) - Counter(before)
    rows = [row for row in added.elements()]
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    mine = [r for r in rows if squash(label) in squash(r) or (note and squash(note)[:30] in squash(r))]
    return mine[0] if len(mine) == 1 else None
