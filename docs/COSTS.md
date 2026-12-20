# Release Me — Cost Model

**Target:** under **$6.00 USD** in third-party AI and cloud cost per 45-minute programme.
**Result:** **$4.57** for a 45-minute programme before fact checking (frame counts measured on a real 45-min run); the worst case, with every stage at its cap, is **$5.26**. Programmes run to 3 hours: the budget and the per-stage caps scale with length (a 3-hour programme gets 4x: **$24.00** budget, worst case **$21.02**). Fact checking adds **$0.06** to find claims plus **$0.085 per fact**, and **every fact is checked** (HSE-03: "No avoidance"): **$4.63** with no facts, **$5.06** with 5, **$6.33** with 20, **$13.13** with 100.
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
| **Per-image Vision APIs on keyframes**, capped per stage (logos 600, landmarks 300, web 100) | Logos $6.75 → ≤ $0.90 |
| **Master deleted after processing** (`RELEASE_ME_DELETE_SOURCE_AFTER_PROCESSING`) | Storage about $0.40 → ≤ $0.013 with the 16 GB upload cap |
| **Budget planner** (`pricing.plan_calls`) trims least-critical stages first (web → landmarks → logos → celebrities → music) | Never exceeds budget; the report states what was reduced |
| **Compute scales with length**: 1 worker-hour per 45 min budgeted | No flat charge on short clips |

## 3. 45-minute programme (US East list prices)

Frame counts from a measured run: 45 min 720p synthetic programme, real extraction and dedupe,
1,350 frames sampled, 270 kept, ffmpeg 142 CPU-seconds (68 s wall). Measured total was $3.36
before the OCR stage was added in v0.3; OCR adds 270 × $0.0015 = $0.41.

| Item | Quantity | Unit price | Cost |
|---|---|---|---|
| Rekognition RecognizeCelebrities | up to 100 people | $0.001 / image | $0.00–0.10 |
| Vision LOGO_DETECTION | 270 frames | $1.50 / 1,000 | $0.41 |
| Vision LANDMARK_DETECTION | 270 frames | $1.50 / 1,000 | $0.41 |
| Vision WEB_DETECTION | 100 frames | $3.50 / 1,000 | $0.35 |
| Vision TEXT_DETECTION (OCR, v0.3) | 270 frames | $1.50 / 1,000 | $0.41 |
| Google Speech-to-Text v1 standard, no data logging | 2,700 s | $0.024 / min, billed per second | $1.08 |
| ACRCloud (10 s windows) ⚠ | 270 requests | $5.80 / 1,000 (unverified) | $1.57 |
| EC2 c7i.2xlarge worker | 1.0 h budgeted | $0.357 / h | $0.36 |
| S3 Standard (deleted after job) | ≤ 16 GB (upload cap) × 1 day | $0.023 / GB-month | ≤ $0.013 |
| **Subtotal without fact checking** | | | **$4.57 · $5.26 (worst case)** |
| Claude Sonnet 5.5 input: claim extraction (v0.9) | 3,000 + 45 min × 200 = 12,000 tokens (estimate) | $2 / MTok | $0.024 |
| Claude Sonnet 5.5 output: claim extraction (v0.9) | 4,000 tokens (estimate) | $10 / MTok | $0.04 |
| **Per fact checked** (v0.9) | 20,000 input + 1,500 output tokens (estimate), 3 web searches | $2 / $10 per MTok; $10 / 1,000 searches | **$0.085** |

| 45-minute programme | Facts found and checked | Total | Worst case |
|---|---|---|---|
| No speech or on-screen text | — (extraction skipped) | $4.57 | $5.26 |
| No facts | 0 | $4.63 | $5.32 |
| A handful of facts | 5 | $5.06 | $5.74 |
| Many facts | 20 | $6.33 | $7.02 |
| Full of facts | 50 | $8.88 | $9.57 |
| Full of facts | 100 | $13.13 | $13.82 |

**Model.** Claude Sonnet 5.5, the lowest-priced current top-tier Claude model
(product owner: "the cheapest but still frontier model"). Claude Haiku 5.5 is cheaper
but is the lightweight tier.

