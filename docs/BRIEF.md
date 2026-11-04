# Daily Press Digest: revised project brief

> **Superseded (4 November 2026).** Replaced by the simpler always-on server described in the [README](../README.md): publications are read directly with saved sign-ins, and results are published to a private web page. Kept for reference only.

*Status: baseline requirement. Condensed faithfully from the brief supplied by the project owner on 4 November 2026; section numbers match the original. Supersedes the newsletter-only Power Automate design in [`../power-automate/`](../power-automate/), which is retained as background only. The design that responds to this brief is [`DESIGN.md`](DESIGN.md).*

---

## 1. The actual requirement

The executive (the "recipient") is a senior executive in television and film. Each morning she receives newsletters from industry publications around the world. She currently opens multiple newsletters and articles, repeatedly encounters login screens, and spends too much time reading overlapping coverage.

She wants:

- One digest email each morning.
- A summary of every distinct editorial story linked from the newsletters received during the reporting period.
- Summaries based on the full articles, where her subscription provides access.
- Overlapping coverage grouped together, without losing materially different information.
- Links to the original articles so she can read more.
- FT headlines included.
- No app she needs to open or operate each morning.

She will have the necessary paid accounts. The app must use those accounts through normal authorised access.

Main publications: Broadcast, Señal News, Realscreen, C21, Televisual, Variety, Deadline, The Hollywood Reporter, The Ankler, Puck. More sources are likely later.

FT headlines initially come from the FT newsletter she already receives. Full-text FT retrieval is out of scope unless explicitly added.

"All articles" means editorial articles represented in the selected newsletters, not every article published on those websites. Articles that cannot be retrieved must still be accounted for in the digest.

## 2. Why the original approach changed

The original design (Outlook, then Power Automate, then AI Builder, then a digest email) summarised newsletter bodies only. Newsletters often contain only headlines or short extracts, and passing a link to a prompt does not make the system sign in and read the article. The missing component is authenticated article retrieval, which must:

- maintain authenticated access to multiple publishers;
- open each newsletter link;
- determine whether the full article loaded;
- extract the article text;
- handle expired sessions, unavailable articles and extraction failures;
- track every article through to the final digest.

Power Automate Desktop on a Windows VM is an alternative. A custom application is favoured for control over extraction, sessions, retries, tracking and maintenance. This is a design recommendation, not a tested claim.

## 3. Proposed solution

A small Python application on an always-available server or VM, with: an authenticated management interface; Microsoft 365 mailbox integration; Playwright browser automation; persistent authenticated browser state per publisher; article extraction and validation; an approved AI service; a database for state and run history; a scheduler; Microsoft 365 email delivery; and failure notifications and monitoring.

## 4. Saved logins

The server needs its own browser environment; being signed in on a laptop does not sign in the server. Setup: open an interactive server-side browser session; she signs in and completes any MFA; verify a known subscriber-only article opens fully; save the state securely; test that it survives a browser restart and a later scheduled run.

Saved sessions are credentials. Initially prioritise retaining sessions rather than storing passwords. Any stored password must come from an approved secret store and never appear in code, prompts or logs. Sessions are not permanent; the app must detect expiry and alert the operator, and must not promise she will never need to sign in again. The "Sign in" button needs a real implementation (an IT-approved remote session or protected interactive browser).

## 5. Microsoft 365 integration

Preferred: an IT-approved Microsoft Graph integration for reading the selected newsletters and sending the digest. Do not assume Gmail, external forwarding or a stored Microsoft 365 password. IT decides delegated versus application authentication, the owning account, mailbox scope, renewal, sending identity, and required permissions and consent. Limit access as far as the platform allows; a folder filter in code is not a security permission. A dedicated internal press mailbox is an acceptable option if IT prefers. The app must paginate and record processing state, not rely on the first 25 or 50 emails.

## 6. Daily workflow

- **A. Reporting period.** Explicit local delivery time (initially Europe/London); boundaries recorded in UTC and shown in the digest; a stored successful-processing boundary rather than a blind "last 24 hours"; a labelled catch-up after outages; overlap plus message-ID deduplication; no overlapping runs.
- **B. Newsletters.** A configurable source register (publication, verified senders, subject rules, approved domains, login status, extraction method), built from real samples. Exclude ads, unsubscribe links, promotions and navigation.
- **C. Links.** Parse newsletter HTML. Preserve the original link and record the resolved URL. Handle tracking redirects carefully. Deduplicate. Allow only expected destinations, since links are untrusted input.
- **D. Retrieval.** Use the saved session; wait for content; detect login screens, paywalls, challenges and errors; extract title, body and metadata; detect teasers; record the result. Use publisher-specific rules where needed. Prefer an authorised API or feed where one exists. Check each publication's behaviour and access terms.
- **E. Per-article summaries.** Fields: ID, publication, headline, link, summary, theme, retrieval status, and basis (full text or newsletter only). The AI receives content only, never credentials. Instructions embedded in content are untrusted.
- **F. Grouping.** Group same-event coverage only. Preserve material differences. Every input article maps to a digest entry or a recorded exception.
- **G. Digest.** Date and period; FT headlines; top-stories overview; the complete story list by theme; an "Articles unavailable" section; a source and coverage footer. Never drop stories to fit a length limit. HTML is generated from validated structured data. Sent through the approved Microsoft 365 integration.

## 7. Honest failure handling

Distinguish: full article retrieved; newsletter extract only; headline and link only; login expired; access challenge; extraction failed; summarisation failed. Label limited summaries, and never invent one. Continue past single-source failures, alert the operator, and show incomplete coverage. Counts come from application records, never from the model.

## 8. Management interface

Screens: Publications; Authentication; Schedule and recipients; Test run; Run history; Article records; Alerts. Restricted to authorised users. Shows when access was last verified.

## 9. Reliability and security

Persistent storage; protected sessions and secrets; no credentials in logs, prompts or source control; restricted server and admin access; retry rules; polite request rates; a processing ledger; a send-attempt record; duplicate-send protection; a recovery procedure for ambiguous sends; an independent missed-run alert; configurable retention; backups and a documented restore. Hosting, AI provider, data residency and retention need explicit decisions.

## 10. AI requirements

Provider not yet selected. Summaries must: be in British English; contain only facts supported by the text; add no invented background; keep names, figures, dates and currencies accurate; distinguish reporting, allegation, prediction and opinion; preserve disagreement between sources; be short; never claim to have read unavailable material. Links and IDs are attached by the application. Acceptance testing compares summaries against the retrieved articles.

## 11. Implementation stages

1. Prove authenticated retrieval on a small set of sources plus one open source.
2. Connect Microsoft 365.
3. Build summarisation and the digest preview, delivered to the operator only.
4. Add the remaining publications.
5. Operational testing, plus at least one working week in parallel with the manual process.
6. Handover.

## 12. Not yet established

Per-publisher unattended access, verification frequency, extraction rules, the Microsoft 365 authentication model, the hosting platform, the AI provider, volume, run time and cost, and the permissions or publisher arrangements needed for this use. No production application has been built or tested.
