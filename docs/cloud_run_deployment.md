# Cloud Run Deployment

This app can be deployed to Google Cloud Run for phone access away from home.

## Important Limits

- This is a personal deployment designed for low usage and low cost.
- `projects.db` is restored from Google Cloud Storage to `/tmp/projects.db` when Cloud Run starts.
- After SQLite commits, the app uploads a consistent database snapshot back to Cloud Storage.
- Planner tasks, scheduler agenda items, Dieter edits, and recipe changes all write to the SQLite database at runtime.
- Uploaded recipe images and generated thumbnails are restored from and synced to Cloud Storage.
- This approach is intended for one-person usage. For heavier concurrent use, move the database to Cloud SQL or another managed database.

## One-Time Setup

1. Install Google Cloud CLI:

```powershell
winget install --id Google.CloudSDK -e
```

If the installer hangs, install manually from:

```text
https://cloud.google.com/sdk/docs/install
```

2. Open a new terminal, then authenticate:

```powershell
gcloud init
gcloud auth login
gcloud auth application-default login
```

3. Create or select a Google Cloud project and make sure billing is enabled.

## Deploy

From the repo root:

```powershell
$env:GOOGLE_CLOUD_PROJECT="your-project-id"
powershell -ExecutionPolicy Bypass -File scripts\deploy_cloud_run.ps1
```

The script deploys with:

- service name: `dieter`
- region: `us-central1`
- public unauthenticated access
- minimum instances: `0` by default, or `1` when using the keep-warm option
- maximum instances: `1`
- concurrency: `1`
- memory: `1Gi`
- database path: `/tmp/projects.db`
- uploads path: `/tmp/uploads`
- Cloud Storage bucket: `<project-id>-dieter-data` by default
- Cloud Storage prefix: `dieter` by default
- OpenAI API key: Secret Manager secret `dieter-openai-api-key`
- Memory key (encrypts restricted memory notes): Secret Manager secret `dieter-memory-key`, mounted as
  `DIETER_MEMORY_KEY` (see "Dieter's memory key" below)
- optional account registration code: `DIETER_REGISTRATION_CODE`

If `OPENAI_API_KEY` is set in your terminal, it is passed to Cloud Run.
If it is not set in your terminal, the deploy script reads it from `.env`.
The key is stored in Secret Manager and mounted into Cloud Run as `OPENAI_API_KEY`.

For multi-user mode, set `DIETER_REGISTRATION_CODE` in your shell or `.env` before deploy.
The first account created becomes admin and claims existing single-user data.

Sharing is available through API endpoints:

- `POST /api/projects/{project_id}/share`
- `POST /api/recipes/meals/{meal_id}/share`
- `POST /api/recipes/components/{component_id}/share`

Each accepts JSON like:

```json
{"email":"friend@example.com","permission":"view"}
```

To override the bucket or object prefix:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy_cloud_run.ps1 `
  -ProjectId your-project-id `
  -DataBucket your-globally-unique-bucket `
  -DataPrefix dieter
```

To keep `dieter.ai` warm and avoid Cloud Run cold starts, deploy with one
minimum instance:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy_cloud_run.ps1 `
  -ProjectId your-project-id `
  -MinInstances 1
```

You can also update the live service without a full redeploy:

```powershell
gcloud run services update dieter `
  --project your-project-id `
  --region us-central1 `
  --min-instances 1
```

After scheduler or planner schema changes, no manual migration command is needed. The app runs `db.init()` on startup and adds missing SQLite tables/columns automatically.

## Cost Controls

Use Cloud Run with `--min-instances 0` when the lowest cost is more important
than startup latency. Use `--min-instances 1` for `dieter.ai` when you want the
site to stay responsive instead of going to sleep.
This SQLite + Cloud Storage persistence path intentionally uses `--max-instances 1`
and `--concurrency 1` to avoid concurrent database snapshot overwrites.
Set a Google Cloud billing budget alert before using it heavily.

## Later Database Upgrade

For heavier production use, move:

- database from SQLite snapshots to Cloud SQL or Firestore
- file serving from local restored files to direct Cloud Storage-backed URLs

## Dieter's memory key

Restricted memory notes (core/memory, docs/dieter_memory_plan.md) are encrypted with `DIETER_MEMORY_KEY`. The database
and its backups hold only the encrypted text. Set it up once, in Cloud Shell:

```bash
openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n' > memory-key.txt
gcloud secrets create dieter-memory-key --project recipes-442702 --data-file=memory-key.txt
rm memory-key.txt
SA=$(gcloud run services describe dieter --region us-central1 --project recipes-442702 \
  --format 'value(spec.template.spec.serviceAccountName)')
SA=${SA:-406739570356-compute@developer.gserviceaccount.com}
gcloud secrets add-iam-policy-binding dieter-memory-key --project recipes-442702 \
  --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor
gcloud run services update dieter --region us-central1 --project recipes-442702 \
  --update-secrets DIETER_MEMORY_KEY=dieter-memory-key:latest
```

