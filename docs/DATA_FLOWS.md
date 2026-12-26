# Release Me — what happens to customers' material (notes for the solicitor)

What the service holds, what leaves it, where it goes and what is kept, as the code stands on 27 December 2026.
These are facts about the software and pointers to the law. They are not legal advice, and nobody has reviewed them.

Settings described: `RELEASE_ME_PROVIDER_SET=google`, `RELEASE_ME_GOOGLE_WORLDWIDE=on` (the product owner's choice
on 26 December 2026), and `RELEASE_ME_GOOGLE_AI=eu` for fact checking.

## In short

* A programme, its release forms and photographs of contributors are uploaded by a production company's staff.
* Faces are found, matched to the release photographs and given an estimated age **on our own computers**.
* **Still pictures from the programme are sent to Google's worldwide service, so they may be processed outside the UK
  and the EU.** Adults' faces can be visible in them.
* The soundtrack, on-screen text and release forms are sent to Google's EU addresses.
* The video file is not sent to any of these analysis services.
* No person looks at the material for us. The customer's own staff make every decision.

Hosting is Google Cloud in London. The website and the scan computers are **not set up yet**; the instructions are in
[GOOGLE_WEBSITE_SETUP_PROMPT.md](GOOGLE_WEBSITE_SETUP_PROMPT.md). As set out there:

| Held where (all `europe-west2`) | What |
|---|---|
| Database (Firestore) | Accounts, companies, projects, episodes, the details read from release forms, scan records, who accepted the agreement |
| Jobs bucket | Programmes until scanned, review copies and stills for 1 to 3 days, reports, decisions and sign-offs |
| Paperwork bucket | The release form files and contributors' photographs |
| Database backups | A daily copy of the database, never footage, kept for 7 days |

The jobs bucket (`release-me-kmfouz-jobs`) was created on 26 December 2026, as reported by the owner's setup agent:
soft delete off, no versioning or retention policy, public access prevented. The server checks these again when it
starts. Google's default bindings also let anyone with a role on the whole project reach its files: check who holds one
before adding people to the project.

## What is sent, and where

Numbers are the most per programme.

| What | Google service | Where | Covered before it is sent |
|---|---|---|---|
| Up to 600 still pictures (logos), 300 (places), 240 (pictures on walls) | Cloud Vision | **Worldwide** | Faces of anyone not confirmed adult, and anything that might be a face. **Adults' faces are not covered.** |
| Up to 60 still pictures, to find copies online | Cloud Vision web detection (a reverse image search) | **Worldwide** | **Every face found**, adults included |
| Up to 40 cut-outs of pictures on walls, to find copies online | Cloud Vision web detection | **Worldwide** | A picture is not sent if a face is found in it |
| Still pictures and cut-outs, to read captions, signs, plates, lettering on badges and the broadcast clock | Cloud Vision text reading | EU | Faces of anyone not confirmed adult |
| Release forms and name lists uploaded as a photograph or scan (names, signatures, whatever is written on them). A PDF with typed text is read on our own computers | Cloud Vision text reading | EU | Every face found on the page |
| The whole soundtrack, in pieces of under a minute | Speech-to-Text | EU | Nothing: everything said is sent |
| Only if the customer pays for fact checking: the words spoken and shown | Gemini on Vertex AI | EU | Text only |
| Only with fact checking: single factual statements, to check against published sources | Gemini with Google's web search | See below | Statements the model marks as about a private person are not searched |

For fact checking, Google's
[web search page](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/grounding/web-grounding-enterprise) says
the search used keeps no customer data. We found no statement of where the search itself runs.

**Never sent to any analysis service:** the video file, contributors' release photographs, face measurements and age
estimates. No music service is connected.

**Limits of the covering.** It is done by software and can miss a face, for example one turned away, very small or
partly hidden. Every report says so.

## What Google says it does with it

