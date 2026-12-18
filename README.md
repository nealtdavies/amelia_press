# Release Me

Automated rights & clearance analysis for broadcast media. Upload a programme and its
release paperwork, and get an interactive report of every **person, logo, artwork/archive
item, location and music cue**, with timecodes, confidence scores, evidence and
clearance status.

> **Status: v0.1 scaffold.** The full pipeline runs end to end on **mock analysers**.
> No real recognition is performed yet. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
> for the design, vendor plan, legal constraints and roadmap.

## Requirements

* Python 3.11+
* FFmpeg 5.1+ (`ffmpeg`, `ffprobe` on `PATH`)

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/uvicorn release_me.api:app --reload
# open http://localhost:8000 and upload a video plus examples/releases_sample.csv
```

Configuration is via environment variables, listed in [`.env.example`](.env.example).

## Tests

```bash
.venv/bin/python -m pytest -q
```

The tests generate a synthetic clip with FFmpeg and cover media extraction, release
parsing, matching, the full pipeline, HTML escaping and the HTTP API.

## API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | Upload page |
| `POST` | `/api/jobs` | Multipart: `title`, `video`, optional `releases` (CSV/JSON). Returns job + quote |
| `POST` | `/api/jobs/{id}/checkout` | Start payment. The stub gateway approves it immediately and queues processing |
| `GET` | `/api/jobs/{id}` | Job status |
| `GET` | `/api/jobs/{id}/report` | Report (JSON) |
| `GET` | `/jobs/{id}/report` | Interactive report (HTML) |
| `GET` | `/api/jobs/{id}/frames/{n}` | Sampled frame image |
| `GET` | `/healthz` | Liveness |

## Release document format

CSV or JSON with fields `release_id, full_name, age, profession, location,
release_type (contributor|location|material|music), signed`. Only `full_name` is
required. See [`examples/releases_sample.csv`](examples/releases_sample.csv).
