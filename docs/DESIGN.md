# DESIGN

## Visual Direction
The interface must feel like a dedicated professional video-editing desktop tool (inspired by DaVinci Resolve, Premiere Pro, or CapCut desktop), not a SaaS marketing landing page.

### Principles:
1. **Dark Neutral Background**: Deep charcoal/slate surfaces (`#0f1115`, `#161920`, `#1f242e`) for high focus and reduced eye strain.
2. **Single Accent Colour**: Electric Amber / Studio Gold (`#e5a93c` / `#f59e0b`) or Precision Emerald (`#10b981`) used strictly for active states, primary CTA, and progress indicators. Avoid excessive decorative colors.
3. **Typography**:
   - Heading font: Geometric sans with technical character (e.g., *Space Grotesk*, *Cabinet Grotesk*, or clean Inter Display).
   - UI / Data font: Monospace / Clean sans (e.g., *JetBrains Mono* / *Inter*) for timestamps, clip scores, and progress metrics.
4. **Icons**: Lucide Icons or standard SVG icon sets. Never use emoji as icons.
5. **Strictly Avoid**:
   - Purple/blue gradients
   - Frosty glassmorphism or blur effects that look like generic templates
   - Grids of identical rounded cards
   - Generic "AI-powered magic" marketing copy; use clear engineering terminology ("Detecting speech", "Selecting moments", "Face tracking 9:16", "Generating ASS subtitles").

---

## Screen Layouts & States

### 1. Main Screen (Drop Zone & Initial State)
- **Top Navigation Bar**: Minimalist header with app identity ("CLIPPER"), connection status badge (`Backend: Connected` / `Offline`), and simple project settings.
- **Center Stage**:
  - Empty State: Large, dashed industrial drop zone with crisp drag-and-drop target, file format notes (`.mp4`, `.mov`, `.mkv`), and a direct "Browse Video" trigger.
  - Active Upload State: Immediate file inspection (file name, duration, resolution, size) with a single primary button: `Generate 10 Viral Clips`.

### 2. Processing Screen (Live Pipeline Progress)
- Stage-by-stage linear timeline tracker showing exact steps:
  1. `Transcribe`: Faster-Whisper audio extraction & word timestamps.
  2. `Moments Selection`: Gemini LLM ranking & scoring.
  3. `FFmpeg Cut`: Precise keyframe-aligned cutting.
  4. `9:16 Reframe`: Face-tracked cropping.
  5. `Captions`: Animated word-by-word ASS subtitle rendering.
  6. `Export`: Final video packaging.
- Per-stage status indicators: Pending, In Progress (with progress percentage/elapsed timer), Done, Error.
- Terminal log drawer for real-time stdout/stderr visibility.

### 3. Results Screen (Clips Inspector)
- **Layout**: Two-column studio view.
  - Left Column (Clips List/Timeline): 10 moments ordered by score (1-100). Each card displays title, timestamp range (`01:14 - 01:58`), viral score badge, and a concise 1-line reason ("High emotional peak during product revelation").
  - Right Column (Clip Preview Player): 9:16 vertical video player with hover/scrub preview, subtitle preview toggle, and quick export actions.
- **Actions**:
  - Global `Download All 10 Clips (.zip)` button.
  - Individual `Download Clip` button per moment.
  - Re-run / Adjust prompt options.

### 4. States Design
- **Empty State**: Technical drop zone with clear instructions.
- **Loading State**: Subtle indeterminate progress bar with stage name and elapsed seconds.
- **Error State**: Explicit error banner with technical error details, retry button, and log export link.
