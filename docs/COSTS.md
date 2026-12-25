# Release Me — Cost Model

**Target:** under **$6.00 USD** in third-party AI and cloud cost per 45-minute programme.
**Result:** **$4.02** measured for a real 44-minute programme, without music (no vendor yet) and before fact checking; the worst case for 45 minutes, with every stage at its cap and music included, is **$5.89**. Programmes run to 3 hours: the budget and the per-stage caps scale with length (a 3-hour programme gets 4x: **$24.00** budget, worst case **$23.54**). Fact checking adds about **$0.05** to find claims plus about **$0.087 per fact**, and **every fact is checked** (HSE-03: "No avoidance").
The hard budget guard (`RELEASE_ME_BUDGET_USD_PER_45_MIN`, default 6.00 for a 45-minute programme, scaled up for longer ones) makes overspend impossible by design for every stage except fact verification, which is never limited (see §3).

## 1. Why v0.1's design cost ~$34

v0.1 planned per-minute *video* APIs: Rekognition face search, celebrity and text
($0.10/min each) and Video Intelligence logos ($0.15/min). That is $20+ before any
other stage. Per-minute pricing charges for every second of the programme, even
when nothing new is on screen.

## 2. What changed (v0.2)

| Change | Effect |
|---|---|
| **Faces run locally** on OpenCV YuNet (detector, MIT) + SFace (recogniser, Apache-2.0) | Face detection, clustering into people and matching to release headshots cost $0 |
| **Celebrity lookup per person, not per minute**: Rekognition image API, $0.001/image, only for people with no release/caption match | $4.50 → about $0.01–0.10 |
| **Near-duplicate frames removed** (256-bit dHash) with a 10 s coverage floor | Paid calls scale with *visual change*, not runtime |
| **Per-image Vision APIs on keyframes**, capped per stage (logos 600, landmarks 300, pictures 240, web 60) | Logos $6.75 → ≤ $0.90 |
| **Master deleted after processing** (`RELEASE_ME_DELETE_SOURCE_AFTER_PROCESSING`) | Storage about $0.40 → ≤ $0.013 with the 16 GB upload cap |
| **Budget planner** (`pricing.plan_calls`) trims least-critical stages first (web → pictures → landmarks → logos → celebrities → music) | Never exceeds budget; the report states what was reduced |
| **Compute scales with length**: 1 worker-hour per 45 min budgeted | No flat charge on short clips |

## 3. 45-minute programme (first-tier list prices)

Four real programmes, run through the live Google services. Frame counts and totals are from their reports.

| Programme | Length | Distinct shots | Cost (no music, no fact checks) |
|---|---|---|---|
| Escape to the Country | 44 min | 887 | $4.02 |
| The Rap Game UK | 37 min | 1,072 | $3.74 |
| Wife Swap Australia | 35 min | 1,138 | $3.72 |
| Supernanny | 47 min | 1,386 | $4.20 |

Worst case for 45 minutes, every cap reached:

| Item | Quantity | Unit price | Cost |
|---|---|---|---|
| Rekognition RecognizeCelebrities (not connected yet) | 100 people | $0.001 / image | $0.10 |
| Vision LOGO_DETECTION | 600 frames | $1.50 / 1,000 | $0.90 |
| Vision LANDMARK_DETECTION | 300 frames | $1.50 / 1,000 | $0.45 |
| Vision WEB_DETECTION | 60 frames + 40 pictures | $3.50 / 1,000 | $0.35 |
| Vision OBJECT_LOCALIZATION (pictures and posters) | 240 frames | $2.25 / 1,000 | $0.54 |
| Vision TEXT_DETECTION | 300 frames + 60 logos and badges read | $1.50 / 1,000 | $0.54 |
| Google Speech-to-Text v1 standard, no data logging | 2,700 s | $0.024 / min, billed per second | $1.08 |
| Music identification ⚠ (no vendor yet) | 270 requests | $5.80 / 1,000 (unverified) | $1.57 |
| EC2 c7i.2xlarge worker | 1.0 h budgeted | $0.357 / h | $0.36 |
| S3 Standard (deleted after job) | 3 GB × 1 day | $0.023 / GB-month | < $0.01 |
| **Total without fact checking** | | | **$5.89** |
| Gemini 4 Hydrogen: finding the claims | 12,000 input + 4,000 output tokens (estimate) | $1.65 / $8.25 per MTok (inside the EU) | $0.05 |
| **Per fact checked** | 20,000 input + 1,500 output tokens (estimate), 3 searches | as above; $14 / 1,000 searches | **$0.087** |

So 5 facts add about $0.44, 20 facts $1.75 and 100 facts $8.74.

