# DECISIONS (Architecture Decision Records)

This document records all significant technical and architectural choices made in the Clipper project.

---

### ADR 001: Use `uv` and `pyproject.toml` for Python Project & Dependency Management
- **Context**: Need a fast, reliable, reproducible Python package management workflow on Windows with Python 3.11+.
- **Decision**: Use `uv` with standard `pyproject.toml` (PEP 517/PEP 621).
- **Consequences**: Fast dependency resolution, automatic virtual environment handling via `uv sync` / `uv run`, eliminating legacy `requirements.txt` fragility.

---

### ADR 002: Backend Framework: FastAPI with Pydantic v2
- **Context**: Video processing requires async request handling, real-time job status reporting, strict payload typing, and automatic OpenAPI documentation.
- **Decision**: Adopt FastAPI with Pydantic v2 and `pydantic-settings`.
- **Consequences**: High performance, strict data validation, native async support for background processing, and clean separation between API routes and processing pipeline logic.

---

### ADR 003: Speech-to-Text: `faster-whisper` on CPU with `int8` Quantization
- **Context**: The user machine runs Windows without a dedicated NVIDIA GPU. Models must run efficiently on local CPU while providing accurate word-level timestamps.
- **Decision**: Use `faster-whisper` (CTranslate2 implementation of Whisper) configured with `device="cpu"` and `compute_type="int8"`.
- **Consequences**: Roughly 4x faster execution and significantly lower RAM usage than standard OpenAI Whisper on CPU, while retaining word-level timestamp generation required for karaoke subtitles.

---

### ADR 004: LLM Integration: Modern `google-genai` SDK with Structured Output
- **Context**: Need to query Gemini (e.g. `gemini-2.5-flash`) to analyze full transcripts and select the 10 best 30-60 second clips. Output must be strictly structured and error-free.
- **Decision**: Use the modern `google-genai` SDK (not the deprecated `google-generativeai`) using `client.models.generate_content` with `response_schema` mapped directly to a Pydantic model (`MomentsResponse`).
- **Consequences**: Guarantees type-safe responses without needing fragile regex or manual JSON parsing. API key is read from `.env` (`GEMINI_API_KEY`).

---

### ADR 005: Video Manipulation & Subtitle Burn: Native FFmpeg + libass
- **Context**: Need fast, reliable video trimming, aspect ratio transformation, and styled animated subtitle burning.
- **Decision**: Invoke system FFmpeg directly with appropriate video filters (`crop`, `subtitles`/`ass`).
- **Consequences**: Utilizes user's pre-installed FFmpeg with native hardware-accelerated video decoding where available, with high-fidelity ASS subtitle rendering.

---

### ADR 006: Local File Hierarchy & Lifecycle: `uploads/`, `work/`, `outputs/`
- **Context**: Large video files and temporary processing artifacts (WAV extracts, cropped clips, subtitle files) must not clutter the workspace or leak between jobs.
- **Decision**: Split storage into:
  - `storage/uploads/`: Original uploaded video files.
  - `storage/work/{job_id}/`: Temporary artifacts, cleaned up after export.
  - `storage/outputs/{job_id}/`: Final generated 9:16 clips for preview and download.
- **Consequences**: Predictable directory structure, isolated per-job working directories, easy cleanup, and gitignored storage prevents repository bloat.

---

### ADR 007: Frontend: Vite + React + TypeScript + Tailwind CSS
- **Context**: Needs to feel like a high-precision video editing suite (dark theme, responsive layout, clear status indicators, video preview).
- **Decision**: Build a modern SPA using Vite, React 18, TypeScript, Tailwind CSS, and Lucide icons.
- **Consequences**: Instant hot module reloading, strong type-safety, rapid styling using Tailwind utility classes, avoiding heavy UI component kits in favor of clean, purposeful custom controls.

---

### ADR 008: Isolation of YouTube Ingestion
- **Context**: User requested that YouTube URL downloading must not be part of the core video processing pipeline.
- **Decision**: Defer YouTube ingestion to Stage 8 as an isolated plugin (e.g. using `yt-dlp`), treating local file uploads as the primary and only first-class citizen in Stages 0 through 7.
- **Consequences**: Core pipeline remains robust, testable with local `test.mp4`, and unaffected by YouTube rate limits or upstream scraper changes.

---

