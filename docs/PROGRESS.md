# PROGRESS

Last updated: 2026-12-25 | Codex + PowerShell
Current stage: Requested Parts 1-5 — implementation and final verification
Overall: Stages 0-5 DONE; requested parts implemented; live media/device checks partially blocked
Agent/tool: Codex, PowerShell, `.venv`, Ruff, pytest, npm/Vite, FastAPI TestClient

## Current local server session

- Ran the production launcher on 2026-12-26 using Copilot SDK / PowerShell. The launcher reported that Clipper did not become ready, but direct verification showed `http://127.0.0.1:8000/` and `/health` both returned HTTP 200 and the production page was served. Next action: use `http://127.0.0.1:8000/`; blocker: investigate why the launcher readiness check exited even though the app responded.
- Ran `scripts/open-clipper.ps1` on 2026-11-16 without changing source code. Backend OpenAPI and saved-job GET on port 8001, frontend page and proxied saved-job GET on port 5173 all returned HTTP 200; the browser showed “Backend connected.” The launcher reported a frontend-proxy check failure and left a prompt, so the app was opened directly at `http://127.0.0.1:5173/`. The backend/frontend are running; retrying the launcher may need investigation.
- Next action: use the app at `http://127.0.0.1:5173/`; next code task remains caption text editing. Blocker: launcher proxy validation did not recognize the already-responsive frontend.
- Re-ran `scripts/open-clipper.ps1` on 2026-11-15 after the owner reported the backend offline. Backend health is `ok` on port 8002, the frontend returns HTTP 200 on port 5173, the API proxy returns `ok`, and the Stage 5 rerender route is present.
- The one-click launcher starts/reuses the Stage 5 backend using the project `storage` folder. It skips the old port-8000 service because that backend does not expose Stage 5 routes.
- `Open Clipper.bat` and `scripts/open-clipper.ps1` are the recommended one-click launcher. They hide service consoles, reuse the right servers on subsequent runs, and open the browser. Older service on port 8000 was left untouched.
- Next action: use the app at `http://127.0.0.1:5173/`; caption text editing remains the next code task. Blockers: none for launch.

## Stage 5 sub-step status
- 5A Hinglish transcript: DONE. Indexed Pydantic mappings preserve each word's timestamps, cache `transcript_roman.json`, and provide the 20-word comparison command. English words in the real sample remained unchanged; this sample did not validate Hindi transliteration quality.
- 5B Layout templates: DONE. `face_focus`, `fit_blur`, `split_screen`, and `auto` are separate from overlay rendering; CPU thresholds are configurable, and choices include reasons. Split Screen falls back to Fit + Blur with a warning when no stable corner facecam is found.
- 5C Word-by-word captions: DONE. ASS subtitles use libass, three JSON-configured presets, safe-area placement, optional hook text, and bundled Anton/Inter fonts with SIL OFL licenses.
- 5D Pipeline/API integration: DONE. Cached transcript/moments/horizontal clips support per-clip rerendering; one clip's failure does not stop siblings; ZIP contains final vertical renders.
- 5E Minimal frontend: DONE. Upload pickers, progress, final preview/template reason/warnings, per-clip rerender controls, and downloads are implemented.
- Full verification: `uv run pytest -q` **75 passed, 1 skipped**; `uv run ruff check .` passed; `npm.cmd run build` passed.
- Synthetic layout tests cover all four template branches. Browser uploaded `test.mp4`, showed live progress, loaded a preview, and re-rendered only clip 1 as `face_focus` + `clean_minimal`; the remaining clip records were unchanged. A media element reached readyState 4. Playback was not manually watched through to the end.
- Real validation used isolated backend port 8001 and frontend port 5174 so the existing port-8000 service was not disturbed. Each requested template job completed with 10 final clips. See timing and ffprobe details below.
- Blockers: none. Stage 5 is complete; wait for the owner before starting Stage 6.

## Stage 5 new files (owner guide)

- `backend/app/pipeline/romanize.py`: Maps transcript words to casual Roman Hinglish while keeping the original timestamps. It caches the mapping and prints the 20-word comparison.
- `backend/app/pipeline/caption_agent.py`: Creates and caches the per-job term glossary and per-clip audio-grounded captions. It aligns words to Whisper timestamps and builds the basic-caption fallback when the model is unavailable.
- `backend/app/pipeline/layout_vision.py`: Samples six small frames, asks Gemini for validated scene/layout guidance, and caches the result for the job. The cache prevents one request per clip and also remembers failed attempts.
- `backend/app/pipeline/layouts/layout.py`: Chooses or renders the four vertical layouts and reports the reason. It also signals a Fit + Blur fallback when Split Screen is unsuitable.
- `backend/app/pipeline/layouts/__init__.py`: Exposes the layout functions from one small package entry point. The pipeline can import layouts without depending on their internal file structure.
- `backend/app/pipeline/captions.py`: Builds timed ASS subtitles and burns them onto a clip. Caption style and optional hook text are independent of the chosen layout.
- `backend/app/pipeline/job_runner.py`: Runs the per-job stages and stores per-clip results. It also rerenders one clip from cached transcript, moments, and horizontal video.
- `config/caption_styles.json`: Holds the three editable caption presets. You can adjust their visual settings without changing Python code.
- `backend/assets/fonts/Anton-Regular.ttf`: Bundled bold display font used by the pop-style captions. It works without installing a font on the computer.
- `backend/assets/fonts/Inter-Variable.ttf`: Bundled lighter font for the other caption presets. It works without relying on system fonts.
- `backend/assets/fonts/OFL-Anton.txt`: Redistribution license for the bundled Anton font. Keep it with the font when copying or distributing that asset.
- `backend/assets/fonts/OFL-Inter.txt`: Redistribution license for the bundled Inter font. Keep it with the font when copying or distributing that asset.
- `backend/tests/test_romanize.py`: Checks one-to-one word mapping, timestamp retention, caching, and fallback. It protects transcript data when Romanization fails.
- `backend/tests/test_caption_agent.py`: Uses fake LLM replies to test glossary and caption caching, request contents, word timing, speech coverage, and fallback. It does not contact Gemini.
- `backend/tests/test_layout_vision.py`: Uses fake providers and stubbed frame samples to test vision caching and coordinate conversion. It checks that manual, vision, then preset boxes are chosen for Split Screen.
- `backend/tests/test_layouts.py`: Checks layout selection, fallbacks, and rendered output properties. Synthetic videos make the decisions repeatable in tests.
- `backend/tests/test_captions.py`: Checks cue timing and the three style presets. It also checks the captioned output has the expected audio and video format.
- `backend/tests/test_job_runner.py`: Checks that rerender updates only the selected clip. It guards against repeating finished job work.
- `backend/tests/test_api_stage5.py`: Checks the Stage 5 upload options and rerender API. It verifies those controls reach the job flow.

## Stage 5 real `test.mp4` validation

All 40 final outputs were checked with ffprobe: H.264 video, 1080x1920, 60 FPS, and AAC audio. Each line below gives the cut time, layout/caption render time, and final video duration in seconds. Auto's original browser job predates timing persistence, so its cut/render times were not captured; its per-clip output durations are listed separately. Browser rerender changed Auto job clip 1 to Face Focus; clips 2-10 remain Auto-selected Fit + Blur.

### Face Focus (`f3333b26-5dbf-405f-8e1b-5ec35bd7d544`)

| Clip | Cut | Render | Duration |
|---|---:|---:|---:|
| Drawing in the Womb | 18.64 | 109.90 | 42.900 |
| You Stole This Fan Art Four Years Ago | 14.60 | 100.53 | 39.600 |
| That's Not Me, That's a Monkey | 16.88 | 144.78 | 51.017 |
| The Nose Roasts Begin | 15.07 | 143.18 | 52.500 |
| Roasting the Fan Art and Friends | 18.12 | 157.28 | 53.467 |
| Why Are You Drawing Snot? | 9.02 | 81.75 | 29.683 |
| Fans Not Out of the Womb | 9.89 | 97.63 | 31.867 |
| Dragon Ball Z Fan Art Approval | 14.62 | 80.83 | 49.083 |
| Trying to Make the Same Face | 8.73 | 31.00 | 30.600 |
| I'm Gonna Be Grateful Chat | 12.76 | 50.01 | 40.733 |

### Fit + Blur (`84e48235-b059-40ba-9cf3-3cdf483a0b2a`)

| Clip | Cut | Render | Duration |
|---|---:|---:|---:|
| Fans in the Womb | 5.33 | 45.67 | 36.450 |
| Why Are You Drawing Snot? | 4.67 | 34.72 | 29.133 |
| They Didn't Even Draw A Nose! | 4.55 | 34.71 | 29.100 |
| Fans Not Out of the Womb Yet | 5.65 | 44.12 | 36.150 |
| Why Do Y'all Make My Nose So Big? | 4.34 | 36.28 | 31.567 |
| Bro You Stole This Fan Art! | 4.39 | 35.30 | 30.067 |
| Speed Please Be Grateful | 4.33 | 36.32 | 30.800 |
| Samurai Shampoo Debacle | 5.64 | 47.43 | 41.183 |
| You Telling Me This Looks Like Me? | 5.70 | 49.20 | 43.733 |
| The 10 Year Old Florida Fan | 6.28 | 52.02 | 44.517 |

### Split Screen (`04cd67f9-1c30-4499-bd35-e714a528e782`)

All 10 clips correctly fell back to Fit + Blur because the real video did not contain a stable small corner facecam; the API records the warning on every clip.

| Clip | Cut | Render | Duration |
|---|---:|---:|---:|
| Why Are You Drawing Snot? | 4.67 | 40.57 | 30.167 |
| Fans In The Womb | 4.83 | 43.76 | 33.533 |
| You Stole This Fan Art! | 5.54 | 50.14 | 37.983 |
| They Didn't Even Draw Me A Nose | 4.59 | 39.97 | 29.100 |
| Samurai Shampoo | 4.62 | 39.60 | 30.483 |
| Please Be Grateful Speed | 6.01 | 53.46 | 41.083 |
| Speed Please Be Grateful | 4.63 | 41.78 | 30.800 |
| Fans Not Out The Womb Yet | 5.13 | 42.78 | 32.983 |
| Why Do They Always Make My Nose So Big? | 4.88 | 40.21 | 31.567 |
| My Nose Is Not That Big | 5.64 | 53.43 | 41.100 |

