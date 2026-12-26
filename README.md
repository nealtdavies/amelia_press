# Release Me

Automated rights & clearance analysis for broadcast media. Upload a programme and its
release paperwork, and get an interactive report of every **person, logo, artwork/archive
item, location and music cue**, with timecodes, confidence scores, evidence and
clearance status.

> **Status: v0.6.** Sign-in, projects, release-form reading, scan settings and the free test are in
> ([`docs/ACCOUNTS.md`](docs/ACCOUNTS.md)); payment is still a stand-in that approves everything. The full pipeline runs end to end. Local face analysis (OpenCV) is
> implemented, and so are the Google ones (`google` provider set); by default the paid analysers are **mocks**. Each job is held to a **cost budget** of $6 per
> 45 minutes, scaled up for longer programmes (up to 3 hours); about $3.76 per 45 min; fact checks run on top for every fact found ($0.085 each). Findings are flagged against **BBC Editorial Guidelines s15 (brands)
> and s9 (children)**, the **Ofcom Broadcasting Code** (s1, s7, s8, s9) and house policy (anyone
> under 18 or clearly young is a child; incidental adults; facts need three independent sources),
> each flag citing its clause. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
> [`docs/COSTS.md`](docs/COSTS.md), [`docs/HOSTING_COSTS.md`](docs/HOSTING_COSTS.md) and [`docs/COMPLIANCE_RULES.md`](docs/COMPLIANCE_RULES.md).

## Requirements

