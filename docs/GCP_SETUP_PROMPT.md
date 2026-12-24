# Prompt: set up the Google Cloud project for Release Me

Paste everything below the line into your AI agent. It needs a terminal signed in to **your** Google
account (Google Cloud Shell is simplest). Command shapes were checked against the built-in reference of
`gcloud` 570.0.0 (`gcloud <command> --help`); Google's online documentation could not be reached when this
was written, so the prompt tells the agent to confirm each command with `--help` before running it.

---

## Your task

Set up a new Google Cloud project for a product called **Release Me**, in my Google account. Work through
the steps in order. Stop and ask me wherever the prompt says **ASK ME**. Do not skip ahead.

### What Release Me is (so you can make sensible decisions)

Release Me is a paid web service for the media industry, mainly factual TV. A production uploads a finished
programme (up to 3 hours) plus its contributor release forms. The service analyses the programme and produces
a clearance report: every identifiable person (matched to release forms), logo and brand, piece of artwork or
archive footage, location, and piece of music, plus a check of facts stated on screen or in speech. A human
reviewer signs the report off.

The programmes are **confidential, unbroadcast material that belongs to our customers**. That drives two rules:

1. Only paid, business-terms Google services may be used, because I need customer data to stay out of model
   training. I believe Google's paid terms provide that, but **step 5 must prove it from Google's own pages**
   before we rely on it. Do **not** use free-tier keys, Google AI Studio keys, or any consumer product for
   this project.
2. Children's faces never leave our own servers. Face detection and matching run locally, not in Google. So
   never use any Google face or celebrity recognition feature (for example Vision's face detection). The
   Vision API itself is needed for logos and text, so it will be enabled, but those features must not be called.

Google will be used for exactly three things:

| Need | Google service | API service name (confirm before enabling) |
|---|---|---|
| Logos, on-screen text, landmarks, web matching of artwork and archive | Cloud Vision API | `vision.googleapis.com` |
| Speech to text for the programme's audio | Cloud Speech-to-Text API | `speech.googleapis.com` |
| Fact checking with web search | Vertex AI (Gemini) | `aiplatform.googleapis.com` |

Cost matters: each programme has a hard cost budget, so I want a billing alert in place before anything runs.

### Rules for you

- Work only inside the **new** project you create. Do not create, change or delete anything in any other project.
- **Never print or paste any secret** (API key strings, service-account keys, tokens) into this conversation. If
  a step produces one, tell me the exact command to run myself to reveal it.
- Before running any command, confirm its flags with `gcloud <command> --help`. If they differ from what is written
  below, use the help and tell me.
- Do not enable any API that is not listed. Do not grant Owner or Editor to anything. Do not request quota increases.
- Do not link billing, create the budget, or run any billable test until I have confirmed at the matching **ASK ME**.
- If a command fails, stop, show me the error (with secrets removed) and what you propose. Do not retry blindly.

### Steps

**0. Check who you are acting as.**
Run `gcloud auth list` and `gcloud config list`. Tell me which Google account is active. If none, tell me how to
sign in and stop. Then run `gcloud billing accounts list` and show me the accounts.

**ASK ME:** (a) which billing account to use, (b) the monthly budget amount, which must be in that billing
account's currency (I think in pounds, so about 50), (c) which region I want for Vertex AI. Productions are UK-based,
so offer a London or EU region if Vertex AI supports one for the model we will use. Check, do not assume.

**1. Create the project.**
Project IDs are globally unique, so use `release-me-` plus a short random suffix. Name it "Release Me".
`gcloud projects create PROJECT_ID --name="Release Me"` (add `--set-as-default`). Do not attach it to an
organisation or folder unless I tell you to. Print the project ID and project number.

**2. Link billing.**
**ASK ME to confirm** the billing account again, then run
`gcloud billing projects link PROJECT_ID --billing-account=ACCOUNT_ID`. Verify with
`gcloud billing projects describe PROJECT_ID` that billing is enabled.

**3. Create a budget with alerts (this alerts, it does not cap spending, so say so to me).**
Enable `billingbudgets.googleapis.com` if needed, then run
`gcloud billing budgets create --billing-account=ACCOUNT_ID --display-name="Release Me" --budget-amount=AMOUNT`
followed by the currency code, with `--filter-projects=projects/PROJECT_NUMBER` and the threshold rules
`--threshold-rule=percent=0.5`, `percent=0.9`, `percent=1.0`, and `percent=1.0,basis=forecasted-spend`.
The flag formats are in `gcloud billing budgets create --help`. Tell me who will be emailed.
If the billing account is on the Google Cloud free trial, trial credits can hide real usage from a budget
that counts spend after credits, so no alert would fire while credits last. Read the
`--credit-types-treatment` section of the `--help` and set it so the budget tracks spend **before** credits,
then tell me which value you chose and why.

**4. Enable the APIs.**
First check each service name exists: `gcloud services list --available --filter="name:vision.googleapis.com"`
(and likewise for the others). Then run `gcloud services enable` for exactly:
`vision.googleapis.com`, `speech.googleapis.com`, `aiplatform.googleapis.com`, `apikeys.googleapis.com`.
Verify with `gcloud services list --enabled`.

**5. Prove the data-use terms.**
For each of Cloud Vision, Cloud Speech-to-Text and Vertex AI (Gemini), find Google's own official statement of
whether customer data is used to train models, and whether the service logs or retains submitted content by
default. Give me, for each service: the statement quoted briefly, and the URL. Use at least **two independent
official Google pages** per claim (for example the service's data-governance page and the Cloud-wide terms or
data-processing terms). If two sources are not available for a claim, say so plainly. Do not summarise from memory.
If any service retains submitted content by default, tell me how to turn that off.

**6. Create credentials with least privilege.**
a. An **API key** for Vision and Speech-to-Text only:
`gcloud services api-keys create --display-name="release-me-vision-speech" --api-target=service=vision.googleapis.com`
with a second `--api-target` for `speech.googleapis.com` (confirm in `--help` how to give two targets).
Do not print the key string. Tell me the key's name and the command I run myself to reveal it:
`gcloud services api-keys get-key-string KEY_NAME`.
b. A **service account** for the Vertex AI fact-checking calls:
`gcloud iam service-accounts create release-me-analyser --display-name="Release Me analyser"`, then grant it
only `roles/aiplatform.user` on this project with `gcloud projects add-iam-policy-binding`. A service account is the standard
least-privilege way for a server to call Vertex AI; if you know a reason to prefer another method, tell me
rather than switching. **Do not create or download a key file for it.** Our production server will use the
service account attached to it.

**Data location.** Customer material must stay in the EU wherever Google offers it (`docs/GOOGLE.md`, "Where
material is processed"). Any key that only works on Google's global address is for testing without customer
material.

**7. Smoke test, cheaply.**
**ASK ME to confirm** before this billable step. Using the API key (read it into a shell variable without
echoing it), make one Vision `images:annotate` request with `LOGO_DETECTION` on a public sample image, and one
Speech-to-Text `speech:recognize` request on a public audio sample of a few seconds. Report only whether each
succeeded, plus HTTP status. Do not test Vertex AI yet.

**8. Report back.**
Give me a table with: project ID and number; billing account linked (yes/no); budget name, amount, thresholds and
recipients; the APIs enabled; the API key's name and its restrictions; the service account's email and roles; the
region chosen; the data-use findings with their URLs (step 5); the smoke-test results; and anything you skipped
or that failed. **No secrets in the report.**

Finish by telling me the one thing I should do next: enter the API key through the secure credential form in my
Release Me coding session.