* Cloud Vision, for requests answered at once (as ours are): pictures are "processed in memory and not persisted to
  disk"; some information about each request, such as its time and size, is logged for a while; content is not used to
  train its features ([data usage](https://docs.cloud.google.com/vision/docs/data-usage)).
* Speech-to-Text does not log audio or transcripts unless the customer joins its data logging programme, which we have
  not ([data logging](https://docs.cloud.google.com/speech-to-text/docs/v1/data-logging)).
* Google will not use customer data to train AI models without permission
  ([service terms](https://cloud.google.com/terms/service-terms), "Training Restriction").
* Google's [Cloud Data Processing Addendum](https://cloud.google.com/terms/data-processing-addendum), section 10.1:
  subject to the location promises in the service terms, customer data "may be processed in any country where Google
  or its Subprocessors maintain facilities". Its appendices hold the transfer terms.

## What we keep, and for how long

| Item | Kept until |
|---|---|
| Uploaded video and extracted soundtrack | Deleted as soon as the scan finishes or fails |
| Smaller review copy of the video, and still pictures | **1, 2 or 3 days after the scan**, as the project is set (3 unless changed). Sooner if the customer deletes the episode. A failed scan is removed at once |
| An upload that is never started | Removed after 24 hours |
| The written report, decisions and sign-offs | The customer deletes the episode |
| Release forms and contributors' photographs | The customer deletes them, or the episode |
| Accounts | No automatic deletion |
| Database backups | 7 days, so a deleted record can remain in one that long |

The written report names people and describes what was seen and said, so it is still personal data after the video
and pictures have gone. A file is deleted when the website next checks, every 10 minutes while it runs, and is not
shown from the moment it is due. On Google's storage, soft delete must be switched off (README), or a deleted file can
still be recovered for 7 days.

**Not built:** automatic deletion of reports, accounts or release forms; a way for a member of the public to ask for
their data; and deleting the report of a one-off scan started without an episode (possible only through the
programming interface, not the website).

## Questions to put to the solicitor

1. **Face matching.** Matching faces to release photographs processes biometric data to identify people, which the
   UK GDPR treats as special category data
   ([Article 4(14)](https://www.legislation.gov.uk/eur/2016/679/article/4),
   [Article 9](https://www.legislation.gov.uk/eur/2016/679/article/9)). What condition do we rely on, and what must
   release forms now say?
2. **Impact assessment.** Do we need one before launch
   ([Article 35](https://www.legislation.gov.uk/eur/2016/679/article/35))? Children may appear in programmes.
3. **Roles and contracts.** We expect to be the production company's processor and Google to be our sub-processor.
   Please confirm, and draft the contract with customers
   ([Article 28](https://www.legislation.gov.uk/eur/2016/679/article/28)), including their agreement to Google.
4. **Sending pictures abroad.** Does Google's addendum cover the transfer of still pictures outside the UK
   ([Article 44A](https://www.legislation.gov.uk/eur/2016/679/article/44A))? Is anything else needed from us?
5. **Words for customers and contributors.** Draft Terms of Service, Data Processing Agreement, Privacy Notice and
   legal statement are on the website at `/legal` and need checking line by line: in particular the liability cap (the
   greater of 12 months' fees and £100), business customers only, English law, refunds for failed scans, 14 days' notice
   of a new supplier and no fixed time limit for reporting a breach. Should release forms mention AI analysis and
   processing outside the UK? Does selling to EU companies require an EU representative (Article 27 of the EU GDPR)?
6. **Retention.** The video and pictures go within 3 days. How long may we keep the written report, the sign-offs and
   the release forms before deleting them ourselves?
7. **Registration.** Confirm the data protection fee to the Information Commissioner's Office.

## What the service already tells people

* Every report made with these settings: "Logos, places, published images and pictures are checked on Google's global
  service, which may process those frames outside Europe. Speech and text are processed in Europe."
* Every report also says how many pictures had faces covered, and that the software can miss one.
* The front page, under "Your programme stays yours", says that still pictures may be processed outside Europe and
  that faces found are covered before an online search for copies.
