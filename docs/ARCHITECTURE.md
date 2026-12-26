# ARCHITECTURE

## System Overview
Clipper is a local video clipping and reframing desktop application designed to run entirely on a personal Windows PC with CPU-only inference (int8 quantized Whisper) and cloud LLM analysis (Gemini 2.5 Flash via `google-genai`).

It takes a long-form video (e.g. podcast, presentation, interview), transcribes audio with word-level timestamps, uses Gemini to select the 10 highest-impact moments (30-60s), cuts the segments, reframes them into 9:16 vertical video using face tracking, burns dynamic word-by-word animated subtitles (ASS), and packages them for download.

---

## High-Level Architecture

```mermaid
flowchart TD
    subgraph Frontend["Frontend (Vite + React + TypeScript + Tailwind)"]
        UI_Upload["Video Drop Zone"]
        UI_Progress["Live Pipeline Monitor"]
        UI_Results["Clip Inspector & 9:16 Preview"]
    end

    subgraph Backend["Backend (FastAPI + Pydantic v2)"]
        API["FastAPI App (/api/v1)"]
        JobManager["Job & State Manager (jobs.py)"]
        
        subgraph Pipeline["Processing Pipeline"]
            P1["1. Transcribe (faster-whisper int8 CPU)"]
            P2["2. Moment Selection (Gemini 2.5 Flash)"]
            P3["3. Lossless/Keyframe Cut (FFmpeg)"]
            P4["4. 9:16 Face-Track Reframe (FFmpeg + OpenCV/Mediapipe)"]
            P5["5. Animated Captions (ASS Subtitle Engine)"]
            P6["6. Export & Package (storage/outputs)"]
        end
    end

    subgraph Storage["Local Storage"]
        S_Uploads["storage/uploads/ (Originals)"]
        S_Work["storage/work/{job_id}/ (Temp audio, json, frames)"]
        S_Outputs["storage/outputs/{job_id}/ (Final 10 Clips)"]
    end

    UI_Upload -->|POST /api/v1/jobs/upload| API
    API --> JobManager
    JobManager --> Pipeline
    P1 --> S_Work
    P2 --> S_Work
    P3 --> S_Work
    P4 --> S_Work
    P5 --> S_Work
    P6 --> S_Outputs
    UI_Progress -->|GET /api/v1/jobs/{job_id}/status| API
    UI_Results -->|GET /api/v1/jobs/{job_id}/clips| API
```

---

## Detailed Pipeline Flow

1. **Upload & Ingestion**
   - User drops a video file (`.mp4`, `.mov`, `.mkv`).
   - File is saved into `storage/uploads/` with a unique `job_id`.
   - Metadata is extracted (duration, resolution, audio tracks).

2. **Stage 1: Transcription (`pipeline/transcribe.py`)**
   - FFmpeg extracts a 16kHz mono audio stream to `storage/work/{job_id}/audio.wav`.
   - `faster-whisper` runs on CPU with `int8` quantization to generate words with exact start and end timestamps.
   - Result is saved as `storage/work/{job_id}/transcript.json`.

3. **Stage 2: Moment Selection (`pipeline/select_moments.py`)**
   - The word transcript is formatted and sent to Gemini (`gemini-2.5-flash`) using the modern `google-genai` SDK.
   - Enforced by a Pydantic schema (`MomentsResponse` with 10 `MomentItem`s).
   - Each item includes `title`, `start_time`, `end_time` (30-60s window), `virality_score` (1-100), and `reason`.

4. **Stage 3: Video Cutting (`pipeline/cut.py`)**
   - FFmpeg cuts each selected moment from the source video.
   - Employs accurate seeking (`-ss` before `-i` with re-encoding or keyframe snapping) to produce clean intermediate clips in `storage/work/{job_id}/cut_{idx}.mp4`.

5. **Stage 4: 9:16 Face Tracking & Reframe (`pipeline/reframe.py`)**
   - Analyzes speaker faces across frames to compute a smooth horizontal pan window centered on the active speaker.
   - Applies FFmpeg crop filter to transform 16:9 landscape into 9:16 vertical (1080x1920) without distorting aspect ratios.

6. **Stage 5: Dynamic Animated Subtitles (`pipeline/captions.py`)**
   - Takes word timestamps for each moment and compiles an Advanced SubStation Alpha (`.ass`) subtitle file.
   - Formats karaoke-style highlighting (current spoken word jumps or changes color).
   - FFmpeg burns subtitles via `libass` filter.

7. **Stage 6: Export & Cleanup (`pipeline/export.py`)**
   - Final 10 clips are moved to `storage/outputs/{job_id}/`.
   - Temp files in `storage/work/{job_id}/` are pruned to conserve disk space.

---

## Directory Hierarchy & Roles

```
clipper/
├── AGENTS.md                  # Strict developer and agent instructions
├── CLAUDE.md                  # Agent redirection to AGENTS.md
├── README.md                  # Project overview and quickstart guide
├── pyproject.toml             # Python dependencies and tool configs (uv)
├── .env.example               # Environment variable templates (no secrets)
├── .gitignore                 # Ignore patterns (.env, storage/, node_modules)
├── docs/
│   ├── PROGRESS.md            # Stage completion tracking and handoffs
│   ├── ARCHITECTURE.md        # System design and pipeline specs
│   ├── DECISIONS.md           # Architecture Decision Records (ADRs)
│   └── DESIGN.md              # UI/UX design specification
├── backend/
│   ├── app/
│   │   ├── main.py            # FastAPI entry point & CORS
│   │   ├── config.py          # Pydantic-settings config
│   │   ├── schemas.py         # Request/response and pipeline data schemas
│   │   ├── jobs.py            # Job runner and progress state tracking
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   └── routes.py      # REST endpoints (/health, /jobs, /clips)
│   │   ├── llm/
│   │   │   ├── __init__.py
│   │   │   └── client.py      # Gemini SDK client with structured outputs
│   │   └── pipeline/
│   │       ├── __init__.py
│   │       ├── transcribe.py  # Stage 1 stub
│   │       ├── select_moments.py # Stage 2 stub
│   │       ├── cut.py         # Stage 3 stub
│   │       ├── reframe.py     # Stage 4 stub
│   │       ├── captions.py    # Stage 5 stub
│   │       └── export.py      # Stage 6 stub
│   └── tests/
│       ├── __init__.py
│       ├── conftest.py        # Pytest client fixtures
│       ├── test_health.py     # /health endpoint test
│       └── test_schemas.py    # Pydantic schema validation tests
├── frontend/
│   ├── index.html
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   ├── tailwind.config.js
│   ├── postcss.config.js
│   └── src/
│       ├── main.tsx
│       ├── App.tsx            # Editor UI layout & health check verification
│       └── index.css          # Dark technical theme styles
├── storage/
│   ├── uploads/               # Raw uploaded user videos
│   ├── work/                  # Temporary processing artifacts
│   └── outputs/               # Finished 9:16 clips for download
└── scripts/
    └── dev.ps1                # Windows one-click developer start script
```
