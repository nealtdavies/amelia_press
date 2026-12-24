# Release Me — Google analysers

What the `google` provider set does, what it sends to Google, and what it still does not do.
Select it with `RELEASE_ME_PROVIDER_SET=google`.

## What is real

| Stage | Service | Code |
|---|---|---|
| Faces | Our own servers (OpenCV YuNet + SFace). **Never sent to Google.** | `providers/local_faces.py` |
| Logos | Cloud Vision `LOGO_DETECTION` | `providers/google_vision.py` |
| Archive shots and stills already online | Cloud Vision `WEB_DETECTION` (whole frame) | `providers/google_vision.py` |
| Pictures and posters in shot | Cloud Vision `OBJECT_LOCALIZATION`, then `WEB_DETECTION` on each picture | `providers/google_pictures.py` |
| Locations | Cloud Vision `LANDMARK_DETECTION` (name, latitude and longitude) | `providers/google_vision.py` |
| On-screen text (captions, signs, plates) | Cloud Vision `TEXT_DETECTION` | `providers/google_vision.py` |
| Speech | Speech-to-Text v1, standard model | `providers/google_speech.py` |
| Facts | Gemini on Vertex AI with web search. **Built, but never run live: it needs a server account or a test key (below).** | `providers/google_facts.py` |

## Where material is processed

The product owner's rule is that customer material stays in Europe. Google can do that for some of the work and not
all of it. Checked on 24 December 2026 against Google's pages and, for Vision and Speech, against the live services.