### Auto (`e9d96f2d-5f88-4131-9b05-6a6155146297`)

The original Auto run selected Fit + Blur for all clips. Clip 1 was subsequently rerendered from the browser as Face Focus to verify the single-clip rerender flow. Original Auto clip durations, in clip order: **40.783, 39.600, 48.333, 39.933, 29.600, 31.567, 56.917, 32.183, 37.800, 34.083 seconds**. Its original cut/render timings were not persisted.

## Stills and browser verification

Three stills (start, middle, end) were extracted for one final clip per selection: Auto uses clip 2 because clip 1 was changed by the browser rerender; other templates use clip 1.

- Auto: `storage/stage5-validation/stills/auto_start.jpg`, `auto_middle.jpg`, `auto_end.jpg`
- Face Focus: `storage/stage5-validation/stills/face_focus_start.jpg`, `face_focus_middle.jpg`, `face_focus_end.jpg`
- Fit + Blur: `storage/stage5-validation/stills/fit_blur_start.jpg`, `fit_blur_middle.jpg`, `fit_blur_end.jpg`
- Split Screen: `storage/stage5-validation/stills/split_screen_start.jpg`, `split_screen_middle.jpg`, `split_screen_end.jpg`

The browser flow verified upload, live status/results, preview readiness, per-clip controls, and rerender isolation. The real Split Screen fallback warning was confirmed through the API response, not visually in the browser. The 20-line transcript check used English source words, so actual Hindi-to-casual-Roman quality remains unverified on this video.

## Earlier runtime status
- Stage 4 pipeline, CLI, browser preview/download integration, docs, and sample outputs are complete.
- Internet is not a current blocker: OpenCV and the YuNet model are installed locally, and the model checksum was verified.
- Historical Stage 4 restricted-run verification: pytest reported 43 passed, 5 skipped, 1 failed because that earlier process could not find `ffmpeg` on PATH. The latest full verification is recorded under “Latest task” below: 56 passed, 1 skipped.
- Stage 5 is now complete. Continue with Stage 6 only when the owner requests it.
## Stage scope
- Stage 3 includes clip cutting and a minimal working web slice: upload, pipeline run, real progress, preview, and download.
- Stage 6 holds remaining full API hardening. Stage 7 holds the final designed UI described in `docs/DESIGN.md`.
- Stages 0-2 are DONE per owner direction.

## Done
- Stage 0: project scaffold and health endpoint.
- Stage 1: faster-whisper transcription, word timestamps, caching, and no-audio detection.
- Stage 2: Gemini moment selection, Pydantic validation, ranking, caching, and tests.
- Stage 3: sequential FFmpeg H.264/AAC re-encoding, configurable boundary padding, ffprobe validation, and per-clip progress callback.
- Minimal web slice: chunked upload, extension/type and size validation, single-worker background pipeline, persisted JSON job state, stage callbacks, browser Range responses, per-clip and ZIP downloads, URL job recovery, and upload/progress/results/error UI.
- Windows job-state bug: protected all `JobManager` reads and writes with one re-entrant lock; moved persistence to `storage/jobs/{job_id}.json`; added unique temporary files, `os.replace` retry/backoff, legacy `jobs.json` migration, and recovery of completed output folders. Failed saves remain dirty and are retried on later state access; they do not turn completed jobs into failures.
- Browser upload progress: keep `XMLHttpRequest` and calculate progress from `loaded / total`, falling back to the selected file size when `lengthComputable` is false. Show `Uploading X%`, then `Upload complete, starting job`, and visible network/abort errors.

## Bug found and fix
- Reproduction reached `selecting_moments` and did not finish. The Gemini SDK HTTP timeout was unset (`None`), so a stalled request could remain open and block the single-job worker. The configured `gemini-3.8-flash` also returned 503 high-demand errors in the reproduction; no 429 quota response was observed.
- Added a 30-second Gemini request timeout, persisted the failing stage, and changed failed-job UI to show stage plus a clear message. The local `.env` now uses `gemini-3.5-flash-lite`, which completed a safe probe and the end-to-end run. The API key was not printed.
- No-audio videos fail with a clear pipeline message; upload type and size checks remain clean. FFmpeg cuts from paths with spaces also succeeded.

## Verification
- Full pytest suite: **40 passed, 1 skipped** (optional live Gemini test skipped). It passed in the local environment with access to the installed FFmpeg executable.
- `ruff check .`: passed. Changed Python files formatted with Ruff.
- `npm.cmd run build`: passed.
- Real API upload of `test.mp4` completed job `d0e6618c-b328-45ab-9c45-cc596ffc53b2`, producing 9 clips. `transcript.json` and `moments.json` exist under that job's `storage/work/` directory.
- All 9 clips exist in `storage/outputs/d0e6618c-b328-45ab-9c45-cc596ffc53b2/clips/`. ffprobe confirmed H.264/yuv420p video and AAC audio; durations were 29.100 to 36.833 seconds. One fewer than 10 moments was returned, which is non-fatal.
- API checks: preview Range returned HTTP 206; single clip download returned HTTP 200; ZIP returned HTTP 200 with 9 entries. Unsupported extension returned 415, no-audio input failed clearly, and a temporary 1 MB cap returned 413 for `test.mp4`.
- Browser: headless Chrome confirmed the failure page shows `Picking moments: Server restarted while this job was running. Please retry.` and a Retry button. Successful media Range and downloads were verified through the frontend proxy/API. I could not confirm successful playback interaction visually in a real browser here.
- Earlier `gemini-3.8-flash` run returned HTTP 503 (high demand). One sandbox-only request failed with WinError 10013 because that environment denied outbound sockets; this was not the application failure.
- Latest run: `scripts/dev.ps1` started the backend and frontend. Backend `/docs` and frontend `/` both returned HTTP 200.
- Persistence verification: full suite **44 passed, 1 skipped**; focused persistence/recovery tests after the final change **4 passed**; Ruff passed on changed Python files. `backend/tests/test_jobs.py` covers threaded read/write contention, permission retries, completed state retention, legacy migration, and output recovery.
- Recovery verification: job `4c4768b9-9312-43cf-8623-c4ccd5c05afd` had 10 clips but a failed state in legacy `jobs.json`. It now has a completed per-job record; API returned `completed` with 10 clips, and the browser displayed all 10 cards.
- Fresh browser upload: `test.mp4` was uploaded as job `6c3634a7-784f-49ee-8ff1-f61333b73e17`. It remained queued because an already-running job (`d409d3b2-fa2f-4edc-9d68-b474c9332e81`) held the single-worker lock at `selecting_moments`; the new job had no output artifacts yet. I did not interrupt that worker, so a fresh run's completion and ffprobe output could not be verified.
- `ffprobe` verified the recovered job's 10 files. Sizes were 5,245,302–10,755,603 bytes and durations were 29.100–49.083 seconds; the full per-clip list is in the task response.
- Upload diagnosis: browser code already used XHR (not `fetch`) and had an `upload.onprogress` handler, but it ignored events when `lengthComputable` was false. Vite `/api` targets `127.0.0.1:8000`, with no explicit request buffering or short proxy timeout configured. Direct and proxy `curl` uploads each sent 121,309,394 bytes and received HTTP 202. The backend route saves in 1 MiB chunks; `python-multipart` 0.0.33 is installed and the effective size limit is 2048 MB.
- Fresh-service attempt: the old Vite listener was stopped and a new Vite server started at `127.0.0.1:5173`. A new backend could not bind port 8000 (`WinError 10048`) because an existing listener remained; its `/health` endpoint returned HTTP 200. Browser, direct `curl`, and proxied `curl` uploads created jobs and saved 121,309,197-byte files. The browser displayed `Upload complete, starting job`, then the job page.
- Pipeline verification blocker: all three new jobs remained queued while the pre-existing single worker was still processing another job. I could verify upload completion and job creation, but not that these new jobs entered transcription. The local browser transfer completed before I could observe an intermediate percentage, so I verified the XHR progress handler by code inspection and build, not a measured live percentage.
- Frontend validation: `npm.cmd run build` passed from `frontend/`. An initial build command from the repository root failed because there is no root `package.json`; the corrected command passed.

## Known issues
- Gemini availability can still vary. Requests have a 30-second timeout, but an existing worker remained at `selecting_moments` during this validation window; I did not verify why it had not transitioned or finished.
- Port 8000 remains occupied by a process that this session could not stop; a fresh backend process cannot start there until that listener is released.
- Browser test job `1492e1b6-5d2e-40ba-93d7-5020797496cd` and the direct/proxy curl jobs (`456374c3-5fb9-4e71-a305-f3172a0b0c8b`, `890e9828-0469-44e4-962d-326299d079b8`) remain queued behind the existing worker; check them after the queue releases.
- Multi-process job coordination and resumable interrupted jobs remain Stage 6 work. Final designed UI remains Stage 7 work.
- Successful results were verified via browser-proxied HTTP/API, but not visually played in a human-operated browser.

## Prior Stage 3 next action (2026-11-14)
- Release the existing port 8000 listener and single-worker queue, then verify browser job `1492e1b6-5d2e-40ba-93d7-5020797496cd` enters transcription and observe a nonzero percentage under a slower connection. Fresh Vite is running at http://127.0.0.1:5173; `/health` on the existing backend returns HTTP 200. Continue Stage 4 when requested; Stage 6 and 7 retain the work listed above.

