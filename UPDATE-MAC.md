# Update your Mac to build 0.17.0

About 10 minutes. Your settings and send history are kept (they live in `~/.momentum-followups`, not in the tool's folder). Yes, you do need to reload the Chrome extension: step 4.

## 1. Close the old tool

In the Terminal window where the tool is running, press **Ctrl+C**. Close the old dashboard tab in Chrome.

## 2. Unzip the new build

Unzip `momentum-followups-0.17.0.zip`. Don't copy it over the old folder; just use the new folder from now on.

## 3. Install it

Open Terminal, type `cd ` (with a space), drag the new `momentum-followups-0.17.0` folder into the window, press Return, then run:

```
bash setup-macos.sh
```

It must end with:

> Installed build 0.17.0 with Momentum Bridge 1.17.1

and, above that, *Configuration is ready for live sending.* If it asks for your Momentum address and name instead, your old settings could not send; type them and it makes new ones (the old file is kept as a backup).

If you set up the background service (`always-on-mac.command`), the script asks for your Mac password, moves the service to this build by itself and says *The background service is running again, on this build.* Skip steps 4 and 5: the dashboard is at `http://127.0.0.1:8765`.

## 4. Reload the extension in Chrome

1. Open `chrome://extensions`.
2. On **Momentum Bridge**, click the round reload arrow. It must say **1.17.1**.
3. Still an older number? Click **Remove**, then **Load unpacked** and choose the `MomentumBridge-extension` folder in your home folder.
4. Reload your Momentum tab (Cmd+R).

## 5. Start it

In the same Terminal window:

```
bash start-macos.command
```

In the dashboard, click **Sign in to CRM**. The bottom of the page must say **Build 0.17.0 · extension 1.17.1**. If a yellow bar says Chrome is running an old Momentum Bridge, click **Reload extension** in it, or repeat step 4.

## 6. What's new

- **One page, three parts:** the top menu switches between **Campaigns** (what you used so far), **Activity** (every result, Export CSV) and **Autopilot**.
- **Texts reach more people:** when a lead has no cell number that may be texted, the text goes to the home or work number instead. Numbers marked do-not-text are still never used.
- **Autopilot** watches the "No Contact > 72 Hours" report every 5 minutes. It starts in **Watch only**: it shows what it would send and sends nothing. While it runs through your own Chrome, it uses your first Momentum tab in the background and never brings it to the front; do your own work in a second Momentum tab.

## 7. Try it

1. In **Campaigns**, click **Sync report**.
2. Tick a few leads. Action: **Log call**. Pick the call type and result, and type a **call note** (Momentum requires one, for example *Left a voicemail*). Leave **Dry run** on and click **Dry run: … call logs**. **Activity** shows who would be logged and who is skipped (do-not-call, for example). Nothing is saved.
3. Action **Send text**, message **Write my own message**: type `Hi {customer_first_name}, ...` and click **Preview**. Each person's name is filled in.
4. For real: turn **Dry run** off, click **Send** (or **Log … call logs now**). The yellow box says exactly what will be saved (for a call: type, result and note); if it's right, click **Yes, do it now**. Start with 3 to 5 leads, and check their Contact History in Momentum. Each call log takes about 7 seconds; a lead that is skipped says why, and the batch carries on.
5. Open **Autopilot**: after its first check it shows the starting list, and from then on every new lead under **Found by Autopilot**, in Watch only.

## If something stops

Send me the exact message and a screenshot that shows the bottom line with the build number. If a result says **uncertain**, don't resend: check that lead's Contact History first.
