# Clipper

Clipper is a local video tool that transcribes speech, selects promising moments, cuts horizontal clips, and renders 9:16 MP4s with captions. Stage 5 adds automatic or selected layouts, word-by-word Roman Hinglish captions, per-clip re-rendering, and final vertical downloads.

## Requirements

- Windows PowerShell, Python managed by `uv`, Node.js/npm, and FFmpeg/ffprobe on `PATH`.
- A Gemini API key in `.env` for moment selection. Copy `.env.example` to `.env` and set `GEMINI_API_KEY`.
- YouTube source settings: `YT_MAX_HEIGHT=1080`, `YT_MAX_DURATION_MIN=120`, optional `YT_COOKIES_FROM_BROWSER=`, and `YT_DOWNLOAD_TIMEOUT_SECONDS=1800`. YouTube support needs Deno 2.3 or newer: `winget install DenoLand.Deno`.
- If the backend cannot see Deno, set `DENO_PATH` to the `deno.exe` path in `.env`. When empty, Clipper checks its process PATH, `%USERPROFILE%\.deno\bin`, and the WinGet links/package folders.
- `yt-dlp[default]` includes `yt-dlp-ejs` for YouTube JavaScript challenges. The lockfile keeps installs repeatable. Check the installed version with `uv run python -m app.sources.youtube`; update yt-dlp and the lockfile with `uv run python -m app.sources.youtube --update`.
- Optional live source test: set a short public link in `YT_TEST_URL` to make `pytest` download/check that source. Leave it empty to skip the network test.
- `MAX_UPLOAD_SIZE_MB` defaults to 2048 and `CLIP_PADDING_SECONDS` defaults to 0.2.
- Downloaded YouTube source cache files are retained for `SOURCE_RETENTION_DAYS` (default 7). Finished job scratch files are removed while transcripts, moments, glossary, captions, and rendered layout caches needed for re-renders remain. The Status panel warns below `LOW_DISK_SPACE_GB` free space (default 10 GB).
- `VERTICAL_FIT_MODE` defaults to `fill`; use `fit_blur` to preserve the full image over a blurred background.
- Face tracking samples at 3 FPS by default. Its confidence, dead zone, pan speed, zoom, and vertical face position are configurable in `.env`.

## Setup from zero

