# AGENTS.md - Clipper
Read this file and docs/PROGRESS.md BEFORE doing anything.

Hard rules:
1. Work on ONE stage at a time. Never touch finished stages except to fix a bug in them.
2. After EVERY task, update docs/PROGRESS.md (status, done, next action, blockers, date, which agent/tool). Mandatory. Another AI agent must be able to continue from it alone.
3. Before adding any dependency, check its latest stable version and current docs. No deprecated libraries.
4. Python: full typing, Pydantic v2, ruff for lint/format, pytest for tests.
5. Secrets only in .env. Never print, log or commit keys. Keep .env.example updated.
6. LLM output must be validated against a Pydantic schema. Model name comes from .env.
7. Every stage must be testable alone (script or pytest) using test.mp4.
8. Temp files go in storage/work and get cleaned up.
9. Explain each new file in 2-3 simple lines for a non-expert owner.
10. Record every important choice in docs/DECISIONS.md.

Keep a "Commands" section here updated (install, run backend, run frontend, test).
Definition of done for a stage: works on test.mp4, test passes, PROGRESS.md updated, README updated.

## Commands

### Environment Setup
- Install uv (if not installed): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
- Sync Python dependencies: `uv sync`

### Backend
- Run backend server: `uv run uvicorn backend.app.main:app --reload --port 8000`
- Run linting: `uv run ruff check .`
- Run formatting: `uv run ruff format .`
- Run tests: `uv run pytest`
- Show/update yt-dlp: `uv run python -m app.sources.youtube` / `uv run python -m app.sources.youtube --update`
- YouTube source requirement on Windows: `winget install DenoLand.Deno` (Deno 2.3+)

### Pipeline Stages
- Stage 1 Transcribe CLI (using helper script): `powershell -ExecutionPolicy Bypass -File scripts/transcribe.ps1 test.mp4`
- Stage 1 Transcribe CLI (direct venv Python): `.\.venv\Scripts\python.exe -m app.pipeline.transcribe test.mp4`
- Stage 1 Transcribe CLI (via uv): `uv run python -m app.pipeline.transcribe test.mp4`
- Stage 3 Cut clips: `uv run python -m app.pipeline.cut <video> <moments.json>`
- Stage 4 Reframe one clip: `uv run python -m app.pipeline.reframe <clip.mp4>`
- Stage 4 Reframe every clip in a job folder: `uv run python -m app.pipeline.reframe --job-folder storage/outputs/<job_id>`
- Stage 4 Debug preview: add `--debug-preview` to either Stage 4 command
- Stage 4 Fit mode: add `--fit-mode fill` or `--fit-mode fit_blur` (default is `.env` `VERTICAL_FIT_MODE`)
- Stage 5 Hinglish comparison (first 20 words): `uv run python -m backend.app.pipeline.romanize storage\work\<job_id>\transcript.json`
- Stage 5 Re-render one clip: `curl.exe -X POST -H "Content-Type: application/json" -d '{"template":"auto","caption_style":"bold_pop","show_hook":false}' http://127.0.0.1:8000/api/jobs/<job_id>/clips/<clip_number>/rerender`
- Stage 5 Re-render options: templates are `auto`, `face_focus`, `fit_blur`, `split_screen`; caption styles are `bold_pop`, `clean_minimal`, and `highlight_box`

### Frontend
- Install packages: `cd frontend; npm.cmd install`
- Run dev server: `npm.cmd run dev` (from `frontend/` directory)
- Open browser: `http://localhost:5173`

### Scripts
- One-command production start (one port): `powershell -ExecutionPolicy Bypass -File scripts/start.ps1` or double-click `start.bat`.
- Development start (Vite on 5173 and API on configured PORT): `powershell -ExecutionPolicy Bypass -File scripts/start.ps1 -Dev`.
- Stop processes started by the new launcher: `powershell -ExecutionPolicy Bypass -File scripts/stop.ps1`.
- Startup logs and launcher process record: `storage/work/`.
- Legacy Stage 5 launcher: `powershell -ExecutionPolicy Bypass -File scripts/open-clipper.ps1`.

### Minimal browser workflow
- Start backend: `uv run uvicorn backend.app.main:app --reload --port 8000`
- Start frontend in a second PowerShell: `cd frontend; npm.cmd run dev`
- Test: `uv run pytest`
- Upload through `http://localhost:5173`; API endpoints are under `/api/jobs`.
