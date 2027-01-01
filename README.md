# Agentic AI Tutor (IGCSE)

[![CI](https://github.com/chinyeukwu/igcse_agent/actions/workflows/ci.yml/badge.svg)](https://github.com/chinyeukwu/igcse_agent/actions/workflows/ci.yml)

An adaptive learning platform for Pearson Edexcel IGCSE students. A FastAPI
backend serves AI‑generated quizzes, a chat tutor, progress analytics, and an
admin panel, backed by SQLite or PostgreSQL. Quizzes are generated and essays evaluated with
Anthropic Claude; quiz questions are modelled on real Pearson past papers.

## Features

- **AI quiz generation** — structured multiple‑choice questions per subject and
  difficulty, styled on authentic Pearson IGCSE questions.
- **Real scoring & history** — quizzes are graded and persisted; the dashboard
  shows genuine progress, analytics, and weak‑topic focus areas.
- **Chat tutor** — ask subject questions via the chat interface.
- **Essay evaluation** — rubric‑based scoring with Claude.
- **Admin panel** — user management and system statistics.
- **Notifications (optional)** — email/SMS reminders and a background scheduler.

## Tech stack

FastAPI · SQLAlchemy + SQLite/PostgreSQL · Anthropic Claude (`claude-opus-5` by default) ·
custom HTML/CSS/JS frontend (served from `src/frontend/`).

## Prerequisites

- Python 3.11+
- An `ANTHROPIC_API_KEY` (for live quiz generation / essay evaluation; the app
  falls back to sample questions if the API is unavailable)

## Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # then edit .env and set ANTHROPIC_API_KEY
```

Configuration is read from environment variables; a local `.env` file is loaded
automatically (see `.env.example` for all options). `.env` is gitignored — never
commit real secrets.

## Running

```bash
# Windows helper script:
./run_backend.ps1
# or directly:
python -m uvicorn src.main:app --host 127.0.0.1 --port 8000
```

Then open:

- `/` — chat tutor (sign-in required)
- `/login` — sign in / create an account
- `/quiz` — take a quiz
- `/dashboard` — progress & analytics
- `/profile` — account settings
- `/admin` — admin panel (admin role required)
- `/docs` — API docs

The first account you create is a normal student. Grant admin via the database
(`users.role = 'admin'`) if you need the admin panel.

## PostgreSQL and Docker

SQLite is the default for local development. Set `DATABASE_URL` to use
PostgreSQL instead; the schema is created and upgraded at startup.

With [Docker](https://www.docker.com/products/docker-desktop/) installed, this
starts the app and a PostgreSQL server at http://127.0.0.1:8000:

```bash
docker compose up --build
```

On a hosted server, set these and point the health check at `/ready`:

| Variable | Value |
|---|---|
| `DATABASE_URL` | the provider's PostgreSQL connection string |
| `ANTHROPIC_API_KEY` | your key, stored as a secret |
| `CLAUDE_MODEL` | optional, see below |
| `PUBLIC_URL` | the address users open, such as `https://tutor.example.com`; used in emailed links |
| `SENDER_EMAIL`, `SENDER_PASSWORD` | the account that sends password reset emails |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | default 5 and 10; keep the total under the server's connection limit |
| `FORWARDED_ALLOW_IPS` | the provider's proxy address, so login limits see real client addresses |

Load the past-paper questions into a new database (run where the SQLite file is):

```bash
python -m scripts.copy_sqlite_to_postgres --questions-only
```

After changing `src/database/models.py`, create a migration against a
PostgreSQL database that is up to date, then review the generated file:

```bash
python -m alembic revision --autogenerate -m "describe the change"
```

## Chat memory

The tutor sees the conversation so far. Recent messages are sent in full; once
there are 20, the oldest are condensed into a short note by
`CLAUDE_SUMMARY_MODEL`. `CHAT_HISTORY_TOKEN_LIMIT` (default 8000) caps what is
sent with each message, so long chats do not keep getting more expensive.

Chats are stored in the database and deleted after `CHAT_RETENTION_DAYS`
(default 30), when the student clears the chat, or when they close their account.

## Accounts and invites

Creating an account needs an invite code, so strangers cannot sign up and spend
your Claude credit. Admins create codes in the admin panel, under **Invites**.
Set `INVITE_ONLY=false` to let anyone sign up.

Create the first admin, or give an existing account admin access and a new
password, from the command line:

```bash
python -m scripts.create_admin USERNAME --email you@example.com
```

## Privacy

- `/privacy` is a **draft** policy in `src/frontend/privacy.html`. Set
  `OPERATOR_NAME`, `PRIVACY_EMAIL` and `HOSTING_DETAILS` to fill in the gaps, and
  `PRIVACY_POLICY_REVIEWED=true` once someone qualified has checked it.
- Sign-up records that the person is an adult or has a guardian's agreement.
- Users can delete their account from their profile, and admins can delete one
  from the admin panel. Everything linked to the account goes with it.
- Expired records are deleted daily (`src/privacy.py`). If you change what is
  stored or for how long, update the policy and `POLICY_VERSION`.

## Forgotten passwords

"Forgot your username or password?" on the login page emails the user's username
and a single-use link that lasts 60 minutes. It needs `SENDER_EMAIL` and
`SENDER_PASSWORD` (for Gmail, an app password), and on a hosted server
`PUBLIC_URL`, the address the link should open.

## Limits

Set these in the environment or `.env`:

- `AI_DAILY_REQUEST_LIMIT` (default 50) — requests per user per UTC day that may
  call Claude: new chat answers, quizzes, and essay marking.
- `MAX_LOGIN_ATTEMPTS` (default 5) within `LOGIN_LOCKOUT_MINUTES` (default 15) —
  failed logins for one username from one address before it is blocked.

## Pearson question extraction (optional, improves quiz quality)

The quiz generator can few‑shot on real Pearson exam questions. To populate them:

```bash
# Point at the folder of Pearson PDFs (or set PEARSON_PAPERS_DIR in .env)
python -m scripts.extract_pearson --papers-dir "/path/to/pearson papers"
# regex-only (no Claude calls):
python -m scripts.extract_pearson --no-llm
```

This writes `PaperQuestion` rows and a `data/pearson_questions.json` cache that
the generator loads at runtime. Re‑running is idempotent.

## Tests

Script‑style checks live in `tests/` and are run directly (they add the repo
root to `sys.path`, so run them from the repo root):

```bash
python tests/test_phase1.py          # auth
python tests/test_phase2.py          # security / validation
python tests/test_phase3.py          # offline / cache
python tests/test_phase4.py          # quiz persistence
python tests/test_phase5.py          # admin
python tests/test_admin_tabs.py      # admin analytics + question bank
python tests/test_frontend_admin.py  # admin panel HTML/JS
python tests/test_notifications.py   # email/SMS building, with a fake SMTP
python tests/test_model_config.py    # Claude model id comes from config
python tests/test_session_lifecycle.py  # DB sessions are closed per request
python tests/test_chat_memory.py      # conversation history, folding, deletion
python tests/test_password_reset.py   # forgotten password links
python tests/test_invites.py          # invite-only sign-up, creating admins
python tests/test_privacy.py          # consent, account deletion, data retention
python tests/test_postgres.py        # PostgreSQL; set TEST_DATABASE_URL for the full run
python tests/test_launch_blockers.py  # auth, limits, Claude replies, study endpoints
```

Each suite calls `use_temp_database()` from `tests/test_support.py` first, so it
runs against a throwaway SQLite file and never touches `data/igcse_tutor.db`.
Set `IGCSE_DB_PATH` to point any process at a different database.

The Claude model is configuration, not a literal: every caller reads
`config.claude_model`, which defaults to `claude-opus-5` and is overridden with
the `CLAUDE_MODEL` environment variable (or a line in `.env`).

These run automatically on push via `.github/workflows/ci.yml`.

Two checks need live SMTP credentials and a real inbox, so they are not tests
but manual scripts, run after setting up or rotating the sender password:

```bash
python scripts/check_email_smtp.py       # connect, authenticate, send one mail
python scripts/check_email_delivery.py   # fuller walkthrough; prompts for a recipient
```

Project documentation lives in `docs/`.

## Notes & known follow‑ups

- **Storage:** SQLite locally (single file at `data/igcse_tutor.db`), PostgreSQL
  when hosted. SQLite files do not get column changes; recreate them.
- **Notifications** are off by default. Set SMTP vars and
  `ENABLE_NOTIFICATION_SCHEDULER=true` to enable the daily/weekly jobs
  (`apscheduler` required; `twilio` optional for SMS).
- **Deployment:** the Docker image is ready to host; no provider is set up yet.
