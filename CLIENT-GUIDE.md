# Momentum follow-ups: a guide for you

This tool works your "No Contact > 72 Hours" list for you, one lead at a time, through Momentum's own screens: it sends emails, sends texts, or logs calls, and every one lands in the lead's Contact History under your name. You choose the leads and the action, preview if you like, and press go once. That's it.

## Setting it up on your Mac (about 10 minutes, once)

1. Make sure you have Python 3.11 or newer (from python.org) and Google Chrome.
2. Open Terminal in the tool's folder and run `bash setup-macos.sh`. It'll ask for your Momentum address (what's in Chrome's address bar when Momentum is open, like `https://yourstore.udccrm.com`) and your name exactly as Momentum shows it at the top right, for example *Alex Morgan Rivera*. Then it installs everything and puts the Chrome extension in `~/MomentumBridge-extension`.
3. In Chrome, go to `chrome://extensions`, switch on **Developer mode**, click **Load unpacked**, and pick the `MomentumBridge-extension` folder. Chrome may nag you about developer-mode extensions when it starts. That's normal, just leave it on.
4. Double-click `start-macos.command`. The tool opens in your browser at http://127.0.0.1:8765.
5. Sign in to Momentum in Chrome like you always do, then click **Sign in to CRM** in the tool. The bar goes green and says *Connected to Momentum as* and your name. You won't be asked for a second code.

If you'd rather use a separate browser window, click **Connect automation browser** instead and sign in there, code and all.

Not sure everything's fine? Close the tool (Ctrl+C in its Terminal window), keep Momentum open in Chrome, and run `bash check-macos.command`. It uses your Chrome tab, reads the report, the templates and a few leads, and ends with `CHECK PASSED: nothing was sent.` It never sends or saves anything.

## Updating to a new build

Follow `UPDATE-MAC.md`: close the tool, run `bash setup-macos.sh` in the new folder, reload **Momentum Bridge** in `chrome://extensions`, reload your Momentum tab, then run `bash start-macos.command`. The bottom of the dashboard shows the build and extension that are really running.

## Your first send

There is no test step any more. Start with Dry run on to see what would happen, then turn it off.

1. Click **Sync report**. It loads your leads from the *FR - No Contact > 72 Hours* report; **Full report** lets you view and search everyone in it and filter by lead source.
2. Tick the leads. Under **Action**, choose **Send email**, **Send text** or **Log call**.
3. For email and text, choose a saved Momentum template, one of **My templates**, or **Write my own message** (see below). For a call, pick the call type and result, and type a call note (Momentum requires one: without it, it saves nothing).
4. Optional: click **Preview** to see each personalized message and who will be skipped.
5. Turn **Dry run** off, click **Send** (or **Log … call logs now**), then **Yes, do it now**. Each lead's Contact History shows the new entry (*Email Outbound*, *Text Message (SMS) Outbound*, or *Outbound Call*) under your name.

## Your own messages

Choose **Write my own message** in the message list. Type the subject (emails) and the message. Click **First name** (or Last name, Full name, My first name) to put a placeholder in, for example `Hi {customer_first_name},`. The tool reads each customer's name from Momentum and fills it in; someone without that name in Momentum is skipped. **Preview** shows the filled-in message for each person.

To keep it, type a **Template name** and click **Save as my template**. It then appears under **My templates** for emails or texts. Pick it, change it and save again to update it, or click **Delete**. Your templates are kept on your Mac with your settings.

## AI review

The AI review reads each selected lead's Contact History before anything is sent, and suggests what to do with your message for that person.

**Once:** open **AI settings** under the **AI review** switch, paste an API key, then click **Save & test key**. The key stays in the tool's settings on your Mac.

