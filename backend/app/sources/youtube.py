"""Single-video YouTube source with a local cache and no pipeline dependencies."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import Event
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import yt_dlp
from pydantic import BaseModel, Field

from backend.app.config import Settings, get_settings
from backend.app.sources.models import ProgressCallback, SourceMetadata, SourceResult

logger = logging.getLogger(__name__)
_ALLOWED_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_BOT_TERMS = ("sign in to confirm", "not a bot", "confirm you're not a bot")
_DENO_VERSION = re.compile(r"(?im)^\s*deno(?:\s+version)?\s+v?(\d+\.\d+(?:\.\d+)?)\b")


class SourceError(RuntimeError):
    """A safe user message and a technical detail for logs/Details UI."""

    def __init__(self, message: str, details: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class YoutubePreview(BaseModel):
    """Validated metadata shown before a video is downloaded."""

    video_id: str
    url: str
    title: str
    channel: str
    duration_seconds: float | None = Field(default=None, ge=0)
    thumbnail: str | None = None
    is_live: bool = False
    warning: str | None = None


class YoutubePreviewRequest(BaseModel):
    """Request body for metadata-only link checks."""

    url: str = Field(min_length=1, max_length=2048)


class YoutubeSourceStatus(BaseModel):
    """Non-secret status for a small frontend version indicator."""

    yt_dlp_version: str
    deno_version: str | None
    deno_ready: bool
    deno_path: str | None
    checked_paths: list[str]


class RuntimeStatus(NamedTuple):
    """Availability of the external JavaScript runtime used by YouTube."""

    deno_path: str | None
    deno_version: str | None
    checked_paths: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        if self.deno_path is None or self.deno_version is None:
            return False
        match = re.match(r"^(\d+)\.(\d+)", self.deno_version)
        if match is None:
            return False
        version = (int(match.group(1)), int(match.group(2)))
        return version >= (2, 3)


def parse_deno_version(output: str) -> str | None:
    """Parse Deno's version line even when it has channel text or extra lines."""
    match = _DENO_VERSION.search(output)
    return match.group(1) if match else None


def _deno_executable(path: Path) -> Path:
    """Accept either a Deno executable path or its install directory."""
    if path.is_dir():
        executable = "deno.exe" if os.name == "nt" else "deno"
        return path / executable
    return path


def _runtime_candidates(settings: Settings, environ: Mapping[str, str]) -> list[Path]:
    """Resolve configured Deno first, otherwise PATH then common Windows installs."""
    configured = settings.deno_path.strip()
    if configured:
        return [_deno_executable(Path(os.path.expandvars(configured)).expanduser())]

    candidates: list[Path] = []
    found_on_path = shutil.which("deno", path=environ.get("PATH"))
    if found_on_path:
        candidates.append(Path(found_on_path))

    user_profile = Path(environ.get("USERPROFILE") or Path.home())
    candidates.extend(
        [
            user_profile / ".deno" / "bin" / "deno.exe",
            user_profile / ".deno" / "bin" / "deno",
        ]
    )
    local_app_data = Path(environ.get("LOCALAPPDATA") or user_profile / "AppData" / "Local")
    winget_root = local_app_data / "Microsoft" / "WinGet"
    candidates.extend(
        [
            winget_root / "Links" / "deno.exe",
            winget_root / "Links" / "deno",
        ]
    )
    packages = winget_root / "Packages"
    if packages.is_dir():
        for package in sorted(packages.glob("DenoLand.Deno_*")):
            candidates.extend([package / "deno.exe", package / "deno"])
            candidates.extend(package.glob("*/*/deno.exe"))
    return list(dict.fromkeys(candidates))


