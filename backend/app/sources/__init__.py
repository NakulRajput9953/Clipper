"""Input sources that prepare local video files for the unchanged pipeline."""

from backend.app.sources.models import SourceMetadata, SourceResult, VideoSource
from backend.app.sources.upload import UploadVideoSource

__all__ = ["SourceMetadata", "SourceResult", "UploadVideoSource", "VideoSource"]
