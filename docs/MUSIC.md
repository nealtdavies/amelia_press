# Music identification

**Requirement:** for every piece of music in a programme, commercial or production
library, find the author and rights holders (composer, publisher), with a timecode.

**Status:** the adapter layer and the test harness are built and tested. **No vendor has
been proven against real library music yet.** That is what the harness is for.

## What is built

| Piece | File | Purpose |
|---|---|---|
| Vendor-neutral result | `release_me/music.py` (`MusicMatch`) | One format for every vendor |
| Cue merging | `merge_cues` | Joins a vendor's per-fragment matches into one cue per track |
| Pipeline provider | `MusicProvider` | Turns cues into report findings; a vendor failure becomes a report notice, never a silent empty list |
| AudD adapter | `release_me/providers/audd_music.py` | Uses AudD's official SDK |
| Evaluation harness | `release_me/music_eval.py` | Scores any vendor on labelled clips |

Choose the vendor with `RELEASE_ME_MUSIC_VENDOR=mock|audd` (provider set `local`).
AudD needs `AUDD_API_TOKEN` and `pip install 'release-me[audd]'`.

A cue the vendor returns without composer or publisher carries the attribute
`rights_holders`: "Composer and publisher were not returned by the music service…".
Nothing is ever filled in by guesswork.

## What is confirmed about AudD, and from where

Read from AudD's official Python SDK, `audd` 1.5.18 (MIT, AudD LLC), on PyPI:

* Long-file call `recognize_enterprise` → `https://enterprise.audd.io/`, multipart form with
  `api_token` and the file. Returns chunks of `songs`; the SDK computes `start_seconds` /
  `end_seconds` in the file.
* Match fields: `artist, title, album, label, isrc, upc, score, audio_id, song_link`.
* **No composer or publisher field.** `score`, `isrc`, `upc` need the Startup plan or higher.
* `audio_id` is set only for matches from the account's own custom catalogue (needs special
  access from AudD).

From AudD's website (vendor statements, unverified by a third party): public database of
roughly 160 million *commercially released* songs; unreleased and production-library tracks
may not match; pricing at <https://audd.io/pricing/>.

## What is NOT confirmed (do not build on these)

| Open point | Where it bites | How it gets settled |
|---|---|---|
| Scale of AudD's `score` | `AUDD_SCORE_SCALE = 100` is an assumption | Record real responses (`--record`) |
| Billing unit of the enterprise call and meaning of its `limit` parameter | Cost per programme; `docs/COSTS.md` music line is still the ACRCloud placeholder | Ask AudD / read the first invoice |
| Whether Audio Network, BMG Production Music etc. are in AudD's public database | The whole point | Run the harness on known library tracks |
| AudD's retention and training terms for uploaded audio | Programmes are confidential | Read their terms/DPA before sending real footage |
| Quality of 16 kHz mono audio for fingerprinting | `media.extract_audio` makes speech-grade audio | Compare the same clip at 16 kHz and 44.1 kHz in the harness |
| BMAT: any API that takes audio and returns cues | The best-evidenced library-music vendor | Ask BMAT (no public API documentation found) |
| ACRCloud adapter | Returns composer/publisher per its docs | Not written: its request signing was not verifiable from documentation we could read |

## Running the harness

1. Pick clips (WAV or MP3): chart tracks, **known** library tracks (Audio Network, BMG…) whose
   composer and publisher you know, music under speech, and a self-made recording as a
   negative control. Use only audio you may send to a third party.
2. Write a manifest (see the docstring of `release_me/music_eval.py`).
3. `AUDD_API_TOKEN=... python -m release_me.music_eval clips.json --vendor audd --record recorded/ --json report.json`
4. Re-score offline, for free, any time: `python -m release_me.music_eval clips.json --replay recorded/`

The report gives, per clip and overall: identified rate (split by `kind`), false-positive
rate on controls, how often composer/publisher came back, whether they were correct, and
whether the start time was within tolerance.