def get_runtime_status(
    settings: Settings | None = None, *, environ: Mapping[str, str] | None = None
) -> RuntimeStatus:
    """Find Deno and parse its version, retaining every path checked."""
    configured_settings = settings or get_settings()
    runtime_environment = environ if environ is not None else os.environ
    candidates = _runtime_candidates(configured_settings, runtime_environment)
    checked: list[str] = []
    for candidate in candidates:
        path_text = str(candidate)
        checked.append(path_text)
        if not candidate.is_file():
            continue
        try:
            result = subprocess.run(
                [path_text, "--version"],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        version = parse_deno_version(f"{result.stdout}\n{result.stderr}")
        return RuntimeStatus(path_text, version, tuple(checked))
    return RuntimeStatus(None, None, tuple(checked))


def require_runtime() -> RuntimeStatus:
    """Raise a direct setup message when Deno 2.3 or newer is unavailable."""
    runtime = get_runtime_status()
    if not runtime.ready:
        checked = "; ".join(runtime.checked_paths) or "PATH and default install folders"
        if not get_settings().deno_path.strip():
            checked = f"PATH lookup (deno); {checked}"
        if runtime.deno_path:
            detected = runtime.deno_version or "version could not be parsed"
            reason = f"Found Deno {detected} at {runtime.deno_path}"
        else:
            reason = "Deno was not found"
        raise SourceError(
            f"{reason}. YouTube downloads need Deno 2.3 or newer. Checked: {checked}",
            f"DENO_PATH is {'set' if get_settings().deno_path.strip() else 'empty'}; "
            f"version={runtime.deno_version!r}; executable={runtime.deno_path!r}; "
            f"checked_paths={runtime.checked_paths!r}",
        )
    return runtime


def log_startup_status() -> None:
    """Log only runtime readiness; never log cookie or request information."""
    try:
        runtime = require_runtime()
    except SourceError as exc:
        logger.warning("YouTube source unavailable: %s", exc.message)
    else:
        logger.info(
            "YouTube source ready (yt-dlp %s, Deno %s)",
            yt_dlp.version.__version__,
            runtime.deno_version,
        )


def validate_youtube_url(url: str) -> tuple[str, str]:
    """Validate a permitted YouTube link and discard playlist parameters."""
    try:
        parsed = urlsplit(url.strip())
    except ValueError as exc:
        raise SourceError("Paste a valid YouTube video link.", str(exc)) from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or host not in _ALLOWED_HOSTS:
        raise SourceError(
            "Only youtube.com and youtu.be video links are allowed.", "Host rejected."
        )
    if parsed.username or parsed.password or parsed.port:
        raise SourceError(
            "Paste a standard YouTube video link.", "Credentials or custom port rejected."
        )

    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/", maxsplit=1)[0]
    else:
        query = parse_qs(parsed.query)
        video_id = (query.get("v") or [""])[0]
        if not video_id:
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) >= 2 and parts[0] in {"shorts", "live", "embed"}:
                video_id = parts[1]
    if not _VIDEO_ID.fullmatch(video_id):
        raise SourceError("Paste a YouTube link to one video.", "Could not read a video ID.")
    clean_url = urlunsplit(("https", "www.youtube.com", "/watch", urlencode({"v": video_id}), ""))
    return video_id, clean_url


def map_youtube_error(error: BaseException) -> SourceError:
    """Convert yt-dlp and network errors into short private-tool messages."""
    detail = str(error).strip() or type(error).__name__
    normalized = detail.lower()
    if any(term in normalized for term in _BOT_TERMS):
        message = (
            "YouTube asked for sign-in confirmation. Setting YT_COOKIES_FROM_BROWSER may help."
        )
    elif "403" in normalized or "forbidden" in normalized:
        message = "YouTube refused this download (403). Update yt-dlp and try again."
    elif "age" in normalized and any(
        term in normalized for term in ("confirm", "restricted", "login")
    ):
        message = "This video is age-restricted and cannot be downloaded without access."
    elif any(term in normalized for term in ("geo", "country", "region")):
        message = "This video is not available in your region."
    elif any(term in normalized for term in ("private", "video unavailable", "removed")):
        message = "This video is private, removed, or unavailable."
    elif any(term in normalized for term in ("deno", "javascript runtime", "js runtime")):
        message = "YouTube needs Deno. Install it with: winget install DenoLand.Deno."
    elif isinstance(error, (TimeoutError, ConnectionError, OSError)) or any(
        term in normalized for term in ("unable to connect", "connection reset", "network")
    ):
        message = "Network error while contacting YouTube. Check your connection and retry."
    else:
        message = "YouTube could not provide this video. Check the link and try again."
    logger.warning("YouTube source failed: %s", detail)
    return SourceError(message, detail)


