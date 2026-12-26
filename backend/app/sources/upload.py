"""Adapter for already-local uploaded video files."""

from pathlib import Path

from backend.app.sources.models import SourceMetadata, SourceResult


class UploadVideoSource:
    """Represent a validated upload using the common source contract."""

    def __init__(self, path: Path, title: str = "") -> None:
        self.path = path
        self.title = title or path.name

    def prepare(self) -> SourceResult:
        if not self.path.is_file():
            raise FileNotFoundError(f"Uploaded video does not exist: {self.path.name}")
        return SourceResult(
            path=self.path,
            metadata=SourceMetadata(source_type="upload", title=self.title),
        )