## Latest upload-progress diagnosis (2026-11-14)
- Re-read `AGENTS.md` and this progress file before checking the reported 0% upload.
- A fresh backend could not bind port 8000 because an existing listener is owned outside this session. Raw error: `[Errno 10048] ... only one usage ...`. To isolate the test, started a fresh backend on 8001 and a temporary fresh Vite server on 5174 proxying to 8001. `/health` returned HTTP 200.
- Direct `curl` upload to fresh backend returned HTTP 202 and job `298a5e6b-f4bb-48c7-ad56-59fc9cee6735`. Same file via fresh Vite proxy returned HTTP 202 and job `7bff752c-9b95-4128-bd20-29a205a84b1d`. Fresh backend log recorded both POSTs as 202. Direct job completed; proxied job reached cutting.
- The browser code uses `XMLHttpRequest`, not fetch, for upload. `request.upload.onprogress` calculates `floor(event.loaded / total * 100)`, using `event.total` when computable and the selected file size otherwise, clamps in-flight progress to 99%, and calls React state setters for the label and bar. Fetch is only used for job polling. Upload network, abort, and HTTP errors are surfaced in the UI.
- Vite's tracked `/api` and `/health` proxies target `127.0.0.1:8000`. It has no explicit request-body buffering or short proxy timeout. The isolated temporary Vite config targeted the fresh 8001 backend. Browser API URLs are relative (`/api`), so no CORS or localhost/127.0.0.1 mismatch is involved in the dev flow.
- Backend route accepts `UploadFile`, reads/writes in 1 MiB chunks, and returns the job ID only after the full file has been written. `python-multipart` 0.0.33 is installed; configured upload maximum is 2048 MB. The 121,309,197-byte test video is within the limit.
- Automated headless Chrome selected `test.mp4`, then uploaded through the Vite proxy with upload throttled. The UI reported increasing values from 0% through 99%, then `Upload complete, starting job`; job `d003e9cf-1e3f-4e0a-95a4-9b07b9391c9b` was created and entered cutting after earlier sequential jobs. The backend later logged Range requests (HTTP 206) for all 10 clips, confirming the results page requested their previews. This reproduces the browser flow successfully; current source did not reproduce the reported stuck-at-0 bug. The current source already contains the non-computable-length fallback described above, so no further code change was warranted. Actual visual playback was not manually observed.
- Browser verification used headless Chrome automation, not a manual visible browser session. Intermediate progress, completion label, job URL, and pipeline status were read from the rendered page/API.
- The Vite HMR Back-Forward Cache warning was not implicated. Direct and proxied uploads both succeeded.

## Prior upload-progress next action (2026-11-14)
- Before using the standard `http://localhost:5173` flow, release the external listener on port 8000, then start backend on 8000 and Vite on 5173. The isolated fresh test used backend 8001 and frontend 5174 because this session could not inspect or stop the existing port-8000 listener. No current code issue was reproduced in the isolated browser test.

## Latest task: Gemini moment-selection reliability (2026-11-15)
- Status: **DONE**. This was a targeted reliability fix; no pipeline stages were expanded.
- `google-genai` installed/latest stable version checked: **3.3.0**. SDK docs confirm sync `models.generate_content`, typed API error status and HTTP response access, request timeout options, and Pydantic structured output.
- Added six attempts per configured model with 2/5/10/20/40-second exponential waits plus random jitter. 503, 429, and network transport timeouts retry; `Retry-After` is honored as a minimum. Authentication, invalid requests, and invalid structured output do not retry.
- Added configurable ordered `GEMINI_FALLBACK_MODELS`; model IDs live in `.env` and `.env.example`, not application defaults. Current configured chain: `gemini-3.5-flash-lite`, then `gemini-3.8-flash`, then `gemini-3.6-flash`. Google docs list all three as stable, with Standard API pricing marked free; project-specific access and quota still vary.
- The provider-neutral `LLMProvider` protocol remains under `backend/app/llm/`; both pipeline call paths use the shared retry/fallback function. Successful responses log the selected model, without logging credentials. Retry updates reach the browser's job message.
- A failed moment-selection job keeps its `transcript.json`, records `failed_stage=selecting_moments`, and shows a retry-from-this-step UI action. The API endpoint resumes by loading that saved transcript and does not call transcription again; it rejects a retry if required input artifacts are missing.
- Tests: **56 passed, 1 skipped** (`uv run pytest -q`). The fake-provider tests cover two 503s then success, six main-model failures then fallback success, permanent 400/403 errors, network timeout retry, Retry-After, all-model failure, and a resumed job that reuses the saved transcript.
- Quality checks: full Ruff passed; frontend `npm.cmd run build` passed; Pylance signature compatibility and changed-file diagnostics reported no issues.
- Real API flow on `test.mp4`: job `0faafe50-1e89-4392-af18-29fd1b2b3352` completed, producing 9 moments, 9 horizontal clips, and 9 vertical clips. The configured primary at run time was `gemini-3.5-flash-lite`; no fallback event was observed, but the output artifact does not record the actual responding model. The saved transcript exists. `ffprobe` confirmed an output is H.264, 1080x1920, with AAC audio.
- What was not verified live: no real provider outage was induced, so live fallback behavior is covered by fake-provider tests only. The browser build and API resume path were tested, but the retry button was not manually clicked in a browser. The real run's `moments.json` does not retain the answering model ID, so the exact responding model was not independently confirmed from that artifact.
- Blockers: none for this fix. Gemini capacity and per-project quotas can still fluctuate; failed moment selection can now retry without re-transcription.
- Next action: none for this task; continue Stage 5 only when requested.
- Agent/tool: Copilot SDK, PowerShell, `web_fetch`, Pylance, `uv`, pytest, Ruff, npm/Vite, curl, FFmpeg, ffprobe.


## Earlier Gemini 503 mitigation (superseded 2026-11-15)
- An initial mitigation extended the retry window and kept the primary model configurable.
- It was superseded by the latest task above: six jittered attempts, `Retry-After`, ordered model fallbacks, and resume-from-moments. The latest task section is the current status and verification record.

## Results page fix — Part 1 complete (2026-11-15)
- Root cause: rerender POST returned a job ID, but status lived in the selected clip row in the persisted job JSON. The UI then polled the broad `GET /api/jobs/{job_id}` endpoint and immediately failed on any non-OK response, showing “Could not check re-render progress”. The same worker also held a global pipeline lock; `_render_clip_pipeline` deleted its intermediate layout, forcing both layout and captions on every rerender.
- Added a per-clip `GET /api/jobs/{job_id}/clips/{clip_number}/rerender-status` endpoint. Rerenders no longer acquire the full-job pipeline lock, so distinct clips can render concurrently.
- Layout outputs now persist under `storage/work/{job_id}/render/{clip_number}/layout.mp4`, with metadata beside them. Caption-only changes reuse that layout; template changes generate a replacement layout and then captions. The final MP4 is still swapped atomically after a successful render, preserving the previous good clip on failure.
- Added stage-specific layout/caption duration logs and clip-only progress state (`queued`, `rendering`, `done`, `failed`).
- Verification: focused rerender/API tests **5 passed**. Ruff passed on the changed backend modules after import formatting.
- Next action: Part 2, redesign results page cards and responsive layout. Browser timing check remains after UI integration.
- Agent/tool: Codex, PowerShell, uv, Ruff, pytest.


## Latest task: per-clip re-render and results cards (2026-11-15)
- Status: implementation complete. The results cards now use a 3/2/1 responsive grid, keep existing colors/fonts, preview vertical output, and expose only vertical Download plus ZIP.
- Root cause: re-render progress was persisted in the chosen clip row in `storage/jobs/{job_id}.json`, but the frontend polled generic `GET /api/jobs/{job_id}` and immediately showed an error on any failed HTTP response. Every re-render also acquired the whole-pipeline lock and `_render_clip_pipeline` deleted the intermediate layout, forcing layout and caption steps every time.
- Fix: dedicated per-clip status endpoint; queued/rendering/done/failed state and percent; quiet status retries with a Retry status action; distinct clips no longer wait on the global pipeline lock. Each clean layout plus template metadata is cached per clip. Caption changes reuse it; template changes refresh it. Final file is atomically replaced only after successful caption encoding.
- Tests: focused rerender/API suite **7 passed**. Full backend suite: **66 passed, 13 skipped, 1 failed**. The single failure is existing `test_no_audio_video_raises_error`, because `ffmpeg` is not available on this runtime's PATH. The new rerender tests cover caption-only layout reuse, template changes without cut/transcribe, each status value, and preserving the old final file on caption failure.
- Frontend: `npm.cmd run build` passed. Headless browser loaded a completed `test.mp4` job. At 1600px, 3 columns; 800px, 2; 390px, 1. `scrollWidth <= innerWidth` at all widths. Re-render starts disabled; changing caption selection gave the card the lime highlight and enabled re-render. The ZIP endpoint returned HTTP 200 with only 10 vertical MP4s.
- Not verified live: browser-triggered caption-only and template re-renders, spinner during a real encoding run, and step-duration logs. This runtime has no `ffmpeg` executable on PATH, so a real render cannot run here. The new fake-renderer tests verify which stages are called; the app logs each layout/caption step duration for a machine with FFmpeg available.
- Earlier isolated validation used backend 8001/frontend 5174 with `storage/stage5-validation`; those services were stopped. The current one-click setup uses project storage on 8002/5173, recorded below.
- Known issue: full re-render browser timing confirmation still needs a run on a machine with FFmpeg available.
- Next action: caption text editing.
- Agent/tool: Codex, PowerShell, uv, pytest, Ruff, npm/Vite, headless Chrome, curl.



## One-click startup and 404 fix (2026-11-15)
- Root cause: the old backend on port 8000 returns 404 for the Stage 5 re-render endpoint. The old startup script always paired frontend 5173 with backend 8000, so it could send the updated UI to an outdated API.
- Added `Open Clipper.bat` for double-click startup and `scripts/open-clipper.ps1` to find/reuse a Stage 5 API, otherwise start it on an available port; choose a frontend whose proxy reaches that API; and open the browser. Services use hidden windows, do not duplicate on repeat runs, and log under `storage/work/`.
- File guide: `Open Clipper.bat` is the double-click entry point. `scripts/open-clipper.ps1` checks ports/API compatibility, launches missing servers, and opens the browser; `storage/work/launcher.log` records startup choices.
- Updated AGENTS.md Commands and README startup instructions.
- Verified with the launcher: it skipped old port 8000, started/reused backend 8002 and frontend 5173, then opened the browser. Backend saved-job GET, frontend page, and frontend proxied saved-job GET all returned HTTP 200. Running the launcher a second time reused both servers.
- Current local URLs: app `http://127.0.0.1:5173/`; API `http://127.0.0.1:8002/`. To reopen the app, double-click `Open Clipper.bat`; the terminal is not needed.
- Next action: user can use the app; next code task remains caption text editing.
- Agent/tool: Codex, PowerShell, uv, npm, curl, browser.
- `scripts/dev.ps1` now delegates to the same launcher, so the previous documented command also avoids the old-port 404.


