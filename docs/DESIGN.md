# Daily Press Digest: architecture and implementation design

> **Superseded (4 November 2026).** Replaced by the simpler always-on server described in the [README](../README.md): publications are read directly with saved sign-ins, and results are published to a private web page. Kept for reference only.

*Version 0.1, 4 November 2026. Responds to [`BRIEF.md`](BRIEF.md) §13 items 1 to 8. Nothing here has been built or tested.*

## How to read this document

Every technical claim carries one of these tags:

| Tag | Meaning |
|---|---|
| **[V]** | Verified against current documentation; source listed in §10. |
| **[S]** | Supported only by secondary or community sources; confirm before relying on it. |
| **[T]** | Must be tested. It is publisher-specific or environment-specific, and no documentation can settle it. |
| **[D]** | A design decision or recommendation. |

Network limits: from the environment that wrote this document, `learn.microsoft.com` and `playwright.dev` could not be fetched directly. Facts from those sites came from search-engine summaries of the official pages. Before implementation, re-read each linked page directly. §10 lists them.

---

## 0. Summary

- **The architecture in the brief is sound.** It is a scheduled Python worker that uses Graph for mail, Playwright for authenticated retrieval, an LLM for per-article summaries and code-enforced accounting.
- **The biggest unsupported assumption is not technical. It is permission.** Puck's terms of service prohibit scraping its content without Puck's permission **[V]**. I could not retrieve the terms for the other publishers. Paying for a subscription does not by itself authorise automated retrieval. A new **Stage 0 (permissions)** must come before the proof of concept.
- **Recommended changes to the brief:**
  1. Make the dedicated internal press mailbox the **default**, not an option. The app's Graph permissions can then be scoped to that one mailbox, and it never needs any access to the recipient's mailbox.
  2. Add a strict rule against evading bot detection. When a site challenges the app, it records and stops; it never bypasses.
  3. Treat newsletter URLs as possible secrets.
  4. Use a draft-then-send pattern with a reconciliation step to prevent duplicate digests.

---

## 1. Critique: unsupported assumptions and risks

| # | Assumption in brief | Assessment | Action |
|---|---|---|---|
| 1 | Her paid accounts allow unattended retrieval | **Not established.** Puck's terms prohibit copying or scraping without permission and give termsofservice@puck.news for requests **[V]**. I couldn't obtain FT, Penske (Variety, Deadline, THR) or The Ankler terms. Publishers commonly ban automated access **[S]**. | Stage 0: review each publisher's terms; seek written permission or an enterprise or API arrangement where needed. Exclude any source until it passes. |
| 2 | A server-side session will keep working | Publishers may bind sessions to device or IP, limit concurrent devices, or challenge cloud-hosted traffic **[T]**. | Measure in the PoC: session lifetime, challenge rate and device limits per publisher. |
| 3 | Challenges can be "handled" | Solving CAPTCHAs, using stealth plugins or spoofing fingerprints would mean circumventing access controls. | **[D]** Hard rule: on any challenge, record `access_challenge`, stop that source for the run, and alert. No evasion code, ever. |
| 4 | Newsletter links are plain article links | Newsletter links often pass through tracking redirectors, and some carry auto-login tokens **[T]**. Following one registers a click as her, and logging one could leak access. | Store the original URL encrypted; log only a hash. Allowlist redirector domains separately from article domains. Never send URLs with query strings to the LLM. |
| 5 | A folder filter limits access | The brief is correct that it doesn't. Exchange Online **RBAC for Applications** scopes an app to specific **mailboxes**, not folders, via a management scope **[V]**. If tenant-wide Mail.Read application consent is also granted in Entra ID, it supersedes the scope **[S]**. | Use a dedicated shared press mailbox; scope the app to it only; do not grant tenant-wide consent (§5). |
| 6 | "Last 24 hours" | The brief correctly asks for a stored boundary. Graph **delta query** on a mail folder gives exactly this: page through `@odata.nextLink`, save `@odata.deltaLink` for the next round **[V]**. | Use delta query, plus `internetMessageId` deduplication. |
| 7 | A send can be retried safely | Graph's send-draft call returns `202 Accepted` with no body **[V]**. I found no documented idempotency key. | Draft, then send, then reconcile against Sent Items using a unique marker (§7). |
| 8 | One VM is enough | Acceptable for this scale. It is a single point of failure, so it needs an independent missed-run alert. | Use a monitor that doesn't run on the same VM (§7). |
| 9 | Volume and cost are unknown | Correct. | Measure in Stages 1 and 2 before committing to a budget. |
| 10 | AI accuracy can be prompted into place | Prompts reduce errors but cannot guarantee accuracy, as the brief says. | Use structured outputs, links attached by code, and acceptance testing against the source text. |