1. Install Python, Node.js/npm, and [uv](https://docs.astral.sh/uv/getting-started/installation/). On Windows, FFmpeg and ffprobe can be installed with `winget install Gyan.FFmpeg`; Deno for YouTube links with `winget install DenoLand.Deno`.
2. In the project folder, run `uv sync`.
3. Run `Copy-Item .env.example .env` and add your `GEMINI_API_KEY` in `.env`. Keep `.env` private. Deno is only needed for YouTube links; set `DENO_PATH` if the backend cannot discover its executable.
4. Run `cd frontend; npm.cmd install` once.
5. Start Clipper with `powershell -ExecutionPolicy Bypass -File scripts/start.ps1` or double-click `start.bat`.

## Daily start and update

- Start the built one-port app: `powershell -ExecutionPolicy Bypass -File scripts/start.ps1`.
- Start the two-port coding setup: `powershell -ExecutionPolicy Bypass -File scripts/start.ps1 -Dev`.
- Stop processes started by that launcher: `powershell -ExecutionPolicy Bypass -File scripts/stop.ps1`.
- Update yt-dlp and its lockfile: `uv run python -m app.sources.youtube --update`.

## Troubleshooting: common five issues

1. **`uv` is missing:** install it with `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`, then open a new terminal.
2. **FFmpeg or ffprobe is missing:** run `winget install Gyan.FFmpeg`, reopen the terminal, and check `ffmpeg -version` and `ffprobe -version`.
3. **YouTube says Deno is missing/too old:** run `winget install DenoLand.Deno` (or `winget upgrade DenoLand.Deno`), then restart Clipper. If discovery still fails, set `DENO_PATH` in `.env` to the `deno.exe` path.
4. **Gemini key/model is missing:** set `GEMINI_API_KEY` and `GEMINI_MODEL=gemini-3.5-flash-lite` in `.env`; restart Clipper. The app never displays the key value.
5. **YouTube returns 403, private, or bot-check errors:** confirm the video is public and allowed for your account, update yt-dlp with the command above, and only if needed set `YT_COOKIES_FROM_BROWSER` to a supported browser name in `.env`.

## Start the browser app

For one-port production startup on Windows, double-click `start.bat` or run `powershell -ExecutionPolicy Bypass -File scripts/start.ps1`. It checks required tools and `.env`, builds the frontend, starts FastAPI in the background, waits for `/health`, and opens the browser. Frontend and API are served from the configured `PORT` (default 8000). Logs are saved under `storage/work/`.

Stop those processes with `powershell -ExecutionPolicy Bypass -File scripts/stop.ps1`. For coding, use `powershell -ExecutionPolicy Bypass -File scripts/start.ps1 -Dev`; this keeps Vite on port 5173 and the API on the configured backend port. The older `Open Clipper.bat` launcher remains available for its existing two-port flow.

For manual startup, in the project PowerShell window:

```powershell
uv sync
uv run uvicorn backend.app.main:app --reload --port 8000
```

In a second PowerShell window:

```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```

Open the URL printed by the launcher (production defaults to **http://127.0.0.1:8000**; dev UI is **http://127.0.0.1:5173**). Choose Auto, Face Focus, Fit + Blur, or Split Screen, and select a caption style. Transcription uses the hidden `WHISPER_LANGUAGE=auto` setting for Hindi/English multilingual detection. You can optionally show the hook line at the top; it is off by default and fades out within three seconds. The page displays upload and pipeline progress, final vertical previews, the chosen layout and reason, split-screen fallback notes, and vertical downloads. Horizontal cuts remain available as backend re-render inputs. The ZIP contains final captioned vertical clips. The job ID is kept in the page URL so refresh reconnects to status.

## Open Clipper from your phone

For personal access, install Tailscale on the Windows computer and phone, sign both into the same tailnet, set `HOST=0.0.0.0` and a strong `APP_PASSWORD` in `.env`, then restart with `scripts/start.ps1`. Open the Windows computer's Tailscale IP or MagicDNS name on the phone at `http://<tailscale-address>:8000`. Tailscale assigns the device address and connects tailnet devices; Clipper still requires its own password.

Cloudflare Tunnel is another option for a named HTTPS URL: create a tunnel in Cloudflare Zero Trust and route its hostname to `http://127.0.0.1:8000` on the Windows computer. Keep `APP_PASSWORD` set, and add Cloudflare Access policy for the hostname. Never expose Clipper publicly without `APP_PASSWORD`. See [Tailscale device connections](https://tailscale.com/docs/how-to/connect-to-devices), [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/), and [Cloudflare Tunnel setup](https://developers.cloudflare.com/tunnel/get-started/).

Supported formats are MP4, MOV, MKV, WEBM, and M4V. Processing runs locally; transcription and face detection use the CPU and may take a while. Horizontal and vertical clips are re-encoded to H.264/AAC with browser-compatible pixel format and fast-start metadata. The first face-tracked export downloads the small YuNet model into `storage/models/` and verifies its checksum.

## Stage 3 CLI

```powershell
uv run python -m app.pipeline.cut <video> <moments.json>
```

The moments JSON may be a list or an object containing a `moments` list. Outputs are written to `storage/outputs/cli/clips/` by default. Use `--output-dir` to choose another folder.

## Stage 4 CLI

```powershell
uv run python -m app.pipeline.reframe <clip.mp4>
uv run python -m app.pipeline.reframe --job-folder storage/outputs/<job_id>
uv run python -m app.pipeline.reframe <clip.mp4> --fit-mode fit_blur --debug-preview
```

Each vertical output is saved in the job's `vertical/` folder beside the original `clips/` folder. The debug preview draws sampled face boxes and the moving crop window; it is saved beside the vertical output with `_debug` in its name.

## Stage 5: layouts and captions

The pipeline keeps layout rendering separate from caption/effect overlays. Auto and Split Screen share one cached six-frame Gemini vision analysis per job; Auto uses the existing CPU rules only if that analysis fails. Split Screen always renders, preferring the manual facecam area, then the vision box, then a bottom-left preset, and the result card says which was used. Caption styles are editable in `config/caption_styles.json`; Anton and Inter fonts and their redistribution licenses are bundled with the project.

After cutting, the caption agent makes one text-only glossary request for the full transcript, then transcribes each clip from its 16 kHz mono audio together with the Whisper word timings and glossary. Phrase text is stored in `storage/work/<job_id>/render/<clip_number>/captions.json`; matched Whisper timings are reused and gaps are estimated inside each phrase. Caption files are cached by clip audio, configured model, prompt version, and glossary, so style or layout changes do not request new caption text. Use **Regenerate caption text** only when you want a fresh transcription. If Gemini fails after its retries, the clip keeps basic Whisper captions (Roman Hinglish for Hindi/English) and displays a note; coverage below 70% is also flagged.

Whisper's detected language is saved with each job. Hindi, English, and mixed Hindi/English keep the existing Hinglish flow. Other languages use their native script in glossary, moment-selection, and caption prompts; those transcripts are not romanized. Cards identify the caption language, and Cyrillic captions use the bundled Inter fallback (including for the Bold Pop style).

The layout vision result is cached in `storage/work/<job_id>/layout_vision.json`. Its facecam boxes use Gemini's documented 0-1000 normalized `[ymin, xmin, ymax, xmax]` coordinates, validated and clamped before conversion to the editor's normalized box format.

To print the first 20 original and Roman Hinglish transcript words side by side:

```powershell
uv run python -m backend.app.pipeline.romanize storage\work\<job_id>\transcript.json
```

The app caches the Roman transcript beside `transcript.json` and does not re-transcribe when a clip is re-rendered. Each clip's clean layout is saved under `storage/work/<job_id>/render/<clip_number>/layout.mp4`: caption-only changes reuse that file, while a template change rebuilds the layout and captions for that clip. Re-render status is available per clip, and a failed replacement leaves the previous final video in place. Results display three cards per row on wide screens, two on medium screens, and one on mobile.

## Tests and quality

```powershell
uv run pytest
uv run ruff check .
uv run ruff format .
```

The clip tests generate a tiny audio/video source with FFmpeg, so they do not need a large fixture file. `test.mp4` is available for a real end-to-end workflow.

## Roadmap

- [x] Stage 0: scaffold
- [x] Stage 1: transcription
- [x] Stage 2: moment selection
- [x] Stage 3: clip cutting and minimal browser workflow
- [x] Stage 4: vertical reframing and face tracking
- [x] Stage 5: layouts, language-aware captions, and per-clip re-rendering
- [ ] Stage 6: full API hardening
- [ ] Stage 7: final designed UI from `docs/DESIGN.md`
- [ ] Stage 8: polish and optional YouTube ingestion

See [docs/PROGRESS.md](docs/PROGRESS.md) for current verification and known issues.
