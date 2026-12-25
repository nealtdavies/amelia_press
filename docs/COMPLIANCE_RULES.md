# Release Me — Compliance Rules

Every flag in a Release Me report cites one of the rules below, and every rule
cites the guideline clause it implements. The registry in code is
[`release_me/rules.py`](../release_me/rules.py); this document and that file
must stay in step (`tests/test_compliance.py` checks that every rule cited in
code exists).

**Principle:** the tool **measures and flags**. It never decides whether a
reference is editorially justified, and it never marks a child as cleared.
Those are human decisions.

## Sources

| Ref | Document | How obtained |
|---|---|---|
| s15 | BBC Editorial Guidelines, Section 15: *Independence from Commercial and other External Interests* | PDF supplied by the product owner (file produced 2025-06-23). Quotes verified verbatim by script |
| s9 | BBC Editorial Guidelines, Section 9: *Children and Young People as Contributors* | Text supplied by the product owner. Quotes checked by hand |
| Ofcom | Ofcom Broadcasting Code, January 2019 edition: Sections One, Seven, Eight and Nine | PDF "Broadcast Code: Full" supplied by the product owner (created 2019-01-02, modified 2019-08-06). Quotes verified verbatim by script. **Check this is the edition in force**: Ofcom has revised the Code since 2019 |
| s7 | BBC Editorial Guidelines, Section 7: *Privacy* | **Not yet supplied**. Needed for incidental/background people (CHD-09) |
| House | Release Me house policy (`HSE-*`) | Instructions from the product owner, quoted as given. House policy may be stricter than the guidelines, never looser |

Only the clauses the tool uses are quoted here. The BBC retains copyright in the guidelines.

## Status key

* **Implemented:** detected and flagged automatically.
* **Planned:** in the registry, not yet automated.
* **Human:** surfaced for reviewers; not automatable.

---

## Brands, products and artistic works (s15)

| ID | Rule | Clause (verbatim) | What the tool does | Status |
|---|---|---|---|---|
| BRD-01 | No undue prominence | 15.2.3: "Brands, products, organisations, services and trade marks can be referred to where it is editorially justified, but must not be given undue prominence." | Every brand, artwork and music finding carries this as an *info* prompt, with prominence measures: appearances, screen time, longest continuous shot, largest size on screen, spoken mentions | Implemented |
| BRD-02 | Close-ups | 15.4.1: "avoid lingering on, or showing close-ups of, brand names or logos" | *Warn* when the logo's bounding box reaches **≥ 10 % of the frame** | Implemented |
| BRD-03 | Lingering | 15.4.1 (as above); 15.4.9: "When real products are used as set dressing, lingering shots should be avoided" | *Warn* when one continuous appearance lasts **≥ 5 s** | Implemented |
| BRD-04 | Aural references | 15.4.1: "use aural references sparingly unless it is editorially justified to do so" | *Warn* with the timecode of each spoken mention (whole-phrase match in the transcript) | Implemented |
| BRD-05 | Verbal + visual combined | 15.4.1: "References to products may be verbal or visual but a combination of the two is likely to create a greater risk of undue prominence than one or the other." | **High** when a spoken mention falls within 1 s of an on-screen appearance of the same brand | Implemented |
| BRD-06 | Recurring visibility | 15.4.9: "content makers should try to avoid their visibility in other shots" | *Warn* when a brand or business name is in **≥ 2 different camera shots** (HSE-05), or a picture in ≥ 3 | Implemented |
| BRD-07 | Cumulative effect | 15.4.2: "Content producers should consider the cumulative effect of repeated references when planning to feature a brand … over a limited period to ensure it does not become unduly prominent." | Series report: per-brand totals across episodes. *Warn* when present in **≥ 3 episodes** | Implemented |
| BRD-08 | Same-day referral | 15.3.1: "When planning to feature a brand … in a number of pieces of editorial content (excluding daily news output), broadcast or published in a limited period, such as a single day, referral must be made" | Series report: **high** when a brand appears in **≥ 2 programmes with the same transmission date**; suggests referral to the output controller and Editorial Policy | Implemented |
| BRD-09 | Artistic works are products | 15.4.1: "A product can include … artistic works, such as films, books or musical tracks." | Artwork and archive findings are treated as products, with BRD-01 prompts and prominence measures. Music cues get BRD-01 and BRD-09 prompts | Implemented |
| BRD-10 | Contributor's own work as a prop | 15.4.6: "Any related products should not be used as a prop unless editorially justified and any references, particularly close-ups, must be editorially justified and appropriately limited." | Planned: link a contributor's release (profession, new work) to book/album/poster detections near them | Planned |
| BRD-11 | Slogans | 15.4.1: "… brands, products, organisations, services, trade marks, and slogans are editorially justified" | Planned: match on-screen text (OCR) and transcript against a slogan list | Planned |
| BRD-12 | Product placement in acquisitions | 15.4.31: "Product placement should normally be removed or obscured." | Blur list export (CSV/JSON): one row per appearance with SMPTE timecode and on-screen position, for every logo or artwork flagged WARN or above. Also lists every person not likely cleared and every possible minor (9.2.1, 9.4.6). Compliance decides what is obscured | Implemented |
| BRD-13 | Output appealing to children | 15.4.1: "minimise references in output designed to appeal to children." | Depends on the programme's audience; noted for reviewers | Human |
| OFC-9.5 | Ofcom undue prominence | Rule 9.5: "No undue prominence may be given in programming to a product, service or trade mark." | Parallel of BRD-01: listed with it under "Rules cited" in every report | Implemented |

