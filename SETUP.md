# IDEA Portal: run it

Keep both repositories in a folder with a short path (for example `C:\idea`); Windows
Python fails to import this project's longest migration names from very deep folders.

## Backend (terminal 1)

```powershell
cd backend
```
```powershell
pip install -r requirements.txt
```
```powershell
python manage.py migrate
```
```powershell
python manage.py seed_topics
```
```powershell
python manage.py runserver
```

Back up `db.sqlite3` before the first `migrate`. Tests: `python manage.py test core.tests_portal`

## Frontend (terminal 2)

```powershell
cd frontend/vec-web-frontend/frontend
```
```powershell
npm ci
```
```powershell
npm run dev
```

Open http://localhost:5174. `/api` is proxied to http://127.0.0.1:8000 (override with `BACKEND_URL`).

## Deploying the frontend to Vercel and backend to Render

The frontend and backend are separate services. Configure the Vercel frontend
and Render backend as described below.

### Frontend project

- Root Directory: `frontend/vec-web-frontend/frontend`
- Framework preset: Vite (auto-detected)
- The production frontend defaults to
  `https://node-try-2.onrender.com/api`. To override it, set
  `VITE_API_BASE_URL` to the backend origin (without `/api`) or set
  `VITE_API_BASE` to the complete API base (ending in `/api`), then redeploy.
- Local development defaults to `/api` and uses the Vite proxy to reach Django.

The frontend's `vercel.json` supplies the SPA fallback so browser routes load
the app shell.

### Render backend service

- Root Directory: `backend`
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn config.wsgi:application --bind 0.0.0.0:$PORT`
- Set `DEBUG` to `False` and `SECRET_KEY` to a unique secret in the Render
  service environment. Never commit the secret.
- Set `ALLOWED_HOSTS` to `node-try-2.onrender.com` (hostname only, no scheme).
  The service's `RENDER_EXTERNAL_HOSTNAME` is also allowed automatically.
- Set `FRONTEND_URL` to
  `https://node-try-2-frontend-fw6h6ye9f-yahya-005.vercel.app`. This allows the
  frontend origin for both CORS and CSRF.
- If setting `CORS_ALLOWED_ORIGINS`, use comma-separated origins. These are
  added to the built-in Vercel and local development origins.

After changing backend code, deploy the latest `main` commit on Render. After
changing `VITE_API_BASE_URL`, redeploy the Vercel frontend because Vite embeds
that value at build time.

### Optional: Vercel backend service

- Root Directory: `backend`
- Framework preset: Django (auto-detected from `manage.py`)
- Set these environment variables before deploying:
	- `SECRET_KEY`: a long, unique production secret. Generate one locally with
		`python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`
		and add the output as a Vercel backend environment variable. Do not commit it.
	- `DEBUG`: `False`.
	- `ALLOWED_HOSTS`: comma-separated backend hostnames; Vercel and Render
		deployment hostnames are also read from the hosting environment.
	- `DB_ENGINE`: `mysql`.
	- `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and `DB_PORT` for a managed
		MySQL-compatible database (`DB_PORT` defaults to `3306`).
	- `FRONTEND_URL`: the frontend's exact origin, such as
		`https://node-try-2-frontend-fw6h6ye9f-yahya-005.vercel.app`; configure this on the Render
		backend to allow the frontend for CORS and CSRF.
	- `CORS_ALLOWED_ORIGINS`: comma-separated exact origins if you also need to
		allow preview/custom frontend domains.
	- `AWS_STORAGE_BUCKET_NAME`: a bucket in an S3-compatible object-storage
		service. This is required on Vercel so uploaded files survive function
		restarts and scaling.
	- `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`: credentials restricted to
		that bucket.
	- `AWS_S3_REGION_NAME`: bucket region (defaults to `us-east-1`).
	- `AWS_S3_ENDPOINT_URL`: optional endpoint for S3-compatible services such as
		Cloudflare R2.

The backend project configures the Django WSGI function. After configuring its
database, link the local `backend/` directory to the backend Vercel project and
pull its environment with `vercel env pull .env.local`. Then run
`python manage.py migrate` and `python manage.py seed_topics` from `backend/`.
`manage.py` loads that ignored local environment file for these commands. Do not
run migrations at function startup. SQLite is rejected on Vercel because its
filesystem is not persistent.

On Vercel, the backend uses S3-compatible object storage for project files, chat
attachments, avatars, and team photos. Locally it continues to use `backend/media`.
The production backend will not start if `AWS_STORAGE_BUCKET_NAME` is missing,
so uploads cannot silently fall back to Vercel's temporary filesystem.

The frontend and backend are separate projects and have separate URLs; the
`VITE_API_BASE_URL`, `FRONTEND_URL`, and CORS values connect them. Never put
database credentials or `SECRET_KEY` in frontend variables.

## API (`/api/portal/`, header `Authorization: Bearer <token>`)

Log in with `/api/auth/register/`, `/api/auth/login/`, `/api/auth/logout/`.

| Endpoint | Methods | Who |
|---|---|---|
| `state/` | GET | all |
| `profile/` | POST, DELETE | all |
| `notifications/read/` | POST | all |
| `projects/` | POST | student |
| `projects/<id>/` | PATCH, DELETE | owner (team project DELETE: leader) |
| `projects/<id>/progress/` | POST | owner |
| `projects/<id>/file/` | POST, DELETE | owner |
| `projects/<id>/share/` | POST | owner who leads the team |
| `projects/<id>/review/` | POST | teacher |
| `topics/select/` | POST | student |
| `topics/upload/` | POST | teacher |
| `teams/` | POST | student |
| `teams/<id>/` | POST, DELETE | leader |
| `teams/<id>/invite/` | POST | leader |
| `teams/<id>/respond/` | POST | invited student |
| `queries/` | POST | student |
| `queries/<id>/` | PATCH, DELETE | author |
| `queries/<id>/answer/` | POST | teacher |
| `chat/team/<id>/` | GET, POST | team member |
| `chat/direct/<user id>/` | GET, POST | student |
| `media/<kind>/<id>/` | GET | people who can see the record |
