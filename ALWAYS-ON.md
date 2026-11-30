# Always-on Momentum (Autopilot)

Autopilot keeps working while your Mac is off. It runs on a cloud server, on a PC that stays on, or in the background on your Mac. Nothing has to be switched on: from the first start it watches (Watch only: it shows what it would do and sends nothing), and it keeps running through restarts.

Every few minutes it checks the "No Contact > 72 Hours" report:

1. **First check:** records the leads already in the report (the starting list). They are never worked.
2. **Every check after that:** each lead that is new to the report gets, in this order:
   - your saved **text**: to the cell number, or to the home or work number when there is no cell number that may be texted
   - your saved **email**
   - a **call task** for you in Momentum (Momentum's **Schedule Call**: your call type, for example Prospecting, due today at the next quarter hour, with your note)

Each step rechecks the lead in Momentum right before it runs, with the same checks as the dashboard:
- **Opted out, or do-not-call / do-not-text numbers:** skipped.
- **Contact since the lead entered the report** (the customer replied, or you or anyone at the dealership called, texted or emailed): everything still pending for that lead stops, including the call task. Only the text and email Autopilot itself just sent don't count.

Texts, emails and call tasks are made in Momentum's own screens, so they appear in the lead's Contact History and Scheduled Follow-up like anything you do yourself. Nothing is ever sent twice, even after a restart. Leads that have already been seen are remembered for good, so a lead that drops out of the report and comes back later is not worked again.

## How it connects to Momentum

Momentum has no public API, so Autopilot uses the same Momentum Bridge extension you use today, in a browser of its own.

- **You sign in yourself, with your code.** The tool never sees or stores your Momentum password. If the code screen offers "remember this device", tick it.
- **It keeps the session going** at all times, even while Autopilot is paused, the way a person at the screen would:
  - it uses Momentum every few minutes
  - it moves the mouse now and then
  - it answers Yes when Momentum asks "are you still there?"
- **Restarts don't sign you out.** The browser restarts by itself if it crashes, and the session is kept across restarts and reboots.
- **If Momentum still signs you out**, Autopilot stops, keeps the new leads waiting, and sends you an alert. Sign in again (about 30 seconds) and it picks up where it stopped.

**Can it stay connected for good after one sign-in?** That depends on Momentum's own rules, and those can only be seen on your account. Autopilot in the dashboard shows how long each session lasted, so we'll know within the first days:
- **Sessions that end only after inactivity:** it stays connected.
- **A fixed limit** (for example every 24 hours, or a new code each time): you sign in again when alerted.
- **One session per user:** signing in to Momentum on your Mac or phone could sign Autopilot out. The first live day checks this too.

## Install

| Where | Run | Where you sign in |
|---|---|---|
| Cloud server (Ubuntu 22.04/24.04, 2 GB RAM) | `sudo MOMENTUM_DOMAIN=autopilot.yourdomain.com bash always-on-cloud.sh` | In the dashboard's Autopilot part, from your phone or laptop: **Sign in to Momentum** shows the server's browser |
| Windows PC that stays on | `powershell -ExecutionPolicy Bypass -File .\always-on-windows.ps1` | On that PC at `http://127.0.0.1:8765`, menu **Autopilot**, **Sign in to Momentum**. Run the command in PowerShell **as administrator**. It starts with Windows, even before anyone signs in to the PC. |
| Alex's Mac | `bash setup-macos.sh` then `bash always-on-mac.command` (asks for the Mac password once) | On that Mac at `http://127.0.0.1:8765`, menu **Autopilot**, **Sign in to Momentum**. It runs in the background with a browser of its own and no window, and starts with the Mac, before anyone logs in. Your own Chrome is never used, and no tab is brought to the front. Keep the Mac plugged in: a closed MacBook lid still makes it sleep. The service installs its own copy of the tool in `~/.momentum-autopilot`, so the unzipped folder can stay in Downloads. |

- **Cloud:** your whole dashboard and Autopilot in the dashboard sit behind a password you choose during install, served over HTTPS. Open your address on your phone or laptop; Autopilot is in the dashboard's menu.
- **PC or Mac:** the dashboard is at `http://127.0.0.1:8765` on that computer, with Autopilot in its menu. It works through the same background browser. On a Mac, `start-macos.command` just says where it is.
- **Updating:** on the Mac, unzip the new build and run `bash setup-macos.sh` in its folder (see `UPDATE-MAC.md`); the background service switches to the new build by itself. On the cloud server or the PC, run the same install command again from the new folder. Your settings, send history and Momentum sign-in are kept.
- **Cloud or Mac:** the same tool runs on either. Use one at a time:
  - Two copies are two Momentum sign-ins for the same account, and Momentum may allow only one, so they could keep signing each other out.
  - Each copy keeps its own send history. (Momentum's own history still stops the second text, since any text in the last 72 hours counts.)

## First start

1. Open the dashboard, go to Autopilot (top menu) and click **Sign in to Momentum**. The server's browser appears; tap a field, type in the box under it, and sign in with your code. On a phone, **Zoom** makes the fields bigger, and **Hide** hides what you type for the password. Then tap **I'm signed in: check now**.
2. Open **Settings** (top right of Autopilot) and click **Read choices from Momentum**. This loads your saved text and email templates and Momentum's call types. Nothing is saved in Momentum.
3. Still in **Settings**, choose:
   - the text and the email
   - the call type, when it is due, and its note
   - your sending hours
   - phone alerts: the page shows a private topic it made for you. Install the free ntfy app once and subscribe to that topic. If Momentum needs a fresh sign-in, the alert's link opens the sign-in screen directly. Alerts about each lead name the customer, so they are off unless you turn them on.
4. It is already in **Watch only**. With your Mac off:
   - **Report checks** shows each scheduled read of the report.
   - **Found by Autopilot** lists every lead that newly enters it.
   - **Activity** shows exactly what would be sent.
5. **Test on one lead:** in **Found by Autopilot**, click **Test** next to one lead and type `TEST ONE LEAD`. It does the real text, email and call task for that lead only, with every check. Automatic outreach stays off.
6. When that lead looks right in Momentum (one text, one email, and the call under Scheduled Follow-up), choose **Live** in Settings and save.

## Safety

- **Sending hours and a daily limit.** New leads that arrive outside your hours wait until the next window.
- **Held for review.** If more new leads appear at once than the review limit (25 by default), none of them are worked until you release them. This protects against a report glitch.
- **Pause** stops all sending at once and stays on even after a restart. The Momentum session is still kept active, so you don't have to sign in again when you resume. The dashboard on the same computer always comes first: Autopilot waits while you use it.
- **Alerts** for a sign-out (with the reconnect link), problems, and optionally each new lead it works.
- **After a sign-in**, Autopilot reads the report again and goes on with the leads that waited. The send history makes sure nothing goes out twice.
