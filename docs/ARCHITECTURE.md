# Release Me — Architecture & Delivery Plan

Status: **v0.4**: end-to-end pipeline, cost budget ≤ $6 per 45 min ([COSTS.md](COSTS.md)),
BBC s15/s9 and Ofcom compliance rules ([COMPLIANCE_RULES.md](COMPLIANCE_RULES.md)).
Local face analysis is implemented; other analysers are still mocked.
Audience: engineering, product, legal/compliance.

---

## 1. Product goal

A paid cloud service where productions upload a programme (plus their release
paperwork). Release Me analyses every shot and the full soundtrack and returns an
**interactive clearance report** covering:

| Area | What is detected | How it is resolved |
|---|---|---|
| **People** | Every distinct face tracked across the programme | Matched against production release forms (face vs. headshot, caption/transcript name, age, profession, location); public figures via celebrity recognition |
| **Logos & branding** | Brand marks, signage, packaging | Logo recognition plus prominence (screen time) |
| **Art & archive** | Artwork, photographs, archive inserts | Reverse image / web-match to find origin and likely rights holder |
| **Locations** | Landmarks, identifiable places | Landmark detection plus audio/transcript cues, matched to location releases |
| **Music** | Every cue: commercial, production library, original | Audio fingerprinting against commercial and production-library catalogues |

Every finding carries **timecodes, a confidence score, the evidence behind it
and a clearance status** (`uncleared` / `needs_review` / `likely_cleared`).
Only a human reviewer can mark something *cleared*. The tool is decision support.

## 2. System overview

```
 Browser ──► API (FastAPI) ──► Object storage (uploads, frames, audio, reports)
               │    ▲
               │    └── Billing (Stripe Checkout → webhook)
               ▼
           Job queue ──► Workers
                           1. Ingest   ffprobe validation, quote
                           2. Extract  scene-change + periodic frames, 16 kHz audio
                           3. Dedupe   256-bit dHash, 10 s coverage floor
                           4. Faces    local detect + cluster + headshot match (free)
                           5. Plan     budget planner sets paid-call allowance per stage
                           6. Analyse  celebrities │ logos │ art/archive │ locations │ music │ speech
                           7. Match    people ↔ releases, items ↔ material/location/music releases
                           8. Rules    BBC s15 / s9 flags (compliance.py)
                           9. Report   JSON + interactive HTML, cost breakdown, rules cited
                          10. Series   cumulative brand totals across episodes
```

### Current build vs. target

| Concern | Current | Target (production) |
|---|---|---|
| API | FastAPI, single process; Google and Microsoft sign-in, one private workspace per company ([ACCOUNTS.md](ACCOUNTS.md)) | FastAPI behind load balancer |
| Jobs | FastAPI `BackgroundTasks` | Durable queue (e.g. SQS / Celery + Redis), GPU worker pool, retries |
| Storage | Local disk + SQLite | S3/GCS with encryption at rest, signed URLs, PostgreSQL |
| Billing | Stub (auto-paid) | Stripe Checkout, fulfil on verified `checkout.session.completed` webhook |
| Analysers | Local faces (OpenCV) + deterministic mocks | Vendor adapters (§4) behind the same `Protocol` interfaces |
| Upload | Straight to a storage bucket, resumable, when one is set; otherwise a single multipart POST | Files are capped at 16 GB (`RELEASE_ME_MAX_UPLOAD_MB`; 3 hours at the recommended 10 Mbps is 13.5 GB) and programmes at 3 hours |

## 3. Code map

