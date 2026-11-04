# Handover Pack: building the Press Digest and moving it to your boss

> **Superseded (4 November 2026).** This newsletter-only Power Automate design does not meet the full-article requirement. See [`../docs/BRIEF.md`](../docs/BRIEF.md) and [`../docs/DESIGN.md`](../docs/DESIGN.md). Kept as background only.

Use this together with [`BUILD_GUIDE.md`](BUILD_GUIDE.md) (how to build the flow) and [`PROMPT.md`](PROMPT.md) (the AI prompt).

**Honesty note.** Items marked *confirm* are details no Microsoft page I could read confirmed. Microsoft Learn was not reachable from the environment that prepared this pack, so exact menu names for "Send a copy" and solution import were not retrieved. On the day, follow the current Microsoft page linked in each section.

---

## 1. The plan in one page

| Phase | Who | Where | Outcome |
|---|---|---|---|
| A. Get clearance | You, IT | Email | Written confirmation of licence, credits, policy |
| B. Build and test | You | **Your** Microsoft 365 account, with sample press emails | A working flow you trust |
| C. Move to her | You, with her present | Her account | Her own copy of the flow, sending to her inbox |
| D. Prove it | You | Her account | Three correct mornings |
| E. Support | You | Her account, as co-owner | You fix problems before she notices |

Why build in your account first: you can experiment freely without touching her mailbox, and she is not involved until it works.

---

## 2. Phase A: clearance (do this before building anything)

Send IT this (edit as needed):

> Subject: Power Automate request for [Boss name]: daily press summary
>
> Hi, I'm setting up a personal Power Automate flow for [Boss name] that reads her `Press` mail folder once a day and emails her a one-page summary using an AI Builder prompt. It does not send data outside Microsoft 365 [confirm this with IT; it depends on how AI Builder is configured].
>
> Please confirm:
> 1. Does [Boss name] have a Power Automate licence that includes premium features and AI Builder? A flow using any AI Builder action needs premium licensing.
> 2. Are AI Builder credits available to her (or the tenant)?
> 3. Is the Office 365 Outlook connector and AI Builder prompts permitted by our data policies?
> 4. Which Power Automate environment should the flow live in?
> 5. Any policy on AI processing of executive email we must follow?
> 6. Can I be added as a co-owner so I can support it?
>
> Thanks.