Never change or delete this secret: restricted notes saved with one key can't be read with another, and there is no
way to get them back. Preview copies of the site don't get the key, so restricted notes stay locked there.

## Push notifications and the hourly clock

Push to his phone (core/notify/push.py) needs a VAPID key, `DIETER_PUSH_KEY`. The hourly clock is a Cloud Scheduler
job that calls `/cron/notify-tick` with `DIETER_CRON_TOKEN`: it reads new runs, posts recovery check-ins and to-dos
due today, takes merged pull requests off For you, and sends pushes (quiet 9 pm to 7 am). Set both up once, in Cloud
Shell:

```bash
P=recipes-442702; R=us-central1
openssl ecparam -name prime256v1 -genkey -noout -out push-key.pem
gcloud secrets create dieter-push-key --project $P --data-file=push-key.pem && rm push-key.pem
openssl rand -hex 32 | tr -d '\n' > cron-token.txt
gcloud secrets create dieter-cron-token --project $P --data-file=cron-token.txt
SA=$(gcloud run services describe dieter --region $R --project $P --format 'value(spec.template.spec.serviceAccountName)')
SA=${SA:-406739570356-compute@developer.gserviceaccount.com}
for S in dieter-push-key dieter-cron-token; do
  gcloud secrets add-iam-policy-binding $S --project $P --member "serviceAccount:$SA" \
    --role roles/secretmanager.secretAccessor
done
gcloud run services update dieter --region $R --project $P \
  --update-secrets DIETER_PUSH_KEY=dieter-push-key:latest,DIETER_CRON_TOKEN=dieter-cron-token:latest
gcloud services enable cloudscheduler.googleapis.com --project $P
gcloud scheduler jobs create http dieter-notify-tick --project $P --location $R --schedule "0 * * * *" \
  --time-zone America/Phoenix --http-method POST --uri https://askdieter.ai/cron/notify-tick \
  --headers "X-Dieter-Cron=$(cat cron-token.txt)"
rm cron-token.txt
```

Then on his phone, in Chrome: askdieter.ai/notifications, "Turn on for this phone", and "Send a test". Changing the
push key later turns push off on every phone until it's turned on again there.

## Builds from the Chat page

The Chat page's Build (core/chat/builds.py, `.github/workflows/claude-chat.yml`) needs three things, once:
`DIETER_GITHUB_TOKEN` (Dieter starts the workflow with it), `DIETER_BUILD_TOKEN` (the workflow's calls back to
Dieter; Dieter and GitHub both have it) and `CLAUDE_CODE_OAUTH_TOKEN` (Claude Code on his Claude subscription).

1. On github.com: Settings → Developer settings → Fine-grained tokens → Generate new token. Name "Dieter builds",
   expiry a year, Repository access: only `DrEaston/agent_assistant`, Permissions: Actions "Read and write". Copy it.
2. In Cloud Shell (it has `gh`, `npx` and `gcloud`):

```bash
P=recipes-442702; R=us-central1; REPO=DrEaston/agent_assistant
read -rsp "Paste the GitHub token: " GHT; echo
printf %s "$GHT" | gcloud secrets create dieter-github-token --project $P --data-file=-
openssl rand -hex 32 | tr -d '\n' > build-token.txt
gcloud secrets create dieter-build-token --project $P --data-file=build-token.txt
SA=$(gcloud run services describe dieter --region $R --project $P --format 'value(spec.template.spec.serviceAccountName)')
SA=${SA:-406739570356-compute@developer.gserviceaccount.com}
for S in dieter-github-token dieter-build-token; do
  gcloud secrets add-iam-policy-binding $S --project $P --member "serviceAccount:$SA" \
    --role roles/secretmanager.secretAccessor
done
gcloud run services update dieter --region $R --project $P \
  --update-secrets DIETER_GITHUB_TOKEN=dieter-github-token:latest,DIETER_BUILD_TOKEN=dieter-build-token:latest
gh auth login   # GitHub.com, HTTPS, log in with a web browser
gh secret set DIETER_BUILD_TOKEN -R $REPO < build-token.txt && rm build-token.txt
npx -y @anthropic-ai/claude-code setup-token   # sign in with his Claude account; it prints a long token
read -rsp "Paste the Claude token: " CT; echo
printf %s "$CT" | gh secret set CLAUDE_CODE_OAUTH_TOKEN -R $REPO
unset GHT CT
```

To check: a Chat conversation, type "say hello from Claude Code", tap Build. A reply arrives in a minute or two.