| Module | Responsibility |
|---|---|
| `release_me/config.py` | Environment-driven immutable settings |
| `release_me/models.py` | Pydantic domain models: jobs, releases, findings, report |
| `release_me/media.py` | ffprobe/ffmpeg: probe, frame sampling, audio extraction |
| `release_me/scans.py`, `limits.py` | Running scans and picking them up after a restart; upload size limits |
| `release_me/providers/` | Analyser contracts (`base.py`), local faces (`local_faces.py`), Google (`google_*.py`, `vertex.py`, `gemini_sight.py`), mock set, registry |
| `release_me/keyframes.py` | Near-duplicate frame removal (dHash) and even sampling |
| `release_me/pricing.py` | Verified unit prices, call planner, budget guard |
| `release_me/rules.py` | Compliance rule registry with verbatim guideline clauses and triage thresholds |
| `release_me/compliance.py` | Brand prominence measures, spoken mentions, child/minor assessment |
| `release_me/camera_shots.py` | Which camera shot something is in, from the sampled frames |
| `release_me/signs.py` | Business names read in two or more camera shots (HSE-05) |
| `release_me/badges.py` | Badges on clothing that nothing else could name, found on our own server (HSE-08) |
| `release_me/animals.py` | Keeps pets off the list of people, on our own server |
| `release_me/trademarks.py` | Characters and brand images named in web answers (HSE-07) |
| `release_me/redaction.py` | Blur list: what to obscure, SMPTE timecode, on-screen position, injection-safe CSV |
| `release_me/factcheck.py` | Approved-source registry, organisation-level independence, HSE-03 verification status |
| `release_me/series.py` | Series-wide brand totals (cumulative effect, same-day referral) |
| `release_me/releases.py` | CSV/JSON release-document parsing and validation |
| `release_me/matching.py` | Weighted multi-signal person ↔ release matching |
| `release_me/pipeline.py` | Orchestration and clearance rules |
| `release_me/report.py`, `templates/report.html` | Interactive, self-contained HTML report |
| `release_me/billing.py` | Quote by programme length, billing gateway interface |
| `release_me/storage.py` | Job repository and per-job workspace |
| `release_me/db.py` | The one SQLite database, with all-or-nothing writes |
| `release_me/accounts.py`, `auth.py` | People, companies, invitations, the free test; sign-in and request checks |
| `release_me/projects.py`, `formreader.py` | Projects, episodes and forms; reading a form into a draft |
| `release_me/naming.py` | The typed list of names, and the reviewer saying who somebody is |
| `release_me/lineup.py`, `clock.py`, `showdata.py` | Bars, clock and black at the start of a master; reading the clock; the file's own facts |
| `release_me/listing.py` | The three scan-setting levels |
| `release_me/site.py`, `pages.py`, `templates/` | The site's pages |
| `release_me/api.py` | HTTP API |

### Frame sampling

`select='gt(scene,T)+isnan(prev_selected_t)+gte(t-prev_selected_t,2)'` keeps a frame
at every scene change **and** at least every 2 s, so static shots such as a logo held on
screen are never skipped. Verified against the FFmpeg `select` filter docs and
covered by `tests/test_media.py`.

### Matching model

Signals are weighted (face 0.60, name 0.25, age 0.08, profession 0.07). Confidence is
the weighted mean over the signals **available** for that pair. Rules:

* No face or name signal → no match is proposed.
* Name-only matches are capped below the *likely cleared* threshold (0.80).
* A match to an **unsigned** release is reported as `uncleared`.

The weights are engineering defaults. They **must be calibrated** on a labelled
validation set before launch (§6).

## 4. Candidate vendors (verified against vendor documentation)

None are wired in yet. Each slots in behind an existing `Protocol`.

