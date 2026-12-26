# Release Me: cost to run the service

Prepared 25 December 2026. Prices are list prices before VAT and before any discount unless stated. US dollars are
converted at **£0.78 to $1** (25 December 2026, §7). Prices change: check them again before committing to anything.
Per-programme Google AI costs are detailed in [COSTS.md](COSTS.md).

## 1. Recommendation

One server holding the website, the database, the files and the scans, which is what the code does today. No separate
web hosting is needed. It does not have to be a Google server: Google is still used for the analysis, and only that
is paid per programme.

**For speed, rent an OVHcloud RISE-M dedicated server in the UK**, about **£119 a month** plus **£112** to set up.

| Per month | Cost |
|---|---|
| OVHcloud RISE-M: Ryzen 9 9900X, 12 real cores, 64 GB, 2 x 512 GB disks, not shared with anyone | £112 |
| Domain (`.tv`, spread over the year) | about £3 |
| ICO data protection fee (spread over the year) | about £4 |
| **Total** | **about £119** |

Before ordering:

* **It has not been timed.** The speed figures in §3 are estimates.
* Check at checkout that London is offered for this model, and the price: a search of OVHcloud's main price page
  returned £85.99, its order list shows £111.99, and the higher figure is budgeted here.
* The program needs changes to make full use of 12 cores (§3).

Cheaper choices: **RISE-3** (Ryzen 9 5900X, 12 older cores) at £81.99 a month, or a **VPS-4** (8 shared cores, 24 GB,
200 GB) at £17 to £21 a month for a trial (£17.34 is the "from" price). Off Google's own servers, the European AI and
fact checking need a Google key file on whichever server is used.

**Where the material is held.** OVHcloud is a French company with data centres in several countries; the location is
chosen when ordering, so choose the UK one (Erith, London). Its contract says it will not move that location without
approval, but that it and its subcontractors may work on content remotely, as needed for the service, security and
maintenance. The VPS's automatic backups stay in the same data centre; whichever server is rented, keep a second copy
of the database and forms in Google's London storage (pennies a month). Analysis is done by Google in the **EU**, not the UK, wherever the server
is: Google offers no UK address for text reading or the AI model ([GOOGLE.md](GOOGLE.md)).

### Alternative: a Google server in London

| Per month | Pilot | Launch | Launch, 1-year commitment |
|---|---|---|---|
| Server | c4-standard-4 (4 vCPU, 15 GB): £128 | c4-standard-8 (8 vCPU, 30 GB): £257 | £162 |
| Disk | 200 GB: £19 | 500 GB: £47 | £47 |
| Public address | £3 | £3 | £3 |
| Backups (database and forms) | £2 | £2 | £2 |
| Domain | £4 | £4 | £4 |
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

**7 programmes a month** cover the recommended server's costs (2 on the VPS-4). On the Google server: about 10
(Pilot) or 19 (Launch).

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

**What more cores buy** (measured 26 December 2026, first 5 minutes of the same programme):

| Step, seconds | 1 core | 2 cores | 4 cores |
|---|---|---|---|
| Sampling pictures | 12 | 11 | 7 |
| Review copy | 50 | 38 | 26 |
| Faces | 30 | 21 | 14 |
| Logo search | 42 | 28 | 15 |

The badge step used about 4 cores in every run (its engine ignores the limit set for the test), so its scaling is not
measured. The steps run one after another. Three changes would use a bigger machine, none of them made yet:

1. Run several programmes at once. This matters most for batches.
2. Let the logo search use every core: it stops at 4.
3. Make the review copy alongside the analysis. On 4 cores this saved only 5 seconds in 106.

Estimate for RISE-M, unchanged program: the 12 minutes of on-server work for a 44-minute programme falls to about 5.
Google's part does not get faster. With the changes, 50 programmes would take roughly 4 to 6 hours instead of 12 to 20.

**Load test, 26 December 2026** (same 4-CPU machine, website on the same machine): 10 one-minute, 215 MB programmes
sent by 5 uploaders at once. All 10 were accepted and completed, one after another, in 170 seconds. No page request
failed; while scanning, pages took 6 ms typically and 18 ms at worst, and during the uploads 329 ms at worst. The web
process peaked at 1.4 GB. Not covered: real internet upload speeds, separate company accounts, Google's steps and the
logo, badge and animal searches.

What would fail first under a heavy load:

* **Disk.** Nothing checks the free space. Fifty waiting 4 GB programmes would fill a 200 GB disk, and uploads, scans
  and saving would then fail. An upload is briefly held twice while it is received.
* **Waiting time.** Strict first come, first served: one company's large batch holds up everyone behind it, and nobody
  is told their place in the queue or sent a message when their report is ready.
* **Dropped uploads** start again from the beginning.

* **Today the site runs one scan at a time.** That is about 3 programmes an hour. Ten arriving together means the
  last waits about 3 hours.
* **More than one at once** needs a code change. CPU is the limit, not memory.
* **Beyond that**: a bigger server, or extra worker servers switched on only while there is work. Workers need a
  queue, a shared database and cloud file storage, none of which is built.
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
* Disk is shared by waiting uploads (up to 16 GB each) and kept programmes. 200 GB holds about 5 waiting uploads
  and 200 kept programmes.

## 5. One-off and yearly costs

| Item | Cost |
|---|---|
| RISE-M set-up fee (once) | £111.99 |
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

* The trial credit pays for the scans: at £3 to £4.50 each, about 40 programmes. It must be used within 90 days of
  sign-up: the console showed **£195 left, ending 20 March 2027**.
* Upgrade to a paid account before any customer uploads anything (customer programmes are confidential). Unused
  credit is kept after upgrading, until it ends.
* While on the trial, quota increases cannot be requested.

## 7. Sources (read 25 December 2026)

| Figure | Sources |
|---|---|
| OVHcloud VPS-4 (UK) | https://www.ovhcloud.com/en-gb/vps/vps-uk/ and https://trackvps.com/ovh-vps |
| OVHcloud dedicated RISE-M and RISE-3 | https://eco.ovhcloud.com/en-gb/ (order list) and, for London, https://www.ovhcloud.com/en-gb/bare-metal/rise/ |
| OVHcloud location and backups | Data processing agreement (UK) https://storage.gra.cloud.ovh.net/v1/AUTH_325716a587c64897acbef9a4a4726e38/contracts/7765b07-OVH_Data_Protection_Agreement-GB-6.0.pdf and https://www.ovhcloud.com/en-gb/vps/options/ |
| ICO free tools | https://ico.org.uk/about-the-ico/media-centre/news-and-blogs/2024/08/we-launch-new-tool-to-generate-privacy-notices and https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/accountability-and-governance/guide-to-accountability-and-governance/data-protection-impact-assessments |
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