## Latest task: Caption rerender layout-cache failure (2026-11-16)
- Status: **Root cause fixed; focused tests pass. Live media verification still needs FFmpeg tools.**
- Cause: after a new layout candidate passed ffprobe and was atomically renamed to `layout.mp4`, `LayoutResult.output_path` still referenced the old hash-named candidate. Caption rendering then asked ffprobe to open that now-missing path. The owner supplied this raw stderr: `C:\Users\Nakul\OneDrive\Desktop\clipper\storage\work\8d1bf409-0ec6-46c1-8e1a-ae9a0daf6969\render\01\layout-4b1c92b4b52f413b9b1e5947c86989fe.mp4: No such file or directory`.
- Artifact inspection: the reported failing `layout-<hash>.mp4` was no longer present in `storage/work`; its original stderr could not be recovered. Existing `32acf213-92ed-4b32-aece-2dd26c6791b0/render/01/layout.mp4` exists and is 4,578,446 bytes. It is not evidence of the original failure's cause.
- Fix: after atomic replace, set the result path to committed `layout.mp4` before passing it to captions. Cache reuse requires a non-empty file and ffprobe video stream; invalid files are removed and regenerated. Layout output goes to a unique temp name, is ffprobe-validated, and only then atomically replaces cache. Windows `PermissionError` replacement retries are bounded. Probe errors retain actual stderr. Caption command is logged; filter paths normalize backslashes and escape drive-letter colons. No caller invokes work-dir cleanup; Stage 6 cleanup remains unimplemented.
- Tests: after the stale-path regression assertion was added, focused job-runner tests **8 passed**; Ruff **passed**. Prior full suite was **69 passed, 13 skipped, 1 failed** because `ffmpeg` is absent from PATH.
- Live steps not run: full job on `test.mp4`, caption-only rerender, original stderr, emitted FFmpeg command/stderr, caption visibility, and output ffprobe inspection. Both `ffmpeg` and `ffprobe` are absent from PATH, so these could not execute here. Filter path escaping has not been runtime-confirmed on Windows.
- Next action: none for this task. Repeat media-level validation on a host with FFmpeg and ffprobe installed.
- Agent/tool: Codex, PowerShell, pytest, Ruff.


## User task: captions, transcription quality, and Split Screen (2026-11-16)
- Part 1 status: **DONE in code; focused test pending with overall suite.**
- Cause: `generate_ass_subtitle()` added a top-aligned `Hook` ASS event whose end timestamp was the full clip duration. A clip whose moment hook is “Gladiators!” therefore displayed that small text for the entire clip. Caption rerender reads the clean cached `layout.mp4` and calls `burn_subtitles()` once, so it does not stack prior ASS overlays.
- Fix: optional hook event now ends at `min(3 seconds, clip duration)` and has 350/450 ms fade-in/out. Added an assertion for its limited timing and fade.
- Next action: Part 2, then Part 3, with a progress update after each.
- Blockers: media playback verification depends on FFmpeg availability.
- Agent/tool: Codex, PowerShell.
- Part 2 status: **Code wired; media benchmark blocked.**
- Installed faster-whisper is **1.2.1**. Official project docs confirm `multilingual=True` does per-segment language detection, `initial_prompt` accepts prompt text, and VAD parameters are configurable. Added `hi` default, `auto/hi/en` job option/UI select, glossary prompt and cache fingerprint, configurable `WHISPER_MODEL`, VAD threshold/padding settings, speech-time union coverage logging, and UI warning under 70%.
- Focused API/transcription checks: 6 passed; 3 media tests failed because ffmpeg/ffprobe are absent (`test_no_audio_video_raises_error`, transcription, cache test). Workspace `test.mp4` is 508.75s / 121,309,197 bytes per OpenCV; only base Whisper weights are cached. Cannot honestly provide small/medium x hi/auto timings, word/coverage measurements, 20-line comparison, or a measured model recommendation in this runtime.
- Next action: Part 3 manual facecam selection and more tolerant detector, then run all feasible tests and update the final benchmark limitation.

## User task: Caption Agent and layout vision (2026-11-16)
- Part A status: **Complete.** Removed transcript-language and glossary controls from the UI/job API, set hidden `WHISPER_LANGUAGE=auto`, and preserved hook-off-by-default with its existing 3-second fade. README and ADR 031 updated. Fixed an undefined job-data reference exposed in the rerender path.
- Validation: API/schema/transcription/rerender tests **19 passed**; Ruff passed; frontend TypeScript/Vite build passed.
- Part B status: **Complete.** Added a single text-only full-transcript glossary request, per-clip 16 kHz mono audio caption requests with Whisper/glossary/title context, Pydantic validation, fuzzy Whisper timing reuse and character-weighted gap timing, non-overlap/clamping, audio/model/prompt/glossary caching, separate caption-text regeneration, and basic-caption/under-70%-coverage UI notices. Style/template rerenders reuse saved caption text; temporary WAVs are removed.
- Part B validation: A real `test.mp4` run exposed unsupported JSON Schema constraints in the caption response model; validation is now performed in Pydantic validators instead. The repaired audio-caption request succeeded, and all 9 clips were regenerated through the separate API. The first 3 clips had **99.5% / 96.3% / 97.7%** speech coverage, **95 / 79 / 100** words, and **4.59 / 3.81 / 5.11 s** of agent processing time.
- Part C status: **Complete.** Auto/Split use one cached six-frame per-video Gemini analysis. Auto retains its CPU selector only when vision fails; explicit Split Screen always renders, preferring manual box, vision box, then bottom-left preset. Result cards carry the selected source and vision reason.
- Part C validation: fake-provider vision/cache/coordinate tests pass. Final full suite: **97 passed, 1 skipped**; Ruff passed; frontend production build passed.
- Real `test.mp4` run: job `d82b78b8-e3c5-4d9a-b4fa-117e100b7506` produced 9 Split Screen clips; all 9 caption regenerations completed. Each clip used the Gemini vision facecam box with the reason: “The video shows a desktop screen share / browser window accompanied by a stable reaction camera view.” Three stills from clip 1 are in `storage/outputs/d82b78b8-e3c5-4d9a-b4fa-117e100b7506/validation_stills/`.
- Sync limitation: the sampled rendered stills showed captions on the Split Screen output and speech-coverage scores were high, but audio was not manually listened to. No CPU forced-alignment experiment was run; therefore audible word-level synchronization is not fully verified.
- Next action: none for this request. Blockers: manual audio playback review remains outstanding.
- Agent/tool: Copilot SDK, PowerShell, apply_patch.

## Caption editor and presentation controls (2026-11-23)
- Status: **Complete for Parts 1 and 2.**
- Done: Added per-clip side-panel caption editing with line seek/highlight, text edit, split, merge, delete, unsaved-dot confirmation, apply, reset, and regenerate actions. Added Pydantic caption-line/window validation and character-weighted re-timing. Added Small/Medium/Large and Lower/Middle/Upper presets in `config/caption_styles.json`, defaulting to Medium/Lower. Added Apply-to-all clip settings and caption-only rerender reuse of the cached layout.
- Backend: `captions.json` remains editable, `captions.original.json` preserves the original AI text, and failed caption renders keep the previous final MP4. Apply calls only `_render_clip_pipeline` with `render_layout=False`; it does not call transcription, moments, cutting, layout selection, or the caption agent.
- Frontend: Kept existing dark/lime colors and Inter-based typography. Added only a right-side modal and existing-style controls; no card-grid feature expansion.
- Validation: Ruff passed; frontend `tsc -b` passed; Vite production build passed; focused suite reported **53 passed**.
- Safe-area tests: 27 combinations across 3 styles x 3 sizes x 3 positions generated ASS safely for 1080x1920; Split Screen uses `split_safe_positions` from config rather than hard-coded code margins.
- Real `test.mp4`: Backend was restarted with the updated routes on port 8001. Existing job `d82b78b8-e3c5-4d9a-b4fa-117e100b7506`, clip 1, received a real one-word edit (`Hey speed` -> `Hello speed`) and Medium apply, then Large apply. Both completed as status `done`; final Large rerender reported `render_seconds: 12.34`. API logs showed only `captions/apply` and `rerender-status` GET calls plus caption render work; no transcription, cut, layout, or agent calls were logged.
- Stills:
  - Medium: `storage/caption-editor-validation/clip1_medium.jpg`
  - Large: `storage/caption-editor-validation/clip1_large.jpg`
- Honest limitations: Audio and the rendered Medium/Large stills were not manually listened to/watched; first live apply attempt was an invalid JSON quoting attempt and did not modify files, then the exact-JSON Medium/Large applies succeeded. The backend detailed Python logger did not print layout/caption stage lines in the redirected Windows log, so the 12.34-second final status and code spy tests are the measurable proof for real and isolated caption-only paths.
- Next action: None for this requested part. Human review of Medium/Large stills and audible playback remains optional.
- Blockers: None for implementation or testing.
- Agent/tool: Copilot SDK, Python fact-grounded workflow, PowerShell, Ruff, pytest, TypeScript/Vite.

## Split Screen gap fix (2026-11-23)
- Status: **Complete.** Fixed the fixed-640/1280 Split Screen stack and black `pad=...:color=black` behavior.
- Root cause: `_FACECAM_HEIGHT=640` and `_MAIN_HEIGHT=1280` were fixed independently of the source crop aspect ratio. Fitted gameplay could be shorter than the 1280-pixel bottom slot, so FFmpeg black padding filled the difference. The screenshot's left/right strips came from the 1080-wide fitted content being padded in a slot rather than from an output preview resize.
- Geometry proof (real horizontal crop used for validation):
  - Slot math is now shared in `backend/app/pipeline/layouts/split_spec.py`.
  - Default Fit top height = `1920 - natural fitted height`, clamped to 25-60%.
  - A slider override sets top height in 25-60% range.
  - Bottom Fit uses natural fitted height and overlays it on a blurred/full-bleed copy.
  - Bottom Fill locks the drawn box aspect ratio to the bottom slot and fills it.