### ADR 009: Reliable local Windows development startup
- **Context**: The app reads list-valued settings from `.env`, `uv` requires explicit wheel packaging metadata, and the Windows installer may place `uv.exe` outside `PATH`.
- **Decision**: Store `CORS_ORIGINS` as a JSON list, declare `[tool.hatch.build.targets.wheel] packages = ["backend"]`, and have the launch script resolve the default user-local `uv.exe` path and use Python 3.13.
- **Consequences**: The documented launcher starts the backend consistently on Windows, and Pydantic can parse the CORS origins setting correctly.

---

### ADR 010: Whisper Model Selection & Audio Pipeline for Stage 1 Transcription
- **Context**: Stage 1 requires high-accuracy word-level timestamps without GPU access on consumer Windows hardware.
- **Decision**: Default `WHISPER_MODEL` to `base` on CPU with `int8` quantization, extracting 16 kHz mono WAV via FFmpeg and loading samples directly into a NumPy float32 waveform buffer.
- **Consequences**:
  - `base` (~74M parameters, ~140 MB download) processes 508 seconds (~8.5 mins) of audio in ~115 seconds on CPU (~4.4x faster than real-time), keeping word timestamp precision high.
  - Reading the PCM WAV directly into NumPy avoids PyAV metadata decoding incompatibilities in faster-whisper.
  - Video SHA-256 caching reuses existing transcripts instantly (< 0.2s) when re-running on identical media.
  - Configurable via `.env` with `WHISPER_MODEL` (e.g., `small`, `medium`) and `WHISPER_LANGUAGE` (auto-detect by default).

---

### ADR 011: Stage Scope for Browser-Testable Clip Creation
- **Context**: The owner asked to test the whole upload-to-download workflow before the later complete API and designed UI stages.
- **Decision**: Stage 3 includes a minimal web slice (chunked upload, queued pipeline, real stage progress, clip preview, and downloads). Stage 6 retains full API hardening, while Stage 7 retains the final UI in `docs/DESIGN.md`.
- **Consequences**: A usable local workflow arrives earlier; Stage 6 and 7 remain planned for hardening and the complete design.

### ADR 012: Frame-Accurate Browser-Ready Clip Rendering
- **Context**: Stream-copy seeking can cut at keyframes and browser playback requires compatible MP4 encoding.
- **Decision**: Stage 3 always re-encodes H.264/AAC with `yuv420p` and `+faststart`, clamps configurable boundary padding to the source duration, then checks duration and audio/video streams with ffprobe.
- **Consequences**: Cuts are accurate and browser-compatible at the cost of extra CPU time. The default boundary padding is 0.2 seconds.

### ADR 013: Minimal Job Queue and Restart State
- **Context**: CPU transcription should not block HTTP requests, and a refreshed browser must recover the current job.
- **Decision**: Run jobs asynchronously behind a single-process lock, persist compact status and result metadata in `storage/jobs.json`, and mark interrupted jobs failed on restart with a retry message.
- **Consequences**: Local single-server use survives refresh and retains completed results. Multi-process coordination and resumable interrupted work remain Stage 6 hardening.

### ADR 014: Keep Local CORS Restricted
- **Context**: The local browser app needs cross-origin access only from its configured Vite origins.
- **Decision**: Always use the configured local `CORS_ORIGINS` list and remove the unused generic `DEBUG` setting from application configuration.
- **Consequences**: A shell-level `DEBUG` value cannot accidentally invalidate settings or open CORS to arbitrary origins.

### ADR 015: Bound Gemini Requests and Surface the Failed Stage
- **Context**: The GenAI SDK default HTTP timeout was unset. A stalled model call left a job in `selecting_moments`, held the single-worker queue, and gave the browser no terminal error. The configured Gemini model also returned repeated 503 high-demand responses during the reproduction.
- **Decision**: Set an explicit 30-second timeout per Gemini request, preserve retry behavior, persist the stage where failures occur, and display that stage with the API error in the UI. Set the local model to `gemini-3.5-flash-lite` after a successful bounded probe and complete end-to-end run.
- **Consequences**: Model requests terminate with a useful error instead of waiting indefinitely, and the UI identifies the failed stage. The chosen stable Flash-Lite model completed this local job; availability can still vary.

