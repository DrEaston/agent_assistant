# Dieter

Dieter is a personal assistant: one place where my projects, plans, training, kitchen and memory live, so whichever
AI I'm talking to (Claude, ChatGPT, Codex, or one day a model of my own) knows the context and can do real work,
with me approving what matters. Live at https://askdieter.ai (private). What it's for and what it isn't:
[docs/mission.md](docs/mission.md).

## What's in it

- **Kitchen:** recipes, meal plan, shopping lists shared with the household. Thanksgiving 2026 is archived read-only.
- **Trainer:** runs from Strava, speed and leg load, a coach view, and the Capstone study of sprint load.
- **Assistant:** projects, to-dos, reading list.
- **Shared core:** memory notes (per person, with privacy levels), the Logbook (checked facts), Media (pictures),
  notifications, and Ask Dieter, a chat that uses every app's tools.
- **Studio:** problem reports and requests. Claude and Codex build changes as pull requests; "Always on" keeps
  working through them within plan limits.
- **Connector:** an MCP server (`/mcp`), so Claude and ChatGPT can read and change Dieter as the signed-in person.

Built with Python, FastAPI, Jinja2 and SQLite on Google Cloud Run, about 900 tests. For agents working on the code:
[CLAUDE.md](CLAUDE.md) and [AGENTS.md](AGENTS.md).

## Demo Mode

For local review, a separate `demo.db` holds invented data and a demo member
account. The seeded demo highlights Kitchen/Recipes with Overnight Cinnamon
Rolls and other sample meals, plus Scheduler, Studio, and Trainer data.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\seed_demo_data.py --force
$env:DB_PATH="demo.db"
.\.venv\Scripts\python.exe -m uvicorn api:app --reload
```

If you have a local Dieter database and want the demo to reuse a few lived-in
examples, copy only sanitized Scheduler, grocery list, and Trainer metrics:

```powershell
.\.venv\Scripts\python.exe scripts\seed_demo_data.py --force --source-db projects.db
```

That copy path omits raw Strava payloads, GPS traces, project/action ownership
links, and account tokens. If no source rows are available, the demo falls back
to curated examples such as the mechanic scheduler card and cinnamon-roll
grocery list.

Open:

```text
http://localhost:8000
```

Sign in with the seeded demo account:

```text
demo@example.com
demo-password
```

AI actions, Spotify, Strava, and Cloud Run persistence are optional. Without
their credentials, the core app still loads and the integration-specific actions
remain unavailable or unconfigured.

For review, Kitchen/Recipes and Scheduler are the strongest product surfaces.
Trainer shows the next important product direction. Music/Spotify is included
as a prototype integration, not as a polished showcase app.

Docker Compose is also available for local runtime state:

```powershell
docker compose up --build
```

Compose stores SQLite data under `data/` and uploads under `uploads/`; both are
ignored by Git.

## Tests

Run the regression suite with:

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

The focused app-boundary checks can also be run directly:

```powershell
python -m unittest tests.test_app_pipeline tests.test_app_issue_menu
```

## Configuration

Copy `.env.example` to `.env` for local development. The only variable needed
for the basic demo is `DB_PATH` if you want to use a database other than
`projects.db`.

Common optional variables:

```text
DB_PATH=demo.db
UPLOADS_DIR=uploads
OPENAI_API_KEY=...
STRAVA_CLIENT_ID=...
STRAVA_CLIENT_SECRET=...
SPOTIFY_CLIENT_ID=...
SPOTIFY_CLIENT_SECRET=...
EEG_REPO_PATH=C:\path\to\eeg_repo
CALCIUM_IMAGING_REPO_PATH=C:\path\to\calcium_imaging_repo
```

Secrets and runtime data should not be committed. Local SQLite databases,
uploads, temporary files, worker status files, and `.env` are ignored.

## Architecture

```text
FastAPI app (api.py)
  HTML routes rendered with Jinja2
  JSON routes under /api/*
  app-specific route groups for Assistant, Kitchen, Music, Trainer, Studio

apps/
  manifests define app shell metadata, navigation, route prefixes, theme values
  registry resolves the active app shell and launcher cards
  pipeline defines app ownership hints for issue/Codex workflows

database.py
  SQLite schema initialization
  project, scheduler, recipe, trainer, playlist, user, and feedback operations

templates/ and apps/*/templates/
  shared templates plus app-owned screens

scripts/
  deployment, local worker, cleanup, and demo-data utilities
```

More detail:

- [App boundaries](docs/app_boundaries.md)
- [New app/page process](docs/new_app_page_process.md)
- [Cloud Run deployment](docs/cloud_run_deployment.md)
- [Architecture notes](docs/architecture.md)
- [Screenshot plan](docs/screenshot_plan.md)

## Deployment

The app can deploy to Google Cloud Run for personal use. The current production
deployment model uses:

- Cloud Run service with max instances set to 1
- optional min instances set to 1 to keep `dieter.ai` warm
- SQLite restored to `/tmp/projects.db`
- Cloud Storage snapshots after database commits
- Cloud Storage sync for uploaded recipe images and thumbnails
- Secret Manager for API keys

See [Cloud Run deployment](docs/cloud_run_deployment.md) for the full setup.

## Repository Safety

This repository should be publishable without personal data:

- Use `demo.db` for portfolio review.
- Keep real `projects.db` and uploads out of Git.
- Keep `.env` out of Git.
- Use `.env.example` for placeholder configuration only.
- Replace screenshots if they contain private tasks, recipes, workouts, or account details.

## Current Tradeoffs

Dieter is a personal project that grew quickly. Some shared files, especially
`api.py` and `database.py`, are intentionally broad right now. The app-boundary
manifest system and regression tests are the first step toward extracting
larger route groups into app-owned routers without losing the convenience of a
single deployable service.
