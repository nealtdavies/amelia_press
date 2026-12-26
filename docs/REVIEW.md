# Reviewer workflow, review copy and PDF

The scan screens. A person decides. This page describes how a reviewer works through a
report, what is recorded, and what the PDF contains. Code: `release_me/review.py`,
`release_me/pdf.py`, `release_me/templates/report.*`.

## Categories

Every finding is placed in exactly one of eight categories by the server (`category_of`). The
page never recomputes this.

| Category | Contains |
|---|---|
| Logos | logos, business names and trade marks that have a name |
| Unidentified logos | badges and logos nothing could name (`HSE-08`) |
| People | person findings, except possible children |
| Children | a person with a possible-minor flag (`HSE-01` or `CHD-01`: under 18, or age not determined) |
| Artwork | art, photographs, archive |
| Places | suggested locations, each with its confidence |
| Music | music |
| Facts | statements to verify |

A possible child is never listed under People, so nothing about a child can be signed off as
part of the adult list.

## The screen

* **One question at a time.** The player opens on the clearest view of the finding, beside a plain question and two
  answers. After an answer the next one waiting in that category comes up; the last answer can be changed from the
  message at the foot of the page.
* **The line** under the player is the programme from start to finish. An orange mark is waiting for a decision, grey is
  settled, white is the finding on screen now. Clicking a mark opens it; clicking elsewhere, or the arrow keys, moves the
  player.
* The category buttons, **See all** and **Sign off** open the sign-off page.
* **Full list** opens everything found, with filters and a search.
* Rows that gather many small things (such as faces seen only briefly) are asked about last.
* A category the scan could not look at (music without a recognition service, facts without a checking service) says
  **wasn't checked**, never that nothing was found.
* What the scan cost us to run is shown only when sign-in is off (`RELEASE_ME_AUTH_MODE=dev`), never to a customer.

## The sign-off page

Sign-off has its own page (`/jobs/{id}/report#signoff/people`), one category at a time, with the same category buttons
along the top. It shows everything in the category at once, so a programme with hundreds of people is not answered one
question at a time.

* **People, children, logos, artwork and places** are close-up pictures cut from the scan's clearest frame, with the
  logo or item outlined. The button on a picture opens that moment in the player; Back returns to the same spot.
* **Facts and music** are lists. A fact shows each source that agrees or disagrees with it, with a link.
* What is still to check is grouped by the answer it is likely to need: people by whether a release form may match,
  facts by whether sources disagree, support it in part, or were not found.
* Pick any number, or a whole group with **Select all**, then answer once with one reason.
* **Anyone who may be under 18 has no Select all.** Possible children, and people whose age needs checking (HSE-04),
  are picked one by one.
* The category is signed here too, and the button then leads to the next unsigned one.

## Show data

A master often starts with line-up bars and a broadcast clock. **Show data** shows what the clock says (title, series,
episode, programme number, version, part, running time and so on) beside a picture of it, with the file's own facts: where
the programme starts, how long it runs, timecode, picture and sound. The PDF has the same.

* Words on the clock with no label are listed as written, never guessed at.
* Where the clock disagrees with the title, series or episode number typed in, or its running time is more than 30 seconds
  from the file's, that is said here and in the key points.
* Bars, clock and black are not programme, so nothing in them is reported as a person, logo or fact. A still opening
  counts as a clock only if its wording says so, or if it sits between bars and black with nobody in it; otherwise it is
  scanned as programme. How they are found, with sources: `release_me/lineup.py` and `release_me/clock.py`.

## Decisions

For each finding the reviewer answers **It's cleared** or **Needs action**, with a reason: one tap for the common ones,
or their own words. Either way it is recorded as their note.

* A finding counts as *cleared* if the reviewer cleared it, **or** the scan rated it likely
  cleared / not required. Anything else is *to check* until a person decides. Only a person can mark a finding as
  *needs action*, and it then blocks the sign-off until it is cleared.
* A note is required to mark a finding as needing action, to clear a finding the scan did not rate
  cleared, and to clear any finding that carries a high-severity rule flag.
* One decision can cover many findings. It is all or nothing: if any of them cannot take it (needs a note, already
  signed, does not exist) none is changed. The audit trail keeps one entry that names every finding.
