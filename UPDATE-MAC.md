# Update your Mac to build 0.18.0

About 10 minutes. Your settings and send history are kept (they live in `~/.momentum-followups`, not in the tool's folder). Yes, you do need to reload the Chrome extension: step 4.

## 1. Close the old tool

In the Terminal window where the tool is running, press **Ctrl+C**. Close the old dashboard tab in Chrome.

## 2. Unzip the new build

Unzip `momentum-followups-0.18.0.zip`. Don't copy it over the old folder; just use the new folder from now on.

## 3. Install it

Open Terminal, type `cd ` (with a space), drag the new `momentum-followups-0.18.0` folder into the window, press Return, then run:

```
bash setup-macos.sh
```

It must end with:

> Installed build 0.18.0 with Momentum Bridge 1.18.0

and, above that, *Configuration is ready for live sending.* If it asks for your Momentum address and name instead, your old settings could not send; type them and it makes new ones (the old file is kept as a backup).

If you set up the background service (`always-on-mac.command`), the script asks for your Mac password, moves the service to this build by itself and says *The background service is running again, on this build.* Skip steps 4 and 5: the dashboard is at `http://127.0.0.1:8765`.

## 4. Reload the extension in Chrome

1. Open `chrome://extensions`.
2. On **Momentum Bridge**, click the round reload arrow. It must say **1.18.0**.
3. Still an older number? Click **Remove**, then **Load unpacked** and choose the `MomentumBridge-extension` folder in your home folder.
4. Reload your Momentum tab (Cmd+R).

## 5. Start it

In the same Terminal window:

```
bash start-macos.command
```

In the dashboard, click **Sign in to CRM**. The bottom of the page must say **Build 0.18.0 · extension 1.18.0**. If a yellow bar says Chrome is running an old Momentum Bridge, click **Reload extension** in it, or repeat step 4.

## 6. Add an AI key (once)

1. Get a key from any AI platform. For a quick try, a free OpenRouter key works (openrouter.ai/keys); for everyday use take a paid key (OpenRouter with credit, OpenAI, Anthropic Claude or Google Gemini), because free keys allow only about 50 reviews a day and the free models are less consistent.
2. In **Campaigns**, choose **Send text** or **Send email**, switch **AI review** on, open **AI settings**, paste the key and click **Save & test key**. A green message names the platform and the model.

## 7. What's new

- **AI review:** before anything is sent, the AI reads each selected lead's Contact History and your message, and suggests **Use template**, **Rewrite**, **Skip** or **Flag for review**, with the reason and the dates it relied on. You edit or leave out any lead, then Dry run and Send as always. The Dry run results (and Export CSV) show each lead's decision, reason and exact message.
- **Safety the tool keeps itself:** opt-outs and do-not-contact are checked by the tool, not the AI, and a note such as "Don't contact" or a customer's "STOP" now skips the lead too. Messages the AI writes that mention an approval, a car's availability or a price that Momentum doesn't show are flagged, never sent on their own.
- **Privacy:** the AI never gets last names, phone numbers, emails, addresses, ID or account numbers, credit scores or documents.
- **Sign-out warning:** Momentum ends sessions after about 3½ to 4 hours. The bar at the top shows when, and turns yellow 15 minutes before.

## 8. Try it

1. In **Campaigns**, click **Sync report**.
2. Tick 4 to 8 leads, choose **Send text** and your message (yours or a Momentum template), switch **AI review** on and click **Review with AI** (about 10 seconds a lead to read Momentum, then about 20 seconds a lead for the AI, three at a time).
3. Read each card: the decision, the reason, and **What the AI read**. Edit a message, switch **Include** off for any lead, then click **Use these messages**.
4. Leave **Dry run** on and click **Dry run: … texts**. The results show each lead's decision and the exact text. Nothing is sent.
5. For real: turn **Dry run** off, click **Send**, then **Yes, do it now**. Start with 2 or 3 leads and check their Contact History in Momentum.

## If something stops

Send me the exact message and a screenshot that shows the bottom line with the build number. If a result says **uncertain**, don't resend: check that lead's Contact History first.