| Sent to Google | Address used | Stays in Europe? |
|---|---|---|
| Speech | `eu-speech.googleapis.com` | **Yes** ([endpoints](https://docs.cloud.google.com/speech-to-text/docs/v1/endpoints)) |
| Frames and forms read for text | `eu-vision.googleapis.com` | **Yes** ([OCR](https://docs.cloud.google.com/vision/docs/ocr)) |
| Frames checked for logos, places, published copies and pictures | `vision.googleapis.com` | **No.** The EU address answers `Feature ... not supported in regional endpoints` for `LOGO_DETECTION`, `LANDMARK_DETECTION`, `WEB_DETECTION` and `OBJECT_LOCALIZATION` |
| Words for fact checking, `RELEASE_ME_FACT_CHECK=eu` | `aiplatform.eu.rep.googleapis.com` | **The model, yes** ([residency](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/data-residency), [locations](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/locations)). Google's [web search page](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/grounding/web-grounding-enterprise) says it stores no customer data; we found no statement of where the search runs |
| Words for fact checking, with a test key | `aiplatform.googleapis.com` | **No.** Google accepts a key on its global address only ([express mode](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/express-mode/vertex-ai-express-mode-api-reference)) |

Every report from the `google` set says which parts may have been processed outside Europe. The test key is refused
when `RELEASE_ME_BASE_URL` starts with `https://`, so it cannot be used on a live server.

The UK has no address for Vision or for the fact model, so "Europe" here means the EU.

## What is not done yet

Each of these appears in the report as a notice, never silently.

* **Music** is not identified until a vendor is chosen (Soundmouse is parked). Notice: "Music was NOT identified".
* **Facts** are not checked until fact checking is set up (below). Notice: "Facts stated in the programme were NOT checked" (HSE-03).
* **Unframed art** (murals, sculpture, prints without a frame) is not found: the picture stage looks for frames and posters.
* **A face the detector misses** is not blacked out. The report says so.
* **OCR confidence**: Vision reports none, so a fixed 0.85 is recorded.
* **Hold times** are over-stated: a detection is taken to last until the next analysed frame, capped at 10 s. This errs towards flagging.
* **Children's voices** in the audio go to Speech-to-Text. CHD-08 covers faces only; whether speech needs a rule is a policy decision.

## How findings are filtered

These rules remove noise Google produces on real programmes. Anything removed is named in a notice
(never silently dropped). The thresholds were chosen by eye on four programmes (Escape to the Country, The Rap
Game UK, Wife Swap Australia, Supernanny); they are not a validated accuracy figure.

| Rule | What it does | Why (test programmes) | Code |
|---|---|---|---|
| Every logo is read | The lettering on each logo is read. A logo scored under 0.80 keeps its name only if the lettering shows a distinctive word of that name. One at 0.80 or more loses its name if the lettering plainly says something else. The rest go into one "Unclear logos to check" row that says what the lettering reads. | A score is no proof of the name: a Vegemite mug was called Marmite at 0.73 in one run and 0.84 in the next. A [US government lab test](https://www.osti.gov/biblio/2003464) found the same: wrong names are usually similar, better-known brands | `providers/google_vision.py` |
| One sign, one logo | Two names for boxes in the same place in the same frames are one logo. | Signs matched under more than one BBC name | `providers/google_vision.py` |
| Own brands | Brands listed at upload as the channel's or producer's are marked "not required". | BBC Radio 1 was the biggest "undue prominence" flag in a BBC programme | `compliance.py` |
| Only true copies count | A shot or picture is "found online" only if Google returns a matching image, not just a page on the same subject. Blank frames and pages about the programme itself are ignored. | Most of the 14 matches made the old way were false ("bed sheet", "studio couch", a black frame) | `providers/google_vision.py` |
| Each picture once | Views of the same picture are matched (SIFT + homography). One that fills 10% of the shot, or has a copy online, gets its own row; the rest share one. | Supernanny showed 31 separate pictures, mostly small family photographs | `providers/google_pictures.py` |
| Own title graphics | The programme title (as submitted) is looked for in the on-screen text. Logo and artwork matches that overlap a moment where it is on screen are set aside. The text stage also reads the frame where each artwork match starts, at no extra cost (same frame budget). | The title card matched a stock "sunflower" image online and was flagged as third-party artwork needing clearance | `own_graphics.py` |
| Locations need support | A landmark match is kept if its distinctive words are all heard or read within 20 s of each other. If the only telling word is a big city or a country, the whole name must be said or shown: "London" once supported two wrong landmarks for one shot. Matches within 2 km for the same shot are one finding (St Michael's Mount came back under five names). A match nothing supports, over 100 km from every place the programme does name, is moved to a note (an Irish fort for Newlyn harbour). Otherwise it is kept only if Google scored it at least 0.45, and labelled "Google's match alone". Below that it is not suggested, and a note names it. Every place is worded as a suggestion with its score: "Possibly Marazion Beach (55%) or St Michael's Mount (53%)". The percentage is Google's own score for the match. We have not measured how often a given score is right. | Seven suggestions, six wrong (Iowa, Michigan, Buenos Aires). The one right one, Minchinhampton, is spoken at 28:05. "Henry" alone does not count for the Henry Ford Museum | `corroboration.py` |
| Flags are not branding | Matches whose name contains "flag" or "Union Jack" are not treated as logos. | Bunting in a street scene was reported as a brand | `providers/google_vision.py` |
| Failed frames are named | A frame Google rejects is retried once, re-saved cleanly. If it still fails, the notice gives the times. | Two frames failed with "Bad image data" and the notice did not say which | `providers/google_vision.py` |

**Tried and left out**, because neither found a confirmed new brand on the four test programmes:

* Searching each frame again in four overlapping zoomed quarters, at 4 times the cost.
* Cropping out lettering that no logo accounts for and showing it to the logo service by itself (about 30 a programme).
  It did not know Danette, Machine Head or Skin Juice even then. So a brand Google has no logo for is reported
  only if its name is read in two or more camera shots ([BRANDS.md](BRANDS.md)).

## Privacy

* Before any frame goes to Google, the face of anyone not confirmed adult is filled black with 25% padding (CHD-08, `masking.py`). So is anything that might be a face but was not sure enough to report (detector score 0.5 to 0.8). Originals are never modified. The masked copies exist only for the job and are deleted afterwards, even if a stage fails.
* Speech-to-Text is called **without data logging**, which is the default; the request carries no logging or model-improvement field. Nothing is opted in.
* A picture with a face in it, or in front of it, is never sent for a web search (`FaceSpotter` errs towards "yes").
* The key travels only in the `X-Goog-Api-Key` header, never in a URL, and is hidden from logs, errors and `repr`.
* Customer programmes need a paid, business Google Cloud account. The free trial is for test or own footage only.

## Setup

1. Create the key in the Google Cloud project and restrict it to the Cloud Vision API and Cloud Speech-to-Text API only (`docs/GCP_SETUP_PROMPT.md`).
2. Give it to the server as `RELEASE_ME_GOOGLE_API_KEY` through the secret store or the environment's settings. Do not put it in a file, in git or in chat. If it has ever been pasted anywhere, delete it and make a new one.
3. Set `RELEASE_ME_PROVIDER_SET=google` and `RELEASE_ME_FACE_MODEL_DIR` (the two `.onnx` face models).
   The age model must be in the same folder ([FACES.md](FACES.md)).
4. Set `RELEASE_ME_GOOGLE_PROJECT` to the project id. It is part of the European addresses; the server will not start without it.
5. Optional: `RELEASE_ME_SPEECH_LANGUAGE` (default `en-GB`).
6. Fact checking on a live server: run the server as a service account that has only the Vertex AI User role (no key
   file), `pip install 'release-me[google]'`, and set `RELEASE_ME_FACT_CHECK=eu`. The code signs in with Google's
   [Application Default Credentials](https://docs.cloud.google.com/docs/authentication/application-default-credentials).
7. Fact checking for a test on one computer, with no customer material: a second key, bound to a service account, as
   `RELEASE_ME_VERTEX_API_KEY`. Vertex AI refuses the key above ("API keys are not supported by this API").
   Optional for both: `RELEASE_ME_FACT_MODEL` and `RELEASE_ME_FACT_SEARCH`.

## Limits found by testing the live services

* Vision accepts at most 16 images per request (17 returns `400 Too many images per request`). The adapter batches at 16.
* Synchronous Speech accepts one minute of audio (65 s returns `400 Sync input too long`). The adapter splits at 55 s, cutting at the quietest 200 ms in the last 6 s so words are not split, and skips silent chunks, which are therefore not billed.
* Vision omits bounding-box coordinates equal to 0; the adapter reads a missing coordinate as 0.
* Up to six calls run at once. HTTP 5xx is retried with back-off, up to four attempts; HTTP 429 (rate limit) up to eight, waiting about two minutes in all, because Google's quotas are per minute. A stage that still fails is reported as not checked; the rest of the programme carries on.

## Prices

Vision $1.50 per 1,000 images (web $3.50, object localisation $2.25); Speech $0.024 per minute without data logging, billed per second. Sources and dates are in [COSTS.md](COSTS.md) §4.

## Tests

`tests/test_google_api.py`, `test_google_vision.py`, `test_google_pictures.py`, `test_google_speech.py`, `test_masking.py` and `test_google_set.py` run without a key or network. Their reply fixtures in `tests/fixtures/` were recorded from the live services. `test_google_facts.py` is the exception: its replies are built from Google's published API definition. `test_google_set.py` runs a whole pipeline against a fake Google and checks that no unmasked face is ever sent.