### ADR 016: Per-Job Atomic State Persistence and Output Recovery
- **Context**: Job state used one shared `storage/jobs.json` file and a fixed `storage/jobs.tmp` replacement path without synchronization. Worker updates and job creation could overlap; Windows file scanners or sync clients can also temporarily deny replacement. API polling only reads the in-memory state and was not itself writing the shared file.
- **Decision**: Serialize in-process job reads and writes with one `JobManager` lock. Persist each job independently under `storage/jobs/{job_id}.json` through a unique temporary file and `os.replace`, retrying Windows `PermissionError` with bounded backoff. Keep the legacy `jobs.json` migration, retain failed saves as dirty in-memory state for later retries, and rebuild completed records when `moments.json` and the matching clip files are present.
- **Consequences**: Jobs no longer contend on one shared temp filename; completed clips remain visible in memory if persistence is temporarily denied, and existing finished output can restore a missing or failed state record. Cross-process job coordination remains outside the current single-server scope.

### ADR 017: Report Real Browser Upload Progress
- **Context**: The browser already used `XMLHttpRequest`, but only updated progress when the browser marked the upload total as computable. Without that flag, the visible percentage stayed at zero. The server and Vite proxy accepted a 115.6 MB test upload directly and through `/api`.
- **Decision**: For upload progress, use the request body's total when computable and otherwise fall back to the selected file size. Display the changing percentage, show `Upload complete, starting job` after a successful response, and show clear network/abort errors.
- **Consequences**: The UI no longer silently depends on `ProgressEvent.lengthComputable`; the existing same-origin Vite proxy and backend size policy remain unchanged.

### ADR 018: CPU Face Tracking and Vertical Reframing
- **Context**: Stage 4 needs reliable face tracking on Windows CPU-only machines, smooth 9:16 camera movement, and browser-safe outputs with preserved audio.
- **Decision**: Use the current stable `opencv-python` 5.0.0.93 `FaceDetectorYN` API with the pinned dynamic-input YuNet model from OpenCV Zoo; sample at 3 FPS, stabilize with a dead zone and EMA, then render through FFmpeg.
- **Consequences**: Detection stays local and CPU-only. FFmpeg retains source timing while encoding H.264/yuv420p and AAC; the model is downloaded once to `storage/models/` and SHA-256 verified. `fit_blur` bypasses face tracking when enabled.

### ADR 019: Bounded Retries for Temporary Gemini Failures
- **Context**: Gemini can return HTTP 503 during temporary high-demand periods, HTTP 429 for rate limits, or transient network timeouts.
- **Decision**: Retry those transient failures for up to six attempts, using 2/5/10/20/40-second exponential waits with random jitter. Honor a longer `Retry-After` header. Do not retry authentication, invalid-request, or response-validation errors.
- **Consequences**: Temporary outages get a bounded recovery window without silently repeating permanent failures. The request timeout remains 30 seconds.

### ADR 020: Configurable Gemini Model Fallbacks
- **Context**: One model can be overloaded while another supported model remains available; model IDs must not be embedded in application code.
- **Decision**: Keep the primary in `GEMINI_MODEL` and configure ordered fallbacks in `GEMINI_FALLBACK_MODELS`. Use stable `gemini-3.5-flash-lite` as the low-cost primary, followed by stable `gemini-3.8-flash` and `gemini-3.6-flash`. Google’s current model and pricing documentation lists these model IDs as stable and the Standard API tier as free of charge; access and quotas can still vary by project.
- **Consequences**: Provider outages can fail over without changing pipeline code. Logs identify the responding model and never include the API key. Model names are configured only in `.env`/`.env.example`.

### ADR 021: Resume Moment Selection Without Re-transcription
- **Context**: A transient LLM outage occurs after transcription has finished, so restarting the whole job wastes completed work.
- **Decision**: Keep the per-job `transcript.json`, persist the failed stage, and expose a retry-from-moments endpoint and UI action. The retry validates and loads the saved transcript, then resumes the existing pipeline at moment selection.
- **Consequences**: Users can retry a failed moment selection without repeating transcription. Resume is rejected if the transcript or source video required for later cutting is missing.

### ADR 022: Keep Layout and Overlay Rendering Separate
- **Context**: A clip's framing and its overlays (captions and effects) change independently, and future overlay renderers should not require layout changes.
- **Decision**: Keep layout templates in their own pipeline module and captions/effects in a separate overlay module.
- **Consequences**: Any template can use any caption style, and another overlay renderer can be added without modifying layout selection.