## House policy

| ID | Rule | Instruction (verbatim) | What the tool does | Status |
|---|---|---|---|---|
| HSE-02 | Incidental adults | Product owner, 2026-12-19: "'incidental. consent not normally required' is fine" | An unidentified adult is marked **not required** ("Incidental person N") only if **all** of these hold: not a possible child (HSE-01); not named on screen, in speech or recognised; face **measured** at under 5 % of the frame; **5 s or less** on screen in total; and **no sensitive place** in the programme (OFC-8.8 then applies). Missing data counts against. Incidental people are left off the blur list. Parallel: OFC-8.8-INC | Implemented |
| HSE-01 | Who is treated as a child | Product owner, 2026-12-19: "Children should be anything clearly young. And under age of 18" | A person is treated as a child if **any** of these holds: (1) the release says under 18; (2) the face **looks clearly young**, meaning the whole estimated age range is under 18 or the band is under 16 / 16–17. This **overrides a release that says adult**, and the flag asks for the age to be verified; (3) the age is **in doubt**: unknown, or the estimate reaches below 18, and no matched release states an adult age. **Every under-18 gets the strictest handling**: the BBC's 16–17 band is still shown, but it is not treated more leniently (see CHD-01, CHD-03) | Implemented |
| HSE-05 | A business name in more than one shot | Product owner, 2026-12-22: "If it's one shot of a shop front, that's fine. If it's 2 or 3 different shots with same shop name, it's an Undue Prominence concern and would need to be flagged for checking" | Names read on signs, vans and clothing are listed, with a BRD-06 *warn*, only when seen in **≥ 2 camera shots**. See [BRANDS.md](BRANDS.md) | Implemented |
| HSE-06 | Well-known brands are covered or cleared | Product owner, 2026-12-22: "Logos are brands too so yes but we would as a rule cover a big multinational logo" | *Warn* on every logo the logo service can name, **even in one shot**, unless it is the channel's or producer's own. It goes on the blur list | Implemented |
| HSE-07 | Trade mark imagery | Product owner, 2026-12-22: "And pics associated ... Or Disney it could be Mickey Mouse etc or other characters. Again that would be more a 'trademark' flag" | *Warn* when Google's web answer for a picture names a known character or brand | Implemented; proven on one drawn silhouette only |
| HSE-08 | Unidentified badges and logos | Product owner, 2026-12-22: "Unidentified Badges and logos as a flag category?" | A sign-off category of its own. Holds badges on clothing that nothing could name, **one row per wearer**, and logos Google could not name reliably, gathered in one row. *Warn*: identify, then cover or clear. See [BRANDS.md](BRANDS.md) | Implemented |