---

## 2. Recommended stack

| Concern | Choice | Notes |
|---|---|---|
| Language | Python 3.12 | Brief requirement. Dependencies locked (e.g. `uv` or `pip-tools`). |
| Browser automation | Playwright for Python, Chromium | Supports saved state (`storage_state`) and persistent profiles (`launch_persistent_context`) **[V]**. |
| HTML parsing | `selectolax` or BeautifulSoup with `lxml` | For newsletter link extraction. |
| Article extraction | Per-publisher CSS rules, with a generic extractor (e.g. `trafilatura`) as a fallback candidate | **[T]** Evaluate in the PoC. No selectors are assumed in this design. |
| Admin UI | FastAPI, Jinja2 server-rendered pages | Kept small. Sign-in through Microsoft Entra ID (OIDC) with user assignment required **[D]**. |
| Worker | Separate CLI entry point (`digest run`), not inside the web process | One code base, two processes. |
| Scheduler | `systemd` timer with `OnCalendar=` and `Persistent=true` | Missed runs fire after downtime **[S]**. Confirm the expression with `systemd-analyze calendar` and the man page. |
| Run lock | PostgreSQL advisory lock | Prevents overlapping runs. |
| Database | PostgreSQL 16, with Alembic migrations | SQLite is acceptable for the PoC only. |
| Microsoft 365 | MSAL for Python, app-only certificate auth; Graph REST over `httpx` | §5. |
| AI | Claude via **Microsoft Foundry**, Azure-hosted deployment, Python `AnthropicFoundry` client, model `claude-opus-5-5` | §2.1. |
| Secrets | Azure Key Vault via the VM's managed identity | No secrets in env files committed to Git. |
| Hosting | One Linux VM in the corporate Azure subscription, Docker Compose | §7. |
| Email rendering | Jinja2 with autoescape, from validated data | The model never writes HTML or links. |

### 2.1 AI provider

- **Recommendation [D]: Claude through Microsoft Foundry, Azure-hosted deployment.**
  - **Hosting and data.** On the Azure-hosted option, prompts and outputs are processed on Azure infrastructure, and data at rest stays in the chosen Azure geography **[V]**.
  - **Exceptions.** Anthropic's documentation says usage metadata, and content flagged by its safety systems, still go to Anthropic **[V]**. IT must accept that.
  - **Billing and sign-in.** Billing runs through the Microsoft Marketplace at standard Claude API rates. Foundry supports Microsoft Entra ID authentication **[V]**.
- **Model: `claude-opus-5-5`**, the current default Opus.
  - Model availability on the Azure-hosted option differs between sources **[S]**. Confirm in the Foundry model catalogue. If it isn't available there, IT must choose between the Anthropic-hosted option (different data processing) and another model.
  - A cheaper model is possible, but that is the owner's decision. At the expected volume (tens of articles a day), cost is unlikely to be the deciding factor. Measure it in Stage 3.
- **Platform constraints [V], from Claude platform documentation:**
  - Structured outputs are supported on Foundry, but server-side refusal fallbacks are not.
  - Handle `stop_reason == "refusal"` by recording the summary as `refused`. Retry once on another approved model only if IT approves one.
- **Alternatives to compare:** Azure OpenAI and other providers are viable. Compare them on the same 30-article evaluation set (§6) for accuracy, cost and policy fit.

---

## 3. Secure interactive login to the server's browser

### 3.1 Recommended: protected remote browser ("sign-in session") [D]

1. **Start the session.** The operator opens **Authentication**, then **Sign in to [publication]**, in the admin UI (behind Entra ID).
2. **Launch the browser.** The server starts a headed Chromium, using `launch_persistent_context` with that publication's own profile directory, inside a separate `login-browser` container with a virtual display (Xvfb).
3. **Stream it to the operator.** The display is streamed to the operator's browser through noVNC. The stream is proxied only through the authenticated admin UI over HTTPS, and never exposed as a raw port.
4. **She signs in.** The recipient, sitting with the operator, signs in with her own credentials and completes MFA. The application never sees or stores her password; it is typed into the publisher's page.
5. **Verify.** The operator clicks **Verify**. The app opens the publication's configured subscriber-only test article and runs that publication's "full article" check (§4).
6. **Close and record.** The browser closes and the profile directory persists. The UI records `last_verified_at`.
7. **Expiry.** Sign-in sessions time out after 15 minutes. Only one runs at a time per profile, and never while the worker is using that profile.

