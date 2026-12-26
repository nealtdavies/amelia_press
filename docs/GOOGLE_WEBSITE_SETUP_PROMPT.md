# Prompt: put the Release Me website on Google

Paste everything below the line into your AI agent, working in **Google Cloud Shell** for your account. Do the two
things in "Before you start" first. Command options were checked against the built-in reference of `gcloud` 570.0.0
and Google's documentation on 27 December 2026. Nothing here has been run against your project yet.

**Before you start (you, not the agent)**

1. On GitHub, open the branch `claude/beautiful-brown-l15xld` of your repository, then **Code → Download ZIP**.
2. In Cloud Shell, use the **⋮ menu → Upload** and choose that ZIP file.

---

## Your task

Put the Release Me website live in my existing Google Cloud project **`release-me-kmfouz`**, in London
(`europe-west2`). The code is the ZIP file I uploaded to Cloud Shell. The storage bucket
`gs://release-me-kmfouz-jobs` and the service accounts `release-me-web` and `release-me-analyser` already exist.

### Rules for you

- Work only in `release-me-kmfouz`. Do not create, change or delete anything in any other project.
- **Never print or paste any secret** into this conversation. The commands below move secrets without showing them.
- Before running a command, confirm its options with `--help`. If they differ from what is written here, stop and
  tell me.
- Grant only the roles listed. Never grant Owner or Editor. Do not request quota increases.
- If a command fails, stop, show me the error (without secrets) and what you propose. Do not retry blindly.
- Do not edit the program. The only files you change are `deploy/web.env.yaml` (the `ASK-ME` values).

### 0. Check and ask

Run `gcloud config set project release-me-kmfouz`, then `gcloud auth list`. Unzip the upload into a new folder and
`cd` into the folder that holds `Dockerfile`. Run every later command from there.

**ASK ME:** (a) the Google email address or addresses that may use the site while card payments do not exist,
separated by commas; (b) the name, postal address and contact email of whoever runs the website. Tell me that (b) is
**shown publicly** on the legal pages. Put the answers into `deploy/web.env.yaml`.

### 1. Turn on the services

Check each name with `gcloud services list --available`, then:

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  firestore.googleapis.com cloudscheduler.googleapis.com secretmanager.googleapis.com \
  firebase.googleapis.com firebasehosting.googleapis.com
```

### 2. The database, in London, with daily backups kept for 7 days

```bash
gcloud firestore databases create --location=europe-west2 --type=firestore-native --delete-protection
gcloud firestore backups schedules create --database='(default)' --recurrence=daily --retention=7d
```

### 3. A second bucket, for release forms and review decisions

It must **not** have the jobs bucket's delete-after-4-days rule.

```bash
gcloud storage buckets create gs://release-me-kmfouz-paperwork --location=europe-west2 \
  --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=0
gcloud storage buckets add-iam-policy-binding gs://release-me-kmfouz-paperwork \
  --member=serviceAccount:release-me-web@release-me-kmfouz.iam.gserviceaccount.com --role=roles/storage.objectUser
```

### 4. Two more service accounts, and project roles

```bash
gcloud iam service-accounts create release-me-scheduler --display-name="Release Me timer"
gcloud iam service-accounts create release-me-build --display-name="Release Me builder"
gcloud projects add-iam-policy-binding release-me-kmfouz --condition=None \
  --member=serviceAccount:release-me-web@release-me-kmfouz.iam.gserviceaccount.com --role=roles/datastore.user
gcloud projects add-iam-policy-binding release-me-kmfouz --condition=None \
  --member=serviceAccount:release-me-build@release-me-kmfouz.iam.gserviceaccount.com \
  --role=roles/cloudbuild.builds.builder
```

Confirm that `release-me-analyser` still has `roles/aiplatform.user` on the project.

### 5. Secrets, kept in London

A **new** API key for this website, limited to two services. The `create` output contains the key, so it is thrown
away; the key then goes straight into Secret Manager without being shown.

```bash
gcloud services api-keys create --display-name=release-me-live \
  --api-target=service=vision.googleapis.com --api-target=service=speech.googleapis.com >/dev/null 2>&1
KEY_NAME=$(gcloud services api-keys list --filter="displayName=release-me-live" --format="value(name)")
gcloud services api-keys get-key-string "$KEY_NAME" --format="value(keyString)" | tr -d '\n' | \
  gcloud secrets create release-me-google-api-key --data-file=- \
  --replication-policy=user-managed --locations=europe-west2
openssl rand -base64 48 | tr -d '\n' | gcloud secrets create release-me-session-secret --data-file=- \
  --replication-policy=user-managed --locations=europe-west2
```

Check that `KEY_NAME` holds exactly one name before using it. Then give each account only what it needs:

```bash
for SECRET in release-me-google-api-key release-me-session-secret; do
  gcloud secrets add-iam-policy-binding $SECRET --role=roles/secretmanager.secretAccessor \
    --member=serviceAccount:release-me-web@release-me-kmfouz.iam.gserviceaccount.com
done
gcloud secrets add-iam-policy-binding release-me-google-api-key --role=roles/secretmanager.secretAccessor \
  --member=serviceAccount:release-me-analyser@release-me-kmfouz.iam.gserviceaccount.com
```

### 6. Build the program

```bash
gcloud artifacts repositories create release-me --repository-format=docker --location=europe-west2
gcloud artifacts repositories set-cleanup-policies release-me --location=europe-west2 \
  --policy=deploy/cleanup-policy.json
IMAGE=europe-west2-docker.pkg.dev/release-me-kmfouz/release-me/app:v1
gcloud builds submit . --tag=$IMAGE --region=europe-west2 --timeout=30m \
  --service-account=projects/release-me-kmfouz/serviceAccounts/release-me-build@release-me-kmfouz.iam.gserviceaccount.com \
  --default-buckets-behavior=regional-user-owned-bucket