**About "a premium licence of sorts".** That wording is too vague to rely on. A Microsoft 365 licence, a Copilot licence and a Power Automate Premium licence are different things. Do not start Phase C until IT names the exact licence and confirms in writing. Source: [AI Builder licensing](https://learn.microsoft.com/en-us/ai-builder/endofaibcredits).

---

## 3. Phase B: build and test in your account

1. Ask your boss to forward you **5 to 10 recent press emails** covering different publications and the FT. Forwarding between colleagues inside the same organisation is not "automatic forwarding", and Microsoft documents that internal automatic forwarding is not affected by the external-forwarding setting ([Microsoft Learn](https://learn.microsoft.com/en-us/defender-office-365/outbound-spam-policies-external-email-forwarding)). Check with her that she is comfortable sharing them.
2. Put them in a `Press` folder in **your** mailbox.
3. Build the flow by following `BUILD_GUIDE.md` Steps 1 to 9, with the recipient set to **you**.
4. For testing, temporarily set the 24-hour filter (Step 3b) to a longer window, for example `addDays(utcNow(), -30)`, so your sample emails are included. **Set it back to 24 hours before moving it.**
5. Run it manually. Check the digest against the originals using the Step 9 checklist. Fix the prompt until it is accurate.

**Do not move on until:** every story and link is verified, duplicates are merged, and you have counted that every sample email appears in the digest.

---

## 4. Phase C: moving the automation to her

Two documented routes. Use **Route 1** unless IT asks for a managed deployment.

### Route 1 (recommended): Send a copy

Microsoft documents "send a copy" as a way to share a scheduled cloud flow; the copy is an independent flow ([Share a cloud flow](https://learn.microsoft.com/power-automate/create-team-flows), [training module](https://learn.microsoft.com/en-us/training/modules/share-cloud-flow)). Follow the current steps on that page.

**Session checklist (20 to 30 minutes, with her at her computer):**
1. [ ] She is signed in to her own Microsoft 365 account.
2. [ ] Send the copy to her. She opens it from her own account. *Confirm: the copy arrives as a flow she owns and must sign in connections for.*
3. [ ] She signs in to each connection when asked (Outlook, and any other). **She does this herself, you do not need her password.**
4. [ ] Create the `Press` folder and the sender rule in **her** Outlook (BuildGuide Step 1). Copy the sender addresses from her real emails.
5. [ ] Open the AI Builder prompt in her environment. If `Press Digest` is not there or the "Run a prompt" step shows an error, recreate it from `PROMPT.md` and re-select it in the step. *Confirm: prompts may not travel with a copy.*
6. [ ] Change **Send an email (V2)** "To" to **her** address, and add yours to the failure alert.
7. [ ] **Set the 24-hour filter back to** `addHours(utcNow(), -24)`.
8. [ ] Set the **Recurrence** time zone and time to hers, with a non-zero minute.
9. [ ] Turn the flow on.
10. [ ] Run it manually once. Check the digest arrives in her inbox and the links work.
11. [ ] **Add yourself as co-owner** (Flow, Share, Owners). Co-owners can edit; the creator cannot be removed ([Share a cloud flow](https://learn.microsoft.com/power-automate/create-team-flows)). *Confirm that you can open and edit it from your account.*
12. [ ] Tell her what to expect and who to call (section 8).

### Route 2: Solution export and import

Use if IT wants it managed or you are moving between environments. Microsoft documents that solution-aware flows must be exported from the solution (not the flow details page), that unmanaged solutions are exportable but managed ones are not, and that connection references let each person supply their own connection on import ([Export a solution](https://learn.microsoft.com/power-automate/export-flow-solution), [Import a solution](https://learn.microsoft.com/power-automate/import-flow-solution), [Connection references](https://learn.microsoft.com/en-us/power-apps/maker/data-platform/create-connection-reference)). Ask IT to do or supervise this. *Confirm whether AI Builder prompts are exported with the solution.*

---

## 5. Phase D: acceptance test (three mornings)

Each morning, compare her digest against her actual `Press` folder:

| Check | Day 1 | Day 2 | Day 3 |
|---|---|---|---|
| Digest arrived by the expected time | | | |
| Every publication that emailed is listed under "Sources received" | | | |
| Email count in folder = emails covered | | | |
| Every link opens the right article | | | |
| No fact appears that is not in the source email | | | |
| FT headlines present | | | |

Sign off only after three clean days. Keep your co-owner access.

---

## 6. When something goes wrong (for you)

| Symptom | Likely cause | What to do |
|---|---|---|
| No digest and no failure alert | Flow turned off, licence lapsed, or trigger delayed | Open the flow, check it is **On**, check **run history** for the day. A community blog on the Recurrence trigger says it fires roughly at the set time, not to the second ([source](https://manueltgomes.com/microsoft/powerautomate/recurrence-trigger/)); that is not Microsoft documentation, so treat it as guidance. |
| "No press received" note but there was press | Rule not filing mail, or sender address changed | Check the `Press` folder and the rule; update the sender address. |
| A publication missing from "Sources received" | Its email did not arrive, or the rule missed it | Search her inbox for it. |
| Flow fails at "Run a prompt" | Credits exhausted, prompt unlinked, or input too large | Check credits with IT; re-select the prompt; shorten the email text (BuildGuide Step 4). |
| Digest cut short or ends oddly | Input too long or the email cap was hit | Raise Top, or cap each email's length. |
| Wrong or invented fact | Prompt weakness | Do not tell her it is reliable on that point; tighten rules in `PROMPT.md`, re-test. |

Menu names for run history and turning flows on or off: *confirm in the live editor.*

---

## 7. Keep it running

- If **her licence** lapses, the flow stops. Ask IT to tell you if it changes.
- If **you** leave or lose access, someone else needs co-owner rights. Add a second owner (IT or a colleague) now.
- Review the sender list monthly: publications change addresses.
- Add new publications by adding their sender to the Outlook rule. No flow change is needed.

---

## 8. Short note for your boss (copy and paste)

> From tomorrow you'll get one email each morning titled "Press Digest [date]". It summarises the previous 24 hours of the trade press and the FT headlines, grouped by theme, with a link to every original article. It is an automated summary: if a story matters, click through and read the original. If you don't get it by [time], or something looks wrong, message [your name]. Nothing for you to set up or log into.

---

## Sources

- [Share a cloud flow](https://learn.microsoft.com/power-automate/create-team-flows)
- [Share a cloud flow (training)](https://learn.microsoft.com/en-us/training/modules/share-cloud-flow)
- [Export a solution](https://learn.microsoft.com/power-automate/export-flow-solution)
- [Import a solution](https://learn.microsoft.com/power-automate/import-flow-solution)
- [Connection references](https://learn.microsoft.com/en-us/power-apps/maker/data-platform/create-connection-reference)
- [AI Builder credits and licensing](https://learn.microsoft.com/en-us/ai-builder/endofaibcredits)
- [Outbound spam policies: external email forwarding](https://learn.microsoft.com/en-us/defender-office-365/outbound-spam-policies-external-email-forwarding)
- [Recurrence trigger reference (community blog)](https://manueltgomes.com/microsoft/powerautomate/recurrence-trigger/)
