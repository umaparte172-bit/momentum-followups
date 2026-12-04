# AI follow-up review: plan (milestone after 0.17.0)

## What Alex asked for

1. **Read each selected lead's history** when he selects leads and picks a template (a saved Momentum template or one of his own). This covers messages we sent, customer replies, CRM notes, and activity such as appointments or "Showroom Appear". Dates and order are kept so the AI knows what happened most recently.
2. **Decide per lead.** The AI gets the history and the template and returns one of four decisions, each with a short reason based on the CRM:
   - **use**: send the template as is.
   - **rewrite**: send a rewritten message that fits where the conversation is.
   - **skip**: do not contact this lead now.
   - **flag**: Alex should look at this lead himself.
3. **Show it in Dry Run.** For each lead the dashboard shows the decision, the reason and the proposed message. Alex can edit or skip any message, then use the existing Send flow (Dry run first, then a live send).
4. **Things the AI must understand:**
   - **Preapproval template, Ann already told:** continue where the conversation left off. If she asked about a specific car, follow up about that car. Approval or preapproval wording must match the current CRM record. If the status is unclear or conflicting, flag.
   - **Repeated outreach, no reply:** recognize repeats even when the wording differs. If there is a specific reason to follow up, use it. Otherwise skip.
   - **Showroom Appear:** read the notes. If she came in and it is unclear why she didn't move forward, draft a visit follow-up, for example "Hey Ann, following up from your visit. Was there anything that held you back from moving forward with the car?"
5. **Safety and privacy.** Do-not-contact checks stay in the tool, not the AI. The model gets only the CRM fields it needs. Pay stubs, IDs and other documents are never sent.
6. **The demo.** A working demo in the current tool covering four cases: a first follow-up, repeated outreach with no reply, a prior showroom visit, and conflicting financing status. For each case Dry Run shows the AI's decision and the exact message it would send.

## Decisions

