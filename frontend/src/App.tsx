import { ChangeEvent, DragEvent, PointerEvent as ReactPointerEvent, useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, Clapperboard, Download, FileVideo2, LoaderCircle, RefreshCw, UploadCloud } from "lucide-react";

const API = "/api";
const allowed = ["mp4", "mov", "mkv", "webm", "m4v"];

type Clip = {
  title: string; hook: string; reason: string; scores: Record<string, number>;
  start: number; end: number; duration: number; url: string | null; download_url: string | null;
  horizontal_url: string | null;
  requested_template?: Template; template?: string | null; template_reason?: string | null;
  pending_template?: Template; pending_caption_style?: CaptionStyle;
  layout_warning?: string | null; caption_style?: CaptionStyle; show_hook?: boolean;
  caption_size?: CaptionSize; caption_position?: CaptionPosition;
  caption_language?: string | null;
  caption_basic?: boolean; caption_coverage_percent?: number | null;
  caption_agent_seconds?: number | null; caption_word_count?: number; caption_warning?: string | null;
  clip_status?: string; clip_error?: string | null; rerender_status?: string;
  rerender_percent?: number; rerender_message?: string; rerender_error?: string | null; rerender_poll_error?: string | null;
  cut_seconds?: number | null; render_seconds?: number | null;
  split_top_percent?: number | null; split_bottom_mode?: SplitBottomMode; split_bottom_box?: FacecamBox | null;
};
type Job = { job_id: string; filename?: string; source_type?: string; source_title?: string; source_thumbnail?: string | null; source_url?: string; status: string; stage: string; percent: number; download_percent?: number; download_speed?: number | null; download_eta?: number | null; message: string; error?: string | null; error_details?: string | null; clips: Clip[]; speech_coverage?: number | null; speech_seconds?: number | null; detected_language?: string | null; language_name?: string | null };
type YoutubePreview = { video_id: string; url: string; title: string; channel: string; duration_seconds: number | null; thumbnail: string | null; is_live: boolean; warning: string | null };
type YoutubeStatus = { yt_dlp_version: string; deno_version: string | null; deno_ready: boolean };
type SystemStatus = { backend: string; ffmpeg_version: string | null; deno_version: string | null; yt_dlp_version: string | null; gemini_key_present: boolean; free_disk_gb: number; low_disk: boolean; low_disk_threshold_gb: number };
type HistoryRow = { job_id: string; title: string; date: string; clip_count: number; status: string };
type Template = "auto" | "face_focus" | "fit_blur" | "split_screen";
type FacecamBox = { x: number; y: number; w: number; h: number };
type CaptionStyle = "bold_pop" | "clean_minimal" | "highlight_box";
type CaptionSize = "small" | "medium" | "large";
type CaptionPosition = "lower" | "middle" | "upper";
type SplitBottomMode = "fit" | "fill";
type SplitLayoutSpec = { top_height: number; bottom_height: number; top_y: number; bottom_y: number };
type CaptionLine = { text: string; start: number; end: number; original_start: number; original_end: number; unclear?: boolean };
const templates: { value: Template; label: string; description: string }[] = [
  { value: "auto", label: "Auto", description: "Clip ke content ke hisaab se layout choose kare" },
  { value: "face_focus", label: "Face Focus", description: "Face ko frame mein center rakhe" },
  { value: "fit_blur", label: "Fit + Blur", description: "Full video, blurred background ke saath" },
  { value: "split_screen", label: "Split Screen", description: "Corner facecam upar, main content neeche" },
];
const captionStyles: { value: CaptionStyle; label: string }[] = [
  { value: "bold_pop", label: "Bold Pop" },
  { value: "clean_minimal", label: "Clean Minimal" },
  { value: "highlight_box", label: "Highlight Box" },
];