**Every fact is checked, so fact checks sit outside the $6 budget.** Product owner:
"If the programme is full of facts, it needs to cover all. No avoidance". There is no
claim cap, and nothing is trimmed or skipped to save money. The budget guard still
covers everything else, including claim extraction, so the $6 target holds for the scan
itself; the fact-check cost depends only on how many facts the programme holds. The
report shows it separately ("fact checks $X, outside the budget") and adds a notice
that all facts were checked. A programme with no speech and no on-screen text skips
extraction. The prices are verified; the token volumes are planning estimates until
measured on real programmes. **Pricing implication:** at £1 per minute a 45-minute
programme earns £45.00 against a worst-case scan of $5.26 before fact checks (the two are in
different currencies; convert at the live rate). A fact-heavy show costs more to run: each
fact adds $0.085, outside the budget.

Worst case is every cap saturated: 600 logo frames, 300 landmark frames, 100 web
frames, 300 OCR frames, 100 celebrity lookups, a 3.4 GB file (45 minutes at 10 Mbps). Covered by `tests/test_pricing.py`.

### Longer programmes (up to 3 hours)

The budget and the per-stage caps above are for 45 minutes. A longer programme gets both
multiplied by `length / 45 min` (`pricing.scale_factor`): 90 minutes doubles them, 3 hours
gives 4x (2,400 logo frames, 1,200 OCR frames, a $24.00 budget). Cost is linear: a worst-case
3-hour scan is $21.02. A programme shorter than 45 minutes keeps the full amounts, since it
cannot use them. Whenever a stage still checks fewer shots than the programme has (because a
cap or the budget bound), the report says so in a notice, for example "Logo detection covered
600 of 1,150 distinct shots (spread evenly through the programme); the rest were not analysed."

## 4. Price sources

| Price | Source | As of |
|---|---|---|
| Rekognition image $0.001; EC2 c7i.2xlarge $0.357/h; S3 $0.023/GB-mo; data in $0 | AWS public price-list files, `pricing.us-east-1.amazonaws.com/offers/v1.0/aws/…` | Sep–Dec 2026 |
| Vision logo/landmark/text $1.50, web $3.50 per 1,000 (first 1,000/month free) | https://cloud.google.com/vision/pricing | 2026-12-19 |
| Speech-to-Text v1 standard $0.024 per minute without data logging, billed per second, first 60 minutes/month free | https://cloud.google.com/speech-to-text/pricing | 2026-12-20 |
| ACRCloud $5.80 / 1,000 requests | dBpoweramp forum, 2020. **Not published. Obtain a quote.** | 2020 |
| Claude Sonnet 5.5 $2 / $10 per MTok; web search $10 / 1,000 searches, results billed as input tokens | https://platform.claude.com/docs/en/about-claude/pricing (also the Claude API reference bundled with Claude Code) | 2026-12-19 |
| YuNet licence MIT; SFace licence Apache-2.0; SFace cosine threshold 0.363 | `opencv/opencv_zoo` model directories and `sface.py` | 2026-12 |

## 5. Risks and remaining levers

* **ACRCloud is the largest and only unverified line (~42% of the typical total).** Mitigations: a
  vendor quote, or running music ID only on segments a local music/speech
  classifier flags as music. At 2× the assumed price a typical run is $5.33. The
  worst case would reach $6.01, so the budget guard would trim web, then landmark
  frames to stay at $6.00.
* **Local face compute is budgeted, not measured.** The ONNX weights are Git LFS
  objects and could not be fetched in the build environment. Measure on the first
  real worker. The 1 h/45 min allowance leaves ~57 min after extraction.
* **Dedupe threshold** (24/256 bits) and **coverage floor** (10 s) are conservative
  defaults. Tune them on real programmes in Phase 3, checking that no clearance item is lost.
* **Picture quality is advice, not a measured guarantee.** Uploads at or above 8 Mbps get a tick and
  below get a warning (10 Mbps recommended). Those thresholds are product settings, not tested
  limits. Compare findings on a compressed copy of a real programme with the full-quality file
  before promising coverage of small logos, distant faces and small text.
* Free tiers (Vision: first 1,000 units/month per feature) are not counted. They lower
  real cost during a pilot.
* Not included: Stripe fees, web/API hosting, database, VAT.