- **Model:** any platform's API key, called with Python's standard library, so there is no new dependency: Gemini's own API, Anthropic's Messages API, and the chat-completions API shared by OpenRouter, OpenAI, Groq, xAI, DeepSeek, Mistral, Together, Fireworks, Cerebras, Perplexity and any OpenAI-compatible address. The platform is recognized from the key. The demo uses a free key (OpenRouter's free models).
  - The model name is a setting. The default is a current Flash model, and "Save & test key" checks which models the key can use.
  - Each request is sent in the strictest form first (JSON schema), then without the settings a model refuses (schema, then JSON mode, then plain), and the answer is read even when wrapped in a code block.
- **Free-key notice:** the settings say plainly that on free keys and free models the platform may keep or use what is sent. Use a paid key for daily use.
- **The AI never sends and never decides eligibility.** The existing checks run first, as today:
  - assignment
  - email opt-out, do-not-text and do-not-call
  - contact in the last 72 hours
  - duplicates and unresolved attempts

  A lead that fails them is skipped by the tool and **never sent to the AI**. Every lead is also checked again right before its own send, as today.
- **The AI is a proposal.** Nothing the AI proposes is sent until Alex approves the list and presses Send. Dry run stays on by default.
- **The send path doesn't change.** Approved messages go through the existing Send flow, the same one proven live in 0.15–0.17:
  - the message is filled into Momentum's own text or email window
  - the recipient and opt-out are checked again
  - Contact History confirms the send
  - every action is recorded in the ledger
- **Per-lead messages:**
  - A lead whose decision is "use" with the template unchanged is sent with the template itself, saved Momentum templates included. Momentum then logs "Template: <name>" as today.
  - A rewritten or edited message is sent as that lead's own custom message.
- **What the AI gets about a lead (data minimization):**
  - **Lead fields:** first name only; today's date; the channel (text or email); the template text; the salesperson's first name (to sign texts).
  - **Contact History rows:** date and time, type (email, text, call, note, status, appointment), direction (dealership or customer), and the row's text.
  - **Phone numbers and email addresses in that text** are replaced with [phone] / [email].
  - **Lead-page fields:** a whitelist of CRM fields that matter for a follow-up:
    - sales status
    - vehicle of interest or stock number
    - lead source
    - appointment
    - credit or approval status, if Momentum shows one
  - **Never sent:** last name, address, birth date, driver's licence, SSN, income or employer, phone numbers, email address, documents and attachments. History rows about documents, uploads, pay stubs or IDs are dropped completely.
- **Checks on what the AI sends back.** Any problem means the lead is flagged and nothing goes out:
  - The decision must be one of the four.
  - The reason must be short and cite the CRM.
  - A message must be present for use and rewrite.
  - A text must fit the 1350-character limit, and an email needs a subject.
  - No {placeholders} may be left.
  - No phone numbers, links or email addresses the template didn't have.
  - **Approval wording rule:** a message that mentions approval or preapproval while the CRM fields and history don't show one is flagged.
- **Repetition signals:** the tool counts outbound messages since the customer's last reply, and repeated template names, and gives these numbers to the AI as facts. The AI still reads the wording, to catch repeats that use different templates.

## How it looks in the dashboard

- Under **Action & preview**, an **AI review** switch: "Read each lead's CRM history and suggest use / rewrite / skip / flag."
  - With it on, Preview becomes **Review with AI**.
- Each lead shows:
  - the decision as a badge (Use template / Rewrite / Skip / Flag for review)
  - the reason
  - the history items it relied on (dates)
  - the message in an editable box
  - an **Include** switch: on for Use and Rewrite, off for Skip and Flag. A flagged lead can be included only after Alex reads it.
- Leads the tool itself skipped (opt-out, recent contact) are listed with the tool's reason and never reach the AI.
- **Use these messages** turns the reviewed list into the approval for **Review & execute**. Dry run, then Send, work exactly as today.
- In Activity, each row keeps the AI decision and reason next to the result.
- **Settings** (in the AI review box): platform (recognized from the key by default), API key, API address (other platforms only), model, **Save & test key**, and the free-tier notice.

## How it is built

1. **CRM context reading** (read only):
   - extension 1.18.0: `readLead` also returns a whitelist of labelled lead-page fields
   - each Contact History row keeps its full text
   - the server builds a dated, newest-first timeline with direction and type
   - redaction and document filtering run before anything leaves the PC
2. **`momentum/ai.py`:**
   - the rules prompt
   - the timeline and facts builder
   - the repetition signals
   - the platform clients: JSON output with a schema, timeouts, retry on 429 or 5xx with the waits free tiers need, and plain messages for a refused key, no credit, a daily limit or OpenRouter's privacy settings
   - the output checks
   - a fake provider for tests
3. **Service:**
   - **`ai_review` job** (in the background like preview, with progress): for each selected lead it rechecks eligibility, reads the context, asks the AI and stores the review.
   - **`ai_approve`** turns the reviewed and edited list into a preview approval, with each lead's custom message or the template.
   - the existing `run` sends it
4. **Adapters:** per-lead custom messages (`custom_by_lead`) in the Momentum Bridge adapter, the automation browser adapter and Demo mode.
5. **UI:** AI review switch, review list with edit, skip and include, AI settings.
6. **Demo:** four scenario leads in Demo mode (offline): first follow-up, repeated outreach without reply, showroom visit, conflicting financing. They are always available to show and test.
7. **Tests:** context building and redaction; documents dropped; opt-out leads never reach the AI; the four rules; output checks (bad JSON, invented approval, leftover placeholder, too long); per-lead messages through preview, Dry run and live send in the fake Momentum; UI flow in the browser tests.
8. **Live (with Alex's Momentum signed in, read only):**
   - check what Contact History rows and the lead page really contain: replies, notes, Showroom Appear, credit and approval fields
   - adjust the whitelist
   - find a real lead for each of the four cases
   - run AI review and Dry Run on them

   Nothing is sent without a separate approval per lead.

## What is needed from outside

- **An API key** from any supported platform (the user chose a free OpenRouter key). It goes into the AI settings box, and is stored only in the tool's local settings.
- **Momentum signed in**, for the read-only discovery and the live Dry Run demo.

## Status

- [x] Plan (this file)
- [x] CRM context and redaction (`momentum/ai.py`, Momentum Bridge 1.18.0 reads the lead page's labelled fields). The customer's last name is removed too, because Momentum's own templates can contain the full name.
- [x] AI module, Gemini client and checks
- [x] Review job, approval, per-lead send (`custom_by_lead`)
- [x] Dashboard: AI review switch, AI settings, review list with edit, include and "What the AI read", "Use these messages". The approval is kept after a Dry run.
- [x] Demo-mode scenarios (`momentum/demo_scenarios.py`): first follow-up, repeated outreach, showroom visit, conflicting financing, and preapproval already sent plus a question about a car
- [x] Tests: `tests/test_ai.py`, 25 tests covering privacy, rules, the Gemini client, the full flow including a live send of per-lead messages in the fake Momentum, and the dashboard in a real browser. GitHub CI still to run.
- [x] Any platform's key (0.18.0, after the first CI run): OpenRouter, Gemini, OpenAI, Anthropic and the other chat-completions platforms, with tests against fake platforms.
- [x] Real-key check before the live test (2026-12-04, OpenRouter free model `nvidia/nemotron-3-ultra-550b-a55b:free`, Demo customers, about 20 s a lead): first follow-up → use, repeated outreach → skip, showroom visit → rewrite about the test drive, conflicting financing → flag, preapproval + asked about a car → rewrite about that car. One problem found and fixed: an email said the car "is still here", which the CRM did not show. The prompt now says so plainly, and the tool itself flags a rewrite that says a car is available, or gives an amount or rate, that the CRM does not show.
- [x] For Alex's real use, found while checking the build against his request:
  - The Dry run results (and **Export CSV**) now show each lead's AI decision, its reason, the exact message, and whether Alex edited it. Before, they showed only the status and a detail line. His request asks for "the decision and the exact message in Dry Run".
  - The AI reviews three leads at a time, after the first one on its own (so a refused key or a limit shows up after one request). With a free model at about 20 s a lead, 50 leads take about 6 minutes instead of 17.
- [x] Second, independent review (three reviewers: AI module, send flow, dashboard), then a real-key end-to-end run in the browser. Fixed:
  - **Privacy:** street addresses, ZIP codes, VINs, IDs with letters in front, and longer last names ("Marie Rivera-Lopez") are now removed. The report's last action is redacted too.
  - **Financing:** "Credit Approved: No", "not yet approved" and "approval pending" are no longer read as an approval. More ways of claiming approval are caught ("pre approved", "your loan is approved", "approved you"). Offers to get preapproved are still allowed.
  - **Invented facts:** the availability check no longer misses ("still available – check it out") or wrongly holds normal lines ("I'm still here if…", "If Saturday is available"). Amounts are caught in more forms ("299 a month at 3.9 APR", $24k = $24,000). Web addresses without http and 7-digit phone numbers are held back.
  - **Platform answers:** an answer in an unexpected shape gives a plain message, not a Python error. A failing platform gets two more tries, not four, and the waits for one request stay within about 90 seconds. Stop ends those waits at once. Two timeouts, or a server that keeps failing, end the review instead of being repeated for every lead.
  - **Keys:** a known platform's key is only ever sent to that platform's own address, even if ai.json says otherwise. Switching platform needs that platform's key. An address with a name or password in it is refused. A new key is tested before it replaces the saved one.
  - **Send flow:** right before each send, the message is compared with the one approved for that lead. If they differ (a connection that cannot type a lead's own message, or a template changed in Momentum), the lead is skipped. Sync, Send and Autopilot steps wait while the AI step runs, so they can't undo a Stop. A new preview or Sync replaces an earlier review. "Edited by you" now means edited by Alex, not "different from the template".
  - **Dashboard:**
    - Edits made while **Use these messages** is on its way are not approved; Alex is asked to click it again.
    - A review or preview that comes back after the selection, message or AI switch changed is dropped.
    - After a Dry run, the live send reuses exactly the approved items.
    - The review shows live progress ("AI review: 2 of 4 leads").
    - Switching platform clears the model for good.
  - **Prompt:** a first follow-up whose message fits is used as is, not rewritten only to add details.
- [x] Third review (three fresh reviewers: the text checks with about 100 realistic messages, the real Momentum send path, the dashboard after the race fixes). Fixed:
  - **Send path:** an email with its own approved message goes out without the template. Its Contact History row names no template, and it was going to be marked "uncertain"; it is now confirmed. A {placeholder} typed into a card is filled in for that lead when Alex approves. Before, that lead was always skipped at send.
  - **Privacy:** the number dialled was in a call row's type column and went to the AI; it is now redacted. Lead fields about other people or free text (applicant, holder, contact, plate, marital, notes, referrer's name) are no longer sent.
  - **Redaction:** it no longer damages vehicles ("2024 Ford Explorer ST", "4 Dr Sedan", "37 Hwy"), appointment times ("2026-11-27 14:30") or lists of prices. It also removes PO boxes, licence numbers, international phone numbers and phone numbers with non-breaking hyphens.
  - **Checks:**
    - A car is "available" only when the same clause names a car, so options, people, days and the salesperson no longer count.
    - Amounts are counted only in a money context, and the CRM evidence is too.
    - Many more phrasings are caught: approval ("the bank said yes", "we got you approved"), holding or unsold cars, payments ("389/mo", "priced at 18,995"), vanity and international phone numbers, links without http, emails without a domain, and [Customer Name]-style placeholders.
    - A credit approval needs a lender or credit word, so "Manager approved the trade value" no longer counts.
    - Odd input is flagged, never raised. A message over 3,000 characters is held back before any check runs.
  - **Dashboard:** switching the platform away and back keeps the chosen model.
  - **Checked against the real model:** every message the free model wrote in the earlier runs still passes, and the invented "is still here" is still caught.
- [x] Fourth review (two fresh reviewers: about 220 new realistic and forbidden messages, real-world failure sequences, the guide against the code). Fixed:
  - **Checks on the AI's own words, now by topic rather than by phrase:** any statement about financing or approval when Momentum shows no approval (offers and questions pass); any availability, hold, reservation or sale of a named car (trims count as the car) that Momentum does not show for that car; any amount in a money context ("30k", "a grand", "zero percent", "4.9 on a 72"; mileage and warranty figures excluded); any fill-in ("[Customer]", "XX", "____"); and added handles, short codes, extensions or addresses.
    - Result on the reviewer's sets: 0 of 79 forbidden phrasings pass, and 1 of 135 harmless messages is held (a borderline stock claim).
    - Every message the real model wrote still passes.
  - **Redaction:**
    - addresses in lower case or capitals, licence plates, partial account, VIN and SSN numbers, spelled-out emails, credit scores and income figures;
    - relatives' and referrers' names ("wife Carmen Ruiz", "Friend - Jane Doe"), and fields such as Vehicle Location or Registered To;
    - last names in lower case (when not an everyday word) and both halves of hyphenated names.
    - "37 MPG highway" is no longer taken for an address.
    - Malformed history never raises.
  - **Platform errors:**
    - Gemini's ordinary per-minute 429 ("exceeded your current quota… billing") is waited out instead of being called "no credit"; its per-day limit is read from the quota details.
    - OpenRouter's "free model rate-limited upstream" says the model is busy instead of blaming the key.
  - **A review cut short:** the screen says why and how many leads were not reviewed. Those leads are marked "Not reviewed", counted apart from the AI's flags, and Alex is told to approve the reviewed ones and review the rest later.
  - **Small fixes:**
    - "Edited by you" no longer appears on unedited skipped or unreviewed leads.
    - The busy state starts before Momentum is read.
    - An approval error names the lead.
    - An "sk-" key goes to one company only.
    - Changing platform or a custom address needs the key again.
    - A typed model that does not answer is reported.
  - **On screen and in the guide:**
    - real timings (Momentum about 10 s a lead, then AI 3 at a time: 30 leads ≈ 8–9 min);
    - Pause off during the AI step, and Stop explains what it does there;
    - a plain-text warning on edited template emails;
    - a clear message when the review is over 4 hours old;
    - an accurate list of what is sent and what is removed;
    - what to do if a review stops early.
  - **Checked with the real model in the browser:** saved-template emails gave the four right decisions, and the Dry run kept Maria's template email and showed everything correctly.
- [x] Live test on the real Momentum (2026-12-03/04 UTC, the client's account, free OpenRouter model `nvidia/nemotron-3-ultra-550b-a55b:free`). Nothing was sent.
  - **Sync:** 959 leads, full report 65,567.
  - **Reading real leads:** history rows, directions, call results and lead-page fields (Sales Status, BDC / Sales Status, Desired Vehicle, Lead Type, Source, Trade-In 1) were read correctly. Dialled numbers showed as [phone].
  - **Real decisions on 19 leads:**
    - Repeated outreach → Skip, 4 leads (7 to 19 unanswered messages and calls).
    - A "Don't contact. Not interested." note → Flag.
    - A lead already sold per its notes while its status is Active → Flag.
    - Conflicting financing (repo dispute, credit report, then an approval claim) → Flag.
    - Approval claimed only in dealership messages → the AI's draft held back by the tool.
    - An open Saturday appointment conversation → Rewrite ("Did you have a time in mind to come see the SUV?").
    - First text in years → Use. In a later run the same lead got Skip: the free model is not fully consistent on borderline leads.
  - **Final real Dry run** on four real leads (a trade-in inquiry, the conflicting-financing lead, an open appointment, a lead not contacted in years): the 2 included leads were rechecked in Momentum and shown as dry-run with the exact message; the 2 left out were shown with their reasons.
  - **Not found among the leads read:** no real showroom-visit lead (those visits only show in Contact History). The showroom case is shown with the Demo customer Ann Carter.
  - **Found during the test (to fix):**
    - An Autopilot report read during the AI step overwrites the progress line with "Ready" (cosmetic).
    - A "don't contact" note is caught only by the AI, not by the tool's own checks.
  - **Session:** the previous Momentum session ended exactly 4.0 hours after sign-in although it was kept active and Momentum showed no expiry box. This looks like a fixed limit set by Momentum; the current session started 23:36 UTC.
- [x] After the live test, two features were built: "Don't contact" notes are now a rule of the tool itself, and a warning comes before Momentum's fixed sign-out. A fifth, independent review then tested 85 notes and messages (English and Spanish) plus session simulations. It found:
  - a customer's "Stop please" cancelled a staff "do not contact" note;
  - no Spanish was understood;
  - only the first channel of "call or text" was blocked;
  - notes on call logs were ignored;
  - "never called back" or "don't call her at work" blocked calls;
  - a tool closed for a day taught a 20-hour limit;
  - a renewed session left a wrong time on screen;
  - the warning could come after the sign-out.

  All fixed. The reviewer's 85 cases now give 0 mismatches; tests were added for the order of notes and replies, staff lifting a note ("OK to call again"), the customer asking for a channel, the session-length learning and the timing of the warning. Rechecked live (preview only, nothing sent): the lead with the "Don't contact" note and a lead who texted "Stop" are skipped, a lead without such a note is not.
- [x] The sign-out watched for real (2026-12-04): the session that began at 23:36 UTC ended after 3.6 hours, at about 03:15 UTC, before the warning based on the earlier 4.0-hour session was due. The "sign in again" alert was delivered at 03:18. The forecast now uses the shortest session seen, so the warning comes early rather than late. Momentum's limit varies (4.0 h, then 3.6 h), and the tool cannot extend it.
- [x] Delivery: demo screenshots of the four cases and the Dry run (Demo customers, real AI), UPDATE-MAC.md for 0.18.0, README, and the message to the client. Merged into main as one commit; package dist/momentum-followups-0.18.0.zip.

## Live test checklist (after Momentum sign-in)

Nothing is sent in this test. Dry run stays on, and Autopilot stays in Watch only.

1. Dashboard shows *Connected to Momentum*, build 0.18.0, extension 1.18.0, and the AI settings line shows the OpenRouter key, the model and *tested*.
2. **Sync report** (read-only).
3. Read-only discovery on 3 or 4 leads: one **Review with AI** with Send text and a short custom check-in, then open **What the AI read** on each card:
   - Contact History rows are there, with dates, direction (customer / dealership / internal) and call results;
   - replies, notes and Showroom Appear rows read correctly;
   - lead-page fields (status, vehicle, source, credit) show up, and no name, phone, email, address or document is there.

   Adjust the field list or the row reading if anything is missing or extra, then run the tests again.
4. Find one real lead for each case from the report and Contact History: first follow-up, several messages with no reply, Showroom Appear, conflicting financing (or the closest real one).
5. **Review with AI** on those four; check each decision, reason, dates and message against Momentum.
6. **Use these messages**, then **Send** with **Dry run** on: every lead is rechecked and logged as *dry-run*; nothing is sent.
7. Screenshots of the four cards and the Dry run result for Alex.

A free OpenRouter key allows about 50 requests a day. The check before this test used about 14 on 2026-12-04, so the live test has room for 3 or 4 reviews of 4 to 8 leads.
