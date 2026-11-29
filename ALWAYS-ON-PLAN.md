# Always-on Momentum: plan and status

Goal: a server (cloud or local PC) that checks "No Contact > 72 Hours" every few minutes. The first sync sets the starting list. After that, every new eligible lead gets the text, then the email, then a call task. The client guide is [ALWAYS-ON.md](ALWAYS-ON.md).

## Rules we work within

- **No Momentum API.** Momentum (Universal Dealer Consultants) publishes no API and has no developer program. Its integrations are deals negotiated between vendors.
- **Current method only.** Autopilot works through the Momentum Bridge extension in a browser that the user signs into. The tool never logs in by itself and never stores the Momentum password.
- **The login needs a code**, so only a person can start a session.

## Built (0.17.0, extension 1.17.0)

| Part | Where |
|---|---|
| Call task action. The extension opens the task screen, then fills and saves it. Fields are found by their labels. The task is confirmed by a new Scheduled Follow-up row. | `extension/agent.js` (`openTask`, `fillTask`, `taskState`, `saveTask`), `tasks.py`, `bridge_adapter.py` |
| Autopilot:<ul><li>report check every N minutes</li><li>`seen` table; the first read is the starting list</li><li>queue: text, then email, then call task</li><li>watch-only and live modes</li><li>sending hours, daily cap</li><li>burst hold for review</li><li>signed-out pause with alerts</li><li>resume after restart without repeats</li></ul> | `autopilot.py`, `service.run_single` |
| Later steps don't count the earlier steps' own contact as "contact in the last 72 hours" | `udc._own_step` |
| Always-on browser:<ul><li>Chromium with the extension, paired directly</li><li>keeps a Momentum tab open</li><li>restarts itself if it crashes</li><li>keeps the session cookies across restarts</li></ul> | `browser_host.py` |
| Autopilot page:<ul><li>local, and password-protected for remote use</li><li>live browser screen for signing in, with click and type</li><li>settings, queue and activity</li></ul> | `autopilot.html`, `remote.py`, `server.py --always-on --headless --remote-port` |
| Installers | `always-on-cloud.sh` (Ubuntu with systemd, Caddy HTTPS), `always-on-windows.ps1` (Scheduled Task), `always-on-mac.command` (launchd) |
| Tests | `test_autopilot.py` (15), `test_always_on.py` (3, with the real extension in the tool's own browser against a mock Momentum) |

## After signing in to the real Momentum: test and fix

1. **Report read time.** Time one full read; it must be well under the check interval.
2. **Map the real task screen**, read-only:
   - the button id
   - the field names and labels
   - the date format
   - where the planned task shows afterwards

   Pin anything the labels don't find with `task.button_ids` and `task.fields` in `autopilot.json`.
3. **One live call task** on an approved lead, confirmed in Momentum.
4. **Connect once.** Three checks on the real account:
   - **How long a session lasts:** the Autopilot page logs each session's length.
   - **Does Momentum log out after a fixed time?** Look for a forced logout that happens even while Autopilot is active.
   - **Does the code screen offer "remember this device"?**
   - **Does Momentum allow only one session per user?** Sign in on the Mac while the always-on browser is signed in, and see whether either one is signed out.
5. **Watch-only run** on the real report for a day, then a small live run that the user approves.