House policy is deliberately stricter than BBC s9, which allows editorial
judgement for 16- and 17-year-olds (9.4.4). Until an age-estimation model is
added, real faces are banded *unknown*, so (3) flags every face that is not
matched to a release stating an adult age.

## Children and young people (s9)

| ID | Rule | Clause (verbatim) | What the tool does | Status |
|---|---|---|---|---|
| CHD-01 | Possible minor | 9.1: "a child is someone under the age of 16 years. Young people are those aged 16 and 17." | Every face gets an age band: under 16, 16–17, adult, or **unknown**. Who counts as a possible minor is set by HSE-01. **High** for every possible minor, 16–17 included (HSE-01) | Implemented |
| CHD-02 | Welfare irrespective of consent | 9.2.1: "Content makers must take due care over the physical and emotional welfare and the dignity of under-18s … This is irrespective of any consent given by the child or young person or by a parent" | A possible minor is **never** marked "likely cleared", even with a signed parental release. Best case is "needs review" | Implemented |
| CHD-03 | Parental consent | 9.4.3: "parental consent should normally be sought before interviewing anyone under the age of 16, or otherwise involving them in output." | Any possible under-18 with no signed release naming who consented → **high**, *uncleared*. The guideline sets this for under-16s; HSE-01 extends it to 16–17s | Implemented |
| CHD-04 | Agreed identification level | 9.4.6: "consent should also be sought from a parent or person acting in loco parentis, about the amount of identifying information to include about a child." | Release field `identification_allowed` (full / first_name / none) is checked against caption and spoken names. Breach → **high**, *uncleared* | Implemented |
| CHD-05 | Identifying features | 9.4.20: "Identifying features include name, age, location, school and specific details about their family or life." | Lists every identifying feature found **anywhere in the programme**: names (caption/spoken), school names and badges, street signs, number plates, house numbers (OCR), identified places | Implemented |
| CHD-06 | Jigsaw identification | 9.4.21: "If an under-18's location should not be disclosed, it must not be revealed inadvertently by 'jigsaw identification'. This is when several pieces of information can be pieced together to make it easy to identify and locate the person." | **High** when **two or more kinds** of identifying feature appear, even if minutes apart. Information already in the public domain (9.4.21) is for the reviewer to weigh | Implemented |
| CHD-07 | Archive featuring children | 9.4.11: "Archive content featuring children when they were unable to give informed consent may become more sensitive over time." | **High** when a possible minor is on screen at the same time as archive material | Implemented |
| CHD-08 | No disclosure to third parties | 9.4.28: "Any proposal to reveal an under-18's personal details to a third party without their consent must be referred to a senior editorial figure" | **System rule:** faces not confirmed as adult are **never sent to any external service** (including celebrity recognition). Analysis stays on Release Me's own servers. Every face on a release form, adult or child, is painted over before the page is sent to be read, and release photos are matched on our own servers | Implemented |
| CHD-09 | Incidental children in public places | s7 Privacy (not yet supplied) | Pending the BBC Privacy section. Ofcom's side is covered by OFC-8.4, 8.8, 8.20 and 8.21. Meanwhile every possible child is flagged under HSE-01 and CHD-01 | Planned |

Not automated, left to reviewers (s9): editorial justification for identifying a
child (9.4.20), welfare and impact assessments (9.4.7, 9.4.30), anti-social or
criminal behaviour (9.4.22), and safeguarding referrals (9.3.2–9.3.4).

## Ofcom Broadcasting Code: children and privacy

Ofcom rules that say the same as a BBC rule are **parallels**. The finding carries
one flag, citing the BBC rule. The report's "Rules cited" section lists the Ofcom
clause beside it, so neither code is missed and findings aren't flagged twice.