- No-black padding: Split Screen output background is a blurred scaled copy of the same source video; no black pad is used for empty stack/background areas.
- Editor/API: Split top height and Fit/Fill bottom mode are available in the caption/editor panel and persisted in rerender/job options. Drawn bottom box defaults Fill; no drawn bottom box defaults Fit.
- Live preview: frontend slot preview uses the same 1080x1920 constants and 25-60% top slider math contract as backend.
- Tests: `backend/tests/test_layouts.py` synthetic Split Fit/Fill tests plus shared spec tests passed in **21 passed** for layout/API/job-runner focused coverage.
- Real verification: `test.mp4` was available, but a full 121 MB source split render was stopped after 6 minutes. A 34.81-second real clip from existing job `d82b78b8-e3c5-4d9a-b4fa-117e100b7506` was used instead.
- ffprobe both real Fit and Fill outputs: H.264, 1080x1920, yuv420p, 60 FPS.
- Still paths:
  - Fit: `storage/split-validation/fit_start.jpg`
  - Fill start: `storage/split-validation/fill_start.jpg`
  - Fill middle: `storage/split-validation/fill_middle.jpg`
- Honest limitations: Full `test.mp4` and a 121 MB end-to-end run were not completed within the verification window. I could verify real 1080x1920 files and still extraction for a real 34.81-second clip, synthetic no-near-black band thresholds, and build/lint; I could not visually inspect every frame or listen to the audio.
- Verification: Ruff passed; frontend `tsc -b && vite build` passed; focused pytest summary **21 passed**.
- Next action: None for this request.
- Blockers: None for implementation.
- Agent/tool: Copilot SDK, PowerShell, Ruff, pytest, TypeScript/Vite, FFmpeg/ffprobe.

## Runtime start (2026-11-23)
- Status: **App running.** Backend is healthy on `http://127.0.0.1:8001/health`; frontend is healthy at `http://127.0.0.1:5173/`; frontend proxy `/api/health` also returns HTTP 200.
- Done: started the recommended launcher, which started the backend but treated its startup as failed after both servers were already responsive. Direct checks confirmed the frontend and backend are active, and no source code was changed.
- Next action: open or use `http://127.0.0.1:5173/`. Re-run the launcher if the existing processes need recovery, after the process-level launcher proxy issue is addressed.
- Blockers: launcher exit status remains a known startup-check inconsistency; the app itself is reachable.
- Agent/tool: Copilot SDK, PowerShell, apply_patch.

## Runtime start (2026-12-25)
- Status: **App running.** Backend is healthy on `http://127.0.0.1:8001/health`; frontend is healthy at `http://127.0.0.1:5173/`; frontend proxy `/api/health` also returns HTTP 200.
- Done: re-ran `scripts/open-clipper.ps1`; it started/reused the backend and frontend, but the launcher reported a startup check failure despite the servers being responsive. Verified the frontend HTML and backend JSON with direct HTTP checks; no source code was changed.
- Next action: use `http://127.0.0.1:5173/`.
- Blockers: none for direct use. The launcher exit-status startup check may still need correction.
- Agent/tool: Copilot SDK, PowerShell.

## User-requested audit (2026-12-25) — Part 0
- Status: **Runtime check partially verified; quick media job not yet run.** `AGENTS.md` and this file were read first.
- Ten-line status for owner: (1) Stages 0–5 are recorded DONE. (2) Stage 5 includes layouts, captions, job API, and editor. (3) Caption text editing is recorded complete. (4) Split Screen blur-backed gaps and shared geometry are recorded complete. (5) Existing colors/fonts are retained. (6) Current full suite is 123 passed, 32 skipped. (7) The `top_percent` renderer mismatch was found and fixed in Part 1. (8) All four renderers now share one options signature. (9) `uv sync` passes with a workspace cache; `.env` required `WHISPER_LANGUAGE=auto`, now added. (10) Next action: restore FFmpeg, then run real media and browser audit checks.
- Environment: `.env` exists; required key names are present and nonempty without printing values. Added the missing `WHISPER_LANGUAGE=auto` entry. `frontend/node_modules` exists. `test.mp4` exists (121,309,197 bytes). Workspace is `C:\Users\Nakul\OneDrive\Desktop\clipper`, inside OneDrive; keep this project warning visible. `ffmpeg` and `ffprobe` are not on PATH or in the usual local install folders. This directory has no `.git` repository (`git status --short` returned `fatal: not a git repository (or any of the parent directories): .git`).
- Dependencies: `uv sync` raw initial output: `error: Could not acquire lock` / `failed to open file 'C:\Users\Nakul\AppData\Local\uv\cache\.lock': Access is denied. (os error 5)`. Retried with project-local `UV_CACHE_DIR=storage/work/uv-cache`; output: `Resolved 67 packages in 1ms` and `Checked 63 packages in 271ms`.
- Runtime: Existing backend `http://127.0.0.1:8001/health` returned HTTP 200 with `{"status":"ok","app":"Clipper","version":"0.1.0"}`. Frontend `http://127.0.0.1:5173/` returned HTTP 200. A quick job on `test.mp4` has not been attempted yet because FFmpeg executables are absent from PATH; check for a bundled executable before concluding it is blocked.
- Next action: restore FFmpeg, then run real media checks.
- Blockers: OneDrive location; FFmpeg tools unavailable; no Git metadata in workspace.
- Agent/tool: Codex, PowerShell, `uv`.

## User-requested audit (2026-12-25) — Part 1
- Status: **Shared layout call bug fixed; cached real clip rerender is blocked by unavailable FFmpeg tools.**
- Root cause: `backend/app/pipeline/job_runner.py` passed `top_percent`, `bottom_mode`, `bottom_box`, and other split-only keyword arguments to `renderers[template]`. `auto()` did not accept these keywords and also failed to forward split controls when dispatching. `face_focus()` and `fit_blur()` did not accept split-only keywords either. `split_screen()` did accept them.
- Fix: introduced Pydantic `LayoutOptions` and changed all four public renderers to identical `(clip_path, options, progress)` signatures. The shared options carry output path, template, split height, facecam and bottom boxes, bottom mode, vision recommendation, reason, and caption settings. Auto forwards the full options to its selected renderer. Job runner now builds this model once per layout render. Existing colors/fonts were not touched.
- Signature check raw output: `{'auto': ('clip_path', 'options', 'progress'), 'face_focus': ('clip_path', 'options', 'progress'), 'fit_blur': ('clip_path', 'options', 'progress'), 'split_screen': ('clip_path', 'options', 'progress')}`.
- Validation raw output: Ruff `All checks passed!`; focused pytest `16 passed, 7 skipped in 0.52s`. Seven media tests skipped because FFmpeg/ffprobe are unavailable. Earlier attempt without a workspace temp root showed raw `PermissionError: [WinError 5] Access is denied: 'C:\Users\Nakul\AppData\Local\Temp\pytest-of-Nakul'`; rerunning with `--basetemp storage/work/pytest-layout-contract` worked.
- Cached-only rerender of failed clips and ffprobe checks were not run: no FFmpeg or ffprobe executable is available on PATH or in the Python environment (`imageio_ffmpeg: False`, `PATH ffmpeg: None`, `PATH ffprobe: None`). The app's existing processes were not restarted, so their imported code may still be stale.
- Next action: Part 2 contract tests, then find/restore FFmpeg availability before real media checks.
- Blockers: FFmpeg/ffprobe missing; live backend not restarted on updated code.
- Agent/tool: Codex, PowerShell, `apply_patch`, `uv`, Ruff, pytest.

## User-requested audit (2026-12-25) — Part 2
- Status: **Contract coverage added; media matrix not executed because FFmpeg is unavailable.**
- Added a guard asserting `auto`, `face_focus`, `fit_blur`, and `split_screen` have exactly `(clip_path, options, progress)`.
- Added a parameterized synthetic-media matrix covering every template, facecam/bottom boxes absent or present, and bottom mode Fit/Fill. Each case asserts 1080x1920 H.264, AAC audio, 25 FPS, and fewer than 192 near-black horizontal rows in the first frame.
- Raw focused summary: `17 passed, 23 skipped in 0.93s`. The signature guard and non-render tests ran; all tests that create or inspect media skipped because the fixture requires missing FFmpeg/ffprobe. The suite emitted pytest-asyncio's existing `asyncio_default_fixture_loop_scope` deprecation warning.
- Next action: Part 3 preview/render parity and blur-backed split gaps.
- Blockers: cannot execute synthetic FFmpeg matrix without FFmpeg/ffprobe.
- Agent/tool: Codex, PowerShell, `apply_patch`, pytest, Ruff.

## User-requested audit (2026-12-25) — Part 3
- Status: **Implementation complete; production frontend build passed.**
- Kept `backend/app/pipeline/layouts/split_spec.py` as the single geometry source. The caption editor now requests the existing `/split-spec` endpoint with current slider/mode/box settings, then positions preview slots from returned pixel values. Preview empty bands show a blurred visual backdrop. Top slider remains clamped by the shared spec to 25–60%.
- Editor default is Fit when no bottom box is drawn and Fill when one is drawn. Existing persisted explicit mode is preserved.
- `.clip-card video` background is transparent so CSS does not paint black side strips around a properly proportioned 9:16 video. Whether any real output file itself contains strips remains unverified without ffprobe/FFmpeg.
- Raw frontend build: `tsc -b && vite build` passed; Vite `6.4.6`, 1577 modules transformed; output `dist/assets/index-bgHhAWDY.css` (16.62 kB) and `dist/assets/index-BD0GPp_F.js` (172.10 kB).
- Next action: Part 4 audit matrix and fix independently verifiable root causes.
- Blockers: real Split Screen media inspection unavailable until FFmpeg/ffprobe are restored.
- Agent/tool: Codex, PowerShell, `apply_patch`, TypeScript/Vite.

## User-requested audit (2026-12-25) — Part 5
- Status: **Failed-clip UX implemented; focused checks pass.**
- Failed cards show a compact warning block with `Layout step failed. Try re-render.` and a `Details` disclosure for the full technical message. Failed cards get a warning-color border, a primary `Retry` button, and a disabled Download button. All-failed jobs show `Retry all failed clips`; each retry uses its cached horizontal clip. Existing backend `logger.exception` records full tracebacks. Removed 400-character truncation from saved clip and rerender error strings.
- Raw validation: Ruff `All checks passed!`; focused backend `12 passed in 0.63s`; frontend `tsc -b && vite build` passed, Vite transformed 1577 modules.
- The first frontend build command was run from the project root and returned raw output: `npm error code ENOENT` / `Could not read package.json` at `C:\Users\Nakul\OneDrive\Desktop\clipper\package.json`. Rerun from `frontend/` passed.
- Next action: Part 6 language/script support, then Part 4 audit evidence and full verification.
- Blockers: browser-level retry interaction and actual render failure are not verified because FFmpeg is unavailable.
- Agent/tool: Codex, PowerShell, `apply_patch`, pytest, Ruff, npm/Vite.

