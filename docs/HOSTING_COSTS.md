# Release Me: cost to run the service

Prepared 25 December 2026. Server prices are Google Cloud list prices for London (`europe-west2`), before VAT and
before any discount unless stated. US dollars are converted at **£0.78 to $1** (25 December 2026, §7). Prices change:
check them again before committing to anything. Per-programme Google AI costs are detailed in [COSTS.md](COSTS.md).

## 1. Recommendation

One London server holding the website, the database, the files and the scans, which is what the code does today.
No separate web hosting is needed. Start at the "Launch" size; a smaller server is enough for a trial with a few
friendly customers, and changing size needs only a restart.

| Per month | Pilot | Launch | Launch, 1-year commitment |
|---|---|---|---|
| Server | c4-standard-4 (4 vCPU, 15 GB): £128 | c4-standard-8 (8 vCPU, 30 GB): £257 | £162 |
| Disk | 200 GB: £19 | 500 GB: £47 | £47 |
| Public address | £3 | £3 | £3 |
| Backups (database and forms) | £2 | £2 | £2 |
| Domain (`.tv`, spread over the year) | £4 | £4 | £4 |
| Business email, one user (optional) | £7 | £7 | £7 |
| **Total** | **about £163** | **about £319** | **about £224** |

## 2. Cost of one 45-minute programme

| Item | Standard | With fact checking |
|---|---|---|
| Customer pays (50p or 75p a minute) | £22.50 | £33.75 |
| Google scan (pictures, text, speech) | £3 to £4.50 | £3 to £4.50 |
| Fact checking (a fact-heavy programme) | none | about £4 |
| Card fee (1.5% + 20p, standard UK card) | £0.54 | £0.71 |
| Storage and downloads | under 10p | under 10p |
| **Left to pay the monthly costs** | **about £17** | **about £24** |

At the Launch total, about **19 standard programmes a month** cover the running costs (13 if all buy fact
checking). Pilot: about 10.

The Google range is £2.90 to £3.30 measured with Cloud Vision on four programmes, plus about £1.15 (estimated from
only 10 real frames) where the European AI model looks at the pictures. Fact checking is an estimate. Music
identification is not included: no supplier has been chosen.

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

Peak memory 3.2 GB. Kept afterwards: 345 MB (pictures 174, review copy 90, sound 81). Earlier live scans of 43 to 59
minute programmes, with the face results reused, took 6 to 10 minutes including Google.

From those two measurements, **allow 15 to 25 minutes for a 45-minute programme** (estimate: a cold, complete run has
not been timed on the server type above). A 1080p 50 Mbps file added about 6 seconds per programme minute to the
two steps that read the whole file (2-minute H.264 test file).

* **Today the site runs one scan at a time.** That is about 3 programmes an hour. Ten arriving together means the
  last waits about 3 hours.
* **Two at once** on the 8-CPU server needs a code change. CPU is the limit, not memory.
* **Beyond that**: extra worker servers switched on only while there is work, at about 35p an hour each
  (c4-standard-8), so 10p to 15p a programme. This needs a queue, a shared database and cloud file storage, none of
  which is built.
* No graphics card is needed.

## 4. Storage and retention

* The uploaded programme is deleted as soon as its scan finishes (existing setting, on by default).
* What stays per programme is about 0.35 GB (0.5 GB used for planning). 100 programmes a month kept for 3 months is
  about 150 GB.
* **Automatic deletion after a set time is not built yet.** It is needed before launch.
* The separate sound file (81 MB per programme) is kept although nothing reads it after the scan. It should be
  deleted with the upload.
* The upload limit is 16 GB (17.2 billion bytes). A 45-minute 50 Mbps master is about 18 GB and would be refused:
  ask for a viewing copy (8 Mbps or more, about 3 to 5 GB), or raise the limit once uploads can resume.
* Disk is shared by waiting uploads (up to 16 GB each) and kept programmes. 500 GB holds about 10 waiting uploads
  and 600 kept programmes.

## 5. One-off and yearly costs

| Item | Cost |
|---|---|
| Domain `releaseme.tv` | £30 to £50 a year at ordinary rates; a registry "premium" name can cost much more |
| ICO data protection fee | £52 a year (£47 by direct debit) for a small organisation |
| Solicitor: terms of service and privacy notice | about £1,700 to £2,300 plus VAT |
| Data protection impact assessment for face matching | no published price: get a quote |
| Professional indemnity and cyber insurance | roughly £500 to £1,300 a year: get quotes |
| Website certificate | free (Let's Encrypt) |

The solicitor and insurance figures come from firms' advertised prices, not quotes for this business.

## 6. Google trial credit

* The trial credit can pay for the server while it lasts. It must be used within 90 days of sign-up: the console
  showed **£195 left, ending 20 March 2027**.
* Upgrade to a paid account before any customer uploads anything (customer programmes are confidential). Unused
  credit is kept after upgrading, until it ends.
* While on the trial, quota increases cannot be requested.

## 7. Sources (read 25 December 2026)

| Figure | Sources |
|---|---|
| London server prices | https://gcloud-compute.com/c4-standard-8.html and https://www.devzero.io/instances/gcp/c4-standard-8 (both $0.451/h); Google's https://cloud.google.com/products/compute/pricing/general-purpose holds the same rate. c4-standard-4: https://gcloud-compute.com/c4-standard-4.html ($0.225/h, half the 8-CPU rate) |
| C4 servers take Hyperdisk only | https://docs.cloud.google.com/compute/docs/general-purpose-machines |
| Disk $0.12 per GB a month (London, balanced disk; used as the planning rate) | https://cloud.google.com/compute/disks-image-pricing and https://gcloud-compute.com/diskpricing.html |
| Cloud Storage standard $0.023 per GB a month (London) | https://cloud.google.com/storage/pricing |
| Public address $0.005 an hour; downloads $0.085 (Standard tier, 200 GB a month free) or $0.12 (Premium) | https://cloud.google.com/vpc/network-pricing |
| Card fees | https://stripe.com/gb/pricing |
| Exchange rate | https://www.forbes.com/advisor/money-transfer/currency-converter/usd-gbp/ and https://www.exchangerates.org.uk/USD-GBP-exchange-rate-history.html |
| `.tv` domain | https://www.gandi.net/en-GB/domain/tld/tv, https://www.ovhcloud.com/en-gb/domains/tld/tv/, https://www.365i.co.uk/domains/tv/ |
| ICO fee | https://ico.org.uk/fee-guide and https://gov.uk/government/consultations/data-protection-fee-regime-proposed-changes/outcome/data-protection-fee-regime-government-response |
| Solicitor | https://caesar.co.uk/saas-and-technology-contracts/ and https://legalvision.co.uk/services/data-privacy-it-lawyers/ |
| Insurance | https://www.simplybusiness.co.uk/business-insurance/software-company-insurance/ and https://getindemnity.co.uk/cyber-insurance/cost |
| Business email £5.90 to £7 a user a month | https://workspace.google.com/intl/en_uk/pricing/ |
| Google trial rules | https://docs.cloud.google.com/free/docs/free-cloud-features |

Not confirmed: the London price of Hyperdisk (the balanced-disk rate is used instead), and how fast a c4 server is
compared with the machine that was timed. Time one programme on the real server before promising turnaround.