Any of these works, and the tool recognizes the platform from the key: OpenRouter, Google Gemini, OpenAI, Anthropic (Claude), Groq, xAI (Grok), DeepSeek, Mistral, Together, Fireworks, Cerebras, Perplexity. For another platform, choose **Other (OpenAI-compatible address)** under **Platform** and type its API address. **Save & test key** picks a model the key may really use (you can type another one under **Model**; if it doesn't answer, the tool says which one it uses instead). A new key is kept only if the platform accepts it, so a mistyped key never replaces one that works. Switching to another platform needs that platform's key: a saved key is never sent anywhere else.

Free options: an OpenRouter key (openrouter.ai/keys) uses OpenRouter's free models, about 50 requests a day (one lead is one request; testing a key uses a few). A Gemini key (aistudio.google.com, **Get API key**) also has a free tier; its limits are shown there. If OpenRouter says its privacy settings don't allow a free model, allow free models at openrouter.ai/settings/privacy. On free keys and free models, the platform may keep or use what is sent, so use a paid key for everyday use.

1. Select leads, choose **Send text** or **Send email**, and pick your template (one of your own or a Momentum one).
2. Switch **AI review** on, then click **Review with AI**. The tool first runs its own checks on each lead: opt-outs, do-not-text and do-not-call, recent contact and repeats. A lead that fails them is skipped by the tool and never reaches the AI. The tool reads each lead in Momentum (about 10 seconds a lead), then the AI reviews three leads at a time (about 20 seconds each on a free model), so 30 leads take about 8 to 9 minutes. The progress shows while it works.
3. Each lead shows one of four decisions, with the reason and the dates in Contact History it relied on:
   - **Use template:** your message fits this person as it is.
   - **Rewrite:** a follow-up makes sense, but your message doesn't fit where the conversation is. For example, she asked about a specific car, or came in for a visit. The AI writes one that does.
   - **Skip:** don't contact this person now. For example, several messages went out without a reply and there's no new reason to follow up.
   - **Flag for review:** you should look first. For example, the financing status is unclear or conflicting, or the customer is upset.

   **What the AI read** shows exactly what it was given.
4. Edit any message, and switch **Include** on or off for each lead. Use and Rewrite start included; Skip and Flag start left out. A flagged lead is included only after you switch it on yourself.
5. Click **Use these messages**. Then **Dry run**, then **Send**, work as always. Each person is checked again right before their own send, with the message you approved. The results show each lead's AI decision and reason, and the exact message that was (or, in a Dry run, would be) sent; **Export CSV** has them too. After a Dry run, the same reviewed messages stay approved for the live send (for 4 hours; after that, review again).

**Emails and templates:** an email you keep as the AI suggested with **Use template** goes out with the Momentum template itself. A rewritten or edited email is sent as plain text, without the template's formatting, logo or links (an unsubscribe link in the template too); the card says so while you edit. If anything about a lead changed between the review and its send (for example the template was edited in Momentum), that lead is skipped rather than sent something you did not approve.

**If the review stops early** (the key's daily limit, the free model busy, **Stop**, or no internet), the screen says so. The leads already reviewed keep their decisions and can be approved and sent; the others are marked **Not reviewed**. Select those later and review them again. **Stop** lets the leads the AI is already reading finish (up to 2 minutes); Pause has no effect during the AI step.

**What is sent to the AI:** the customer's first name, your first name, today's date, the template name and your message, and from Momentum: the lead's status, vehicle, source and financing fields (credit status, lender, down payment, trade, budget), and Contact History (dates, calls, texts, emails, notes and status changes).

**What is removed first:** last names, phone numbers, email addresses, street addresses and ZIP codes, VINs, licence plates, ID and account numbers, credit scores and income figures, the names of relatives or referrers, and fields about other people. Documents and pay stubs are never sent. A note can still contain things the tool cannot recognize (for example another person's name written on its own), so keep personal details out of notes where you can.

The tool also checks every message the AI writes itself. It is flagged, and never sent on its own, when it:
- talks about financing or approval while Momentum's record shows no approval, or shows a conflicting status;
- says a car is available, on hold, reserved or sold when Momentum doesn't say so;
- gives a price, payment, rate or other amount that isn't in Momentum;
- adds a link, phone number, email address, address or social media handle, or still has a fill-in like [Customer Name].

## Long lists

In **Full report**, filter by lead source and by **Has a phone number** (texts and call logs), then **Select all matching**, and send. If you preview a list of more than 25 people, **Quick start** shows a sample of 10; untick it to preview everyone. A long run waits out a short internet or Momentum outage.

## Day to day

1. Click **Sync report**. Then tick one lead, several, or **Select all loaded leads** for the full list. **Select no contact 72 h+** picks the newest active leads that really have gone 72 hours without contact.
2. Choose the action and the message (or the call type and result).
3. **Preview** is optional. Without it, each person is checked once, right before their own email, text or call log, and skipped if anything is wrong.
4. Turn **Dry run** off, click **Send**, then **Yes, do it now**. The whole selection is queued and done one lead at a time. There's no hourly or daily cap of the tool's own.
5. The batch numbers update in **Campaigns**; open **Activity** in the top menu for every result: *sent*, *skipped* and *failed*. You can export it as CSV there. **Pause**, **Resume** and **Stop** work any time, but something that's already been sent can't be pulled back.

While it works, Chrome pulls the Momentum tab to the front and then brings you back to the tool. Keep that Chrome window where you can see it. Each lead takes about 7 to 10 seconds.

**Call logs:** a call log records a call you made, so it is saved even if the person was contacted recently. Anyone Momentum marks as do-not-call is skipped and the rest are logged. If only one of a person's numbers is do-not-call, the call is logged against a number that may be called. If Momentum shows a warning for a lead, that lead is skipped with Momentum's message and the batch goes on.

Don't be surprised if lots of leads get skipped for emails and texts: the rest had been contacted recently, had no email or no phone number that may be texted, or were opted out. Skipping those is the tool doing its job.

## The rules it follows for you

| Rule | What it does |
|---|---|
| Whose leads | Anyone in the report (build 0.13.0 and later, at the account owner's request), through Momentum's own screens and permissions. A lead Momentum does not allow is skipped with that reason. `"lead_scope": "mine"` in the config puts the Sales Person 1 restriction back. |
| Opt-outs | Emails: skips any lead Momentum marks as opted out or bad email, on the lead page or on the email screen. Texts and calls: skips a number Momentum marks as do-not-text or do-not-call, and a lead with no phone. Texts go to the cell number, or to the home or work number when there is no cell number that may be texted. |
| "Don't contact" notes | A note in Contact History that says not to contact the customer skips the lead, for the kind of contact it names: "Don't contact", "stop contacting", "DNC", "remove from list", "opted out", or the customer texting "STOP" rule out everything; "Do not call" only calls and call tasks; "Don't text" only texts; "Don't email" or "remove from mailing list" only emails. A list counts in full ("Don't call or text, email only": calls and texts). Spanish notes and replies count too ("no me llamen", "favor de no llamar", "Alto", "Baja"), and so do notes written on call logs. The lead can be contacted again when the customer writes in since that note (a real message, not "Stop" or an automatic out-of-office reply), when the customer asks for a way to be reached ("just text me"), or when staff note "OK to call again". A note about when or which number ("do not call before 10am", "don't call her at work", "do not call cell, call home"), about what happened ("never called back"), or about something else ("opted out of the extended warranty") doesn't count. The skip reason quotes the note. |
| "No contact for 72 hours" | Calls, texts, emails, visits and appointments count. **Notes, status changes, alerts and reminders don't.** Tasks set for the future never count. If it can't read a contact date, it plays safe and skips the lead. |
| Recent email or text | Skips a lead that already got an email (or, for texts, a text) in the last 72 hours. Call logs are not held back by recent contact. |
| Repeats | The same action for the same person is possible again 72 hours after it was done. Before that, and for any uncertain send, it stays blocked, even after a restart. `"repeat_after_hours": 0` makes it once only, for good. |
| Confirming each action | After it clicks Send or Save, the tool looks in Contact History for the one new entry it just made: an outbound email (from this template, if one was used), a text starting with this message, or a call log with this result, from you, in the last few minutes. If it can't find exactly that, it marks it *uncertain* and holds the lead. |
| Limits | No hourly, daily or batch-size cap of the tool's own: the whole selection is queued and done one at a time, a few seconds apart. If Momentum refuses something or shows a warning, the tool never clicks through it: that lead is skipped with Momentum's message and the batch goes on. If you ever want caps back, set `"enforce_limits": true` with `hourly_limit` and `daily_limit` in the config. |

## Autopilot

**Autopilot** in the top menu watches the "No Contact > 72 Hours" report every 5 minutes and follows up on each lead that newly enters it: your text, your email, then a call task for you. It starts in **Watch only**, which shows what it would send and sends nothing. To keep it working while your Mac is off, it can run on a cloud server or in the background on your Mac. Everything about it is in `ALWAYS-ON.md`.

## When something looks off

- **Not connected:** open Momentum in Chrome, make sure you're signed in, and click **Sign in to CRM** again.
- **Signed out after about 3½ to 4 hours:** Momentum ends a session after a set time (3.6 and 4.0 hours so far), even while the tool keeps it in use. The tool can't stretch that. It learns the length from your sessions, using the shortest one seen so the warning comes early, and shows when the current one is expected to end next to *Connected to Momentum*. Fifteen minutes before, the bar turns yellow and an alert is sent (to your phone too, if alerts are set up in Autopilot), so it never catches you halfway. When it happens, sign in to Momentum again in the same Chrome window; nothing is lost. If Momentum's sign-in page has a "Keep me signed in" or "Remember this device" option, tick it: that is the only thing that may lengthen the session.
- **Account doesn't match:** `account_name` in `~/.momentum-followups/config.json` has to be exactly the name Momentum shows at the top right.
- **A send says uncertain:** don't resend. Open that lead's Contact History, see whether the email is there, and then use **Resolve an uncertain send**.
- **After updating the tool:** open `chrome://extensions` and click the reload arrow on Momentum Bridge (or copy the new `MomentumBridge-extension` folder first with `bash install-extension-macos.command`).
- **Never delete** `~/.momentum-followups/sends.sqlite`. It's how the tool remembers who's already been contacted.
