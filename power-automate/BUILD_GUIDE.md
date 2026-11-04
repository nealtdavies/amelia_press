# Daily Press Digest: Power Automate Build Guide

> **Superseded (4 November 2026).** This newsletter-only Power Automate design does not meet the full-article requirement. See [`../docs/BRIEF.md`](../docs/BRIEF.md) and [`../docs/DESIGN.md`](../docs/DESIGN.md). Kept as background only.

**Goal:** every morning, one email in your inbox that summarises all of the previous 24 hours of trade press (plus FT headlines), with a link to each original article.

**How it works:** an Outlook rule files the press emails into one folder. A scheduled flow reads that folder, passes the emails to an AI Builder prompt, and emails you the result.

```
Outlook rule  ->  "Press" folder  ->  Scheduled flow (daily)
                                         1. Recurrence
                                         2. Get emails (V3)
                                         3. Filter array (last 24h)
                                         4. Build text of all emails
                                         5. Run a prompt (AI Builder)
                                         6. Send an email (V2)
```

Everything stays inside your Microsoft 365 tenant.

## How to read this guide

- **Documented** means a Microsoft Learn page supports it. Sources are listed at the end.
- **Confirm in your tenant** means no Microsoft page confirmed the detail. Menu names and limits change, so check the screen in front of you.

---

## Step 0. Before you start (ask IT once, in one message)