### ADR 023: Use the Existing LLM Interface for Casual Hinglish
- **Decision**: Use the provider-neutral LLM interface to produce casual spellings such as `kya`, `hai`, and `nahi`; keep each source word and timestamp as an indexed, Pydantic-validated mapping.
- **Alternatives**: `indic-transliteration` 2.3.82 is current and MIT-licensed, but its documented script/scheme conversion is not aimed at casual Hinglish spellings.
- **Fallback**: On a failed or invalid batch, preserve its original words and timings; no new dependency is required.

### ADR 024: Keep Layout Choice Explainable and Configurable
- **Decision**: Sample each clip on CPU, use configured face-size/stability and image-motion/edge thresholds, and persist the selected template with a short reason.
- **Fallback**: If Split Screen cannot find a stable corner facecam or usable main-content area, render `fit_blur` and return an explicit warning instead of failing the clip.
- **Validation**: Synthetic FFmpeg clips cover each output format and auto-choice branch; face samples are injected in selector tests to keep them deterministic.

### ADR 025: Render Captions with Bundled OFL Fonts
- **Decision**: Use FFmpeg's verified libass filter with ASS overlays and bundle Anton for `bold_pop` plus Inter for the lighter presets.
- **Licensing**: Both fonts are distributed under SIL Open Font License 1.1; their upstream license texts are included beside the font files.
- **Rendering**: Keep caption timing/style independent from layout and put the optional hook behind an off-by-default switch.

### ADR 026: Preserve Horizontal Clips as Rerender Inputs
- **Decision**: Persist the horizontal cut, Roman transcript, and moments before per-clip layout/caption export. Rerender only the selected clip from these cached inputs and atomically replace its final output after a successful render.
- **Consequences**: A template or caption-style change does not repeat transcription, moment selection, or cutting, and a single clip's render failure does not block other clips.

### ADR 027: Reuse Per-Clip Layouts and Isolate Re-render Status
- **Context**: Caption changes should not pay for layout rendering again, and one clip's re-render must not serialize unrelated clips or overload the job-level status endpoint.
- **Decision**: Save each clean vertical layout with its selected-template metadata in that clip's work folder. Re-render captions from the cached layout unless the template changed. Store progress in the clip row, expose a dedicated per-clip status endpoint, and keep atomic replacement for final videos.
- **Consequences**: Caption-only renders skip layout; template changes affect one clip; a failed caption render preserves the prior final video. Distinct clips can render concurrently.

### ADR 028: Keep Vite's API Target Configurable for Isolated Validation
- **Context**: The standard API port may already be occupied while an isolated validation backend runs on another local port.
- **Decision**: Read the optional `CLIPPER_API_TARGET` environment variable in the dev proxy, defaulting to `http://127.0.0.1:8000`.
- **Consequences**: The normal local command is unchanged, and validation can use a separate local backend without editing Vite configuration for each run.

### ADR 029: One-Click Windows Startup with API Version Detection
- **Context**: The default backend port can be occupied by an older server that does not expose current Stage 5 routes, causing frontend API requests to return 404.
- **Decision**: Provide a double-click launcher that checks the OpenAPI route set and a saved job, starts missing services on free ports, points Vite at the selected backend, and opens the browser. Keep server windows hidden and write logs under `storage/work/`. Keep `scripts/dev.ps1` as a compatibility wrapper to the same launcher.
- **Consequences**: The owner does not need to open two terminals, repeat startup commands, or stop older unrelated services. Re-running the launcher reuses compatible servers.

### ADR 030: Validate Cached Layouts Before Reuse
- **Context**: Caption-only rerenders reused a layout based only on file existence, allowing empty or damaged MP4s to reach subtitle rendering.
- **Decision**: Require a non-empty file that ffprobe can read with a video stream; otherwise remove it and regenerate to a unique temporary MP4, validate it, then atomically replace the cache with bounded Windows PermissionError retries.
- **Consequences**: An interrupted render cannot become the reusable cached layout. ffprobe failures include stderr for diagnosis.
- **Implementation note**: After replacing a verified candidate, downstream caption rendering must receive the committed `layout.mp4` path, never the now-removed candidate name.

