"""Demo-mode customers for the AI review: one per case the AI must handle, with Contact History the way Momentum shows it.
Dates are relative to today, so the demo always looks current. Nothing here is a real person."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SALES = "User, Demo"  # how Momentum writes the salesperson in Contact History ("Last, First")

# Each row: days ago, Momentum's contact method, who, and the row's own text.
SCENARIOS = [
    {"id": "9001", "name": "Maria Lopez", "case": "First follow-up", "fields": {"Sales Status": "Active", "Lead Source": "Nissan USA - Website",
                                                                               "Vehicle of Interest": "2025 Nissan Rogue SV"},
     "history": [
         (4.1, "Email Outbound", SALES, "Template: Internet Lead Auto Response"),
         (4.1, "Prospect Status", SALES, "Prospect Status changed to Active"),
     ]},
    {"id": "9002", "name": "Daniel Kim", "case": "Repeated outreach, no reply", "fields": {"Sales Status": "Active", "Lead Source": "CarGurus"},
     "history": [
         (4.0, "Text Message (SMS) Outbound", SALES, "Template: Still in the market"),
         (11.0, "Email Outbound", SALES, "Template: Still intrested"),
         (18.2, "Text Message (SMS) Outbound", SALES, "Hi Daniel, just checking in. Are you still looking for a vehicle? - Demo"),
         (25.0, "Outbound Call", SALES + " [ Left Message ]", "Left a voicemail"),
         (32.3, "Text Message (SMS) Outbound", SALES, "Template: Still in the market"),
         (39.0, "Email Outbound", SALES, "Template: Internet Lead Auto Response"),
     ]},
    {"id": "9003", "name": "Ann Carter", "case": "Prior showroom visit", "fields": {"Sales Status": "Showroom Appear", "Lead Source": "Walk-in",
                                                                                     "Vehicle of Interest": "2024 Nissan Altima SR"},
     "history": [
         (5.0, "Text Message (SMS) Outbound", SALES, "Template: Thank you for visiting"),
         (6.2, "Remark", SALES, "Test drove the 2024 Altima SR (gray). Liked it. Left without numbers, said she would think about it."),
         (6.3, "Prospect Status", SALES, "Prospect Status changed to Showroom Appear"),
         (8.0, "Text Message (SMS) Inbound", "Carter, Ann", "Can I come by Saturday to see the Altima?"),
         (8.5, "Text Message (SMS) Outbound", SALES, "Template: Still in the market"),
     ]},
    {"id": "9004", "name": "Sofia Ramirez", "case": "Conflicting financing status", "fields": {"Sales Status": "Pending Finance", "Lead Source": "Capital One Auto Navigator",
                                                                                              "Vehicle of Interest": "2025 Nissan Kicks SV"},
     "history": [
         (3.5, "Text Message (SMS) Inbound", "Ramirez, Sofia", "Did my approval go through? I really like the white Kicks"),
         (6.0, "Remark", SALES, "Westlake declined the credit app. Needs a cosigner. Customer not told yet."),
         (12.0, "Text Message (SMS) Outbound", SALES, "Template: Preapproval"),
         (20.0, "Remark", SALES, "Capital One Auto Navigator shows customer pre-approved up to $28,000."),
         (21.0, "Email Outbound", SALES, "Template: Internet Lead Auto Response"),
     ]},
    {"id": "9005", "name": "Ann Rivera", "case": "Preapproval already sent, asked about a car", "fields": {"Sales Status": "Active", "Lead Source": "Capital One Auto Navigator",
                                                                                                          "Credit Status": "Approved - Capital One"},
     "history": [
         (5.0, "Text Message (SMS) Inbound", "Rivera, Ann", "Thanks! Is the blue 2023 Nissan Sentra SV still available?"),
         (5.2, "Text Message (SMS) Outbound", SALES, "Template: Preapproval"),
         (9.0, "Remark", SALES, "Capital One approval received: approved up to $24,000."),
         (10.0, "Email Outbound", SALES, "Template: Internet Lead Auto Response"),
     ]},
]


def _when(days, zone):
    moment = datetime.now(zone) - timedelta(days=days)
    return moment.strftime("%m/%d/%Y ") + moment.strftime("%I:%M %p").lstrip("0")


def history(scenario, zone):
    rows = []
    for days, method, by, text in scenario["history"]:
        when = _when(days, zone)
        rows.append({"when": when, "method": method, "by": by, "text": f"{when} {method} {by} {text}"})
    return rows


def parse_when(text, zone):
    try:
        return datetime.strptime(text, "%m/%d/%Y %I:%M %p").replace(tzinfo=zone)
    except (TypeError, ValueError):
        return None


def leads(zone):
    out = []
    for s in SCENARIOS:
        last = min(d for d, *_ in s["history"])
        out.append(dict(id=s["id"], name=s["name"], email=s["name"].lower().replace(" ", ".") + "@example.com", assigned_to="Demo User",
                        opt_out=False, report_eligible=last >= 3, recent_email=False, recent_text=False, to="(555) 010-" + s["id"][-4:],
                        phone_opt_out=False, phones=[{"kind": "cell", "phone": "(555) 010-" + s["id"][-4:], "call": "preferred call", "text": "preferred text"}],
                        age_hours=round(last * 24), action=s["history"][0][1], status=s["fields"].get("Sales Status"), case=s["case"]))
    return out


def context(lead_id, zone):
    s = next((s for s in SCENARIOS if s["id"] == str(lead_id)), None)
    if not s:
        return None
    return {"history": history(s, zone), "fields": dict(s["fields"]), "report_row": {"status": s["fields"].get("Sales Status")},
            "parse_when": lambda text: parse_when(text, zone)}


def zone(config):
    return ZoneInfo(config.get("timezone") or "America/Los_Angeles")