| ID | Rule | Clause (verbatim) | What the tool does | Status |
|---|---|---|---|---|
| OFC-1.28 | Welfare of under-18s | 1.28: "Due care must be taken over the physical and emotional welfare and the dignity of people under eighteen who take part or are otherwise involved in programmes. This is irrespective of any consent given by the participant or by a parent, guardian or other person over the age of eighteen in loco parentis." | Parallel of CHD-02 | Implemented |
| OFC-7.4 | Consent for contributors under 16 | 7.4: "If a contributor is under sixteen, consent should normally be obtained from a parent or guardian, or other person of eighteen or over in loco parentis." | Parallel of CHD-03 | Implemented |
| OFC-8.2 | Location of home or family | 8.2: "Information which discloses the location of a person's home or family should not be revealed without permission, unless it is warranted." | Parallel of CHD-06 (identifying details that could locate a child) | Implemented |
| OFC-8.4 | Public places | 8.4: "Broadcasters should ensure that words, images or actions filmed or recorded in, or broadcast from, a public place, are not so private that prior consent is required before broadcast from the individual or organisation concerned, unless broadcasting without their consent is warranted." | Whether something filmed in public is "so private" is a reviewer's call | Human |
| OFC-8.8 | Sensitive places | 8.8: "in potentially sensitive places such as ambulances, hospitals, schools, prisons or police stations, separate consent should normally be obtained before filming or recording and for broadcast from those in sensitive situations (unless not obtaining consent is warranted). If the individual will not be identifiable in the programme then separate consent for broadcast will not be required." | When a school, hospital, ambulance, prison or police station is detected anywhere in the programme (on-screen text or place detection), every person **without consent** gets a *warn* with the place and timecode. The person goes on the blur list, since being not identifiable removes the need for consent. Matched across the programme, not shot by shot | Implemented |
| OFC-8.8-INC | Incidental members of the public | 8.8: "Individual consent of employees or others whose appearance is incidental or where they are essentially anonymous members of the general public will not normally be required." | Parallel of HSE-02 | Implemented |
| OFC-8.20 | Privacy of under-16s | 8.20: "Broadcasters should pay particular attention to the privacy of people under sixteen." | Parallel of CHD-01 | Implemented |
| OFC-8.21 | Privacy consent for under-16s | 8.21: "Where a programme features an individual under sixteen or a vulnerable person in a way that infringes privacy, consent must be obtained from: … a parent, guardian or other person of eighteen or over in loco parentis" | Parallel of CHD-03 | Implemented |

Where Ofcom differs:

* **Who is a child.** Section One: "Children are people under the age of fifteen years."
  This is used for scheduling. Rules 7.4, 8.20 and 8.21 say "under sixteen", and
  1.28 says "under eighteen". Release Me uses the strictest reading: under 18, or
  clearly young (HSE-01).
* **Incidental members of the public.** Ofcom 8.8 says their consent "will not normally
  be required". The product owner adopted this as HSE-02, with triage limits on face size
  and screen time. Children are never incidental: they are always flagged under HSE-01.

Not automated, left to reviewers: whether any privacy infringement is *warranted*
(8.1), news events (8.3), doorstepping and surreptitious filming (8.11–8.15),
suffering and distress (8.16–8.19), and questioning under-16s on private matters (8.22).

## Facts (HSE-03)

| ID | Rule | Clause (verbatim) | What the tool does | Status |
|---|---|---|---|---|
| HSE-03 | Triple verification of facts | Product owner, 2026-12-19: "Anything that isa verbal fact said by someone or written fact shown, needs triple verification from authorised sources where possible." Later the same day: "If the programme is full of facts, it needs to cover all. No avoidance" | Every check-worthy claim **spoken** (transcript) or **shown** (on-screen text) is searched for on the web (up to 3 searches per claim). **Verified** (*likely cleared*, info): 3 or more independent sources support it and no trusted source contradicts it; the report says how many of them are trusted. **Partially verified** (*needs review*, warn): 1–2 support it, and the reviewer records why no more could be found ("where possible"). **Disputed** (*uncleared*, high): any trusted source contradicts it. **Unverified** (*uncleared*, high): no source found. **Every claim found is checked**: no cap, and fact checks are never limited by the job budget. Parallel: OFC-2.2 | Implemented |
| OFC-2.2 | Factual programmes must not mislead | 2.2: "Factual programmes or items or portrayals of factual matters must not materially mislead the audience." | Parallel of HSE-03 | Implemented |
| OFC-5.1 | Due accuracy in news | 5.1: "News, in whatever form, must be reported with due accuracy and presented with due impartiality." | The tool does not know whether a programme is news; reviewers apply it | Human |
| OFC-7.9 | Material facts and fairness | 7.9: "Before broadcasting a factual programme, including programmes examining past events, broadcasters should take reasonable care to satisfy themselves that: … material facts have not been presented, disregarded or omitted in a way that is unfair to an individual or organisation" | Omissions can't be detected automatically | Human |

