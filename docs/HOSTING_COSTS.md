# Release Me: cost to run the service

Revised 26 December 2026. Prices are list prices before VAT and before any discount unless stated. US dollars are
converted at **£0.78 to $1** (25 December 2026, §7). Prices change: check them again before committing to anything.
Per-programme Google AI costs are detailed in [COSTS.md](COSTS.md).

## 1. The plan

* A website on Google Cloud Run in London that **sleeps when nobody is using it**.
* Each paid scan gets **a computer of its own** from Google (a Cloud Run job) in London, which switches off when it
  has finished. Customers do not wait behind one another, and there is no server to look after.
* Files are kept in Google's London storage. The AI analysis is done in Google's **EU** data centres: Google offers no
  UK address for text reading or the AI model ([GOOGLE.md](GOOGLE.md)).

| Per month, with no customers | Cost |
|---|---|
| Website (Cloud Run): paid only while answering. A timer calls it every minute, about 44,000 short calls a month, inside the free allowance | £0 |
| Web address service (Firebase Hosting): free up to 360 MB sent a day, then $0.15 a GB | £0 at first |
| Database (Firestore): free up to 1 GB and tens of thousands of reads and writes a day | £0 at first |
| Timer (3 free), secrets (6 free) | £0 |
| Stored copies of the program (about 2.6 GB a version, two kept) | under 50p |
| Reports, release forms, database backups | under £1 |
| Domain (`.tv`, spread over the year) | about £3 |
| ICO data protection fee (spread over the year) | about £4 |
| **Total** | **about £8** |

**Not built yet:** card payments, spending limits, email, and a timed run on Google. Until payments exist, only named
testers can use the live site, and their scans are at your cost.

## 2. Cost of one 45-minute programme

| Item | Standard | With fact checking |
|---|---|---|
| Customer pays (50p or 75p a minute) | £22.50 | £33.75 |
| Google AI (pictures, text, speech) | £3 to £4.50 | £3 to £4.50 |
| Fact checking (a fact-heavy programme) | none | about £4 |
| Its computer (8 vCPU, 32 GiB, 25 minutes) | £0.30 | £0.30 |
| Card fee (1.5% + 20p, standard UK card) | £0.54 | £0.71 |
| Storage and downloads | under 10p | under 10p |
| **Left to pay the monthly costs** | **about £17** | **about £24** |

**One programme a month** covers the monthly costs. The computer is paid by the second: about 70p if a programme took a
full hour, and about 25p if 16 GiB proves enough (the most seen in use is 3.2 GB). Google's free monthly allowance
covers roughly the first 8 programmes' computers. Nothing is paid while no scan is running.

The Google AI range is £2.90 to £3.30 measured with Cloud Vision on four programmes, plus about £1.15 (estimated from
only 10 real frames) where the European AI model looks at the pictures. Fact checking is an estimate. Music
identification is not included: no supplier has been chosen.

**Cloud Vision's logo, landmark and picture checks are not offered in Europe.** The product owner chose on
26 December 2026 to use them anyway (`RELEASE_ME_GOOGLE_WORLDWIDE=on`), so still pictures may be processed outside
Europe ([DATA_FLOWS.md](DATA_FLOWS.md)).

**Keeping spending in hand:** nothing is scanned before payment (built, but payment itself is still a stand-in);
`RELEASE_ME_SCANS_AT_ONCE` limits the computers running together (built); a daily limit on free tests (not built);
a budget alert in Google, which warns but does not stop spending.

## 3. Speed and capacity

Measured on a 4-CPU, 16 GB cloud machine (Intel Xeon 2.3 GHz), one 44-minute 720p programme, on-server steps only:

| Step | Minutes |
|---|---|
| Sampling pictures and taking out the sound | 1.0 |
| Review copy | 3.3 |
| Faces, grouping and ages | 1.8 |
| Badges and animals | 1.9 |
| Logo search | 4.4 |
| **Total** | **12.4** |

Peak memory 3.2 GB. Kept at the time: 345 MB (pictures 174, review copy 90, sound 81; the sound is now deleted). Earlier live scans of 43 to 59
minute programmes, with the face results reused, took 6 to 10 minutes including Google.

From those two measurements, **allow 15 to 25 minutes for a 45-minute programme** (estimate: a cold, complete run has
not been timed on the server type above). A 1080p 50 Mbps file added about 6 seconds per programme minute to the
two steps that read the whole file (2-minute H.264 test file).

**What more cores buy** (measured 26 December 2026, first 5 minutes of the same programme):

| Step, seconds | 1 core | 2 cores | 4 cores |
|---|---|---|---|
| Sampling pictures | 12 | 11 | 7 |
| Review copy | 50 | 38 | 26 |
| Faces | 30 | 21 | 14 |
| Logo search | 42 | 28 | 15 |

The badge step used about 4 cores in every run (its engine ignores the limit set for the test), so its scaling is not
measured.

A computer from Google has 8 virtual cores, weaker than real ones. **Estimate:** about 8 minutes for the on-server
steps of a 44-minute programme, within the 15 to 25 minutes above. Not measured.