* Python 3.11+
* FFmpeg 5.1+ with the `libx264` and `aac` encoders (`ffmpeg`, `ffprobe` on `PATH`)
* Poppler (`pdftotext`, `pdftoppm`, `pdfinfo` on `PATH`) to read release forms
* For the PDF report: the Pango and HarfBuzz-Subset system libraries and at least one font family,
  see [`docs/REVIEW.md`](docs/REVIEW.md#system-requirements-for-the-pdf)

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
RELEASE_ME_AUTH_MODE=dev .venv/bin/uvicorn release_me.api:app --reload
# open http://localhost:8000, make a project and an episode, then add examples/releases_sample.csv and a video
```

Configuration is via environment variables, listed in [`.env.example`](.env.example).

### The look

`release_me/templates/brand.css` holds the shared styles and `release_me/assets/` the typeface and artwork. The typeface is
[Mona Sans](https://github.com/github/mona-sans), SIL Open Font License 1.1, unmodified, with its licence beside it. The
artwork was rendered for this project. Icons are from [Lucide](https://lucide.dev), ISC licence.

### Local face analysis

Set `RELEASE_ME_PROVIDER_SET=local` and `RELEASE_ME_FACE_MODEL_DIR` to a folder containing
`face_detection_yunet_2023mar.onnx` and `face_recognition_sface_2021dec.onnx` from
[opencv_zoo](https://github.com/opencv/opencv_zoo) (fetch with Git LFS), `ediffiqa_tiny_jun2024.onnx` (face clarity,
CC-BY-4.0, the same project's `face_image_quality_assessment_ediffiqa` folder; SHA-256
`9426c899cc0f01665240cb7d9e7f98e18e24e456c178326c771a43da289bfc6a`), and `fairface_age_vit.onnx`: the file
`onnx/model.onnx` from [onnx-community/fairface_age_image_detection-ONNX](https://huggingface.co/onnx-community/fairface_age_image_detection-ONNX),
renamed. Its SHA-256 is `7f28fc7e890b4c21bf48f65d9985cefaea3430c28df1391e4f91293c0d89555a`. The `google` set also needs
`owlv2_base_patch16_ensemble_int8.onnx` (badge finding, Apache-2.0): the file `onnx/model_quantized.onnx` from
[onnx-community/owlv2-base-patch16-ensemble-ONNX](https://huggingface.co/onnx-community/owlv2-base-patch16-ensemble-ONNX),
renamed. Its SHA-256 is `88efc8080e992f8a600c069f2cf5a33b5012dff048c1fe1991e94cdb4e3127c5`. Install with
`pip install -e ".[local]"`.

## Tests

```bash
.venv/bin/python -m pytest -q
```

Before a change is committed, all three must pass (settings are in `pyproject.toml`):

```bash
.venv/bin/python -m pytest -q -W error   # tests, with warnings treated as failures
.venv/bin/ruff check release_me tests    # style and common mistakes
.venv/bin/mypy release_me                # types
```

The tests generate a synthetic clip with FFmpeg and cover media extraction, frame
de-duplication, release parsing, matching, local face clustering, the cost planner and budget
guard, the full pipeline, HTML escaping, the HTTP API, the reviewer workflow and the PDF.

## API

Every route needs a signed-in member of the company that owns the item, except sign-in and `/healthz`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/`, `/projects/{id}`, `/episodes/{id}`, `/forms/{id}`, `/team` | The site's pages |
| `POST` | `/api/jobs` | Multipart: `video` and either `episode_id` or, for a one-off, `title`, optional `releases` (CSV/JSON), `series`, `transmission_date` (YYYY-MM-DD). Returns the job with its quote (50p per started minute) and a `quality` check (tick at 8 Mbps or more, warning below, never a refusal). `422` if the programme is over 3 hours or its length cannot be read; `413` if the file exceeds 16 GB |
| `POST` | `/api/jobs/{id}/checkout` | Start payment. Send `fact_check=true` to add fact checking (75p a minute in all). The stub gateway approves it immediately and queues processing |
| `GET` | `/api/jobs/{id}` | Job status |
| `GET` | `/api/jobs/{id}/report` | Report (JSON) |
| `GET` | `/jobs/{id}/report` | Interactive report (HTML) |
| `GET` | `/api/jobs/{id}/redactions` | Blur list (JSON): items to consider obscuring, with timecodes and positions |
| `GET` | `/api/jobs/{id}/redactions.csv` | Blur list as CSV for editors |
| `GET` | `/api/jobs/{id}/frames/{n}` | Sampled frame image |
| `GET` | `/api/jobs/{id}/proxy` | Review copy of the programme (MP4, range requests) |
| `GET` | `/api/jobs/{id}/report.pdf` | PDF report, DRAFT until every category is signed, then FINAL |
| `GET`, `POST` | `/api/jobs/{id}/review…` | Reviewer decisions, per-category sign-off, re-open. See [`docs/REVIEW.md`](docs/REVIEW.md) |
| `GET` | `/api/series?name=…` | Series-wide brand totals (JSON) |
| `GET` | `/series?name=…` | Series report (HTML) |
| `GET` | `/healthz` | Liveness |

## Speed and load

| Setting | Default | Meaning |
|---|---|---|
| `RELEASE_ME_SCANS_AT_ONCE` | 1 | Programmes scanned together. Each needs about 3.5 GB of memory. |
| `RELEASE_ME_MIN_FREE_GB` | 10 | Disk left free for scans. An upload that would eat into it is refused. |

When more are waiting than can run, companies take turns, so one large batch cannot hold up everyone else, and a
waiting episode says how many are ahead of it. The review copy is made while the analysis runs, and the logo search
uses every core it is allowed. Run one server process per data folder.

## Scans on their own computers

With `RELEASE_ME_CLOUD_RUN_JOB` set, each scan gets a Google Cloud Run job to itself and nothing waits behind
anything else. `RELEASE_ME_SCANS_AT_ONCE` is then the most computers running together: the limit on spending.

* The website writes an order into the job's folder. The computer needs that folder and the analysers, and opens no
  database. It runs `python -m release_me.worker` and is told which job in `RELEASE_ME_SCAN_ID`.
* The website and the job both have the same storage bucket mounted, and `RELEASE_ME_JOBS_DIR` names that folder.
* A restarted website goes back to watching a computer already running; it does not start a second one.
* A computer that fails without saying why is replaced once. Set the job's own retries to 0 (`--max-retries 0`), and
  its time limit well above the longest scan (`--task-timeout`, the default is 10 minutes).
* The computer's settings (`RELEASE_ME_PROVIDER_SET`, keys, model folder) are set on the Cloud Run job.

Not yet tried against Google: it is tested with a stand-in that follows Google's published API description.

## The website on Google Cloud Run

Follow [`docs/GOOGLE_WEBSITE_SETUP_PROMPT.md`](docs/GOOGLE_WEBSITE_SETUP_PROMPT.md). One image (`Dockerfile`) runs
both the website and the scan job; its settings are in `deploy/`.

* The database is Firestore (`RELEASE_ME_FIRESTORE_PROJECT`); release forms are on a second bucket mounted as
  `RELEASE_ME_DATA_DIR`.
* The website sleeps when unused. Cloud Scheduler calls `/tasks/housekeeping` every minute
  (`release_me/housekeeping.py`), which moves scans along and deletes old footage.
* The website refuses to start on Cloud Run with settings that would lose records or show demonstration results.
* While payments are a stand-in, only the Google addresses in `RELEASE_ME_TESTERS` may start a company there.
* After changing dependencies and passing the tests, run `.venv/bin/python deploy/pin.py`.

To try the database contract tests against Google's Firestore emulator, set `FIRESTORE_EMULATOR_HOST`; add
`RELEASE_ME_TEST_FIRESTORE=1` to run the whole suite on it.

## Uploads straight to Google storage

A server on Cloud Run takes no request over 32 MiB, so live programmes do not come through the website. With
`RELEASE_ME_UPLOAD_BUCKET` set, the browser sends the file to the bucket itself (a resumable upload,
`release_me/upload_bucket.py` and `direct_upload.py`). After a dropped connection, or a closed tab and the same file
chosen again, it carries on where it stopped. An upload not finished within a day is removed.

* The bucket must be mounted as `RELEASE_ME_JOBS_DIR`.
* The website will not start unless the bucket is in London (`europe-west2`), closed to the public, and really deletes
  (no soft delete, versioning or retention policy). A scan's computer must be in London too.
* No CORS setting is needed: the upload uses Google's JSON API, which always allows it.
* To create the bucket, paste [`docs/GOOGLE_STORAGE_SETUP_PROMPT.md`](docs/GOOGLE_STORAGE_SETUP_PROMPT.md) into an
  AI agent signed in to your Google account.

Not yet tried against Google: it is tested with a stand-in that follows Google's published protocol, in a real browser.

## How long footage is kept

The video is deleted when its scan ends. The review copy and still pictures are deleted 1, 2 or 3 days later, as the
project is set. The written report, decisions and sign-offs stay until the episode is deleted. An upload that is never
started is removed after 24 hours. The website checks when it starts and every 10 minutes (`release_me/retention.py`).

A storage bucket needs two settings, or Google keeps what has been deleted:

1. **Switch off soft delete**, which is on for every new bucket and keeps deleted files recoverable for 7 days
   ([Google's page](https://docs.cloud.google.com/storage/docs/disable-soft-delete)):
   `gcloud storage buckets update --clear-soft-delete gs://BUCKET`
2. **A safety net** in case the website is not running: Google deletes pictures, sound and video 4 days after they were
   written ([lifecycle rules](https://docs.cloud.google.com/storage/docs/lifecycle-configurations); Google may take up
   to a day longer). Use a bucket that holds only the jobs folder. Save this as `lifecycle.json`, then run
   `gcloud storage buckets update gs://BUCKET --lifecycle-file=lifecycle.json`

```json
{"lifecycle": {"rule": [{"action": {"type": "Delete"}, "condition": {"age": 4, "matchesSuffix":
  [".mp4", ".mov", ".mxf", ".mkv", ".avi", ".m4v", ".webm", ".wav", ".jpg", ".jpeg", ".png"]}}]}}
```

## The legal pages

`/legal` holds the legal statement, Terms of Service, Data Processing Agreement, Privacy Notice, Security, Cookies and
Suppliers. Each person accepts the terms and the agreement before using the service, and is asked again if the wording
changes; the text they accepted is kept (`release_me/legal.py`). **They are drafts written without a lawyer.**

| Setting | Meaning |
|---|---|
| `RELEASE_ME_LEGAL_NAME`, `_ADDRESS`, `_EMAIL` | Who runs the website. A public (https) server will not start without them. |
| `RELEASE_ME_LEGAL_COMPANY_NUMBER`, `_VAT_NUMBER`, `_ICO_NUMBER` | Shown if set. |
| `RELEASE_ME_LEGAL_APPROVED` | `true` once a solicitor has checked the documents: removes the draft warning. |

The documents promise that stored files stay in the United Kingdom or the European Union. Create the storage bucket,
website and scan job in a region there (London is `europe-west2`).

## Release document format

CSV or JSON with fields `release_id, full_name, age, profession, location,
release_type (contributor|location|material|music), signed, is_minor, consent_by,
identification_allowed (full|first_name|none)`. Only `full_name` is required. See [`examples/releases_sample.csv`](examples/releases_sample.csv).

## Signed forms and photos

A form added as a PDF or picture is read, and a person checks and confirms it. If it carries a photo of the
contributor, the face is cut out and kept beside the form; a different photo can be added, or the photo removed. The
scan matches faces against it on our own server:

| Likeness to the photo | What the report does |
|---|---|
| 80% or more (and the form is signed) | names the person, rated likely cleared, for the reviewer to confirm at sign-off |
| 65% to 80% | names the person, to be checked |
| under 65%, or no sighting clear enough | names nobody from the photo |
| two people within 10 points of each other | names nobody, and says which two it could be |

Pages sent to be read have their faces painted over first. A `reference_image` column in a spreadsheet is ignored.
