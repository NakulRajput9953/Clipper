"""Contract tests for local video sources and YouTube runtime detection."""

from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from backend.app.config import Settings, get_settings
from backend.app.sources import youtube
from backend.app.sources.upload import UploadVideoSource
from backend.app.sources.youtube import (
    RuntimeStatus,
    SourceError,
    YouTubeVideoSource,
    map_youtube_error,
    require_runtime,
    validate_youtube_url,
)


def test_upload_source_returns_local_path_and_metadata(tmp_path: Path) -> None:
    video_path = tmp_path / "input.mp4"
    video_path.write_bytes(b"video")

    result = UploadVideoSource(video_path, "sample.mp4").prepare()

    assert result.path == video_path
    assert result.metadata.source_type == "upload"
    assert result.metadata.title == "sample.mp4"


def test_upload_source_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Uploaded video does not exist"):
        UploadVideoSource(tmp_path / "missing.mp4").prepare()


def test_youtube_runtime_error_shows_checked_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "backend.app.sources.youtube.get_runtime_status",
        lambda: RuntimeStatus(None, None, (r"C:\custom\deno.exe",)),
    )

    with pytest.raises(SourceError) as error:
        require_runtime()
    assert "Checked:" in str(error.value)
    assert r"C:\custom\deno.exe" in str(error.value)


def test_unsupported_deno_error_shows_detected_version_and_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        youtube,
        "get_runtime_status",
        lambda: RuntimeStatus(r"C:\old-deno\deno.exe", "2.2.0", (r"C:\old-deno\deno.exe",)),
    )

    with pytest.raises(SourceError, match=r"Found Deno 2\.2\.0 at C:\\old-deno\\deno\.exe"):
        require_runtime()


def test_parse_deno_version_ignores_channel_text_and_extra_lines() -> None:
    output = "deno 2.3.1 (stable, release, x86_64-pc-windows-msvc)\nv8 13.7.152.6\ntypescript 5.7.3"

    assert youtube.parse_deno_version(output) == "2.3.1"


def test_deno_path_override_is_checked_and_used_by_ytdlp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    executable = tmp_path / "custom-deno.exe"
    executable.write_bytes(b"fake executable")
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(
            stdout="deno 2.6.1 (stable, release, x86_64-pc-windows-msvc)\nv8 14.0\n",
            stderr="",
        )

    monkeypatch.setattr(youtube.subprocess, "run", fake_run)
    runtime = youtube.get_runtime_status(Settings(deno_path=str(executable)), environ={"PATH": ""})
    source = YouTubeVideoSource("https://youtu.be/abcdefghijk", work_dir=tmp_path)
    monkeypatch.setattr(youtube, "get_runtime_status", lambda: runtime)

    options = source._options(download=False)

    assert runtime.deno_version == "2.6.1"
    assert runtime.checked_paths == (str(executable),)
    assert calls == [[str(executable), "--version"]]
    assert options["js_runtimes"] == {"deno": {"path": str(executable)}}


def test_deno_lookup_checks_default_user_install_after_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    user_profile = tmp_path / "nakul"
    executable = user_profile / ".deno" / "bin" / "deno.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"fake executable")

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        assert command == [str(executable), "--version"]
        return SimpleNamespace(stdout="deno 2.3.0 (stable, release)\n", stderr="")

    monkeypatch.setattr(youtube.subprocess, "run", fake_run)
    status = youtube.get_runtime_status(
        Settings(deno_path=""),
        environ={
            "PATH": "",
            "USERPROFILE": str(user_profile),
            "LOCALAPPDATA": str(tmp_path / "local"),
        },
    )

    assert status.ready
    assert status.deno_path == str(executable)
    assert str(executable) in status.checked_paths


def test_deno_lookup_checks_winget_links_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    local_app_data = tmp_path / "local"
    executable = local_app_data / "Microsoft" / "WinGet" / "Links" / "deno.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"fake executable")

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(stdout="deno 2.7.0 (stable, release)\n", stderr="")

    monkeypatch.setattr(youtube.subprocess, "run", fake_run)
    status = youtube.get_runtime_status(
        Settings(deno_path=""),
        environ={
            "PATH": "",
            "USERPROFILE": str(tmp_path / "user"),
            "LOCALAPPDATA": str(local_app_data),
        },
    )

    assert status.deno_path == str(executable)
    assert status.deno_version == "2.7.0"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.youtube.com/watch?v=abcdefghijk&list=playlist&index=2", "abcdefghijk"),
        ("https://youtu.be/abcdefghijk?t=10", "abcdefghijk"),
        ("https://m.youtube.com/shorts/abcdefghijk?feature=share", "abcdefghijk"),
    ],
)
def test_youtube_url_validation_strips_playlist_and_tracking(url: str, expected: str) -> None:
    video_id, clean = validate_youtube_url(url)

    assert video_id == expected
    assert clean == f"https://www.youtube.com/watch?v={expected}"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/watch?v=abcdefghijk",
        "https://youtube.com.evil.test/watch?v=abcdefghijk",
        "https://youtube.com@evil.test/watch?v=abcdefghijk",
        "ftp://youtube.com/watch?v=abcdefghijk",
        "https://www.youtube.com/playlist?list=abcdefghijk",
    ],
)
def test_youtube_url_validation_rejects_non_video_or_host(url: str) -> None:
    with pytest.raises(SourceError):
        validate_youtube_url(url)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Sign in to confirm you're not a bot", "YT_COOKIES_FROM_BROWSER may help"),
        ("HTTP Error 403: Forbidden", "403"),
        ("This video is private", "private, removed, or unavailable"),
        ("This video is not available in your country", "not available in your region"),
        ("Unable to connect", "Network error"),
        ("age restricted; please login", "age-restricted"),
    ],
)
def test_youtube_errors_map_to_simple_messages(message: str, expected: str) -> None:
    assert expected in map_youtube_error(RuntimeError(message)).message


