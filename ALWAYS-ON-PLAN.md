# Always-on Momentum: plan and status

Goal: a server (cloud or local PC) that checks "No Contact > 72 Hours" every few minutes. The first sync sets the starting list. After that, every new eligible lead gets the text, then the email, then a call task. The client guide is [ALWAYS-ON.md](ALWAYS-ON.md).

## Rules we work within

- **No Momentum API.** Momentum (Universal Dealer Consultants) publishes no API and has no developer program. Its integrations are deals negotiated between vendors.
- **Current method only.** Autopilot works through the Momentum Bridge extension in a browser that the user signs into. The tool never logs in by itself and never stores the Momentum password.
- **The login needs a code**, so only a person can start a session.

## Built (0.17.0, extension 1.17.1)

| Part | Where |
|---|---|
| Call task action. The extension opens the task screen, then fills and saves it. Fields are found by their labels. The task is confirmed by a new Scheduled Follow-up row. | `extension/agent.js` (`openTask`, `fillTask`, `taskState`, `saveTask`), `tasks.py`, `bridge_adapter.py` |
| Autopilot:<ul><li>report check every N minutes</li><li>`seen` table; the first read is the starting list</li><li>queue: text, then email, then call task</li><li>watch-only and live modes</li><li>sending hours, daily cap</li><li>burst hold for review</li><li>signed-out pause with alerts</li><li>resume after restart without repeats</li></ul> | `autopilot.py`, `service.run_single` |
| Later steps don't count the earlier steps' own contact as "contact in the last 72 hours" | `udc._own_step` |
| Always-on browser:<ul><li>Chromium with the extension, paired directly</li><li>keeps a Momentum tab open</li><li>restarts itself if it crashes</li><li>keeps the session cookies across restarts</li></ul> | `browser_host.py` |
| Autopilot section of the dashboard (one page, one section at a time):<ul><li>local, and password-protected for remote use</li><li>live browser screen for signing in, with click and type</li><li>settings in a side panel, queue and activity</li></ul> | `index.html`, `remote.py`, `server.py --always-on --headless --remote-port` |
| Installers, each run for real in GitHub checks | `always-on-cloud.sh` (Ubuntu with systemd, Caddy HTTPS), `always-on-windows.ps1` (Scheduled Task; without a console it logs to `momentum.log`), `always-on-mac.command` (launchd) |
| Tests | `test_autopilot.py` (41), `test_always_on.py` (10, the real extension in the tool's own browser against a mock Momentum, with a Watch-then-Live check), `test_autopilot_chrome.py` (2, through a normal Chrome), `test_every_control.py` (every dashboard control) |

## Already checked live (read-only, nothing saved)

- **Report check:** about 35 seconds for 505 leads.
- **Text window:** it offers the home number, so texting home and work numbers works.
- **Call task:** it is Momentum's **Schedule Call** screen (`call_back`), not Set Appointment.
- **Schedule Call fields:**
  - Call Back Date
  - Call Back Time as three lists: hour, minute (00/15/30/45), AM/PM
  - Group Assignment and Employee Assignment
  - Call Type: Owner Follow Up, Prospecting, Retention or Service
  - Popup Alert
  - Call Notes
- **Filling Schedule Call:** every field read back as filled. Momentum flips AM/PM after the hour is picked, and the tool fills it again.

## Live test checklist

Run it in order. Each step lists what must be true before the next one starts. Nothing is sent before step 4, and step 4 sends to one lead only, with approval.

| # | Step | Passes when |
|---|---|---|
| 1 | Sign in to Momentum in Chrome (the tab with Momentum Bridge). Open the dashboard, then Autopilot. | Connection shows "Signed in as …". Mode shows Watch only. |
| 2 | Click **Check now**. | Report checks shows one check. The starting list shows about the number of your leads. Activity shows "Starting list recorded". |
| 3 | Leave it running in Watch only until a lead enters the report. Report checks adds a row every 5 minutes. | The lead appears under Found by Autopilot. In Activity, text, email and call task each show "Would do (watch only)", or a skip reason. Momentum shows nothing new on that lead. |
| 4 | **With approval for that lead, during sending hours:** click **Test** and type `TEST ONE LEAD`. | Activity shows the text, email and call task each as "Done", with Momentum's confirmation. |
| 5 | Open that lead in Momentum. | Contact History has the text and the email, sent once each. Scheduled Follow-up has the call: today, the next quarter hour, Prospecting, assigned to you, with the note. |
| 6 | Click **Check now** again. | Nothing is done twice for that lead. |
| 7 | Leave it running for a day or more (Watch only, or Live if approved). | Each session's length is logged. Autopilot alerts once if Momentum signs out. |
| 8 | Sign in to Momentum on another device with the same account. | Note whether Autopilot gets signed out (one session per user). |

If step 4 or step 5 shows anything unexpected, stop. Fix it and repeat steps 3 to 5 on another approved lead before going Live.

## Live test results (Nov 30, 2026, the account owner's own Chrome, Momentum Bridge 1.17.1)

| # | Result |
|---|---|
| 1 | Passed: signed in, Watch only. |
| 2 | Passed: starting list of 828 leads; a check every 5 minutes after that. |
| 3 | Passed on an approved lead put back in the queue (no lead entered the report on its own during the test): text, email and call task each "ready, nothing sent". |
| 4 | Passed in 25 seconds: the text (to the lead's home number, its only number), the email and the call task, each confirmed from Contact History. First real call task. |
| 5 | Passed: Scheduled Follow-up lists the call once (Prospecting, the next quarter hour, assigned to the account, with the note); the lead's other follow-ups untouched. |
| 6 | Passed: the next check did nothing for that lead. |
| 7 | Running: the session has held since it began, through several restarts of the tool. |
| 8 | Not done yet. |

Found and fixed during the test: the status stayed "signed out" after a good check; the starting list was shown as new leads; a Momentum tab left on the sign-in page while the session was alive was not brought back (Momentum Bridge 1.17.1 does); a restart of the tool, before Momentum Bridge reconnected, was logged as the end of the session (a session now ends only when the sign-out lasts 3 minutes, and its start is kept across restarts).
