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

## Deploying

Build with `VITE_API_BASE` set to the deployed backend, e.g. `https://your-backend/api`.
For GitHub Pages, add it as a repository variable named `VITE_API_BASE`.
Uploaded files and SQLite need persistent disk: set `SQLITE_PATH` and `MEDIA_ROOT` to it.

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