| Check | Why | Source |
|---|---|---|
| Do I have a Power Automate **Premium** licence? | A flow using any AI Builder action is a premium flow. | [AI Builder licensing](https://learn.microsoft.com/en-us/ai-builder/endofaibcredits) |
| Are **AI Builder credits** available to me? | The prompt action consumes AI Builder credits (or Copilot credits when none remain). | [AI Builder licensing](https://learn.microsoft.com/en-us/ai-builder/endofaibcredits) |
| Are AI Builder prompts and the Office 365 Outlook connector allowed by our data policies? | Company data-loss-prevention policy can block connectors. | Confirm with IT |
| Which environment should I build in? | Needed later if the flow goes into a solution. | Confirm with IT |

If you do not have the licence, stop here. You can still complete Steps 1 to 3 to check the plumbing.

---

## Step 1. Collect the press into one folder

1. In **Outlook on the web**, create a folder called `Press`.
2. Create a rule (Settings, Mail, Rules) that moves mail **from** each sender below into `Press`.

   | Publication | Sender address |
   |---|---|
   | Broadcast | *fill in from a real email* |
   | Senal News (spelling as in your brief; check the real name) | *fill in* |
   | Real Screen | *fill in* |
   | C21 | *fill in* |
   | Televisual | *fill in* |
   | Variety | *fill in* |
   | Deadline | *fill in* |
   | The Hollywood Reporter | *fill in* |
   | The Ankler | *fill in* |
   | Puck | *fill in* |
   | Financial Times (newsletter) | *fill in* |

   Copy each address from a real email's "From" line. Do not guess them. Newsletters often send from a different address than the website name suggests.
3. Tick "Run rule now" for existing mail if offered, so the folder has data to test with.

*Outlook rules are not covered by a source I could cite. Confirm the exact menu names in your Outlook.*

**Alternative with no rule:** skip the folder and use the **Search Query** field in Step 3 to match senders. The folder is simpler to see and fix, so it is the recommended route.

---

## Step 2. Create the scheduled flow

1. Go to **make.powerautomate.com**, then **Create**, then **Scheduled cloud flow**.
2. Name it `Daily Press Digest`.
3. Set it to repeat every **1 Day**. Choose a start time a few minutes in the future.
4. Select **Create**.
5. On the **Recurrence** trigger, open the advanced options:
   - **Time zone:** set this explicitly to your own. Do not leave it on UTC, or the run time will shift against your local clock.
   - **At these hours / minutes:** set the hour you want the digest delivered. Pick a minute that is not 0 (for example 10 minutes past) to reduce delay when many flows start on the hour.

*Sources on the time zone default and start-time behaviour are community and training sites, not Microsoft Learn. Treat the settings as guidance and confirm that the first scheduled run fires at the time you expect.*

---

## Step 3. Get the emails

1. **New step**, search `Get emails (V3)` (connector: **Office 365 Outlook**).
2. Set:
   - **Folder:** `Press`
   - **Fetch Only Unread Messages:** `No` (so a read email is still included)
   - **Include Attachments:** `No`
   - **Top:** `50`
3. The action returns an **array**, so any step that uses the emails must loop over it or filter it ([guide to the action](https://manueltgomes.com/microsoft/power-platform/powerautomate/power-automate-action-reference/power-automate-office-365-outlook-get-emails-action/)).

**Known limit.** Community sources report the action returns at most 25 emails by default, and some guides set Top to 50. **Test with your real daily volume.** Count the emails in the folder against the run output. If they differ, raise Top or split the flow (for example, one flow per half of the sources).

*Microsoft's [connector overview page](https://learn.microsoft.com/connectors/office365) is the reference to check the current parameter names. I could not retrieve its parameter table, so confirm the field names on screen.*

### 3b. Keep only the last 24 hours

1. Add the **Filter array** action (Data Operations).
2. **From:** the `value` output of Get emails.
3. In the condition, use the **Received Time** dynamic content, `is greater than`, and this expression:

   ```
   addHours(utcNow(), -24)
   ```

*Confirm that the dynamic content name is "Received Time" in your picker.*

---

## Step 4. Turn the emails into one block of text

1. Add **Initialize variable**: name `allEmails`, type **String**, value empty. Place it **directly after the Recurrence trigger**, at the top level of the flow, not inside the condition from Step 8 or any loop. (Power Automate variables are normally initialised at the top level; confirm in your editor if it refuses to place it elsewhere.)
2. Add **Apply to each** over the **Filter array** `Body` output.
3. Inside the loop add **Append to string variable**: name `allEmails`, value:

   ```
   ===== EMAIL =====
   SOURCE: <From>
   SUBJECT: <Subject>
   RECEIVED: <Received Time>
   CONTENT:
   <Body>
   ```

   Insert each of `From`, `Subject`, `Received Time`, `Body` from the dynamic content list.

**Why the HTML body.** The article links live in the email's HTML. Passing it through lets the prompt return the links. The short **Body Preview** field has no links, so do not use it.

**Size.** HTML can be large, and I could not find a documented input limit for the prompt. If runs fail or truncate, wrap the body in `substring()` to cap each email's length, and tell me so I can adjust the design.

---

## Step 5. Create the prompt (AI Builder)

1. In Power Automate, go to **AI hub** (or **AI Builder**), then **Prompts**, then **New custom prompt**. ([Create a custom prompt](https://learn.microsoft.com/en-us/ai-builder/create-a-custom-prompt))
2. Name it `Press Digest`.
3. Add one input variable named `emails` of type **Text**.
4. Paste in the instructions from [`PROMPT.md`](PROMPT.md), placing the `emails` variable where `{{emails}}` appears.
5. In the prompt's test panel, paste real email text and run it. Check every headline, claim and link against the original email. Do not move on until the output is accurate.
6. Save.

---

## Step 6. Run the prompt in the flow

1. Back in the flow, after the loop, add the action **Run a prompt** (AI Builder). Older tutorials call it "Create text with GPT using a prompt". ([Use your prompt in Power Automate](https://learn.microsoft.com/en-us/ai-builder/use-a-custom-prompt-in-flow))
2. In **Prompt**, select `Press Digest`.
3. The `emails` input appears underneath. Set it to the variable `allEmails`.

---

## Step 7. Send the digest

1. Add **Send an email (V2)** (Office 365 Outlook).
2. **To:** your own address.
3. **Subject:** use an expression so each day is distinct:

   ```
   concat('Press Digest ', formatDateTime(utcNow(), 'dd MMM yyyy'))
   ```

4. **Body:** the **text** output of Run a prompt. If the dynamic content list does not show it, community walkthroughs report the path `body > predictionOutput > text`. Confirm the name in your picker.
5. Under advanced options set **Is HTML** to **Yes**, because the prompt returns HTML. A guide on this exact flow warns that without this the markup shows as raw tags ([walkthrough](https://www.wrvishnu.com/daily-ai-email-summary-power-automate/)).

---

## Step 8. Handle a quiet or failed day

1. After **Filter array**, add a **Condition**: `length(body('Filter_array'))` is equal to `0`.
2. In the **Yes** branch, send yourself "No press emails received in the last 24 hours". This stops you wondering if the flow broke.
3. Put Steps 4, 6 and 7 (the loop, the prompt and the digest email) in the **No** branch.
4. For failures, add a **Send an email (V2)** step with **Configure run after** set to **has failed**, pointing at the prompt step.

---

## Step 9. Test before you trust it

1. Select **Test**, then **Manually**, then **Run flow**.
2. Check the digest against the source emails:
   - [ ] every publication that sent mail that day appears
   - [ ] each story has a working link to the original article
   - [ ] duplicated stories are merged and credit all sources
   - [ ] nothing is stated that the emails do not say
   - [ ] the FT headlines appear in their own section
   - [ ] the email count matches the folder (see the 25 limit in Step 3)
3. Let it run on its own for three mornings and recheck.

---

## Step 10. Share it

Microsoft documents three ways to share a scheduled cloud flow: co-ownership, a Dataverse **solution**, or **Send a copy** ([Share a cloud flow](https://learn.microsoft.com/power-automate/create-team-flows), [Learn module](https://learn.microsoft.com/en-us/training/modules/share-cloud-flow)).

| Method | Use when | Notes |
|---|---|---|
| **Add co-owner** | A colleague should help maintain *your* flow. | Open the flow, **Share**, enter their email in **Owners**. The creator cannot be removed. |
| **Send a copy** | A colleague wants their *own* digest from *their* inbox. | They get an independent flow. |
| **Solution** | IT wants it managed and moved between environments. | Needs an IT-agreed environment. |

For a colleague who wants the digest in their own mailbox, use **Send a copy**. The copy reads *their* `Press` folder, so they must also do Step 1 and sign in to the connections in their copy. *Confirm the connection prompts when you send a copy.* They should also check Step 0 for their own licence.

Note that a co-owner shares **your** flow and connections, so the digest still goes to your inbox and reads your folder.

---

## Sources

- [Share a cloud flow (Microsoft Learn)](https://learn.microsoft.com/power-automate/create-team-flows)
- [Share a cloud flow training module (Microsoft Learn)](https://learn.microsoft.com/en-us/training/modules/share-cloud-flow)
- [Create a custom prompt (Microsoft Learn)](https://learn.microsoft.com/en-us/ai-builder/create-a-custom-prompt)
- [Use your prompt in Power Automate (Microsoft Learn)](https://learn.microsoft.com/en-us/ai-builder/use-a-custom-prompt-in-flow)
- [AI Builder credits and licensing (Microsoft Learn)](https://learn.microsoft.com/en-us/ai-builder/endofaibcredits)
- [Office 365 Outlook connector (Microsoft Learn)](https://learn.microsoft.com/connectors/office365)
- [Get emails action reference (community)](https://manueltgomes.com/microsoft/power-platform/powerautomate/power-automate-action-reference/power-automate-office-365-outlook-get-emails-action/)
- [Daily AI email summary walkthrough (community)](https://www.wrvishnu.com/daily-ai-email-summary-power-automate/)