class YouTubeVideoSource:
    """Download one checked YouTube video into a settings-keyed local cache."""

    def __init__(
        self,
        url: str,
        *,
        work_dir: Path | None = None,
        ydl_factory: Callable[[dict[str, Any]], Any] = yt_dlp.YoutubeDL,
        progress: ProgressCallback | None = None,
        cancel_event: Event | None = None,
    ) -> None:
        self.video_id, self.url = validate_youtube_url(url)
        self.settings = get_settings()
        self.work_dir = work_dir or self.settings.work_path / "youtube"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.ydl_factory = ydl_factory
        self.progress = progress
        self.cancel_event = cancel_event or Event()
        self._started = 0.0

    def _options(self, *, download: bool, output: Path | None = None) -> dict[str, Any]:
        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": not download,
            "socket_timeout": min(self.settings.yt_download_timeout_seconds, 30),
            "retries": 2,
            "extractor_retries": 1,
        }
        runtime = get_runtime_status()
        if runtime.deno_path:
            options["js_runtimes"] = {"deno": {"path": runtime.deno_path}}
        if download:
            max_height = self.settings.yt_max_height
            options.update(
                {
                    "format": (
                        f"bestvideo[height<={max_height}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                        f"best[height<={max_height}][vcodec^=avc1][acodec^=mp4a]/"
                        f"bestvideo[height<={max_height}]+bestaudio/best[height<={max_height}]"
                    ),
                    "merge_output_format": "mp4",
                    "outtmpl": str(output.with_suffix(".%(ext)s")),
                    "overwrites": False,
                    "progress_hooks": [self._progress_hook],
                }
            )
            browser = self.settings.yt_cookies_from_browser.strip().lower()
            if browser:
                if browser not in {
                    "brave",
                    "chrome",
                    "chromium",
                    "edge",
                    "firefox",
                    "opera",
                    "safari",
                    "vivaldi",
                }:
                    raise SourceError("YT_COOKIES_FROM_BROWSER must name a supported browser.")
                options["cookiesfrombrowser"] = (browser,)
        return options

    def _progress_hook(self, data: dict[str, Any]) -> None:
        if self.cancel_event.is_set():
            raise SourceError("Download cancelled.", "Cancellation requested by user.")
        if (
            self._started
            and time.monotonic() - self._started > self.settings.yt_download_timeout_seconds
        ):
            raise SourceError(
                "Download timed out. Try again.", "YouTube total download timeout reached."
            )
        total = data.get("total_bytes") or data.get("total_bytes_estimate")
        downloaded = data.get("downloaded_bytes", 0)
        percent = min(100.0, downloaded * 100 / total) if total else 0.0
        if self.progress:
            self.progress(percent, "Downloading video", data.get("speed"), data.get("eta"))

    def preview(self) -> YoutubePreview:
        """Fetch metadata without downloading, then mark live/too-long warnings."""
        require_runtime()
        try:
            with self.ydl_factory(self._options(download=False)) as ydl:
                info = ydl.extract_info(self.url, download=False)
        except SourceError:
            raise
        except Exception as exc:
            raise map_youtube_error(exc) from exc
        if not isinstance(info, dict):
            raise SourceError(
                "YouTube returned incomplete video information.", "Metadata was empty."
            )
        duration = info.get("duration")
        is_live = bool(info.get("is_live") or info.get("live_status") in {"is_live", "is_upcoming"})
        warning = "Live streams cannot be processed." if is_live else None
        if (
            not is_live
            and duration is not None
            and float(duration) > self.settings.yt_max_duration_min * 60
        ):
            warning = (
                f"This video is longer than the {self.settings.yt_max_duration_min}-minute limit."
            )
        return YoutubePreview(
            video_id=self.video_id,
            url=self.url,
            title=str(info.get("title") or "YouTube video"),
            channel=str(info.get("channel") or info.get("uploader") or ""),
            duration_seconds=float(duration) if duration is not None else None,
            thumbnail=str(info["thumbnail"]) if info.get("thumbnail") else None,
            is_live=is_live,
            warning=warning,
        )

    def prepare(self) -> SourceResult:
        """Preflight and download one video, reusing a compatible cache entry."""
        runtime = require_runtime()
        preview = self.preview()
        if preview.is_live:
            raise SourceError("Live streams cannot be processed.", "Metadata marked is_live.")
        if (
            preview.duration_seconds
            and preview.duration_seconds > self.settings.yt_max_duration_min * 60
        ):
            raise SourceError(
                f"This video is longer than the {self.settings.yt_max_duration_min}-minute limit.",
                f"Duration was {preview.duration_seconds} seconds.",
            )
        cache_key = hashlib.sha256(
            f"{self.video_id}:{self.settings.yt_max_height}:h264-aac-mp4-v1".encode()
        ).hexdigest()[:24]
        cached_path = self.work_dir / f"{cache_key}.mp4"
        if cached_path.is_file() and _is_compatible(cached_path):
            return self._result(cached_path, preview)
        partial_path = self.work_dir / f".{cache_key}.partial.mp4"
        self._started = time.monotonic()
        try:
            with self.ydl_factory(self._options(download=True, output=partial_path)) as ydl:
                ydl.download([self.url])
            if self.cancel_event.is_set():
                raise SourceError("Download cancelled.", "Cancellation requested by user.")
            produced = next(self.work_dir.glob(f".{cache_key}.partial.*"), None)
            if produced is None:
                produced = partial_path
            if not produced.is_file():
                raise SourceError(
                    "YouTube did not produce a video file.", "Expected MP4 is missing."
                )
            if not _is_compatible(produced):
                _reencode_mp4(produced, cached_path)
                produced.unlink(missing_ok=True)
            else:
                produced.replace(cached_path)
            if not _is_compatible(cached_path):
                cached_path.unlink(missing_ok=True)
                raise SourceError(
                    "Downloaded video could not be prepared for processing.",
                    "ffprobe compatibility check failed.",
                )
        except SourceError:
            raise
        except Exception as exc:
            raise map_youtube_error(exc) from exc
        finally:
            for stale in self.work_dir.glob(f".{cache_key}.*"):
                stale.unlink(missing_ok=True)
        if self.progress:
            self.progress(100.0, f"Downloaded with Deno {runtime.deno_version}", None, None)
        return self._result(cached_path, preview)

    def _result(self, path: Path, preview: YoutubePreview) -> SourceResult:
        return SourceResult(
            path=path,
            metadata=SourceMetadata(
                source_type="youtube",
                title=preview.title,
                channel=preview.channel,
                duration_seconds=preview.duration_seconds,
                thumbnail=preview.thumbnail,
                video_id=self.video_id,
            ),
        )