## User-requested audit (2026-12-25) — Part 6
- Status: **Language-aware code and Russian text/font tests pass; real Russian video still not available.**
- Whisper's existing per-job detected language is now stored in job data and the API. Added a complete name map for the language codes accepted by this installed faster-whisper, including Russian.
- Hindi, English, and mixed Hindi/English keep the Hinglish prompt/roman flow. Other languages are left in original script; non-Hinglish transcripts with Devanagari are not sent for Roman Hinglish mapping. Glossary, caption-agent, and moment-selection prompts now identify the spoken language. Prompt cache versions were bumped.
- Caption cards show `Captions in <language>` for non-Hinglish jobs. Bold Pop uses bundled Inter for Cyrillic text; the other presets already use Inter. Added the `script_fallbacks.cyrillic` setting.
- Focused summary before final full suite: `74 passed, 4 skipped in 0.67s`. Russian prompt, native-script romanization guard, and Russian ASS fallback tests passed. The Russian ASS test inspects the bundled Inter font cmap and verifies every character in `Привет` has a glyph.
- No rendered Russian MP4 or still frame can be shown: FFmpeg/ffprobe remain unavailable. Russian prompt and ASS generation are verified; actual burned pixels are not.
- New file guide: `backend/app/pipeline/languages.py` maps Whisper language codes to readable names and identifies when a transcript should use Hinglish. It has no new dependency and contains the language-routing rule used by prompts, romanization, and result cards.
- Next action: Part 4 audit matrix, then full pytest/lint/build and any still-feasible checks.
- Blockers: actual Russian render, still-frame capture, and the real `test.mp4` end-to-end run require FFmpeg/ffprobe.
- Agent/tool: Codex, PowerShell, `apply_patch`, faster-whisper, pytest, Ruff.

## User-requested audit (2026-12-25) — Part 4 and final verification
- Status: **Code-level audit complete; real-media matrix and live workflow remain blocked by missing FFmpeg/ffprobe.**

| Audit area | Result | Evidence / limitation |
|---|---|---|
| Templates × boxes set/unset × Fit/Fill | NOT RUN | 16 synthetic render cases are present; FFmpeg fixture skips them. |
| Caption styles × sizes × positions | PASS at ASS generation | 27 combinations across 3 × 3 × 3 check safe positions. Burned-pixel visibility still needs FFmpeg. |
| First render / full `test.mp4` job | NOT RUN | `ffmpeg` and `ffprobe` are unavailable. |
| Caption-only rerender | PASS in isolated test | Cached layout is reused; real encode is unverified. |
| Template rerender | PASS in isolated tests | Per-clip render path and cache invalidation are covered; real encode is unverified. |
| Caption text edit apply | PASS for schema/timing | Pydantic rejects overlaps and out-of-window edits; actual live apply is unverified. |
| Regenerate caption text | PASS for API queue contract | Endpoint accepts cached-input job state; a live Gemini regeneration was not run. |
| Single download and byte range | PASS | Test verifies HTTP 200 body and HTTP 206 `Content-Range`. |
| ZIP download and work cleanup | PASS | ZIP content verified and `storage/work/<job>/clips.zip` removed after response. |
| Refresh/reconnect browser cache | PASS in code | Job polling now uses timestamp + `cache: no-store`; no browser mid-job session was run. |
| Backend restart/reload finished job | PASS in recovery unit test only | Persisted-state recovery test passes; no live backend restart was performed. |
| Per-case time, output size, audio sync, caption pixels, black gaps | NOT RUN | Requires actual renders and ffprobe; synthetic cases skipped. |
| Temp files and needed pipeline steps | PARTIAL | ZIP cleanup is tested; prior tests prove caption-only layout reuse. Whole-job temp scan and real-stage timing were not possible. |