**Why a persistent profile rather than a state file:**
- Playwright's saved state covers cookies, local storage and IndexedDB, but not session storage **[V]**.
- A persistent profile keeps the browser's full user-data directory **[V]**.
- Some logins depend on state beyond cookies **[T]**, so default to the persistent profile.
- Keep `storage_state` export as the fallback. Don't pass `storage_state` into `launch_persistent_context`, which is a known incompatibility **[S]**.
- Which method each publisher needs is a PoC test item.

**One profile per publication.** This isolates failures, and lets one source be revoked without touching the others.

### 3.2 Alternatives

| Option | Use when | Trade-off |
|---|---|---|
| Azure Bastion remote desktop to a VM desktop session | IT prefers its own remote-access tool | No UI to build; needs a desktop environment on the VM. |
| SSH tunnel to a remote-debugging browser | Operator-only debugging | Not suitable for the recipient. |

### 3.3 Protecting sessions [D]

- Store profiles on an encrypted disk, owned by a dedicated service user, with mode `0700`.
- Never put them in Git or backups. Recovery is re-login, so there are fewer copies of credentials.
- Never pass session data, cookies or headers to the LLM or into logs. Redact `Cookie` and `Authorization` from any captured traces.
- On suspected compromise: delete the profile and ask her to sign out of all devices on that publication. Whether a publisher offers that is **[T]**.

---

## 4. Proof of concept (Stage 1)

**Goal:** answer one question for each candidate publication. Can the server's own browser reliably retrieve full article text on schedule, without evasion?

**Entry condition:** a publication enters the PoC only after it passes Stage 0. The brief suggests Puck, but Puck can only enter once it gives permission.

**Sources:** two or three paywalled publications that pass Stage 0, plus one openly accessible source as a control.

**What to build (about 300 lines, no database, no UI):**

```
poc login  <publication>              # headed browser, persistent profile, manual sign-in
poc verify <publication>              # open test article, run full-article check
poc fetch  <publication> <urls.txt>   # headless; write one JSON record per URL
```

Each JSON record contains:
- URL hash and final URL (path only)
- HTTP status and page title
- detected state: `full`, `teaser_only`, `login_required`, `access_challenge`, `not_found` or `extraction_failed`
- extracted word count and extraction method
- elapsed time
- a screenshot path when the state isn't `full`

**Full-article check (per publication, configured from observation, never assumed) [T]:**
- the expected article-body element is present;
- no login or paywall element is present;
- the word count is at least a set share of a manually counted baseline for the same article.

**Test protocol:**

| # | Test | Pass criterion |
|---|---|---|
| 1 | Sign in, then fetch 10 known subscriber articles | 10 of 10 detected `full`; word counts within ±10% of a manual copy |
| 2 | Close browser, fetch again | Same result |
| 3 | Restart container, fetch again | Same result |
| 4 | Repeat at +1 day, +3 days, +7 days | Record when the session expires |
| 5 | Delete cookies and fetch | Every article detected `login_required`, **never** `full` |
| 6 | Fetch the control source | `full` with no session |
| 7 | Run from the cloud VM, not a laptop | Record any challenges |

**Output:** a one-page result per publication covering session lifetime, challenge rate, extraction accuracy and a go/no-go.

**Timebox:** two weeks. If fewer than two paywalled publications pass, revisit the approach before building more.

---

## 5. Microsoft 365 setup requiring IT

### 5.1 Recommended mailbox model [D]

```
Recipient's mailbox --(Outlook rule: forward press senders)--> pressdigest@<corp> (shared mailbox)
App (Graph, app-only) reads pressdigest@<corp> only, and sends the digest from it to the recipient
```

- **Forwarding stays internal.** Automatic forwarding between internal users isn't affected by the outbound spam policy's external-forwarding control **[V]**.
- **Least privilege.** The app needs no access to the recipient's mailbox.
- **Simpler deployment.** The flow from the brief's §5 becomes simpler, because only one mailbox is ever touched.
- **IT may prefer delegated access to her mailbox instead.** That is their decision. Delegated tokens depend on her sign-in and Conditional Access policies, which makes them less suited to unattended runs **[S]**.