def _probe_media(path: Path) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise SourceError(
            "FFprobe is required to check the downloaded video.", "ffprobe was not found on PATH."
        )
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def _is_compatible(path: Path) -> bool:
    try:
        probe = _probe_media(path)
    except (OSError, subprocess.SubprocessError, ValueError, SourceError):
        return False
    streams = probe.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
    return (
        probe.get("format", {}).get("format_name", "").split(",")[0] == "mov"
        and video.get("codec_name") == "h264"
        and audio.get("codec_name") == "aac"
    )


def _reencode_mp4(source: Path, destination: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SourceError(
            "FFmpeg is required to prepare this video.", "ffmpeg was not found on PATH."
        )
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(source),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=get_settings().ffmpeg_timeout_seconds,
    )


def _update_packages() -> int:
    """Upgrade the lockfile and install yt-dlp plus its YouTube EJS extra."""
    lock_result = subprocess.run(["uv", "lock", "--upgrade-package", "yt-dlp"], check=False)
    if lock_result.returncode != 0:
        return lock_result.returncode
    sync_result = subprocess.run(["uv", "sync"], check=False)
    if sync_result.returncode == 0:
        print(f"yt-dlp {importlib.metadata.version('yt-dlp')}")
    return sync_result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="YouTube source maintenance")
    parser.add_argument("--update", action="store_true", help="Upgrade yt-dlp and YouTube EJS")
    args = parser.parse_args()
    if args.update:
        return _update_packages()
    print(f"yt-dlp {yt_dlp.version.__version__}")
    status = get_runtime_status()
    print(f"Deno {status.deno_version or 'not found'}")
    print(f"Max height {get_settings().yt_max_height}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