**What counts as a source** (product owner, 2026-12-25: a regional fact has to rest on regional sites). Any website, except Wikipedia and its copies, social media, forums and self-published pages (`factcheck.BARRED_DOMAINS`), which never support a fact. At most one tabloid newspaper counts towards the three (`factcheck.TABLOIDS`). A contradiction from a site that is not trusted does not make a fact disputed, but the reviewer is told and a fact that would otherwise be verified goes back to *needs review*. **Limit to know:** sites copy one another, so three agreeing sources are not proof; check the report's count of trusted ones.

**Private people.** A statement about a private person, or one that names them, is not a fact to search: the model is told to set it aside. As a second guard, a claim holding the first and last name of a contributor (from the release forms or the names list) is never searched; it is listed for the production to confirm. The guard does not recognise a first name or surname on its own.

**Trusted sources** (`factcheck.DEFAULT_SOURCES`) are a starting list: official and primary bodies, heritage
bodies, museums, universities (any `ac.uk` or `edu` address, each institution counting once), the Cotswolds National
Landscape, the Rare Breeds Survival Trust, the BBC, Britannica, The Times, The Guardian, The Telegraph, The
Independent and the Financial Times. **Each customer should replace it with their own list.**
Independence is counted by **organisation**: `www.nhs.uk` and `digital.nhs.uk` are one
source, and a site not on the list counts once however many addresses it has (its registered
domain, from the [Public Suffix List](https://publicsuffix.org)). Only HTTPS addresses count,
and look-alikes such as `evilons.gov.uk` or `ons.gov.uk.example.com` are never taken for the
trusted body.

Limits: what counts as check-worthy is decided by the claim-extraction model, and a source's
stance is read by a model and must be confirmed by the reviewer before relying on a
"verified" result.

## Release document fields for minors

| Field | Values | Used by |
|---|---|---|
| `is_minor` | yes / no | CHD-01, CHD-03 |
| `age` | whole years | HSE-01 (under 18; an adult age resolves a doubtful estimate), CHD-01 band shown |
| `consent_by` | e.g. parent, guardian, head teacher (9.4.3), local authority (9.4.4) | CHD-03 |
| `identification_allowed` | full / first_name / none | CHD-04 |

## Thresholds

The guidelines set **no numeric limits**. The figures below are Release Me
review-triage defaults (`rules.Thresholds`), chosen to surface items for a
human. They are not compliance limits. Tune them with the customer's compliance team.

| Threshold | Default | Rule |
|---|---|---|
| Close-up frame share | 10 % | BRD-02 |
| Lingering | 5 s continuous | BRD-03 |
| Recurrence, brand or business name | 2 camera shots | BRD-06, HSE-05 |
| Recurrence, picture | 3 camera shots | BRD-06 |
| Verbal/visual overlap window | 1 s | BRD-05 |
| Series spread | 3 episodes | BRD-07 |
| Same-day programmes | 2 | BRD-08 |
| Incidental face size | under 5 % of frame | HSE-02 |
| Incidental screen time | 5 s total | HSE-02 |

## Known limitations (v0.4)

* **Analysers are mocked** except local face detection. No age-estimation model
  yet, so real faces are banded *unknown* and flagged (fail-safe). This also means
  no public-figure lookups happen on real footage until an age model is added.
* Screen time is measured from sampled frames: at least one every 10 s after dedupe,
  every 2 s before. Short appearances between samples can be under-counted. Dense
  tracking for prominence is planned.
* Blur list positions are the union of the boxes sampled within each appearance, so a
  moving subject may need a wider blur than listed; a row with no sampled position says
  "check whole frame". Timecode is non-drop-frame, counted from 00:00:00:00, and only for
  integer frame rates (25 fps in the UK); offset it by the programme's start timecode.
  29.97 fps material gets seconds only.
* Series totals need the series name and transmission date on upload, and only count
  completed jobs on this deployment. Repeats and marketing (15.4.2) are outside the tool's view.