### 5.2 Requests for IT

| # | Item | Detail |
|---|---|---|
| 1 | Shared mailbox | `pressdigest@<corp>`. Licensing requirements for shared mailboxes need IT confirmation **[S]**. |
| 2 | Outlook rule | In the recipient's mailbox, forward the agreed sender list to the shared mailbox. Set up with her consent. |
| 3 | Entra app registration "Press Digest Worker" | Single tenant. **Certificate** credential, held in Key Vault. No client secret. |
| 4 | Graph permissions, scoped | Read and send for the shared mailbox only, via **Exchange Online RBAC for Applications**. The steps are: create the Exchange service principal pointer, create a management scope containing only the shared mailbox, then assign the application roles. "Application Mail.Read" appears in Microsoft's example **[V]**. Confirm the send role's name with `Get-ManagementRole` **[S]**. |
| 5 | **Do not** grant tenant-wide Graph `Mail.Read` or `Mail.Send` application consent in Entra | It would supersede the scope **[S]**. |
| 6 | Entra app registration "Press Digest Admin" | OIDC sign-in for the admin UI; "assignment required"; assign the operator and one backup admin. |
| 7 | Azure resources | Resource group; Linux VM with managed identity; Key Vault; Foundry resource with a Claude deployment (Azure-hosted); storage account for database backups; monitoring. |
| 8 | Network | VM outbound only to the publisher domains, the redirector domains, Graph, Entra ID and Foundry. Admin UI reachable only from the corporate network or VPN. |
| 9 | Policy sign-off | AI processing of press content; retention periods (§6.4); the Anthropic data terms that apply under Foundry. |

**Graph calls used:**
- **Reading:** delta on `/users/{shared}/mailFolders/{id}/messages/delta`, with `$select` limited to the needed fields, following `nextLink` and saving the `deltaLink` **[V]**.
- **Sending:** create a draft, then `POST /users/{shared}/messages/{id}/send`, which returns 202 and saves to Sent Items **[V]**.

---

## 6. Data model and processing states

### 6.1 Tables

| Table | Key columns |
|---|---|
| `source` | id, name, enabled, terms_status (`unreviewed`, `approved`, `excluded`), extraction_method, fullness_rule (JSON), test_article_url |
| `source_sender` | source_id, sender_address, subject_pattern (nullable) |
| `source_domain` | source_id, domain, kind (`article`, `redirector`) |
| `auth_profile` | source_id, status (`unknown`, `valid`, `expired`, `challenged`, `revoked`), last_verified_at, last_failure_at |
| `run` | id, kind (`scheduled`, `catch_up`, `test`), window_start_utc, window_end_utc, status, started_at, finished_at |
| `mail_sync_state` | folder_id, delta_link (encrypted), updated_at |
| `newsletter` | id, graph_message_id (unique), internet_message_id (unique), source_id, received_at, subject, status, first_run_id |
| `article_link` | id, newsletter_id, position, url_hash, url_encrypted, resolved_url_path, headline_in_email, teaser_text, classification (`editorial`, `ad`, `navigation`, `unsubscribe`, `offsite`), article_id |
| `article` | id, canonical_url (unique), source_id, title, published_at, body_text, body_sha256, word_count, retrieval_status, attempts, last_error_code, retrieved_at |
| `article_summary` | article_id, run_id, basis (`full_text`, `newsletter_extract`, `headline_only`), summary, theme, claims_type, model, prompt_version, status |
| `story` | id, run_id, headline, theme, rank, is_top_story |
| `story_member` | story_id, article_id, difference_note |
| `digest` | id, run_id (unique), status, marker (UUID), graph_draft_id, html_sha256, counts (JSON), sent_at |
| `alert` | id, run_id, kind, severity, message, created_at, acknowledged_at |
| `audit_event` | id, actor, action, target, created_at |

### 6.2 State machines

**Article retrieval status:**
`pending` → `retrieving` → one of:
- `full`
- `teaser_only`
- `login_required`
- `access_challenge`
- `not_found`
- `extraction_failed`
- `blocked_domain`

`retrieving` → `pending` is allowed only for transient errors, with at most 3 attempts.