* Re-deciding is allowed until the category is signed. Every decision is kept in the audit
  trail; nothing is edited or deleted.

## Who is this?

On a person, or on any number of people picked on the sign-off page, the reviewer can choose a name from the production's
own list: typed names, forms and spreadsheets for the episode and its series, as they are now. The software never puts a
name to a face this way itself.

* With a signed release the person is then cleared, with the note "Signed release held for ...". With an unsigned one
  they are named but not cleared.
* **A name never settles an age question.** Someone whose age needs checking stays to be checked unless the release
  states 18 or over. Someone who looks like a child stays under Children until a person clears them. A release that
  states under 18 moves the person to Children.
* A name stays on the list once used, marked "already picked". The scan can find one person twice: picking the same name
  again joins the two into one person (see below), as does giving one name to several pictures at once. People given different names cannot be joined.
* It is recorded with who said so, can be taken off again, and is blocked while the category is signed. The page and the
  PDF say that the reviewer named the person, not the scan.

## Same person (merging)

Face matching can leave one person as two findings. On a person's card the reviewer can choose
**another person** from the list, give a reason, and merge. Only people can be merged, and a reason is
required.

* `report.json` is never changed. The merge is stored in `review.json` and the page, PDF, blur
  list and every count are shown through it. It is reversible: **separate** on the merged card, with a
  reason, makes them two findings again.
* A merge can only make things stricter. The merged person takes the stricter clearance, keeps every
  flag from both (so a possible-minor flag moves the whole person to Children), and keeps the
  appearances and on-screen positions of both. If the two were matched to different release forms,
  the clearance is at least needs-review and the second form is listed as an alternative match.
* Both findings' earlier decisions are cleared on a merge or a separation, because the person has
  changed and needs a fresh decision.
* Merging and separating are blocked while either person's category is signed; re-open it first.
* Merges and separations are recorded in the audit trail with the reason.

## Sign-off

Each category is signed separately by the reviewer's **name and initials**, with a ticked
confirmation: *"I have reviewed all N findings in X, and I am happy with it."*

* A category cannot be signed while anything in it is unresolved. An empty category is signed
  too: the reviewer confirms there is nothing in it.
* A signed category is locked. To change a decision, **re-open** it with a written reason; the
  re-opening is audited.
* The review is **complete** when every category is signed.
* Each sign-off records the SHA-256 of the exact `report.json` it covers. If the analysis is
  ever re-run the digest changes and the sign-offs show as stale and must be redone.
  The same happens if a change to the project's scan settings alters what the category lists.