function sizeLabel(bytes: number): string {
  return bytes < 1024 ** 3 ? `${(bytes / 1024 ** 2).toFixed(1)} MB` : `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}
function timeLabel(seconds: number): string {
  return `${Math.floor(seconds / 60).toString().padStart(2, "0")}:${Math.floor(seconds % 60).toString().padStart(2, "0")}`;
}

export default function App() {
  const inputRef = useRef<HTMLInputElement>(null);
  const facecamFrameRef = useRef<HTMLDivElement>(null);
  const facecamDragStart = useRef<{ x: number; y: number } | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [sourceTab, setSourceTab] = useState<"youtube" | "upload">("youtube");
  const [youtubeUrl, setYoutubeUrl] = useState("");
  const [youtubePreview, setYoutubePreview] = useState<YoutubePreview | null>(null);
  const [youtubeChecking, setYoutubeChecking] = useState(false);
  const [youtubeStatus, setYoutubeStatus] = useState<YoutubeStatus | null>(null);
  const [splitSetupJobId, setSplitSetupJobId] = useState<string | null>(null);
  const [splitFrameUrl, setSplitFrameUrl] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [uploadPercent, setUploadPercent] = useState(0);
  const [uploadStatus, setUploadStatus] = useState("");
  const [uploading, setUploading] = useState(false);
  const [retryingMoments, setRetryingMoments] = useState(false);
  const [retryingDownload, setRetryingDownload] = useState(false);
  const [retryingSource, setRetryingSource] = useState(false);
  const [template, setTemplate] = useState<Template>("auto");
  const [manualFacecamBox, setManualFacecamBox] = useState<FacecamBox | null>(null);
  const [facecamOpen, setFacecamOpen] = useState(false);
  const [frameUrl, setFrameUrl] = useState<string | null>(null);
  const [captionStyle, setCaptionStyle] = useState<CaptionStyle>("bold_pop");
  const [showHook, setShowHook] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState("");
  const [online, setOnline] = useState(false);
  const [systemStatus, setSystemStatus] = useState<SystemStatus | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyRows, setHistoryRows] = useState<HistoryRow[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState("");
  const [captionPanelIndex, setCaptionPanelIndex] = useState<number | null>(null);
  const [captionLines, setCaptionLines] = useState<CaptionLine[]>([]);
  const [captionBaseline, setCaptionBaseline] = useState<CaptionLine[]>([]);
  const [captionSize, setCaptionSize] = useState<CaptionSize>("medium");
  const [captionPosition, setCaptionPosition] = useState<CaptionPosition>("lower");
  const [applyToAll, setApplyToAll] = useState(false);
  const [captionApplying, setCaptionApplying] = useState(false);
  const [captionError, setCaptionError] = useState("");
  const [captionLoading, setCaptionLoading] = useState(false);
  const [splitFrameError, setSplitFrameError] = useState(false);
  const [selectedCaptionLine, setSelectedCaptionLine] = useState<number | null>(null);
  const [currentCaptionLine, setCurrentCaptionLine] = useState<number | null>(null);
  const captionVideoRef = useRef<HTMLVideoElement>(null);
  const [splitTopPercent, setSplitTopPercent] = useState<number | null>(null);
  const [splitBottomMode, setSplitBottomMode] = useState<SplitBottomMode>("fit");
  const [splitBottomBox, setSplitBottomBox] = useState<FacecamBox | null>(null);
  const [splitPreviewSpec, setSplitPreviewSpec] = useState<SplitLayoutSpec | null>(null);

  const loadJob = useCallback(async (id: string) => {
    try {
      const response = await fetch(`${API}/jobs/${id}?_=${Date.now()}`, { cache: "no-store" });
      if (!response.ok) throw new Error("Job not found");
      const data = (await response.json()) as Job;
      setJob(data);
      setOnline(true);
      if (["completed", "failed"].includes(data.status)) {
        return data.clips.some((clip) => ["queued", "rendering"].includes(clip.rerender_status ?? ""));
      }
      return true;
    } catch {
      setError("Backend se connect nahi ho raha. Backend start karke retry karein.");
      setOnline(false);
      return false;
    }
  }, []);

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("job_id");
    if (!id) return;
    let active = true;
    const poll = async () => {
      if (!active) return;
      const running = await loadJob(id);
      if (running && active) window.setTimeout(poll, 1500);
    };
    void poll();
    return () => { active = false; };
  }, [loadJob]);

  useEffect(() => {
    fetch("/health").then((r) => setOnline(r.ok)).catch(() => setOnline(false));
    fetch(`${API}/sources/youtube/status`).then((r) => r.json()).then((data: YoutubeStatus) => setYoutubeStatus(data)).catch(() => setYoutubeStatus(null));
    const refreshStatus = () => fetch(`${API}/status`).then((r) => r.json()).then((data: SystemStatus) => setSystemStatus(data)).catch(() => setSystemStatus(null));
    void refreshStatus();
    const timer = window.setInterval(() => { void refreshStatus(); }, 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const loadHistory = async () => {
    setHistoryLoading(true); setHistoryError("");
    try {
      const response = await fetch(`${API}/jobs/history`, { cache: "no-store" });
      if (!response.ok) throw new Error("History load nahi ho saki.");
      setHistoryRows(await response.json() as HistoryRow[]);
    } catch (reason) { setHistoryError(reason instanceof Error ? reason.message : "History load nahi ho saki."); }
    finally { setHistoryLoading(false); }
  };
  const openHistoryJob = (id: string) => {
    const target = new URL(window.location.href); target.searchParams.set("job_id", id); window.location.assign(target);
  };
  const deleteHistoryJob = async (id: string) => {
    try {
      const response = await fetch(`${API}/jobs/${id}`, { method: "DELETE" });
      if (!response.ok) throw new Error("Job delete nahi hua.");
      setHistoryRows((rows) => rows.filter((row) => row.job_id !== id));
      if (new URLSearchParams(window.location.search).get("job_id") === id) {
        const target = new URL(window.location.href); target.searchParams.delete("job_id"); window.location.assign(target);
      }
    } catch (reason) { setHistoryError(reason instanceof Error ? reason.message : "Job delete nahi hua."); }
  };

  useEffect(() => {
    if (!job || job.stage !== "awaiting_split_areas" || job.source_type !== "youtube" || splitSetupJobId === job.job_id) return;
    setSplitSetupJobId(job.job_id);
    setSplitFrameError(false);
    setSplitFrameUrl(`${API}/jobs/${job.job_id}/frame?t=1&_=${Date.now()}`);
    setManualFacecamBox(null);
    setFacecamOpen(true);
  }, [job, splitSetupJobId]);

  useEffect(() => {
    if (captionPanelIndex === null || !job || job.clips[captionPanelIndex]?.template !== "split_screen") {
      setSplitPreviewSpec(null);
      return;
    }
    const controller = new AbortController();
    const query = new URLSearchParams({ bottom_mode: splitBottomMode });
    if (splitTopPercent !== null) query.set("top_percent", String(splitTopPercent));
    if (splitBottomBox) query.set("bottom_box", JSON.stringify(splitBottomBox));
    fetch(`${API}/jobs/${job.job_id}/clips/${captionPanelIndex + 1}/split-spec?${query}`, {
      cache: "no-store", signal: controller.signal,
    }).then(async (response) => {
      if (!response.ok) throw new Error("Split preview geometry unavailable");
      setSplitPreviewSpec(await response.json() as SplitLayoutSpec);
    }).catch((reason: unknown) => {
      if (!(reason instanceof DOMException && reason.name === "AbortError")) setSplitPreviewSpec(null);
    });
    return () => controller.abort();
  }, [captionPanelIndex, job, splitTopPercent, splitBottomMode, splitBottomBox]);

  useEffect(() => {
    if (!file) { setFrameUrl(null); return; }
    const url = URL.createObjectURL(file);
    setFrameUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (captionPanelIndex !== null) closeCaptionEditor();
      if (facecamOpen) {
        setFacecamOpen(false);
        setSplitFrameUrl(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [captionPanelIndex, facecamOpen, captionLines, captionBaseline]);

  const acceptFile = (candidate?: File) => {
    setError("");
    if (!candidate) return;
    const extension = candidate.name.split(".").pop()?.toLowerCase() ?? "";
    if (!allowed.includes(extension)) { setError("Unsupported file. MP4, MOV, MKV, WEBM ya M4V choose karein."); return; }
    setFile(candidate);
    setManualFacecamBox(null);
  };

  const startJob = async () => {
    if (sourceTab === "upload" && !file) { setError("Pehle video file choose karein."); return; }
    if (sourceTab === "youtube" && !youtubePreview) { setError("Pehle YouTube link check karein."); return; }
    setError(""); setUploading(true); setUploadPercent(0); setUploadStatus("Uploading 0%"); setJob(null);
    if (sourceTab === "youtube") {
      const form = new FormData();
      form.append("url", youtubeUrl);
      form.append("template", template);
      form.append("caption_style", captionStyle);
      form.append("show_hook", String(showHook));
      form.append("split_top_percent", "40");
      form.append("split_bottom_mode", splitBottomMode);
      if (manualFacecamBox) form.append("manual_facecam_box", JSON.stringify(manualFacecamBox));
      setUploadStatus("Starting YouTube download");
      try {
        const response = await fetch(`${API}/jobs`, { method: "POST", body: form });
        const body = await response.json() as { job_id?: string; detail?: string | { message?: string } };
        if (!response.ok || !body.job_id) {
          const message = typeof body.detail === "string" ? body.detail : body.detail?.message;
          throw new Error(message ?? "YouTube job start nahi hua.");
        }
        setUploading(false);
        setUploadPercent(0);
        setUploadStatus("");
        const pageUrl = new URL(window.location.href); pageUrl.searchParams.set("job_id", body.job_id); window.history.replaceState({}, "", pageUrl);
        const poll = async () => { const running = await loadJob(body.job_id!); if (running) window.setTimeout(poll, 1500); };
        void poll();
      } catch (reason) {
        setUploading(false);
        setUploadStatus("");
        setError(reason instanceof Error ? reason.message : "YouTube job start nahi hua.");
      }
      return;
    }
    if (!file) { setUploading(false); return; }
    const form = new FormData(); form.append("file", file);
    form.append("template", template);
    if (manualFacecamBox) form.append("manual_facecam_box", JSON.stringify(manualFacecamBox));
    form.append("caption_style", captionStyle);
    form.append("show_hook", String(showHook));
    form.append("split_top_percent", "40");
    form.append("split_bottom_mode", "fit");
    const request = new XMLHttpRequest();
    request.open("POST", `${API}/jobs`);
    request.upload.onprogress = (event) => {
      const total = event.lengthComputable && event.total > 0 ? event.total : file.size;
      const percent = total > 0 ? Math.min(99, Math.floor(event.loaded / total * 100)) : 0;
      setUploadPercent(percent);
      setUploadStatus(`Uploading ${percent}%`);
    };
    const failUpload = (message: string) => {
      setError(message);
      setUploading(false);
      setUploadStatus("");
    };
    request.onerror = () => failUpload("Upload network error. Backend se connect nahi hua. Retry karein.");
    request.onabort = () => failUpload("Upload cancel ho gaya. Dobara try karein.");
    request.onload = () => {
      setUploading(false);
      let body: { job_id?: string; detail?: string } = {};
      try { body = JSON.parse(request.responseText) as typeof body; } catch { /* handled below */ }
      if (request.status < 200 || request.status >= 300 || !body.job_id) {
        setUploadStatus("");
        setError(body.detail ?? "Upload fail hua. File size/type check karke retry karein.");
        return;
      }
      setUploadPercent(100);
      setUploadStatus("Upload complete, starting job");
      const url = new URL(window.location.href); url.searchParams.set("job_id", body.job_id); window.history.replaceState({}, "", url);
      window.setTimeout(() => {
        setUploadStatus("");
        const poll = async () => { const running = await loadJob(body.job_id!); if (running) window.setTimeout(poll, 1500); };
        void poll();
      }, 600);
    };
    request.send(form);
  };

  const checkYoutubeLink = async () => {
    setYoutubeChecking(true); setError(""); setYoutubePreview(null);
    try {
      const response = await fetch(`${API}/sources/youtube/preview`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: youtubeUrl }),
      });
      const body = await response.json() as YoutubePreview | { detail?: string | { message?: string } };
      if (!response.ok) {
        const detail = "detail" in body ? body.detail : undefined;
        throw new Error(typeof detail === "string" ? detail : detail?.message ?? "YouTube link check fail hua.");
      }
      setYoutubePreview(body as YoutubePreview);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "YouTube link check fail hua.");
    } finally { setYoutubeChecking(false); }
  };

  const finishSplitAreas = async (skipAi: boolean) => {
    if (!splitSetupJobId) return;
    try {
      const response = await fetch(`${API}/jobs/${splitSetupJobId}/split-areas`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ manual_facecam_box: skipAi ? null : manualFacecamBox, skip_ai: skipAi }),
      });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Split areas save nahi hue.");
      setFacecamOpen(false); setSplitFrameUrl(null);
      const running = await loadJob(splitSetupJobId);
      if (running) window.setTimeout(() => { void loadJob(splitSetupJobId); }, 700);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Split areas save nahi hue."); }
  };

  const getFacecamPoint = (event: ReactPointerEvent<HTMLDivElement>) => {
    const rect = facecamFrameRef.current?.getBoundingClientRect();
    if (!rect) return null;
    return {
      x: Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height)),
    };
  };
  const beginFacecamBox = (event: ReactPointerEvent<HTMLDivElement>) => {
    const point = getFacecamPoint(event);
    if (!point) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    facecamDragStart.current = point;
    setManualFacecamBox({ ...point, w: 0.01, h: 0.01 });
  };
  const moveFacecamBox = (event: ReactPointerEvent<HTMLDivElement>) => {
    const start = facecamDragStart.current;
    const point = getFacecamPoint(event);
    if (!start || !point) return;
    const x = Math.min(start.x, point.x); const y = Math.min(start.y, point.y);
    setManualFacecamBox({ x, y, w: Math.max(0.01, Math.abs(point.x - start.x)), h: Math.max(0.01, Math.abs(point.y - start.y)) });
  };
  const finishFacecamBox = (event: ReactPointerEvent<HTMLDivElement>) => {
    moveFacecamBox(event);
    facecamDragStart.current = null;
  };

  const retry = () => { setJob(null); setError(""); setUploadStatus(""); if (inputRef.current) inputRef.current.value = ""; };
  const retryFromMoments = async () => {
    if (!job) return;
    setRetryingMoments(true);
    setJob({ ...job, status: "selecting_moments", message: "Resuming from the saved transcript", error: null });
    try {
      const response = await fetch(`${API}/jobs/${job.job_id}/retry-from-moments`, { method: "POST" });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Could not resume moment selection.");
      const poll = async () => {
        const running = await loadJob(job.job_id);
        if (running) window.setTimeout(poll, 1500);
      };
      void poll();
    } catch (reason) {
      setJob({ ...job, status: "failed", error: reason instanceof Error ? reason.message : "Could not resume moment selection." });
    } finally {
      setRetryingMoments(false);
    }
  };
  const retryFailedDownload = async () => {
    if (!job) return;
    setRetryingDownload(true);
    try {
      const response = await fetch(`${API}/jobs/${job.job_id}/retry-download`, { method: "POST" });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Download retry failed.");
      const poll = async () => { const running = await loadJob(job.job_id); if (running) window.setTimeout(poll, 1500); };
      void poll();
    } catch (reason) {
      setJob({ ...job, status: "failed", error: reason instanceof Error ? reason.message : "Download retry failed." });
    } finally { setRetryingDownload(false); }
  };
  const retryFailedCachedSource = async () => {
    if (!job) return;
    setRetryingSource(true);
    try {
      const response = await fetch(`${API}/jobs/${job.job_id}/retry-cached`, { method: "POST" });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Could not resume from the saved video.");
      const poll = async () => { const running = await loadJob(job.job_id); if (running) window.setTimeout(poll, 1500); };
      void poll();
    } catch (reason) {
      setJob({ ...job, status: "failed", error: reason instanceof Error ? reason.message : "Could not resume the saved video." });
    } finally { setRetryingSource(false); }
  };
  const setClipOption = (index: number, option: Partial<Clip>) => {
    setJob((current) => current ? {
      ...current,
      clips: current.clips.map((clip, clipIndex) => clipIndex === index ? { ...clip, ...option } : clip),
    } : current);
  };
  const wait = (milliseconds: number) => new Promise<void>((resolve) => window.setTimeout(resolve, milliseconds));
  const pollClipRerender = async (jobId: string, index: number) => {
    let consecutiveErrors = 0;
    while (true) {
      try {
        const response = await fetch(`${API}/jobs/${jobId}/clips/${index + 1}/rerender-status?_=${Date.now()}`, { cache: "no-store" });
        if (!response.ok) throw new Error(`Status request returned ${response.status}.`);
        const status = await response.json() as { status: string; percent: number; message: string; error?: string | null };
        consecutiveErrors = 0;
        setClipOption(index, {
          rerender_status: status.status,
          rerender_percent: status.percent,
          rerender_message: status.message,
          rerender_error: status.status === "failed" ? status.error ?? "This clip could not be rendered." : null,
          rerender_poll_error: null,
        });
        if (status.status === "done" || status.status === "failed") {
          const refreshed = await fetch(`${API}/jobs/${jobId}?_=${Date.now()}`, { cache: "no-store" });
          if (refreshed.ok) {
            const updated = await refreshed.json() as Job;
            if (status.status === "done" && updated.clips[index]?.url) {
              const previewUrl = new URL(updated.clips[index].url!, window.location.origin);
              previewUrl.searchParams.set("_", String(Date.now()));
              updated.clips[index].url = `${previewUrl.pathname}${previewUrl.search}`;
            }
            setJob((current) => {
              if (status.status !== "failed" || !current) return updated;
              const previousClip = current.clips[index];
              return {
                ...updated,
                clips: updated.clips.map((item, clipIndex) => clipIndex === index
                  ? { ...item, pending_template: previousClip?.pending_template, pending_caption_style: previousClip?.pending_caption_style }
                  : item),
              };
            });
          }
          return;
        }
        await wait(900);
      } catch {
        consecutiveErrors += 1;
        if (consecutiveErrors > 3) {
          setClipOption(index, {
            rerender_poll_error: "Progress check failed after a few tries. Retry the status check.",
          });
          return;
        }
        await wait(900);
      }
    }
  };
  const rerenderClip = async (clip: Clip, index: number, regenerateCaptions = false) => {
    if (!job) return;
    const options = {
      template: clip.pending_template ?? clip.requested_template ?? "auto",
      caption_style: clip.pending_caption_style ?? clip.caption_style ?? "bold_pop",
      show_hook: clip.show_hook ?? false,
    };
    setClipOption(index, { rerender_status: "queued", rerender_percent: 0, rerender_message: "Queued for rendering", rerender_error: null, rerender_poll_error: null });
    try {
      const endpoint = regenerateCaptions ? "regenerate-captions" : "rerender";
      const response = await fetch(`${API}/jobs/${job.job_id}/clips/${index + 1}/${endpoint}`, {
        method: "POST",
        ...(regenerateCaptions ? {} : {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(options),
        }),
      });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Clip re-render failed.");
      await pollClipRerender(job.job_id, index);
    } catch (reason) {
      setClipOption(index, {
        rerender_status: "failed",
        rerender_error: reason instanceof Error ? reason.message : "Clip re-render failed.",
      });
    }
  };
  const retryAllFailedClips = async () => {
    if (!job) return;
    const failed = job.clips
      .map((clip, index) => ({ clip, index }))
      .filter(({ clip }) => clip.clip_status === "failed" && Boolean(clip.horizontal_url));
    await Promise.all(failed.map(({ clip, index }) => rerenderClip(clip, index)));
  };
  const openCaptionEditor = async (index: number) => {
    if (!job) return;
    setCaptionError("");
    setCaptionLoading(true);
    setCaptionPanelIndex(index);
    try {
      const response = await fetch(`${API}/jobs/${job.job_id}/clips/${index + 1}/captions?_=${Date.now()}`, { cache: "no-store" });
      const body = await response.json() as { lines?: CaptionLine[]; caption_size?: CaptionSize; caption_position?: CaptionPosition; detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Captions load nahi hui.");
      const lines = (body.lines ?? []).map((line) => ({
        ...line,
        original_start: line.original_start ?? line.start,
        original_end: line.original_end ?? line.end,
      }));
      setCaptionLines(lines);
      setCaptionBaseline(lines.map((line) => ({ ...line })));
      setCaptionSize(body.caption_size ?? "medium");
      setCaptionPosition(body.caption_position ?? "lower");
      const clip = job.clips[index];
      const box = (clip as Clip & { split_bottom_box?: FacecamBox }).split_bottom_box ?? null;
      setSplitTopPercent(clip.split_top_percent ?? null);
      setSplitBottomMode(clip.split_bottom_mode ?? (box ? "fill" : "fit"));
      setSplitBottomBox(box);
    } catch (reason) {
      setCaptionError(reason instanceof Error ? reason.message : "Captions load nahi hui.");
      setCaptionLines([]);
      setCaptionBaseline([]);
    } finally {
      setCaptionLoading(false);
    }
  };
  const closeCaptionEditor = () => {
    const dirty = JSON.stringify(captionLines) !== JSON.stringify(captionBaseline);
    if (dirty && !window.confirm("Unsaved caption changes hain. Panel close karein?")) return;
    setCaptionPanelIndex(null);
    setCaptionError("");
  };
  const updateCaptionLine = (index: number, patch: Partial<CaptionLine>) => {
    setCaptionLines((lines) => lines.map((line, lineIndex) => lineIndex === index ? { ...line, ...patch } : line));
  };
  const splitCaptionLine = (index: number) => {
    const line = captionLines[index];
    if (!line) return;
    const words = line.text.trim().split(/\s+/);
    if (words.length < 2) return;
    const midpoint = Math.ceil(words.length / 2);
    const duration = line.end - line.start;
    const splitText = words.slice(0, midpoint).join(" ");
    const remainderText = words.slice(midpoint).join(" ");
    const splitAt = line.start + duration * (splitText.length / line.text.trim().length);
    setCaptionLines((lines) => {
      const first: CaptionLine = { ...line, text: splitText, end: splitAt };
      const second: CaptionLine = { ...line, text: remainderText, start: splitAt };
      return [...lines.slice(0, index), first, second, ...lines.slice(index + 1)];
    });
  };
  const mergeCaptionLine = (index: number) => {
    if (index >= captionLines.length - 1) return;
    setCaptionLines((lines) => {
      const left = lines[index];
      const right = lines[index + 1];
      return [...lines.slice(0, index), {
        text: `${left.text.trim()} ${right.text.trim()}`.trim(),
        start: left.start,
        end: right.end,
        original_start: left.original_start,
        original_end: right.original_end,
        unclear: left.unclear || right.unclear,
      }, ...lines.slice(index + 2)];
    });
  };
  const deleteCaptionLine = (index: number) => {
    setCaptionLines((lines) => lines.filter((_, lineIndex) => lineIndex !== index));
  };
  const seekCaptionLine = (index: number) => {
    const line = captionLines[index];
    if (!line) return;
    setSelectedCaptionLine(index);
    if (captionVideoRef.current) {
      captionVideoRef.current.currentTime = line.start;
      void captionVideoRef.current.play();
    }
  };
  const applyCaptionEdits = async () => {
    if (!job || captionPanelIndex === null) return;
    setCaptionApplying(true);
    setCaptionError("");
    try {
      const response = await fetch(`${API}/jobs/${job.job_id}/clips/${captionPanelIndex + 1}/captions/apply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lines: captionLines,
          caption_size: captionSize,
          caption_position: captionPosition,
          apply_to_all: applyToAll,
          split_top_percent: splitTopPercent,
          split_bottom_mode: splitBottomMode,
          split_bottom_box: splitBottomBox,
        }),
      });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Caption apply fail hua.");
      setCaptionBaseline(captionLines.map((line) => ({ ...line })));
      await pollClipRerender(job.job_id, captionPanelIndex);
    } catch (reason) {
      setCaptionError(reason instanceof Error ? reason.message : "Caption apply fail hua.");
    } finally {
      setCaptionApplying(false);
    }
  };
  const resetCaptionEdits = async () => {
    if (!job || captionPanelIndex === null) return;
    setCaptionApplying(true);
    setCaptionError("");
    try {
      const response = await fetch(`${API}/jobs/${job.job_id}/clips/${captionPanelIndex + 1}/captions/reset`, { method: "POST" });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail ?? "Reset fail hua.");
      await openCaptionEditor(captionPanelIndex);
      await pollClipRerender(job.job_id, captionPanelIndex);
    } catch (reason) {
      setCaptionError(reason instanceof Error ? reason.message : "Reset fail hua.");
    } finally {
      setCaptionApplying(false);
    }
  };
  const onDrop = (event: DragEvent<HTMLDivElement>) => { event.preventDefault(); setDragging(false); acceptFile(event.dataTransfer.files[0]); };
  const onSelect = (event: ChangeEvent<HTMLInputElement>) => acceptFile(event.target.files?.[0]);
  const busy = uploading || (!!job && !["completed", "failed"].includes(job.status));

  return <div className="app-shell">
    <header className="topbar"><a href="/" className="brand"><span className="brand-mark"><Clapperboard size={19} /></span><span>CLIPPER</span><small>LOCAL STUDIO</small></a><div className="topbar-actions"><button className="text-button" onClick={() => { const next = !historyOpen; setHistoryOpen(next); if (next) void loadHistory(); }}>History</button><div className={`connection ${online ? "online" : "offline"}`}><i />{online ? "Backend connected" : "Backend offline"}</div></div></header>
    <main className="page">
      <section className="intro"><div className="eyebrow">VIDEO &gt; SHORTS WORKFLOW</div><h1>Long videos.<br /><span>Sharp moments.</span></h1><p>Apna video upload karein. Clipper best moments choose karke browser-ready clips banayega.</p></section>

      <section className="status-panel" aria-label="System status"><div className="status-heading"><strong>Status</strong><span>{systemStatus ? "Updated just now" : "Checking…"}</span></div><div className="status-grid"><span>Backend <b>{systemStatus?.backend === "ok" ? "OK" : "Checking"}</b></span><span>FFmpeg <b>{systemStatus?.ffmpeg_version ?? "Unavailable"}</b></span><span>Deno <b>{systemStatus?.deno_version ?? "Unavailable"}</b></span><span>yt-dlp <b>{systemStatus?.yt_dlp_version ?? "Unavailable"}</b></span><span>Gemini key <b>{systemStatus?.gemini_key_present ? "Present" : "Missing"}</b></span><span>Free disk <b>{systemStatus ? `${systemStatus.free_disk_gb} GB` : "Checking"}</b></span></div>{systemStatus?.low_disk && <p className="status-warning">Disk space is low ({systemStatus.free_disk_gb} GB free). Clear some space before processing a large video.</p>}</section>

      {historyOpen && <section className="history-panel"><div className="status-heading"><strong>Past jobs</strong><button className="text-button" onClick={() => setHistoryOpen(false)}>Close</button></div>{historyLoading ? <p className="empty">Loading your jobs…</p> : historyError ? <div className="error-box"><span>{historyError}</span><button onClick={() => void loadHistory()}>Retry</button></div> : historyRows.length === 0 ? <p className="empty">No jobs yet. Completed and past jobs will appear here.</p> : <div className="history-list">{historyRows.map((row) => <article className="history-row" key={row.job_id}><div><strong>{row.title}</strong><span>{new Date(row.date).toLocaleString()} · {row.clip_count} clips · {row.status}</span></div><button className="button secondary" onClick={() => openHistoryJob(row.job_id)}>Open</button><button className="button secondary" onClick={() => void deleteHistoryJob(row.job_id)}>Delete</button></article>)}</div>}</section>}

      {!historyOpen && !job && <section className="upload-panel">
        <div className="source-tabs" role="tablist" aria-label="Video source">
          <button className={sourceTab === "youtube" ? "active" : ""} role="tab" aria-selected={sourceTab === "youtube"} onClick={() => { setSourceTab("youtube"); setError(""); }}>YouTube link</button>
          <button className={sourceTab === "upload" ? "active" : ""} role="tab" aria-selected={sourceTab === "upload"} onClick={() => { setSourceTab("upload"); setError(""); }}>Upload file</button>
        </div>
        {sourceTab === "youtube" ? <div className="youtube-source">
          <label htmlFor="youtube-url">YouTube video link</label>
          <div className="youtube-url-row"><input id="youtube-url" value={youtubeUrl} onChange={(event) => { setYoutubeUrl(event.target.value); setYoutubePreview(null); }} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); if (youtubeUrl.trim() && !youtubeChecking) void checkYoutubeLink(); } }} placeholder="Paste a YouTube link" inputMode="url" /><button className="button secondary" disabled={!youtubeUrl.trim() || youtubeChecking} onClick={() => void checkYoutubeLink()}>{youtubeChecking ? "Checking…" : "Check link"}</button></div>
          {youtubePreview && <div className="youtube-preview">{youtubePreview.thumbnail && <img src={youtubePreview.thumbnail} alt="YouTube thumbnail" />}<div><strong>{youtubePreview.title}</strong><span>{youtubePreview.channel} · {youtubePreview.duration_seconds === null ? "Duration unknown" : timeLabel(youtubePreview.duration_seconds)}</span>{youtubePreview.warning && <small>{youtubePreview.warning}</small>}</div></div>}
          <div className="youtube-source-note">{youtubeStatus ? `yt-dlp ${youtubeStatus.yt_dlp_version} · ${youtubeStatus.deno_ready ? `Deno ${youtubeStatus.deno_version}` : "Deno not found"}` : "YouTube source status unavailable"}</div>
        </div> : <div className={`dropzone ${dragging ? "dragging" : ""}`} onDragOver={(e) => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={onDrop}>
          <input ref={inputRef} type="file" accept=".mp4,.mov,.mkv,.webm,.m4v,video/*" hidden onChange={onSelect} />
          <div className="upload-icon"><UploadCloud size={25} /></div><h2>Video yahan drop karein</h2><p>MP4, MOV, MKV, WEBM ya M4V</p>
          <button className="button secondary" onClick={() => inputRef.current?.click()}>Choose file</button>
        </div>}
        {sourceTab === "youtube" && <div className="youtube-start-row"><button className="button primary" disabled={!youtubePreview || Boolean(youtubePreview.warning) || uploading} onClick={() => void startJob()}>{uploading ? "Starting…" : "Start creating clips"}</button></div>}
        <div className="render-options">
          <label>Layout template
            <select value={template} onChange={(event) => setTemplate(event.target.value as Template)}>
              {templates.map((option) => <option value={option.value} key={option.value}>{option.label} — {option.description}</option>)}
            </select>
          </label>
          <label>Caption style
            <select value={captionStyle} onChange={(event) => setCaptionStyle(event.target.value as CaptionStyle)}>
              {captionStyles.map((option) => <option value={option.value} key={option.value}>{option.label}</option>)}
            </select>
          </label>
          <label className="hook-toggle"><input type="checkbox" checked={showHook} onChange={(event) => setShowHook(event.target.checked)} /> Show hook text at top</label>
        </div>
        {file && sourceTab === "upload" && <div className="facecam-picker"><button className="button secondary" onClick={() => setFacecamOpen(true)}>Set facecam area</button>{manualFacecamBox && <span>Manual facecam area saved for this job</span>}</div>}
        {facecamOpen && (frameUrl || splitFrameUrl) && <div className="facecam-modal" role="dialog" aria-modal="true" aria-labelledby="facecam-title">
          <div className="facecam-dialog"><h2 id="facecam-title">Set facecam area</h2><p>Video frame ke upar facecam ko drag karke box select karein.</p>
            <div className="facecam-frame" ref={facecamFrameRef}>
              {splitFrameUrl ? (splitFrameError ? <div className="split-frame-error">Preview could not load. You can skip and let AI choose the split areas.</div> : <img src={splitFrameUrl} alt="Downloaded YouTube video frame" onError={() => setSplitFrameError(true)} />) : <video src={frameUrl ?? undefined} muted preload="auto" onLoadedData={(event) => event.currentTarget.pause()} />}
              <div className="facecam-overlay" onPointerDown={beginFacecamBox} onPointerMove={moveFacecamBox} onPointerUp={finishFacecamBox}>
                {manualFacecamBox && <i style={{ left: `${manualFacecamBox.x * 100}%`, top: `${manualFacecamBox.y * 100}%`, width: `${manualFacecamBox.w * 100}%`, height: `${manualFacecamBox.h * 100}%` }} />}
              </div>
            </div>
            <div className="facecam-actions">{splitSetupJobId ? <><button className="button secondary" onClick={() => void finishSplitAreas(true)}>Skip, let AI choose</button><button className="button primary" disabled={!manualFacecamBox || Boolean(facecamDragStart.current)} onClick={() => void finishSplitAreas(false)}>Save areas</button></> : <><button className="button secondary" onClick={() => { setManualFacecamBox(null); setFacecamOpen(false); }}>Cancel</button><button className="button primary" disabled={!manualFacecamBox || Boolean(facecamDragStart.current)} onClick={() => setFacecamOpen(false)}>Save area</button></>}</div>
          </div>
        </div>}
        {file && sourceTab === "upload" && <div className="file-row"><FileVideo2 size={18} /><div><strong>{file.name}</strong><span>{sizeLabel(file.size)}</span></div><button className="button primary" disabled={uploading} onClick={() => void startJob()}>{uploading ? "Uploadingâ€¦" : "Upload & create clips"}</button></div>}
        {(uploading || uploadStatus) && <div className="progress-block"><div className="progress-label"><span>{uploadStatus}</span></div><div className="track"><i style={{ width: `${uploadPercent}%` }} /></div></div>}
        {error && <ErrorBox message={error} onRetry={retry} />}
        <div className="pipeline-note"><span>01 Transcribe</span><b>-&gt;</b><span>02 Pick moments</span><b>-&gt;</b><span>03 Cut clips</span><b>-&gt;</b><span>04 Make layout</span><b>-&gt;</b><span>05 Add captions</span></div>
      </section>}

      {!historyOpen && job && <section className="job-panel">
        <div className="job-heading"><div><div className="eyebrow">{job.status === "completed" ? "YOUR CLIPS ARE READY" : job.status === "failed" ? "PROCESSING STOPPED" : "WORKING ON YOUR VIDEO"}</div><h2>{job.status === "completed" ? "Ready to preview" : job.status === "failed" ? "Unable to finish this video" : "Finding your best moments"}</h2><p>{job.message}</p></div>{busy && <LoaderCircle className="spin" />}</div>
        {job.status === "failed" ? job.source_type === "youtube" ? <div className="failed-job-box"><div><strong>{job.error ?? "YouTube processing failed."}</strong>{job.error_details && <details><summary>Details</summary><pre>{job.error_details}</pre></details>}</div><button className="button primary" disabled={retryingDownload || retryingSource} onClick={() => void (job.stage === "downloading" ? retryFailedDownload() : retryFailedCachedSource())}>{retryingDownload || retryingSource ? "Retrying…" : "Retry"}</button></div> : <><ErrorBox message={`${stageName(job.stage)}: ${job.error ?? "Processing failed."}`} onRetry={retry} />{job.stage === "selecting_moments" && <button className="button secondary" disabled={retryingMoments} onClick={() => void retryFromMoments()}>{retryingMoments ? "Retrying from this step..." : "Retry from this step"}</button>}</> : <>
          {job.speech_coverage != null && job.speech_coverage < 70 && <div className="warning-box">Captions may be incomplete ({job.speech_coverage}% speech coverage).</div>}
          {busy && <div className="progress-block"><div className="progress-label"><span>{stageName(job.stage)}{job.stage === "downloading" && job.download_speed ? ` · ${(job.download_speed / 1024 ** 2).toFixed(1)} MB/s${job.download_eta ? ` · ${Math.ceil(job.download_eta)}s left` : ""}` : ""}</span><span>{job.stage === "downloading" ? Math.round(job.download_percent ?? 0) : Math.round(job.percent)}%</span></div><div className="track"><i style={{ width: `${job.stage === "downloading" ? job.download_percent ?? 0 : job.percent}%` }} /></div><div className="stage-list">{["downloading", "transcribing", "selecting_moments", "cutting", "reframing", "burning_captions"].map((stage, i) => <span className={job.stage === stage ? "active" : job.stage === "completed" || stageIndex(job.stage) > i ? "done" : ""} key={stage}>{i + 1}. {stageName(stage)}</span>)}</div></div>}
          {job.clips.length > 0 && <>
            <div className="results-toolbar">
              <div><strong>{job.filename ?? "Your video"}</strong><span>{job.clips.length} clips</span></div>
              {job.status === "completed" && job.clips.some((clip) => clip.download_url) &&
                <a className="button primary" href={`${API}/jobs/${job.job_id}/download`}><Download size={16} /> Download all (ZIP)</a>}
            </div>
            {job.clips.length > 0 && job.clips.every((clip) => clip.clip_status === "failed") && <div className="all-clips-failed">
              <span>All clips failed to render.</span>
              <button className="button secondary" onClick={() => void retryAllFailedClips()}>Retry all failed clips</button>
            </div>}
            <div className="clip-grid">{job.clips.map((clip, index) => {
              const rerendering = ["queued", "rendering"].includes(clip.rerender_status ?? "");
              const savedTemplate = clip.requested_template ?? "auto";
              const savedCaption = clip.caption_style ?? "bold_pop";
              const selectedTemplate = clip.pending_template ?? savedTemplate;
              const selectedCaption = clip.pending_caption_style ?? savedCaption;
              const dirty = selectedTemplate !== savedTemplate || selectedCaption !== savedCaption;
              const hasFinal = Boolean(clip.download_url);
              const failed = clip.clip_status === "failed" || clip.rerender_status === "failed";
              const technicalError = clip.clip_error ?? clip.rerender_error;
              return <article className={`clip-card ${dirty ? "pending" : ""} ${failed ? "failed" : ""}`} key={`${clip.title}-${index}`}>
                {clip.url ? <video controls preload="metadata" src={clip.url} /> : failed ? <div className="failed-preview">
                  <span>Layout step failed. Try re-render.</span>
                  {technicalError && <details><summary>Details</summary><pre>{technicalError}</pre></details>}
                </div> : <div className="video-placeholder">Final preview is not ready yet</div>}
                <div className="clip-copy">
                  <div className="clip-meta"><span>{timeLabel(clip.start)} - {timeLabel(clip.end)}</span><b>{clip.scores.overall.toFixed(1)}/10</b></div>
                  <h3>{clip.title}</h3><p className="hook">“{clip.hook}”</p><p>{clip.reason}</p>
                  <div className="template-info"><strong>Template used:</strong> {clip.template ?? "Not rendered"}{clip.template_reason ? <span> · {clip.requested_template === "auto" ? "Auto reason" : "Reason"}: {clip.template_reason}</span> : null}</div>
                  {clip.caption_basic && <small className="caption-note">basic captions</small>}
                  {clip.caption_language && <small className="caption-note">Captions in {clip.caption_language}</small>}
                  {clip.caption_warning && <div className="warning-box">{clip.caption_warning}</div>}
                  {clip.layout_warning && <div className="warning-box">{clip.layout_warning}</div>}
                  <div className="clip-controls-row">
                    <label className="clip-select">Template<select disabled={rerendering} value={selectedTemplate} onChange={(event) => setClipOption(index, { pending_template: event.target.value as Template })}>{templates.map((option) => <option value={option.value} key={option.value}>{option.label}</option>)}</select></label>
                    <label className="clip-select">Caption style<select disabled={rerendering} value={selectedCaption} onChange={(event) => setClipOption(index, { pending_caption_style: event.target.value as CaptionStyle })}>{captionStyles.map((option) => <option value={option.value} key={option.value}>{option.label}</option>)}</select></label>
                  </div>
                  <button className="text-button" disabled={rerendering || !clip.horizontal_url}
                    onClick={() => void openCaptionEditor(index)}>Edit captions</button>
                  <button className="text-button" disabled={busy || rerendering || !clip.horizontal_url}
                    onClick={() => void rerenderClip(clip, index, true)}>Regenerate caption text</button>
                  {clip.rerender_poll_error && <div className="warning-box">{clip.rerender_poll_error}</div>}
                  {clip.url && clip.rerender_error && <details className="clip-error-details"><summary>Render details</summary><pre>{clip.rerender_error}</pre></details>}
                  <div className="clip-actions-row">
                    <button className={`button ${failed ? "primary" : "secondary"}`} disabled={busy || (!failed && !dirty && !clip.rerender_poll_error) || (rerendering && !clip.rerender_poll_error) || !clip.horizontal_url}
                      onClick={() => clip.rerender_poll_error ? void pollClipRerender(job.job_id, index) : void rerenderClip(clip, index)}>
                      {rerendering && !clip.rerender_poll_error ? <><LoaderCircle className="spin" size={15} /> {clip.rerender_status === "queued" ? "Queued" : `Rendering ${Math.round(clip.rerender_percent ?? 0)}%`}</> : clip.rerender_poll_error ? "Retry status" : failed ? "Retry" : "Re-render"}
                    </button>
                    <button className="button primary" disabled={failed || !hasFinal || rerendering} onClick={() => clip.download_url && window.location.assign(clip.download_url)}><Download size={15} /> Download</button>
                  </div>
                </div>
              </article>;
            })}</div>
          </>}
          {job.status === "completed" && job.clips.length === 0 && <div className="empty-state">Job finished, but no clips were saved. Start another video or check the job details.</div>}
          {busy && job.clips.length === 0 && <div className="empty-state">Your clips will appear here after moment selection.</div>}
        </>}
        <button className="text-button" onClick={retry}><RefreshCw size={14} /> Start another video</button>
      </section>}
      {captionPanelIndex !== null && job && <div className="caption-editor-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) closeCaptionEditor(); }}>
        <aside className="caption-editor" role="dialog" aria-modal="true" aria-label="Edit captions">
          <div className="caption-editor-header">
            <div><span className={`unsaved-dot ${JSON.stringify(captionLines) !== JSON.stringify(captionBaseline) ? "visible" : ""}`} /> <h2>Edit captions</h2></div>
            <button className="caption-close" onClick={closeCaptionEditor}>Close</button>
          </div>
          <div className="caption-preview">
            {job.clips[captionPanelIndex]?.url && <video
              ref={captionVideoRef}
              controls
              muted
              preload="metadata"
              src={`${job.clips[captionPanelIndex].url?.split("?")[0]}?_=${Date.now()}`}
              onTimeUpdate={(event) => {
                const seconds = event.currentTarget.currentTime;
                const active = captionLines.findIndex((line) => seconds >= line.start && seconds <= line.end);
                setCurrentCaptionLine(active);
              }}
            />}
          </div>
          {captionLoading && <div className="empty-state" role="status"><LoaderCircle className="spin" size={16} /> Loading captions…</div>}
          <div className="caption-appearance">
            <label>Size<select value={captionSize} onChange={(event) => setCaptionSize(event.target.value as CaptionSize)}><option value="small">Small</option><option value="medium">Medium</option><option value="large">Large</option></select></label>
            <label>Position<select value={captionPosition} onChange={(event) => setCaptionPosition(event.target.value as CaptionPosition)}><option value="lower">Lower</option><option value="middle">Middle</option><option value="upper">Upper</option></select></label>
          </div>
          {job.clips[captionPanelIndex]?.template === "split_screen" && <div className="split-layout-controls">
            <label>Top height
              <input type="range" min="25" max="60" step="1" value={splitTopPercent ?? 40}
                onChange={(event) => setSplitTopPercent(Number(event.target.value))} />
              <span>{splitTopPercent ?? 40}%</span>
            </label>
            <label>Bottom mode
              <select value={splitBottomMode} onChange={(event) => setSplitBottomMode(event.target.value as SplitBottomMode)}>
                <option value="fit">Fit</option>
                <option value="fill">Fill</option>
              </select>
            </label>
            {splitPreviewSpec ? <div className="split-live-preview" aria-label="Live split layout preview">
              <i className="split-live-backdrop" aria-hidden="true" />
              <i className="split-live-face" style={{
                top: `${splitPreviewSpec.top_y / 19.2}%`, height: `${splitPreviewSpec.top_height / 19.2}%`,
              }} />
              <i className="split-live-bottom" style={{
                top: `${splitPreviewSpec.bottom_y / 19.2}%`, height: `${splitPreviewSpec.bottom_height / 19.2}%`,
              }} />
            </div> : <div className="split-preview-loading" role="status"><LoaderCircle className="spin" size={14} /> Loading split preview…</div>}
          </div>}
          <label className="apply-all"><input type="checkbox" checked={applyToAll} onChange={(event) => setApplyToAll(event.target.checked)} /> Apply to all clips</label>
          {!captionLoading && !captionError && captionLines.length === 0 && <div className="empty-state">No caption lines are available for this clip.</div>}
          <div className="caption-lines">
            {captionLines.map((line, index) => <div className={`caption-line ${currentCaptionLine === index ? "playing" : ""} ${selectedCaptionLine === index ? "selected" : ""}`} key={`${index}-${line.original_start}-${line.original_end}`}>
              <button className="caption-seek" onClick={() => seekCaptionLine(index)}>{timeLabel(line.start)} - {timeLabel(line.end)}</button>
              <input aria-label={`Caption text ${index + 1}`} value={line.text} onChange={(event) => updateCaptionLine(index, { text: event.target.value })} />
              <div className="caption-line-actions">
                <button onClick={() => splitCaptionLine(index)} disabled={line.text.trim().split(/\s+/).length < 2}>Split</button>
                <button onClick={() => mergeCaptionLine(index)} disabled={index >= captionLines.length - 1}>Merge</button>
                <button onClick={() => deleteCaptionLine(index)}>Delete</button>
              </div>
            </div>)}
          </div>
          {captionError && <div className="warning-box">{captionError}</div>}
          <div className="caption-editor-actions">
            <button className="button secondary" disabled={captionApplying} onClick={() => void resetCaptionEdits()}>Reset to AI text</button>
            <button className="button secondary" disabled={captionApplying} onClick={() => { if (!job) return; void rerenderClip(job.clips[captionPanelIndex], captionPanelIndex, true).then(() => openCaptionEditor(captionPanelIndex)); }}>Regenerate with AI</button>
            <button className="button primary" disabled={captionApplying} onClick={() => void applyCaptionEdits()}>{captionApplying ? <><LoaderCircle className="spin" size={15} /> Applying</> : "Apply"}</button>
          </div>
        </aside>
      </div>}
      <footer>Processing stays on this machine <span>|</span> Upload limit set in backend .env <span>|</span> yt-dlp {youtubeStatus?.yt_dlp_version ?? "…"}</footer>
    </main>
  </div>;
}

function stageName(stage: string): string { return ({ downloading: "Downloading", awaiting_split_areas: "Set split areas", transcribing: "Transcribing", selecting_moments: "Picking moments", cutting: "Cutting clips", reframing: "Making layout", burning_captions: "Adding captions", completed: "Complete", queued: "Queued" } as Record<string, string>)[stage] ?? stage; }
function stageIndex(stage: string): number { return ["downloading", "awaiting_split_areas", "transcribing", "selecting_moments", "cutting", "reframing", "burning_captions", "completed"].indexOf(stage); }
function ErrorBox({ message, onRetry }: { message: string; onRetry: () => void }) { return <div className="error-box"><AlertCircle size={18} /><span>{message}</span><button onClick={onRetry}>Retry</button></div>; }


