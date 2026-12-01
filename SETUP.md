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

## Deploying to Vercel

This repository's Vercel configuration builds the Vite frontend from
`frontend/vec-web-frontend/frontend` and publishes its `dist` directory. Import
the repository into Vercel with the repository root as the project root; the
build and SPA fallback are configured in `vercel.json`.

Set `VITE_API_BASE` in the Vercel project's Environment Variables to the public
Django API base URL ending in `/api`, for example `https://your-backend.example.com/api`.
Add it for each environment you deploy (Production, Preview, and Development),
then redeploy because Vite embeds this value at build time.

Vercel hosts the frontend here, not this Django/SQLite backend. Deploy Django
separately to a service that supports Python and persistent database and media
storage. SQLite and uploaded files on Vercel's serverless filesystem are not
persistent. Configure the backend's `SECRET_KEY`, `DEBUG=False`, allowed hosts,
and persistent `SQLITE_PATH`/`MEDIA_ROOT` (or use a managed database and media
store) in that service's environment. Allow the deployed Vercel frontend origin
in the backend's CORS/CSRF settings.

To use MySQL for the Django backend, install `backend/requirements.txt` and set
`DB_ENGINE=mysql`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and `DB_PORT`
in the backend service environment. `DB_PORT` defaults to `3306`; SQLite
remains the local default. After provisioning the MySQL database, run
`python manage.py migrate` from `backend/`.

For GitHub Pages, add `VITE_API_BASE` as a repository variable instead.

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