**Model.** Gemini 4 Hydrogen through Vertex AI: the same vendor as the other stages, and the
lowest-priced of the Gemini 4 models on the price page (product owner: "the cheapest but still frontier
model"). Change it with `RELEASE_ME_FACT_MODEL`. The report shows the tokens and searches actually
used, once fact checking has run.

**Logos, places and pictures in Europe.** With the AI model doing these (`RELEASE_ME_GOOGLE_AI=eu`), Cloud
Vision's logo, landmark and object lines above are not paid for; the model's tokens are, at the same Gemini
prices.

First measurement (24 December 2026, only 10 real frames, all from one programme): 1,977 input and 223 output
tokens a frame, so about **$0.0051 a frame** at the EU prices. A dry run of a 44-minute episode, with nothing sent,
counted 658 distinct pictures to ask about: about **$3.36** an episode, against about $1.89 for Cloud Vision's logo,
landmark and object lines in the same run. The worst case above therefore does not hold for this set-up, and the
budget cap still trims frames by Cloud Vision's prices. The count is high because the three checks each pick their
own frames; sharing them should lower it and is not yet done.

**Every fact is checked, so fact checks sit outside the $6 budget.** Product owner:
"If the programme is full of facts, it needs to cover all. No avoidance". There is no
claim cap, and nothing is trimmed or skipped to save money. The budget guard still
covers everything else, including claim extraction, so the $6 target holds for the scan
itself; the fact-check cost depends only on how many facts the programme holds. The
report shows it separately ("fact checks $X, outside the budget") and adds a notice
that all facts were checked. A programme with no speech and no on-screen text skips
extraction. The token volumes are planning estimates until measured on real programmes, and the search price
still needs confirming for Vertex AI. **Pricing implication:** a 45-minute programme earns £25.00, or £30.00 with
fact checking, against a worst-case scan of $5.89 (about £4.60 at £0.78 to the dollar, December 2026) before fact
checks. The fact-check extra of £5.00 is close to what one fact-heavy programme cost to check (about £3.90), so
watch it on real programmes.

The caps are covered by `tests/test_pricing.py`.

### Longer programmes (up to 3 hours)

The budget and the per-stage caps above are for 45 minutes. A longer programme gets both
multiplied by `length / 45 min` (`pricing.scale_factor`): 90 minutes doubles them, 3 hours
gives 4x (2,400 logo frames, 1,200 OCR frames, a $24.00 budget). Cost is linear: a worst-case
3-hour scan is $23.54. A programme shorter than 45 minutes keeps the full amounts, since it
cannot use them. Whenever a stage still checks fewer shots than the programme has (because a
cap or the budget bound), the report says so in a notice, for example "Of 1,138 distinct
shots, the number examined was: logos 600, locations 300 …".

## 4. Price sources

| Price | Source | As of |
|---|---|---|
| Rekognition image $0.001; EC2 c7i.2xlarge $0.357/h; S3 $0.023/GB-mo; data in $0 | AWS public price-list files, `pricing.us-east-1.amazonaws.com/offers/v1.0/aws/…` | Sep–Dec 2026 |
| Vision logo/landmark/text $1.50, web $3.50, object localisation $2.25 per 1,000 (first 1,000/month free) | https://cloud.google.com/vision/pricing | 2026-12-22 |
| Speech-to-Text v1 standard $0.024 per minute without data logging, billed per second, first 60 minutes/month free | https://cloud.google.com/speech-to-text/pricing | 2026-12-20 |
| ACRCloud $5.80 / 1,000 requests | dBpoweramp forum, 2020. **Not published. Obtain a quote.** | 2020 |
| Gemini 4 Hydrogen $1.65 / $8.25 per MTok outside the global address (global $1.50 / $7.50) | https://cloud.google.com/vertex-ai/generative-ai/pricing | 2026-12-24 |
| Search grounding $14 / 1,000 after 5,000 free a month. The rate for the no-storage search used by default is not confirmed. | https://aistudio.google.com/docs/pricing | 2026-12-22 |
| YuNet licence MIT; SFace licence Apache-2.0; SFace cosine threshold 0.363 | `opencv/opencv_zoo` model directories and `sface.py` | 2026-12 |

## 5. Risks and remaining levers

* **Music is the largest and only unverified line.** At 2× the assumed price the worst case would pass
  $6.00, so the budget guard would trim web and picture frames first.
* **Compute is budgeted, not billed yet.** Faces, ages and pictures ran on a four-core machine; measure
  on the first real worker.
* **Dedupe threshold** (24/256 bits) and **coverage floor** (10 s) are conservative
  defaults. Tune them on real programmes in Phase 3, checking that no clearance item is lost.
* **Picture quality is advice, not a measured guarantee.** Uploads at or above 8 Mbps get a tick and
  below get a warning (10 Mbps recommended). Those thresholds are product settings, not tested
  limits. Compare findings on a compressed copy of a real programme with the full-quality file
  before promising coverage of small logos, distant faces and small text.
* Free tiers (Vision: first 1,000 units/month per feature) are not counted. They lower
  real cost during a pilot.
* Not included: Stripe fees, web/API hosting, database, VAT.