### ADR 031: Keep Transcription Language Hidden and Automatic
- **Context**: The upload UI should not ask users to choose a language or manually provide a glossary; uploads may mix Hindi and English.
- **Decision**: Remove those controls from the upload and rerender API. Set `WHISPER_LANGUAGE=auto` as the hidden default, retaining `.env` configurability.
- **Consequences**: Whisper detects speech language automatically with multilingual mode; proper nouns are supplied by the later per-job glossary agent instead of user-entered text.

### ADR 032: Cache Audio-Grounded Caption Text Separately from Rendering
- **Context**: Whisper word text can be inaccurate for mixed Hindi/English speech, while caption-style and layout edits should remain fast and deterministic.
- **Decision**: Generate a cached per-job glossary from the full transcript, then request validated clip-relative phrase captions from each clip's 16 kHz mono audio and use Whisper word times as alignment anchors. Save editable caption JSON keyed by audio, configured model, prompt version, and glossary; expose caption-text regeneration separately from visual rerendering.
- **Consequences**: Matched Whisper timing is retained, gaps are estimated within phrase timing, and unavailable Gemini captions fall back to basic Roman Whisper text with a visible note and speech-coverage warning.

### ADR 033: Analyze Layout Once per Job and Always Honor Explicit Split Screen
- **Context**: Per-clip face detection can be inconsistent, and an explicitly requested Split Screen should not be rejected just because automatic face detection misses a facecam.
- **Decision**: For Auto or Split Screen, send six evenly sampled, downscaled frames to the configured Gemini model once per source video and cache the validated scene classification, facecam boxes, stability, recommendation, and reason. Interpret box coordinates using Google's documented 0-1000 `[ymin, xmin, ymax, xmax]` convention, clamp them, and normalize them for rendering. Keep CPU detection as Auto's vision-failure fallback; explicit Split Screen always chooses manual box, then vision box, then bottom-left preset.
- **Consequences**: Per-clip layout choices share one explainable analysis. Split Screen renders with a clear reason even when neither manual nor vision boxes are available. Reference: [Gemini image object detection](https://aistudio.google.com/docs/image-understanding#object-detection).

### ADR 034: Save Edited Captions Separately and Reuse the Cached Layout
- **Context**: Caption text and presentation need exact per-line editing without repeating transcription, moment selection, cutting, layout analysis, or layout rendering.
- **Decision**: Store the agent caption document as `captions.json` plus an immutable `captions.original.json` snapshot in the clip work folder. Validate edited line windows, non-overlap, clip duration, and text length with Pydantic. Character-weight word timings inside each original line window. Add Medium as the default size and Lower as the default position, with presets sourced from `config/caption_styles.json`. Use the existing cached layout for caption-only apply; template changes remain the only rerender case that regenerates layout.
- **Consequences**: Apply/reset/regenerate do not repeat pipeline stages. Every non-Split layout uses configured positions; Split Screen uses split-safe positions below and outside the facecam band. Previous good MP4 output remains on disk until a caption-only candidate succeeds and replaces it atomically.
# ADR 035 — Shared layout renderer options (2026-12-25)

- Every layout renderer (`auto`, `face_focus`, `fit_blur`, `split_screen`) accepts the same `clip_path, options, progress` signature.
- `LayoutOptions` carries the output path, template, facecam and bottom boxes, split height/mode, vision recommendation, and caption settings. Renderers ignore fields that do not apply.
- Auto forwards the same options object data to its selected renderer so split controls cannot be lost at dispatch.
- This directly prevents passing `top_percent` as an unsupported keyword to Auto or the simpler templates.

# ADR 036 — Split preview uses backend geometry (2026-12-25)

- The editor requests `/split-spec` for its active clip and current top height, bottom mode, and drawn bottom box.
- The returned `SplitLayoutSpec` determines preview top/bottom positions and heights, matching the FFmpeg renderer's layout math.
- A missing bottom box defaults the editor to Fit; a drawn bottom box defaults it to Fill. The slider still sets a 25–60% top slot through the shared spec.
- The preview uses a blurred backdrop layer for empty bands. The video element's CSS background is transparent so card chrome does not create black side strips around a correctly proportioned 9:16 source.

# ADR 037 — Failed clip retry presentation (2026-12-25)

- Per-clip failure details remain in job state and backend exception logs; technical error text is no longer truncated to 400 characters.
- Failed cards use a short warning-color message and native Details disclosure. Their primary action retries from the cached horizontal clip, and Download stays disabled.
- When every clip failed, show one banner with a retry-all action that starts each cached clip independently.

# ADR 038 — Localized captions follow detected speech language (2026-12-25)

- Store Whisper's per-job language code and use the corresponding language in glossary, moment-selection, and audio-caption prompts.
- Hindi, English, and mixed Hindi/English retain the existing Hinglish behavior; other languages keep their original script and skip Hinglish romanization.
- Use the bundled Inter font as the Cyrillic fallback, including when the selected visual preset normally uses Anton. Bump prompt versions so old English/Hinglish cache entries cannot be reused.

# ADR 039 — Clean temporary ZIPs and bypass status cache (2026-12-25)

- Attach ZIP deletion to the response's background task so the temporary archive is removed after transfer.
- Job reconnect polls use a timestamped URL and `cache: no-store` so refresh/reconnect reads persisted current state.

# YouTube input source boundary

- Keep upload and YouTube acquisition behind `backend.app.sources` contracts. A source returns a local `Path` plus metadata, so the existing pipeline continues to receive local files and its core stages do not need source-specific branches.
- Use the PyPI `yt-dlp[default]` extra. It brings the maintained `yt-dlp-ejs` integration; Deno is an external runtime requirement and is checked when the app starts and before YouTube work.
- Keep source configuration in Pydantic Settings and persist no cookies or request headers. The optional browser cookie setting remains empty by default.
- Persist the downloaded local input path before entering the existing pipeline. Retrying a source failure checks the source cache; retrying a later failed stage uses that saved path and skips source acquisition.
- Keep preview and job source metadata in persisted job state. The frontend can reconnect after reload and show progress without placing YouTube-specific logic inside pipeline stages.
- Resolve Deno from explicit DENO_PATH first; otherwise check the backend process PATH, the user .deno\bin, and WinGet install folders. Parse only the deno X.Y.Z line and pass the resolved executable with yt-dlp's Python js_runtimes={deno: {path: ...}} option.

## Windows one-command launcher

- `scripts/start.ps1` defaults to production mode: build the React app and serve `frontend/dist` from FastAPI so the browser uses one port. `-Dev` runs the API and Vite separately for coding.
- Keep required tool and secret-presence checks in the launcher. Never echo `.env` values; missing Deno is a warning because local-file processing can still run.
- `scripts/stop.ps1` terminates only process trees recorded by the new launcher under `storage/work/`.

## Status, history, and cleanup

- Expose tool versions, Gemini key presence, and free disk space through a local status endpoint; report only a boolean for the key.
- Persist a UTC creation time on each job and let history delete only finished jobs. Delete that job's output/work/upload files; keep a downloaded YouTube cache file only when another saved job still references it.
- After processing succeeds or fails, remove work scratch files but keep transcript, moments, glossary, roman transcript, vision cache, caption JSON, and layout MP4 files needed for re-render. Expire old YouTube cache files by `SOURCE_RETENTION_DAYS` (default 7).

## Personal network access

- Bind to loopback by default. Refuse wildcard `HOST` (`0.0.0.0` or `::`) when `APP_PASSWORD` is empty, both in FastAPI lifespan and the Windows launcher.
- Sign an eight-hour HttpOnly, SameSite=Strict cookie with HMAC-SHA256 using the configured app password. Throttle login attempts to eight per client in a 15-minute window; do not log submitted passwords.
- Keep phone access instructions centered on a private Tailscale tailnet. Document Cloudflare Tunnel with Cloudflare Access and the same app password, and warn against public access without the password.

## UI polish

- Reuse the current palette and fonts; the favicon repeats the existing lime/charcoal Clipper mark.
- Use native keyboard events for Enter on the link field and Escape for editor panels, with a visible focus outline for keyboard users.
- Keep loading, empty, and failure messages in the current screen and use brief user-facing copy.

## Final verification record (2026-12-25)

- Full automated result: pytest 160 passed, 33 skipped in 7.86s; Ruff check passed and 64 files were formatted; frontend TypeScript/Vite build passed. The frontend has no separate lint command.
- The real upload stopped during Gemini moment selection after repeated network failures. The YouTube preview was blocked because Deno was unavailable. Do not count later caption, rerender, or download steps as verified until the media flow is rerun with working dependencies and Gemini access.
- A status/history request and reopening the active uploaded job worked. Deletion correctly refused an active job; the isolated test job was cleaned after stopping its server.