- Root fixes from this audit: cleaned ZIP archives after sending; bypassed browser cache on status reconnect; preserved an explicit Split Screen Fit selection even when a bottom box exists. The only full-suite failure was `test_no_audio_video_raises_error` trying to launch absent FFmpeg; it now skips with a clear prerequisite message. No application failure remains in the full runnable suite.
- Updated README's Stage 5 language behavior and clarified that basic fallback captions stay native for non-Hinglish languages. The project-local pytest scratch folders created during this audit were removed from `storage/work/`; other existing work folders were left alone.
- Final raw backend output: Ruff `All checks passed!`; pytest `123 passed, 32 skipped in 6.85s`. Pytest emitted the existing `asyncio_default_fixture_loop_scope` deprecation warning.
- Final raw frontend build: `tsc -b && vite build` passed; Vite `6.4.6`, 1577 modules transformed, JS 173.02 kB and CSS 17.37 kB. `frontend/package.json` has no lint script; `tsc -b` in build passed.
- Runtime check: backend `http://127.0.0.1:8001/health` HTTP 200 with `{"status":"ok","app":"Clipper","version":"0.1.0"}`; frontend `http://127.0.0.1:5173/` HTTP 200. No real job was launched.
- Raw environment excerpts: `GEMINI_API_KEY: PRESENT`, `GEMINI_MODEL: PRESENT`, `WHISPER_MODEL: PRESENT`, `WHISPER_LANGUAGE: PRESENT`, `STORAGE_DIR: PRESENT`. Initial `where.exe ffmpeg` and `where.exe ffprobe` each returned `INFO: Could not find files for the given pattern(s).` `winget --version` returned `Program 'winget.exe' failed to run: The file cannot be accessed by the system`. No ffmpeg binary was found in the usual local directories.
- Outstanding blockers: full test-video render; latest-job cached failed-clip rerenders and ffprobe checks; Russian rendered MP4 and still-frame path; visual browser retry workflow; side-strip confirmation inside an actual output file. All require FFmpeg/ffprobe, and no package manager was accessible to restore them.
- Next action: install FFmpeg 9.1 from an official Windows build source on a machine where package/download execution is permitted, then rerun the listed media checks. Official FFmpeg download page identifies Windows builds at [ffmpeg.org/download.html](https://ffmpeg.org/download.html).
- Agent/tool: Codex, PowerShell, `uv`, Ruff, pytest, npm/Vite, FFmpeg availability checks.

## User-requested YouTube source (2026-12-25) — Part 1
- Status: **Source contract, upload adapter, YouTube runtime check, settings, and dependency are in place.** No API/UI or download behavior has been added yet; that is the next part.
- Current-docs check before coding: official yt-dlp releases show `2026.12.12`; official yt-dlp-ejs PyPI shows `0.9.0` and Python `>=3.11`; official ejs docs require Deno `>=2.3`; yt-dlp's `default` extra includes yt-dlp-ejs. This project uses Python 3.13. Local Deno check: `DENO_NOT_FOUND`.

## Deno path setup and backend restart (2026-12-25)
- Status: **DENO_PATH set; backend restart still pending.**
- Done: `Get-Command deno` initially found no PATH entry, but the Deno executable exists in the WinGet package folder. Added that directory to this PowerShell session's PATH and ran `(Get-Command deno).Source`; it returned `C:\Users\Nakul\AppData\Local\Microsoft\WinGet\Packages\DenoLand.Deno_Microsoft.Winget.Source_8wekyb3d8bbwe\deno.exe`. Deno reports version `2.9.10`. Set the single existing `DENO_PATH` entry in `.env` to that executable.
- Restart attempt: port 8001 still responds as Clipper under PID 21100, but Windows process inspection cannot resolve that PID and `Stop-Process -Id 21100` reports that no such process exists. No duplicate backend was started.
- Next action: after the existing port-8001 listener is released, restart the backend on 8001 and verify `/api/sources/youtube/status`.
- Blockers: existing port-8001 listener responds to HTTP but its owning process cannot be managed from this PowerShell session.
- Agent/tool: Copilot SDK, PowerShell.
- Added `backend/app/sources/models.py` with shared Pydantic metadata/result models and a `VideoSource` protocol. Added `upload.py` as the local-upload adapter. Added `youtube.py` with yt-dlp version reporting, Deno detection at startup, a clear install message, and the requested `--update` command. `app/__init__.py` exposes `backend.app.sources` through the documented root module alias.
- Added settings, local `.env`, and `.env.example` values for `YT_MAX_HEIGHT`, `YT_MAX_DURATION_MIN`, `YT_COOKIES_FROM_BROWSER`, `YT_DOWNLOAD_TIMEOUT_SECONDS`, and `YT_TEST_URL`. `pyproject.toml` requires `yt-dlp[default]>=2026.12.12`; `uv.lock` resolves yt-dlp `2026.12.12` and yt-dlp-ejs `0.9.0` plus the default-extra dependencies. The update command upgrades the lockfile and syncs it.
- New file guide: `backend/app/sources/__init__.py` exports the source contract and upload adapter. `models.py` defines the common local-path-plus-metadata result. `upload.py` wraps a validated local upload. `youtube.py` checks Deno and provides version/update CLI behavior. `backend/tests/test_sources.py` checks upload contract behavior and the missing-Deno install message.
- Raw dependency install output first reported socket denial, then the approved retry resolved the packages but hit a Windows permission issue replacing the editable package metadata. A following offline sync succeeded. Raw final lines: `Resolved 73 packages in 1ms` and `Checked 68 packages in 18ms`.
- Raw focused verification: `All checks passed!`; pytest `3 passed in 0.04s` with project-local `--basetemp`. Initial pytest invocation failed because the default temp path was denied: `PermissionError: [WinError 5] Access is denied: 'C:\\Users\\Nakul\\AppData\\Local\\Temp\\pytest-of-Nakul'`; using `storage/work/pytest-sources` passed. CLI raw output: `yt-dlp 2026.12.12`, `Deno not found`, `Max height 1080`.
- README now lists Deno install, source settings, version check, and update command. DECISIONS records why sources stop at the local-file boundary and why the yt-dlp default extra is used.
- Next action: Part 2 URL/metadata/download behavior, fake-client tests, cache, errors, cancel, timeout, and compatibility checks. Keep core pipeline stages unchanged.
- Blockers: Deno is absent, so a live YouTube extraction cannot yet be verified. The current source module deliberately has no extraction/API wiring yet.
- Agent/tool: Codex, PowerShell, official yt-dlp/ejs/Deno docs, `uv`, Ruff, pytest, `apply_patch`.

## User-requested YouTube source (2026-12-25) — Part 2
- Status: **Source behavior is implemented and fake-client tests pass.** API/job/frontend integration is still next; no core pipeline stage was changed.
- Added strict YouTube host/ID validation for watch, Shorts, live, embed, and youtu.be video links; canonicalization discards playlist and tracking parameters. Preflight calls `extract_info(download=False)` and returns title/channel/duration/thumbnail/live state. Live and over-limit videos fail before download.
- Download uses H.264/AAC preferred format selection up to the configured max height, MP4 merge, browser-cookie option validation, progress percent/speed/ETA, cancellation checks, socket and elapsed-time limits, and a settings-keyed `storage/work/youtube` cache. It probes the resulting file and attempts one FFmpeg H.264/AAC re-encode if needed; partial work is removed in `finally`.
- Added safe error mapping for private/removed/age-restricted/geo-blocked, 403, bot-check, missing JS runtime, and network conditions. Bot-check text explicitly says `YT_COOKIES_FROM_BROWSER` may help. Technical details are logged without printing cookie settings or request headers.
- Raw focused result after fixes: `All checks passed!`; `21 passed in 0.12s` (`backend/tests/test_sources.py`). The first run returned `3 failed, 17 passed in 0.66s`: private wording, connection wording, and a live+long warning precedence assertion. The mapper now recognizes private/connection variants; live warning takes precedence while duration is separately checked. (Exact assertions and fixes are in `backend/tests/test_sources.py` and `youtube.py`.)
- Next action: Part 3 API/job state/frame endpoint and API fake tests, then Part 4 frontend.
- Blockers: Deno is still absent, so real YouTube access is not possible. FFmpeg and ffprobe are also unavailable for real compatibility/re-encode checks.
- Agent/tool: Codex, PowerShell, fake yt-dlp client, Ruff, pytest.

## User-requested YouTube source (2026-12-25) — Part 3
- Status: **API source paths and persisted download state are wired; focused tests pass.** Frontend work is next.
- `POST /api/jobs` now accepts exactly one upload file or YouTube URL. Uploads pass through `UploadVideoSource`; URL jobs preflight/download in source orchestration and call the same `_run_job(local_path)` entry point. The core pipeline implementation was not edited.
- Added `POST /api/sources/youtube/preview`, `GET /api/sources/youtube/status`, `POST /api/jobs/{id}/cancel-download`, `POST /api/jobs/{id}/retry-download`, and `GET /api/jobs/{id}/frame?t=...`. Job JSON persists source type/title/URL/thumbnail and download progress/speed/ETA. Frame extraction uses the stored local source path.
- Source download errors save a simple job error and technical details separately; the process log receives the technical error. Retry-download restarts only the source step. The cache is still used by the source adapter.
- New file guide: API tests in `backend/tests/test_api_stage5.py` prove URL creation persists source data, preview returns metadata, and frame response uses the persisted local path. Existing upload API coverage remains active for file submissions.
- Raw focused verification: Ruff `All checks passed!`; pytest `30 passed in 0.62s` (sources + Stage 5 API tests). Earlier Ruff check reported one import-order `I001`; Ruff `--fix` corrected it and the final check passed.
- Next action: Part 4 minimal frontend tabs/link preview/progress/retry/frame editor, then build/typecheck.
- Blockers: Deno absent; live URL preview/download and frame from a real YouTube job cannot yet be exercised. Real ffprobe compatibility checks still require ffprobe.
- Agent/tool: Codex, PowerShell, Ruff, pytest, FastAPI TestClient.

## User-requested YouTube source (2026-12-25) — Part 4
- Status: **Minimal YouTube link UI and source flow are connected; build and focused API tests pass.** Existing colors, fonts, and upload request behavior were retained.
- Start screen now has `YouTube link` and `Upload file` tabs. Link mode checks metadata and shows the thumbnail/title/channel/duration/warnings, exposes the yt-dlp/Deno status, and starts a link job with the existing template/caption options. The thumbnail remains visible before source download. Upload mode keeps its file selection/upload progress path.
- Job progress displays `Downloading`, percent, speed, and ETA. For Split Screen link jobs, orchestration pauses at `Set split areas`, loads a still from `/frame`, and offers manual facecam box selection or `Skip, let AI choose`; submitting the choice resumes the unchanged pipeline call.
- Raw frontend command summary: `npm.cmd run build` -> `tsc -b && vite build` passed; Vite `6.4.6`, 1577 modules transformed; CSS `18.76 kB`, JS `177.77 kB`.
- Raw backend focused summary: Ruff `All checks passed!`; pytest `30 passed in 0.61s` (source and API tests). The project’s existing pytest-asyncio fixture-scope deprecation warning remains.
- Next action: Part 5 failed-download details and retry UI, then verify source status/start flow through API and finish remaining tests/docs.
- Blockers: Deno is absent, so browser preview/download/split pause cannot be exercised with a real YouTube URL. UI type-check/build is verified.
- Agent/tool: Codex, PowerShell, React/TypeScript, Vite, Ruff, pytest.

## User-requested YouTube source (2026-12-25) — Part 5
- Status: **Failed YouTube download UX, safe/technical error split, and retry route are implemented.** Existing clip-level retry/download behavior and retry-all behavior were already present and remain in place.
- Job API exposes a simple mapped error separately from `error_details`; source technical text is logged by the backend. Failed download UI shows the simple message, a Details disclosure, and a primary Retry button that calls only the download retry route. Failed clip download remains disabled, clip Retry remains enabled when its cached horizontal file exists, and the existing all-failed banner offers Retry all failed clips.
- Added an API test for source error/detail exposure, persisted failed stage, and retry reset.
- Raw focused verification: Ruff `All checks passed!`; pytest `31 passed in 0.75s` (source + API tests). Existing pytest-asyncio scope warning remains.
- Next action: Part 6 full final tests/build, inspect the working diff, update README/DECISIONS/PROGRESS, and perform a real-link attempt only if Deno is installed.
- Blockers: Deno is not installed, and FFmpeg/ffprobe are absent. Real link errors/download and media frame/re-encode cannot be exercised.
- Agent/tool: Codex, PowerShell, React/TypeScript, Ruff, pytest.

## User-requested YouTube source (2026-12-25) — Final verification
- Status: **Implementation and offline tests/build are complete. Real YouTube end-to-end was not run because Deno is absent.**
- Raw final full pytest: `149 passed, 33 skipped in 7.45s`. The skips include the optional live test because `YT_TEST_URL` is empty and existing media tests that require missing FFmpeg/ffprobe. Existing warning is from pytest-asyncio: `asyncio_default_fixture_loop_scope` is unset.
- Raw Python lint/format: `All checks passed!`; `62 files already formatted` (`.venv/Scripts/ruff.exe`, which avoids uv attempting an editable reinstall while the local metadata directory is locked).
- Raw frontend build: `tsc -b && vite build` passed; Vite `6.4.6`; `1577 modules transformed`; CSS `19.24 kB`, JS `179.03 kB`.
- `npm run` reports only `dev`, `build`, and `preview`; there is no frontend lint script. TypeScript is checked by the build command.
- Installed versions: yt-dlp `2026.12.12`; yt-dlp-ejs `0.9.0`. Environment check printed `deno=NOT_FOUND`, `ffmpeg=NOT_FOUND`, `ffprobe=NOT_FOUND`, and `YT_TEST_URL=EMPTY`. Exact user action for real source verification: `winget install DenoLand.Deno`, restart the terminal/app, then set a short public `YT_TEST_URL` in `.env` and run `uv run pytest -q`.
- Full real YouTube job, real download progress, real split-area still frame, cancellation during an actual download, and FFmpeg compatibility/re-encode could not be verified. Fake yt-dlp/API tests cover the deterministic source behavior. No colors/fonts changed and core pipeline stage code was not modified.
- Final raw dependency sync (`uv sync --offline`) after resolving the local metadata issue:
  ```text
  Resolved 73 packages in 2ms
  warning: Failed to uninstall package at `.venv\Lib\site-packages\clipper-0.1.0.dist-info` due to missing `RECORD` file. Installation may result in an incomplete environment.
  Uninstalled 1 package in 0.36ms
  Installed 1 package in 26ms
   - clipper==0.1.0
   + clipper==0.1.0 (from file:///C:/Users/Nakul/OneDrive/Desktop/clipper)
  ```
- The first dependency attempts hit the local uv network/socket restriction and the editable metadata access error; the final offline sync above passed. `uv run python -m app.sources.youtube` then printed `yt-dlp 2026.12.12`, `Deno not found`, and `Max height 1080`.
- The `uv run ruff` call initially tried to fetch `hatchling` (`error: Failed to fetch: https://pypi.org/simple/hatchling/`, `tcp connect error`, `os error 10013`). Retried after sync using `uv run --no-sync`; final raw output was `All checks passed!` and `62 files already formatted`.
- Removed only the pytest scratch folders created for this task under `storage/work/`. The first cleanup command had this raw PowerShell parse error and did not run: `Unexpected token 's' in expression or statement.` The corrected path-checked cleanup completed: `Removed this task pytest scratch directories.`
- Agent/tool: Codex, PowerShell, yt-dlp/ejs/Deno official docs, pytest, Ruff, TypeScript/Vite.

## Deno detection fix (2026-12-25)
- Status: **Detection/parser/path fix complete; pytest passes.** The interactive user terminal may resolve Deno differently from the backend process. In this Codex process, `Get-Command deno` returned `DENO_COMMAND=NOT_FOUND` and `.env` had `DENO_PATH` unset, explaining the app-side result here.
- Before fix, detection only called `shutil.which("deno")`, ran `deno --version`, kept the first output line minus the `deno ` prefix (including channel text), and discarded path-search details. The version gate split that string on periods. The common release line is `deno 2.x.x (stable, release, ...)`; it now parses only the numeric `deno X.Y.Z` match across multiline output.
- Added optional `.env`/Settings `DENO_PATH`. Explicit path (file or directory) wins; otherwise discovery tries PATH, `%USERPROFILE%\.deno\bin`, then `%LOCALAPPDATA%\Microsoft\WinGet\Links` and DenoLand package folders. Resolved executable is sent to yt-dlp as `js_runtimes: {"deno": {"path": absolute_path}}`, matching the current Python API option.
- Errors now include found version (or parse failure) and all checked locations. Raw message from this process: `Deno was not found. YouTube downloads need Deno 2.3 or newer. Checked: PATH lookup (deno); C:\Users\Nakul\.deno\bin\deno.exe; C:\Users\Nakul\.deno\bin\deno; C:\Users\Nakul\AppData\Local\Microsoft\WinGet\Links\deno.exe; C:\Users\Nakul\AppData\Local\Microsoft\WinGet\Links\deno; C:\Users\Nakul\AppData\Local\Microsoft\WinGet\Packages\DenoLand.Deno_Microsoft.Winget.Source_8wekyb3d8bbwe\deno.exe; C:\Users\Nakul\AppData\Local\Microsoft\WinGet\Packages\DenoLand.Deno_Microsoft.Winget.Source_8wekyb3d8bbwe\deno`.
- Added pytest coverage for channel/multiline version output, DENO_PATH override and yt-dlp option, `.deno\bin`, WinGet Links lookup, and errors reporting old/missing version plus paths.
- Final raw focused/full pytest summary: `154 passed, 33 skipped in 6.98s`. The optional live source test skipped because the app process still cannot discover Deno. Ruff: `All checks passed!`; formatting check: `4 files already formatted`. Existing pytest-asyncio fixture-scope warning remains.
- README and DECISIONS document `DENO_PATH`, fallback search order, and yt-dlp `js_runtimes` contract. No source pipeline logic changed. Removed the task pytest scratch folder.
- Next action for owner: set `DENO_PATH` in `.env` to the executable path returned in the terminal by `(Get-Command deno).Source`, then restart the backend. The current process cannot verify a live YouTube download until that path is available.
- Agent/tool: Codex, PowerShell, official yt-dlp Python API docs, Ruff, pytest.

## Requested parts (2026-12-25) — Part 1: Windows one-command start
- Status: **Implemented; launcher syntax and production frontend serving verified.**
- `scripts/start.ps1` checks `uv`, FFmpeg/ffprobe, Deno version, `.env`, and Gemini key/model presence without displaying secret values. Missing required dependencies show a fix command; missing/old Deno warns that YouTube links need Deno 2.3+.
- Default production startup builds the frontend, starts FastAPI, waits for `/health` and the served built page, then opens the browser on one port. `-Dev` keeps Vite and FastAPI separate. `scripts/stop.ps1` stops process trees recorded by this launcher; root `start.bat` delegates to the PowerShell launcher.
- FastAPI serves `frontend/dist` at `/` when `CLIPPER_MODE=production` (default); the Vite development flow remains available. README and AGENTS Commands now describe start/stop modes. Important startup choices are in DECISIONS.md.
- New-file guide: `scripts/start.ps1` validates local prerequisites and launches production or dev mode. `scripts/stop.ps1` stops the launcher's saved process IDs. `start.bat` is the double-click Windows entry point.
- Verification: PowerShell parser reports `scripts/start.ps1 PARSE_OK` and `scripts/stop.ps1 PARSE_OK`. `npm.cmd run build` passed (`tsc -b && vite build`, Vite 6.4.6, 1577 modules). Direct `.venv` Python TestClient returned `/health` 200 and `/` 200 with asset references.
- Environment blocker: this process cannot find FFmpeg, ffprobe, or Deno. Therefore the launcher could not be run end-to-end here; its required media-tool checks will stop with `winget install Gyan.FFmpeg`, while Deno is a non-blocking YouTube warning (`winget install DenoLand.Deno`). `uv run --no-sync` verification was blocked by access denied on the global uv cache lock; direct `.venv` Python validation succeeded.
- Next action: Part 2 status panel, history, cleanup, and disk warning. Do not start another requested part until this Part 1 record is complete.
- Agent/tool: Codex, PowerShell, npm/Vite, direct `.venv` Python/FastAPI TestClient.

## Requested parts (2026-12-25) — Part 2: Status and housekeeping
- Status: **Implemented; focused tests and frontend build pass.**
- Added `/api/status` for backend, FFmpeg, Deno, yt-dlp, Gemini-key presence (boolean only), and free disk. The status panel refreshes once per minute and warns under `LOW_DISK_SPACE_GB` (default 10 GB).
- Added UTC job creation time, history list/reopen/delete, and deletion of each finished job's output, work, and upload folders. Deletion is blocked while a job is active. An unshared cached YouTube source is removed with its job.
- Finished jobs (success or failure) remove scratch files while keeping transcript, roman transcript, moments, glossary, layout vision, caption JSON, and cached layout MP4. YouTube cache entries older than `SOURCE_RETENTION_DAYS` (default 7) are removed at startup and after jobs finish.
- New-file guide: `backend/tests/test_api_status_history.py` checks secret-safe status, history/deletion, and preserved cleanup inputs. `scripts/start.ps1`, `scripts/stop.ps1`, and root `start.bat` are documented above under Part 1.
- Verification: focused tests **3 passed in 0.16s**; Ruff passed on changed backend files; frontend `npm.cmd run build` passed (`tsc -b`, Vite 6.4.6, 1577 modules). Live endpoints returned status/history HTTP 200. The pytest-asyncio fixture-scope warning remains.
- Next action: Part 3 host/password access controls and README remote-access guidance.
- Agent/tool: Codex, PowerShell, Ruff, pytest, TypeScript/Vite, FastAPI TestClient.

## Requested parts (2026-12-25) — Part 3: Personal network access
- Status: **Implemented; focused security tests pass.**
- Added optional `APP_PASSWORD`; `HOST` stays `127.0.0.1` by default. FastAPI lifespan and `scripts/start.ps1` reject `HOST=0.0.0.0` or `::` without a password, with a clear `.env` fix.
- Password login issues an eight-hour HMAC-SHA256 signed, HttpOnly, SameSite=Strict cookie. API/page access is gated; failed logins are limited to eight attempts per client per 15-minute window. Passwords are not logged or returned. No package was added.
- README now explains Tailscale phone access and Cloudflare Tunnel with Cloudflare Access, and says never to expose Clipper publicly without `APP_PASSWORD`.
- New-file guide: `backend/tests/test_auth.py` covers login/cookie/API gating, attempt limits, and wildcard-host refusal. Login HTML is served by `backend/app/main.py` and uses the existing palette.
- Verification: focused auth tests **3 passed in 0.22s**; Ruff passed on changed auth files. No real phone/tunnel session was available for verification.
- Next action: Part 4 responsive layout, loading/empty/error states, app title/icon, keyboard support, and console cleanup.
- Agent/tool: Codex, PowerShell, Ruff, pytest, FastAPI TestClient, current Tailscale and Cloudflare docs.

## Requested parts (2026-12-25) — Part 4: UI polish
- Status: **UI changes implemented; TypeScript/Vite build passes.**
- Added Enter submission for the YouTube link and Escape close behavior for caption and split panels. Added visible keyboard focus rings, phone/touch sizing, empty/loading states for history/results/captions/split preview, and a friendly split-frame error state.
- Updated the browser title, removed the Vite favicon reference, and added `frontend/public/clipper.svg` using the existing lime/charcoal palette. No UI colors or font families changed. `rg` found no `console.*`, debug strings, or Vite asset references in the frontend source/entry page.
- New-file guide: `frontend/public/clipper.svg` is the small tab icon and uses the existing Clipper mark colors. No other new files were added for this part.
- Verification: `npm.cmd run build` passed; Vite 6.4.6 transformed 1577 modules (CSS 21.30 kB, JS 183.44 kB). No browser automation tool is available in this environment, so visual checks of all screens at desktop/tablet/phone widths were not performed.
- Next action: Part 5 full tests/build, upload and YouTube end-to-end flows, documentation review, and honest blocker report.
- Agent/tool: Codex, PowerShell, TypeScript/Vite, source inspection.

## Requested parts (2026-12-25) — Part 5: Final checks
- Status: **Implementation and automated checks complete; end-to-end media run is blocked by external service/tool availability.**
- Final full pytest: **160 passed, 33 skipped in 7.86s**. Existing pytest-asyncio warning: fixture loop scope is unset. Ruff: **All checks passed**; Ruff format: **64 files already formatted**. Frontend `npm.cmd run build` passed (`tsc -b && vite build`, Vite 6.4.6, 1577 modules, CSS 21.30 kB, JS 183.45 kB). `frontend/package.json` has no lint script; TypeScript checking runs in build.
- Startup parser check: both `scripts/start.ps1` and `scripts/stop.ps1` parse successfully. TestClient returned `/health` 200, built `/` 200 with assets, and `/login` 200.
- Upload attempt with `test.mp4`: API accepted the upload in **1.29s**. It reached `selecting_moments` and remained there for about **55s**; Gemini `gemini-3.5-flash-lite` failed all six retries and its fallback began failing too. The job never produced clips, so caption editing, rerender, single download, ZIP download, and a completed-job history delete could not be exercised. A history lookup and reopen by job ID did return the active job. Delete correctly returned 409 while it was active. After stopping the test server, only this test job and its upload/work/output folders were removed.
- YouTube preview attempt returned **HTTP 422 in 0.04s** because Deno is unavailable; no external video was downloaded. Local tool check: `ffmpeg`, `ffprobe`, and `deno` are absent from this process PATH. Phone/Tailscale/Cloudflare access and desktop/tablet/phone visual checks were not performed.
- README now includes setup from zero, daily start/stop, yt-dlp update, five common troubleshooting cases, and private Tailscale/Cloudflare instructions. DECISIONS.md records startup, cleanup, auth, UI, and final verification choices.
- Next action: install FFmpeg/ffprobe (`winget install Gyan.FFmpeg`) and Deno (`winget install DenoLand.Deno`), then rerun real media flows and visual device checks. No further implementation part remains in this request.
- Agent/tool: Codex, PowerShell, direct `.venv` Python, pytest, Ruff, npm/Vite, FastAPI TestClient, `curl.exe`.