```

### 7. The computer that runs a scan

```bash
gcloud run jobs deploy release-me-scan --image=$IMAGE --region=europe-west2 \
  --service-account=release-me-analyser@release-me-kmfouz.iam.gserviceaccount.com \
  --cpu=8 --memory=32Gi --tasks=1 --max-retries=0 --task-timeout=4h \
  --command=python --args=-m,release_me.worker --env-vars-file=deploy/job.env.yaml \
  --set-secrets=RELEASE_ME_GOOGLE_API_KEY=release-me-google-api-key:latest \
  --add-volume=name=jobs,type=cloud-storage,bucket=release-me-kmfouz-jobs,mount-options="uid=10001;gid=10001;metadata-cache-ttl-secs=0;metadata-cache-negative-ttl-secs=0" \
  --add-volume-mount=volume=jobs,mount-path=/mnt/jobs
for ROLE in roles/run.jobsExecutorWithOverrides roles/run.viewer; do
  gcloud run jobs add-iam-policy-binding release-me-scan --region=europe-west2 --role=$ROLE \
    --member=serviceAccount:release-me-web@release-me-kmfouz.iam.gserviceaccount.com
done
```

### 8. Sign in with Google (I do this part; give me the steps)

In the Google Cloud console, **Google Auth Platform**: set up branding (app name "Release Me", my support email),
audience **External**, and publish the app. Then **Clients → Create client → Web application**, with this one
authorised redirect URI: `https://release-me-kmfouz.web.app/auth/google/callback`.

Put the client ID into `deploy/web.env.yaml`. **I** run the next lines myself and paste the client secret when
asked, so that you never see it:

```bash
read -rsp "Paste the client secret, then press Enter: " S; echo
printf %s "$S" | gcloud secrets create release-me-oauth-secret --data-file=- \
  --replication-policy=user-managed --locations=europe-west2; unset S
```

Then:

```bash
gcloud secrets add-iam-policy-binding release-me-oauth-secret --role=roles/secretmanager.secretAccessor \
  --member=serviceAccount:release-me-web@release-me-kmfouz.iam.gserviceaccount.com
```

### 9. The website

It sleeps when unused (`--min-instances=0`). It does its own sign-in, so Cloud Run's separate check is switched off.

```bash
grep -c ASK-ME deploy/web.env.yaml   # must print 0
gcloud run deploy release-me --image=$IMAGE --region=europe-west2 \
  --service-account=release-me-web@release-me-kmfouz.iam.gserviceaccount.com \
  --no-invoker-iam-check --min-instances=0 --max-instances=1 --cpu=1 --memory=2Gi --timeout=300 \
  --env-vars-file=deploy/web.env.yaml \
  --set-secrets=RELEASE_ME_GOOGLE_API_KEY=release-me-google-api-key:latest,RELEASE_ME_SESSION_SECRET=release-me-session-secret:latest,RELEASE_ME_GOOGLE_CLIENT_SECRET=release-me-oauth-secret:latest \
  --add-volume=name=jobs,type=cloud-storage,bucket=release-me-kmfouz-jobs,mount-options="uid=10001;gid=10001;metadata-cache-ttl-secs=0;metadata-cache-negative-ttl-secs=0" \
  --add-volume-mount=volume=jobs,mount-path=/mnt/jobs \
  --add-volume=name=paperwork,type=cloud-storage,bucket=release-me-kmfouz-paperwork,mount-options="uid=10001;gid=10001" \
  --add-volume-mount=volume=paperwork,mount-path=/mnt/paperwork
```

### 10. The web address

```bash
firebase projects:addfirebase release-me-kmfouz   # skip if the project is already listed by: firebase projects:list
firebase deploy --only hosting --project release-me-kmfouz
```

If `firebase` asks to sign in, run `firebase login --no-localhost` and tell me to follow it.

### 11. The timer that moves scans along and deletes old footage

```bash
RUN_URL=$(gcloud run services describe release-me --region=europe-west2 --format="value(status.url)")
gcloud scheduler jobs create http release-me-housekeeping --location=europe-west2 --schedule="* * * * *" \
  --uri="$RUN_URL/tasks/housekeeping" --http-method=post --attempt-deadline=5m \
  --oidc-service-account-email=release-me-scheduler@release-me-kmfouz.iam.gserviceaccount.com \
  --oidc-token-audience=https://release-me-kmfouz.web.app
gcloud scheduler jobs run release-me-housekeeping --location=europe-west2
```

### 12. Prove it, and report

Check and tell me each result:

- `curl -sS https://release-me-kmfouz.web.app/healthz` answers.
- `https://release-me-kmfouz.web.app/legal` opens and shows the name and address I gave.
- `gcloud run services logs read release-me --region=europe-west2 --limit=50` shows the timer's call to
  `/tasks/housekeeping` answered **204**, and no errors.
- **I** sign in at the site with a tester address and reach the page that asks for a company name.
- The project's CPU quota for Cloud Run in `europe-west2` (console → IAM & Admin → Quotas). Each scan uses 8 CPUs
  and up to 5 run together; tell me if the quota is lower than 40.
- The budget alert from the first set-up still exists.

Do **not** start a scan; I will do that myself with a short test programme.

### Later updates

Upload the new ZIP, then build with a new tag (`app:v2`) as in step 6 and run
`gcloud run jobs deploy release-me-scan --image=NEW_IMAGE --region=europe-west2` and
`gcloud run deploy release-me --image=NEW_IMAGE --region=europe-west2`. Settings, secrets and volumes are kept.