**Summary status:**
`pending` → one of `ok`, `refused`, `invalid_output` or `failed`. Summary basis follows from retrieval:

| Retrieval status | Summary basis |
|---|---|
| `full` | `full_text` |
| Teaser or blocked, with newsletter text available | `newsletter_extract` (labelled in the digest) |
| No text at all | `headline_only`, with no model call |

**Digest status:**
`building` → `rendered` → `draft_created` → `send_requested` → `sent`.

If the send result is unknown, the digest goes to `send_unknown` and is reconciled (§7.3). `failed` is terminal for the run.

**Run status:**
`running` → one of:
- `completed`
- `completed_with_exceptions`
- `failed`

### 6.3 Accounting invariant [D]

For a run R, every editorial `article_link` in R's window must end in exactly one of these:
1. a `story_member` of a story in R; or
2. the digest's **Articles unavailable** list, with its status shown.

The unavailable list is generated from the database, never by the model. The send step checks the invariant. If the check fails, which can only mean a code defect, the digest goes to the operator only and an alert is raised.

Grouping enforcement:
- Grouping is one model call over article summaries and IDs, with structured output.
- Code validates that **every ID appears exactly once**.
- On failure the call is retried once. After that, each article becomes its own story, which is safe though not merged.

### 6.4 Retention defaults (for IT to confirm)

| Data | Keep |
|---|---|
| Article body text | 30 days |
| Summaries and stories | 1 year |
| Run, digest and alert records | 1 year |

All three are configurable.

---

## 7. Build sequence, deployment and recovery

### 7.1 Stages

| Stage | Content | Exit criterion |
|---|---|---|
| **0. Permissions (new)** | Publisher terms review and permissions; IT approvals from §5.2; AI policy sign-off | Written approvals; each source `approved` or `excluded` |
| 1. Retrieval PoC | §4 | A go/no-go result for each publication |
| 2. Microsoft 365 | Shared mailbox, delta sync, link extraction and classification, catch-up and dedup tests | 2 weeks of real newsletters parsed; every link classified |
| 3. Summaries and digest | Per-article summaries, grouping, rendering; preview sent to the operator only | 30-article evaluation: no unsupported claims; every link correct |
| 4. Remaining sources | One publication at a time, each through §4 tests 1 and 5 | A documented supported-source list |
| 5. Operations | Failure drills (§7.3); one working week in parallel with the manual process, including a busy day | All drills pass; the operator signs off |
| 6. Handover | Turn on delivery to the recipient; operator runbook | Recipient receives digests; runbook complete |

### 7.2 Deployment [D]

- **Containers:** Docker Compose with `app` (FastAPI), `worker` (CLI image), `login-browser` (Chromium, Xvfb, noVNC), and `postgres`.
- **Images:** built in CI from this repository, pinned by digest, and pulled onto the VM.
- **Schedule:** the host's `systemd` timer runs `docker compose run --rm worker digest run`.
- **Configuration:** non-secret settings in a versioned file; secrets from Key Vault at startup.
- **Migrations:** Alembic runs as an explicit deploy step, never at application start.

### 7.3 Recovery procedures

| Situation | Behaviour |
|---|---|
| **Missed run** (VM down) | The timer fires after boot (`Persistent=true`). The window starts at the last successful boundary, and the digest is labelled "catch-up: covers <from> to <to>". |
| **Overlapping start** | The advisory lock is held, so the second run exits and logs. |
| **Ambiguous send** (timeout, or a crash after `send`) | Status `send_unknown`. The reconciler searches the shared mailbox's Sent Items for the digest's unique marker, carried in a custom header or a subject suffix (header naming rules to confirm **[S]**). If found, mark `sent`. If not found after 10 minutes, send once more and alert. The app **never** resends without reconciling first. |
| **Expired login** | Articles are marked `login_required`; the digest lists them; the operator is alerted to run a sign-in session. |
| **Access challenge** | That source stops for the run; it is listed in the digest; the operator is alerted. No bypass. |
| **AI outage** | Retry with backoff. If it still fails, send a headline-and-link digest clearly labelled "summaries unavailable". |
| **No newsletters** | Send a short "no press received" digest, so silence never means failure. |
| **Run never completes** | An **independent** check outside the VM, such as an Azure Monitor alert on a missing "digest sent" log event by the agreed time, alerts the operator. |
| **VM lost** | Rebuild from the repository and Compose file; restore PostgreSQL from the nightly `pg_dump` in Azure storage; re-run sign-in sessions, since profiles are deliberately not backed up. |

