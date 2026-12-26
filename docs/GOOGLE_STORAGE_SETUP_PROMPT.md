# Prompt: create the London storage for Release Me

Paste everything below the line into your AI agent. It needs a terminal signed in to **your** Google account
(Google Cloud Shell is simplest). The commands were checked against `gcloud` 570.0.0 (`gcloud <command> --help`).

---

## Your task

In my existing Google Cloud project `release-me-kmfouz`, create the one storage bucket the Release Me website needs,
and give two service accounts access to it. Nothing else.

The bucket will hold customers' unbroadcast programmes and their reports. The website's legal pages promise that they
are kept in London, are never public, and are really gone when deleted. The website checks this when it starts and
refuses to run against a bucket that does not keep those promises.

### Rules for you

- Work only in `release-me-kmfouz`. Do not create, change or delete anything not listed here.
- Before running any command, confirm its flags with `gcloud <command> --help`. If they differ, stop and tell me.
- Do not print any key or token. Do not create service-account keys: none are needed.
- Do not grant Owner or Editor, and do not grant anything on the project as a whole: only on this bucket.
- If a command fails, stop, show me the error and what you propose. Do not retry blindly.

### Steps

**1. Check.** `gcloud config get-value project` and `gcloud auth list`. Tell me both. Then
`gcloud storage buckets list --project=release-me-kmfouz --format="value(name,location)"` and tell me what exists.

**2. Create the bucket in London.**

```
gcloud storage buckets create gs://release-me-kmfouz-jobs --project=release-me-kmfouz --location=europe-west2 \
  --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=0
```

If the name is taken, **ASK ME** before choosing another.

**3. A safety net for deletion.** The website deletes footage itself. In case it is ever not running, Google should
delete pictures, sound and video 4 days after they were written. Save as `lifecycle.json`:

```json
{"lifecycle": {"rule": [{"action": {"type": "Delete"}, "condition": {"age": 4, "matchesSuffix":
  [".mp4", ".mov", ".mxf", ".mkv", ".avi", ".m4v", ".webm", ".wav", ".jpg", ".jpeg", ".png"]}}]}}
```

then run `gcloud storage buckets update gs://release-me-kmfouz-jobs --lifecycle-file=lifecycle.json`.

**4. The website's own account.**

```
gcloud iam service-accounts create release-me-web --project=release-me-kmfouz --display-name="Release Me website"
```

**5. Access to this bucket only.** The website reads and writes files and reads the bucket's settings; a scan's
computer (which runs as `release-me-analyser`) reads and writes files.

```
gcloud storage buckets add-iam-policy-binding gs://release-me-kmfouz-jobs \
  --member=serviceAccount:release-me-web@release-me-kmfouz.iam.gserviceaccount.com --role=roles/storage.objectUser
gcloud storage buckets add-iam-policy-binding gs://release-me-kmfouz-jobs \
  --member=serviceAccount:release-me-web@release-me-kmfouz.iam.gserviceaccount.com --role=roles/storage.legacyBucketReader
gcloud storage buckets add-iam-policy-binding gs://release-me-kmfouz-jobs \
  --member=serviceAccount:release-me-analyser@release-me-kmfouz.iam.gserviceaccount.com --role=roles/storage.objectUser
```

**6. Prove it.** Run `gcloud storage buckets describe gs://release-me-kmfouz-jobs --raw --format=json` and tell me:
`location` (must be `EUROPE-WEST2`), `softDeletePolicy.retentionDurationSeconds` (must be `0` or absent),
`versioning` (must be absent or off), `retentionPolicy` (must be absent),
`iamConfiguration.publicAccessPrevention` (must be `enforced`), and the `lifecycle` rule. Then run
`gcloud storage buckets get-iam-policy gs://release-me-kmfouz-jobs` and show me who has access.