* Findings the scan rated cleared are not individually clicked. The sign-off is the reviewer's
  confirmation of them, and the PDF says so ("rated cleared by the scan and confirmed at
  sign-off").

### Who signed

Every decision and signature carries the name and permanent id of the signed-in account, whatever the page sends. The
reviewer types only their initials. Reviews made before accounts existed keep the name that was typed at the time. See
[ACCOUNTS.md](ACCOUNTS.md).

## Review copy (proxy video)

After analysis the master is deleted (`RELEASE_ME_DELETE_SOURCE_AFTER_PROCESSING`), but a small
H.264/AAC copy is kept so the reviewer can play the programme with detections drawn over it.

| Setting | Default | Meaning |
|---|---|---|
| `RELEASE_ME_KEEP_PROXY` | `true` | Keep a review copy. If `false`, or if making it fails, the page shows sampled stills and the job still succeeds |
| `RELEASE_ME_PROXY_HEIGHT` | `480` | Height in pixels; never upscaled. Audio is mono 64 kbit/s |

Served at `GET /api/jobs/{id}/proxy` with HTTP range requests so the player can seek.

**Retention.** The review copy is a copy of a confidential, usually unbroadcast programme, so it is deleted 1, 2 or 3
days after the scan, together with the still pictures. Each project chooses (3 days unless changed), and the episode
and report pages give the date. The written report, decisions and sign-offs stay. After the date the report has no
playback and no pictures, on screen or in the PDF. An upload that is never started is removed after 24 hours. The rules
are in `release_me/retention.py`.

## PDF

`GET /api/jobs/{id}/report.pdf` (A4). Available at any time.

* **DRAFT** on every page until every category is signed against this analysis, then **FINAL**.
* Contents: cover (programme, analysis digest, notices), show data, summary by category, the sign-off
  boxes (name, initials, time, counts), outstanding items, every finding by category with its rule
  flags and the reviewer's decision and note, rules cited with their clauses, the audit trail, and a
  statement of the report's limits.
* A finding seen many times prints its first 8 time ranges and points to the blur list for the rest.
* The PDF never loads external resources (only the screenshots it embeds itself, as data URIs;
  http, https and file are refused), and all report text is escaped.

### Screenshots

Code: `release_me/shots.py`.

* Each finding row prints the sampled frame in which the finding appears, with its detection
  outlined in the category colour, and a caption ("frame at HH:MM:SS, detection outlined").
* Each signed sign-off box prints up to 3 example screenshots from that category.
* The frame shown is the one nearest the finding's largest detection, using `Report.frame_times`
  (the timestamp of every sampled frame, recorded by the pipeline). Reports made before that field
  existed fall back to the finding's thumbnail frame, printed without an outline.
* Music findings have no picture, so the Music category prints none.
* At most 250 screenshots are printed (480 px wide JPEG). Children and high-severity findings come
  first, then unresolved ones, then by start time. When findings are left out the PDF says how many;
  they remain in the interactive report.
* The extracted frames on disk are never modified; outlines are drawn on a copy.
* **Children are blacked out.** Every detected face of a finding in the Children category (anyone
  who looks under 18, or whose age could not be worked out) is filled solid black, with 25% padding,
  in every printed picture, including pictures that belong to other findings (a child in the
  background of a logo's screenshot is covered too). The black is applied to the full-size frame
  before it is shrunk, so no face detail survives. A Children finding with no box to cover gets no
  picture. Captions say "possible under-18 faces blacked out".
  * Limits: only faces the detector found can be covered, and a person never classed as a child is
    shown as detected. The reviewer still sees the unredacted faces in the interactive report, which
    is needed to clear them; the blur list export remains the source for blurring the programme.

### System requirements for the PDF

PDF export uses WeasyPrint, which needs system libraries that `pip` does not install:

* Pango (and its dependencies), per the WeasyPrint installation guide.
* **HarfBuzz-Subset**. WeasyPrint 70 warns that it will be required by future versions. On Ubuntu:
  `apt-get install libharfbuzz-subset0`. The tests run with warnings as errors, so they fail
  without it.
* Fonts. The PDF asks for Carlito, then Helvetica Neue, Arial, DejaVu Sans. On a server with none of
  these installed, install at least one family (for example `fonts-dejavu-core`).

If WeasyPrint cannot load, the endpoint answers `503` with the reason; the rest of the app is unaffected.

## API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/jobs/{id}/review` | Overview, decisions, audit trail, plus each finding's category, status and whether clearing it needs a note |
| `GET` | `/api/jobs/{id}/frames/{n}/close-up?x&y&w&h` | Part of a sampled frame as a small JPEG; the numbers are shares of the frame |
| `POST` | `/api/jobs/{id}/review/decisions` | `{finding_ids: [...], decision: cleared \| action_required, note, reviewer: {name, initials}}` |
| `POST` | `/api/jobs/{id}/review/signoffs` | `{category, confirm: true, reviewer}` |
| `POST` | `/api/jobs/{id}/review/merges` | `{keep_id, absorb_id, reason, reviewer}`: treat two people as one |
| `POST` | `/api/jobs/{id}/review/unmerge` | `{finding_id (the absorbed one), reason, reviewer}` |
| `POST` | `/api/jobs/{id}/review/names` | `{finding_ids: [...], release_id, reviewer}`: these are one person, and this is who |
| `POST` | `/api/jobs/{id}/review/unname` | `{finding_id, reviewer}` |
| `POST` | `/api/jobs/{id}/review/reopen` | `{category, reason, reviewer}` |
| `GET` | `/api/jobs/{id}/proxy` | Review copy (MP4, range requests) |
| `GET` | `/api/jobs/{id}/report.pdf` | The PDF |

Status codes: `404` unknown job or finding, `422` the request is incomplete (missing note, tick or
reason, bad name or initials), `409` it conflicts with the review's state (unresolved findings,
category already signed or locked, nothing to re-open).

Review state is stored in `data/jobs/<id>/review.json`, written atomically.