**Restore test:** run once in Stage 5, and then every quarter.

---

## 8. Summarisation design

- **Per-article call.** The input is the article text inside a delimited block, plus the publication and a fixed instruction. Structured output fields:
  - `summary` (at most 2 sentences)
  - `theme` (fixed list)
  - `claims_type` (`reported`, `allegation`, `forecast`, `opinion`)
  - `key_entities`
  - `key_figures`
  - `event_descriptor`
- **No tools are given to the model.** Text inside articles is treated as data. The instruction says so, and the model has no actions available even if an article tries to give it one.
- **Grouping call.** Inputs are summaries and IDs only. The output is clusters of IDs, each with a `difference_note` where sources differ. It is validated per §6.3.
- **Rendering.** Code builds the email from records: headlines, links, sources and counts all come from the database.
- **Evaluation set.** 30 real articles with human-written reference notes. Every prompt or model change is scored for unsupported claims, wrong figures and missed differences.

---

## 9. Verified vs needs testing

| Item | Status |
|---|---|
| Playwright saved state: cookies, local storage, IndexedDB; not session storage | **[V]** |
| Playwright persistent profile (user data directory) | **[V]** |
| Graph delta query for mail folders (`nextLink`, `deltaLink`) | **[V]** |
| Graph send draft: 202, Mail.Send, saved to Sent Items | **[V]** |
| Exchange RBAC for Applications mailbox scoping; replaces application access policies | **[V]** |
| Tenant-wide Mail.Read consent supersedes the RBAC scope | **[S]** |
| Internal automatic forwarding unaffected by the external-forwarding control | **[V]** |
| Claude on Foundry: Azure-hosted processing, Entra ID authentication, structured outputs, no server-side fallbacks | **[V]** |
| `claude-opus-5-5` on the Azure-hosted Foundry option | **[S]** (sources conflict) |
| Puck prohibits scraping without permission | **[V]** |
| FT, PMC, The Ankler, Broadcast, C21, Televisual, Realscreen, Señal News terms | Not yet reviewed |
| `systemd` `Persistent=true` catch-up | **[S]** |
| Graph custom header naming rules | **[S]** |
| Per-publisher: session lifetime, device or IP binding, challenges, extraction rules, full-article markers | **[T]** |
| Volume, run time, cost | **[T]** |

---

## 10. Sources

- [Playwright: authentication](https://playwright.dev/docs/auth), with [Java version](https://playwright.dev/java/docs/auth)
- [Microsoft Power Platform Playwright sample: storage-state security notes](https://learn.microsoft.com/en-ca/power-platform/developer/playwright-samples/authentication)
- [Crawlee note on `storage_state` with persistent contexts](https://backiee.wasmer.app/http_www_github_com/apify/crawlee-python/pull/1796)
- [Graph: message delta](https://learn.microsoft.com/en-us/graph/api/message-delta), [delta query for messages](https://learn.microsoft.com/en-us/Graph/delta-query-messages)
- [Graph: message send](https://learn.microsoft.com/en-us/graph/api/message-send)
- [Exchange Online: RBAC for Applications](https://learn.microsoft.com/Exchange/permissions-exo/application-rbac), [Practical365 explainer](https://practical365.com/rbac-for-applications/), [Icewolf blog](https://blog.icewolf.ch/archive/2025/12/03/exchange-online-app-access-policies-are-replaced-by-RBAC-for-applications/)
- [Outbound spam policies and external forwarding](https://learn.microsoft.com/en-us/defender-office-365/outbound-spam-policies-external-email-forwarding)
- [Claude in Microsoft Foundry](https://platform.claude.com/docs/build-with-claude/claude-in-microsoft-foundry), [Microsoft: Claude data privacy in Foundry](https://learn.microsoft.com/en-my/Azure/foundry-classic/responsible-ai/claude-models/data-privacy), [Microsoft: use Claude in Foundry](https://learn.microsoft.com/en-my/Azure/foundry/foundry-models/how-to/use-foundry-models-claude)
- [Puck terms of service](https://puck.news/terms/)
- [systemd timers guide (secondary)](https://flaviocopes.com/courses/systemd/handle-missed-and-randomized-runs/); authority is `man systemd.timer` and `man systemd.time`