| Capability | Candidate | Documented operation | Source |
|---|---|---|---|
| Face ↔ release headshot | **Self-hosted** OpenCV YuNet (MIT) + SFace (Apache-2.0) | `cv.FaceDetectorYN`, `cv.FaceRecognizerSF`; cosine threshold 0.363 (**implemented**) | [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet), [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) |
| Public figures | AWS Rekognition | `RecognizeCelebrities` (image API, $0.001/image), once per unidentified person | [StartCelebrityRecognition / RecognizeCelebrities refs](https://docs.aws.amazon.com/rekognition/latest/APIReference/API_StartCelebrityRecognition.html) |
| Logos | Google Cloud Vision | `LOGO_DETECTION` on de-duplicated keyframes | [Detect logos](https://docs.cloud.google.com/vision/docs/detecting-logos) |
| *Rejected for cost* | Rekognition video APIs, Video Intelligence | $0.10–0.15 per programme minute per feature | [COSTS.md](COSTS.md) §1 |
| Art / archive provenance | Google Cloud Vision | `WEB_DETECTION`: matching images and pages | [Detect web entities](https://docs.cloud.google.com/vision/docs/detecting-web) |
| Locations | Google Cloud Vision | `LANDMARK_DETECTION`: name and lat/lng | [Detect landmarks](https://docs.cloud.google.com/vision/docs/detecting-landmarks), [Codelab](https://developers.google.com/codelabs/cloud-vision-intro) |
| Music | ACRCloud | File/stream identification, broadcast monitoring | [ACRCloud docs](https://docs.acrcloud.com/tutorials/recognize-music), [Broadcast monitoring](https://acrcloud.com/broadcast-monitoring) |
| Payments | Stripe | Checkout + `checkout.session.completed` webhook fulfilment | [Fulfillment](https://docs.stripe.com/checkout/fulfillment), [Usage-based billing](https://docs.stripe.com/get-started/use-cases/usage-based-billing) |

**Still to confirm with vendors:** whether production-music libraries (e.g. Audio
Network) are in ACRCloud's catalogue or need a custom bucket; pricing and quotas for
each API; data-residency (UK/EU) options.

## 5. Legal & privacy constraints (product-defining)

Faces used to identify people are **biometric special-category data** under UK/EU
GDPR Art. 9. In the US, Illinois BIPA requires written informed consent *before*
collection and carries a private right of action (amended August 2024). Sources:
[IAPP](https://iapp.org/news/a/how-should-we-regulate-facial-recognition-technology),
[JD Supra GDPR FAQ](https://www.jdsupra.com/legalnews/privacy-faqs-can-an-application-use-38132),
[BIPA overview](https://en.wikipedia.org/wiki/Biometric_Information_Privacy_Act).

Design decisions taken as a result, enforced in `providers/base.py`:

1. **No open-web face search of private individuals.** Names for non-public people
   come only from the production's own release documents, on-screen captions or the
   programme's audio. Web search is used for logos, artwork, music and locations only.
2. Public-figure recognition is a config switch
   (`RELEASE_ME_ALLOW_PUBLIC_FIGURE_RECOGNITION`), on by default.
3. Release headshots are used **only** to match within that job. Face collections are
   deleted when the job ends.
4. Retention policy, DPA with customers, and a DPIA are required **before** real data
   is processed. **This needs sign-off from legal counsel.**

## 6. Delivery roadmap

| Phase | Scope | Exit criteria |
|---|---|---|
| **0. Scaffold** ✅ | Pipeline, matching, report, API, mocks, tests | End-to-end run verified in a browser |
| **0.5 Cost model** ✅ | Budget guard, dedupe, local faces, per-person celebrity lookup | Real 44-min run $4.02 without music; worst case $5.89 with it ([COSTS.md](COSTS.md)) |
| **0.6 Compliance rules** ✅ | BBC s15 brand prominence, s9 children rules, series totals, rule citations in reports | Every flag cites a verbatim clause; 53 tests |
| **0.7 Blur list** ✅ | Face/logo positions, BRD-12 export (CSV/JSON) with timecodes | 65 tests; checked on an end-to-end run |
| **0.8 Children & Ofcom** ✅ | House policy HSE-01 (under 18 or clearly young), Ofcom s1/s7/s8 rules with parallels, sensitive-place check (8.8) | 72 tests; Ofcom quotes verified verbatim; incidental adults (HSE-02) |
| **0.9 Fact checking** ✅ (mocked) | HSE-03 triple verification of spoken and on-screen facts against approved sources; model and web search costs in the planner | 97 tests. Every claim checked, no cap; verification costed outside the budget guard. Real adapter: Gemini on Vertex AI (0.14) |
| **0.10 Music adapter** ✅ (untested on real library music) | Vendor-neutral music layer, AudD adapter, evaluation harness, music failures reported in the report | 140 tests. AudD standard endpoint tried on 2 Audio Network files: no match; see [MUSIC.md](MUSIC.md). Soundmouse parked |
| **0.11 Reviewer workflow** ✅ | Report page rebuilt in the supplied Compliance.io style; retained review copy with detections over the video; six categories each signed with name and initials; DRAFT/FINAL PDF; audit trail | 193 tests. Checked in a real browser (desktop and phone). Reviewer identity is typed, not authenticated, until Phase 1. Review copy is retained with no expiry yet. See [REVIEW.md](REVIEW.md) |
| **0.12 Google analysers** ✅ (live-checked with a restricted key; not yet run on a whole programme) | Cloud Vision logos, landmarks, web matches and on-screen text; Speech-to-Text transcript; faces of anyone not confirmed adult blacked out before any frame leaves our servers (CHD-08); provider set `google` | Contract tests on replies recorded from the live services; [GOOGLE.md](GOOGLE.md) |
| **0.13 Face grouping** ✅ (checked on one real episode) | Same-frame rule, clear-face filter, brief-appearance label; 18 people became 7 reliable + 9 brief | [FACES.md](FACES.md); 320 tests |
| **0.14 Concise reports** ✅ (four real programmes) | Age estimation, doubtful logos read, pictures in shot, own brands, glimpsed faces gathered, key points first; Vertex AI fact checking built but not run live | Rows per report: 15, 17, 24 and 22 |
| **0.15 Accounts and projects** ✅ (sign-in not yet tried live) | Google and Microsoft sign-in, companies, projects and episodes, form reading, scan settings, free 10-minute test | [ACCOUNTS.md](ACCOUNTS.md). Every route tested against a signed-out visitor, project pages and jobs against another company |
| **0.16 New look** ✅ | A public front page; every page redesigned (dark, one typeface, one colour that always means "this needs you"); masters and forms dropped in together; review one question at a time with the full list a tap away; PDF in the same style on white | Walked through in a real browser at desktop and phone size: upload, form check, review, sign-off, keyboard, text contrast of at least 4.5:1. The front page leaves out music and fact checking until those services are connected. See [REVIEW.md](REVIEW.md) |
| **0.17 Sign-off page** ✅ | Sign-off on its own page, a category at a time: close-up pictures (lists for facts and music), pick many or a whole group, one decision and one reason for all of them; anyone who may be under 18 is still picked one by one | Walked through in a real browser at desktop and phone size with a made-up episode of 300 people. See [REVIEW.md](REVIEW.md) |
| **0.18 Names and show data** ✅ | Names typed in for releases with no photo, and "Who is this?" on a person in the review; line-up bars and the broadcast clock found, read and kept out of the scan, with a Show data tab | Bars, clock and black found to the frame on a made-up master, whose clock was read once with Google (every field right). None of ten real programmes, all online copies with no line-up, gave a false one. **Not yet tried on a real broadcast master.** See [REVIEW.md](REVIEW.md) |
| **0.19 Europe** ✅ (partly possible) | Speech and text reading moved to Google's EU addresses; fact checking can run in the EU signed in as the server's account; every report says what may be processed elsewhere | EU text and speech matched the global answers on a live sample. Logo, landmark, web and object detection are not offered in the EU. **EU fact checking not yet run live.** See [GOOGLE.md](GOOGLE.md) |
| **0.20 Europe only** | Logos, places and pictures done by Google's AI model in the EU; the worldwide services and the test key are testing only and refused on a live server; scans run one at a time | Tested against a stand-in. **The AI model has not been run live, so its accuracy and cost are unmeasured.** Search for online copies is not offered in Europe. See [GOOGLE.md](GOOGLE.md) |
| **0.21 Hardening** | Scans left by a stopped server are run again (once); a failed scan keeps none of the customer's material and shows no technical text; too-big uploads are refused before they are received; reports are saved whole or not at all | Tested. Run **one server process per data folder** (`scans.py`) |
| **0.22 Missed logos** | Each named logo is searched for again, on our own server, in the camera shots where the logo service did not report it | 105 shots added across eight programmes, all checked by eye, none wrong. See [BRANDS.md](BRANDS.md#finding-a-logo-again) |
| **0.23 First live fact checks** | 74 checkable claims read from one 46-minute programme; 60 private statements set aside. At the model's default thinking level one claim took 76 billed searches; at the lowest level, with a four-search instruction, 3 to 4 (measured on a few claims). Still open: Google refuses many calls on a free-trial account; the approved-source list is narrow; evidence links go to a site's front page; a claim naming private people was marked public | Run before and after on the same claims |
| **0.24 Fact checking fixes** | Heritage bodies, museums and universities added to the approved sources; a disagreement from any source is shown; the evidence link opens the page (through Google's own link, never followed by us) and each fact's sources are listed in the PDF; a claim naming a contributor is never searched | Source addresses checked against each body's site or a search listing; the model kept a club-membership statement private when run again. Not yet run live with the wider list. Links may expire, so each source is also named by its site |
| **0.25 Photos on release forms** | A contributor's photo is cut from their form (or added by hand), kept private and matched on our own server; 65% names them, 80% with a signed form is likely cleared, two within 10 points names neither. Pages sent to be read have faces painted over. A spreadsheet can no longer point at a picture on the server | Six programmes with stand-in photos from the same shoot; one upload-to-report run through the website. Real form photos and real handwriting still untested |
| **0.26 Speed and load** | Several scans at once, each with its own analysers; companies take turns; the review copy is made alongside the analysis; the logo search uses every core; uploads there is no disk room for are refused; the sound file is deleted after the scan; face search on release forms made safe for two people at once | See [HOSTING_COSTS.md](HOSTING_COSTS.md), section 3 |
| **0.27 A computer per scan** | A scan runs from one folder on any machine: a written order in, the report, pictures and review copy out. The website can start each as a Google Cloud Run job and watches it, without paying twice after a restart. |
| **0.28 Older checks on a live site** | Cloud Vision's worldwide logo, landmark, picture and online-copy checks can run on a live server; every face found is covered before the online-copy search; the front page and reports say pictures may leave Europe; notes for the solicitor in [DATA_FLOWS.md](DATA_FLOWS.md) |
| **0.29 Footage is kept for days, not for good** | The video goes when its scan ends; the review copy and stills 1 to 3 days later, per project; unstarted uploads after 24 hours. Reports, decisions and sign-offs stay |
| **0.30 Legal pages and agreement** | Seven legal pages, accepted by each person before use, with the accepted text kept; drafts until a solicitor approves |
| **0.31 Uploads straight to storage** | The browser sends the programme to a London bucket and carries on after a dropped connection; the server refuses a bucket that would keep deleted footage. The agreement downloads as a PDF |
| **0.32 A website that sleeps** | Cloud Run in London with a Firestore database: a timer call every minute moves scans along and deletes old footage, large files are sent in parts, and one container image serves the website and the scan computers. Public sign-up is closed to all but named testers until card payments exist. Set-up: [GOOGLE_WEBSITE_SETUP_PROMPT.md](GOOGLE_WEBSITE_SETUP_PROMPT.md); built and run here, not yet on Google |
| **1. Platform** | S3 storage, resumable upload, durable queue, PostgreSQL, Docker + IaC, CI | Deployable staging environment |
| **2. Real analysers** (remaining) | Music vendor (open), a complete live run of Vertex AI fact checking, public-figure lookup | Each adapter has contract tests and recorded fixtures |
| **3. Accuracy** | Labelled validation set of real programmes; calibrate weights and thresholds; precision/recall report per category | Agreed precision targets met |
| **4. Commercial** | Stripe Checkout + webhooks, metered pricing, invoices, usage dashboard | Paid pilot with one production company |
| **5. Reviewer workflow** | Human sign-off per finding, audit trail, PDF/Excel export (clearance log / music cue sheet) | Pilot customer signs off a real delivery |

## 7. Open decisions for the product owner

1. Music-ID vendor decision (largest, only unverified cost line): adapter layer and test harness are built, see [MUSIC.md](MUSIC.md); needs real clips run through the vendors.
2. Pricing model: implemented as 50p a started minute, or 75p with fact checking, chosen at checkout (45 minutes is £22.50 or £33.75); configurable. The alternative is a subscription. To do with real payments: give the fact checking charge back when facts could not be checked.
3. Freelancer bank (offline and online editors): what it should do is still to be agreed.
4. Legal position on public-figure recognition per territory.