class FakeYDL:
    """Small yt-dlp stand-in for deterministic metadata/download tests."""

    def __init__(self, options: dict[str, object], info: dict[str, object]) -> None:
        self.options = options
        self.info = info
        self.download_calls = 0

    def __enter__(self) -> "FakeYDL":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def extract_info(self, url: str, download: bool = False) -> dict[str, object]:
        return self.info

    def download(self, urls: list[str]) -> int:
        self.download_calls += 1
        template = str(self.options["outtmpl"])
        Path(template.replace("%(ext)s", "mp4")).write_bytes(b"fake mp4")
        return 0


def test_youtube_preview_flags_duration_and_live(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(youtube, "require_runtime", lambda: RuntimeStatus("deno", "2.6.0"))
    metadata = {"title": "Long stream", "duration": 7201, "is_live": True}

    def factory(options: dict[str, object]) -> FakeYDL:
        return FakeYDL(options, metadata)

    source = YouTubeVideoSource(
        "https://youtu.be/abcdefghijk", work_dir=tmp_path, ydl_factory=factory
    )

    preview = source.preview()

    assert preview.is_live is True
    assert "Live streams" in (preview.warning or "")
    with pytest.raises(SourceError, match="Live streams"):
        source.prepare()


def test_youtube_preview_warns_when_duration_limit_is_exceeded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(youtube, "require_runtime", lambda: RuntimeStatus("deno", "2.6.0"))

    def factory(options: dict[str, object]) -> FakeYDL:
        return FakeYDL(options, {"title": "Long video", "duration": 7201})

    source = YouTubeVideoSource(
        "https://youtu.be/abcdefghijk", work_dir=tmp_path, ydl_factory=factory
    )

    assert "120-minute limit" in (source.preview().warning or "")
    with pytest.raises(SourceError, match="120-minute limit"):
        source.prepare()


def test_youtube_cache_reuses_compatible_video(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(youtube, "require_runtime", lambda: RuntimeStatus("deno", "2.6.0"))
    monkeypatch.setattr(youtube, "_is_compatible", lambda path: path.is_file())
    ydl_instances: list[FakeYDL] = []

    def factory(options: dict[str, object]) -> FakeYDL:
        client = FakeYDL(options, {"title": "Sample", "duration": 12})
        ydl_instances.append(client)
        return client

    source = YouTubeVideoSource(
        "https://youtu.be/abcdefghijk", work_dir=tmp_path, ydl_factory=factory
    )
    first = source.prepare()
    second = source.prepare()

    assert first.path == second.path
    assert first.metadata.video_id == "abcdefghijk"
    assert sum(client.download_calls for client in ydl_instances) == 1


def test_youtube_cancel_cleans_partial_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(youtube, "require_runtime", lambda: RuntimeStatus("deno", "2.6.0"))
    cancel = Event()

    class CancellingYDL(FakeYDL):
        def download(self, urls: list[str]) -> int:
            template = str(self.options["outtmpl"]).replace("%(ext)s", "mp4")
            Path(template).write_bytes(b"partial")
            self.options["progress_hooks"][0]({"downloaded_bytes": 1, "total_bytes": 2})
            return 0

    def cancel_progress(*args: object) -> None:
        cancel.set()

    # The event is set before the progress hook is checked, like a UI cancellation race.
    cancel.set()
    source = YouTubeVideoSource(
        "https://youtu.be/abcdefghijk",
        work_dir=tmp_path,
        ydl_factory=lambda options: CancellingYDL(options, {"title": "Sample", "duration": 12}),
        cancel_event=cancel,
        progress=cancel_progress,
    )

    with pytest.raises(SourceError, match="cancelled"):
        source.prepare()
    assert not list(tmp_path.glob(".*.partial.*"))


@pytest.mark.skipif(
    not get_settings().yt_test_url.strip() or not youtube.get_runtime_status().ready,
    reason="YT_TEST_URL is unset or Deno is not discoverable by the app process",
)
def test_youtube_optional_live_source() -> None:
    result = YouTubeVideoSource(get_settings().yt_test_url).prepare()

    assert result.path.is_file()
    assert result.metadata.video_id