## 4. Storage and retention

* The uploaded programme is deleted as soon as its scan finishes (existing setting, on by default).
* What stays per programme is about 0.27 GB (0.5 GB used for planning). 100 programmes a month kept for 3 months is
  about 150 GB.
* The review copy and pictures are deleted 1 to 3 days after the scan, so real storage will be far below the planning
  figure above, which assumed everything was kept for 3 months. The report stays until the episode is deleted.
* The separate sound file (81 MB per programme) is deleted with the upload.
* The upload limit is 16 GB (17.2 billion bytes). A 45-minute 50 Mbps master is about 18 GB and would be refused:
  ask for a viewing copy (8 Mbps or more, about 3 to 5 GB), or raise the limit once uploads can resume.

## 5. One-off and yearly costs

| Item | Cost |
|---|---|
| Domain `releaseme.tv` | £30 to £50 a year at ordinary rates; a registry "premium" name can cost much more |
| ICO data protection fee | £52 a year (£47 by direct debit) for a small organisation |
| Privacy notice and data protection assessment, to start | free: ICO's notice generator and assessment template |
| Solicitor: terms of service and privacy notice (when income allows) | about £1,700 to £2,300 plus VAT |
| Professional indemnity and cyber insurance | roughly £500 to £1,300 a year: get quotes |
| Website certificate | free (Let's Encrypt) |

The solicitor and insurance figures come from firms' advertised prices, not quotes for this business. The ICO tools
do not write the contract a customer needs for handing over personal data, and face matching is sensitive: expect a
customer to ask for both.

## 6. Google trial credit

* The trial credit pays for Cloud Vision and speech, not for the AI model, which needs a paid billing account
  ([GOOGLE.md](GOOGLE.md)). It must be used within 90 days of sign-up: the console showed **£195 left, ending
  20 March 2027**.
* Upgrade to a paid account before any customer uploads anything (customer programmes are confidential). Unused
  credit is kept after upgrading, until it ends.
* While on the trial, quota increases cannot be requested.

## 7. Sources (read 25 and 26 December 2026)

| Figure | Sources |
|---|---|
| ICO free tools | https://ico.org.uk/about-the-ico/media-centre/news-and-blogs/2024/08/we-launch-new-tool-to-generate-privacy-notices and https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/accountability-and-governance/guide-to-accountability-and-governance/data-protection-impact-assessments |
| Cloud Storage standard $0.023 per GB a month (London) | https://cloud.google.com/storage/pricing |
| Card fees | https://stripe.com/gb/pricing |
| Exchange rate | https://www.forbes.com/advisor/money-transfer/currency-converter/usd-gbp/ and https://www.exchangerates.org.uk/USD-GBP-exchange-rate-history.html |
| `.tv` domain | https://www.gandi.net/en-GB/domain/tld/tv, https://www.ovhcloud.com/en-gb/domains/tld/tv/, https://www.365i.co.uk/domains/tv/ |
| ICO fee | https://ico.org.uk/fee-guide and https://gov.uk/government/consultations/data-protection-fee-regime-proposed-changes/outcome/data-protection-fee-regime-government-response |
| Solicitor | https://caesar.co.uk/saas-and-technology-contracts/ and https://legalvision.co.uk/services/data-privacy-it-lawyers/ |
| Insurance | https://www.simplybusiness.co.uk/business-insurance/software-company-insurance/ and https://getindemnity.co.uk/cyber-insurance/cost |
| Business email £5.90 to £7 a user a month | https://workspace.google.com/intl/en_uk/pricing/ |
| Google trial rules | https://docs.cloud.google.com/free/docs/free-cloud-features |
| Cloud Run job prices, London (Tier 2: $0.0000216 per vCPU-second, $0.0000024 per GiB-second), one-minute minimum, free allowance | https://cloud.google.com/run/pricing and https://exodus.elim.io/blog/choosing-a-cloud-run-region |
| Cloud Run job limits (8 vCPU, 32 GiB, 7 days), files held in memory, retries | https://docs.cloud.google.com/run/docs/configuring/jobs/cpu , .../jobs/memory-limits , .../task-timeout , https://docs.cloud.google.com/run/docs/container-contract |
| Firebase Hosting free data and price | https://firebase.google.com/pricing and https://firebase.google.com/docs/hosting/usage-quotas-pricing |
| Firestore free daily allowance | https://cloud.google.com/firestore/pricing and https://firebase.google.com/pricing |
| Cloud Scheduler, Secret Manager, Artifact Registry free allowances | https://cloud.google.com/scheduler/pricing, https://cloud.google.com/secret-manager/pricing, https://cloud.google.com/artifact-registry/pricing |
| Spending alerts do not cap spending | https://docs.cloud.google.com/billing/docs/how-to/budgets |

Not confirmed: how fast Google's cores are compared with the machine that was timed, and the London price of the
server's disk (the balanced-disk rate is used). Time one programme on Google before promising turnaround.
