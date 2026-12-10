# NovaWork

NovaWork is a Flask and SQLite job-search application.

Every account can search and apply for jobs. Users can add an employer profile
to the same account and switch between job-seeker and employer modes.

## Run locally

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000`.

## Production start

Use Python 3.10 or later. Configure these environment variables in the hosting
provider (do not commit them):

| Variable | Required | Purpose |
| --- | --- | --- |
| `APP_ENV` | Yes | Set to `production` to enable secure cookies and require `SECRET_KEY` and `DATABASE_PATH`. |
| `SECRET_KEY` | Yes | Long, random signing key; keep it stable across restarts and private. |
| `DATABASE_PATH` | Yes | Absolute path to a SQLite file on persistent storage. |
| `PORT` | Usually provided by the host | Port for the Waitress server; defaults to `8000`. |

Generate a secret locally with:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Set the platform's start command to `python serve.py`. Terminate HTTPS at the
hosting platform's TLS proxy. The health-check URL is `/healthz`.

SQLite is suitable for a small, single-instance launch only when its directory
is on a persistent volume and backups are configured. Do not run multiple
application replicas against the same SQLite file; migrate to a shared database
such as PostgreSQL before scaling out. The local `database.db` is deliberately
excluded from new Git changes and must not be used as production data.

Before making this repository public, review its Git history as well: removing
a database from the current revision does not remove copies stored in earlier
commits.
