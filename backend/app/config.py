"""Application configuration using Pydantic Settings."""

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central settings loaded from environment variables and .env file."""

    app_name: str = "Clipper"
    app_version: str = "0.1.0"
    # Gemini LLM configuration
    gemini_api_key: str = ""
    gemini_model: str = ""
    gemini_fallback_models: str = ""

    # Server & Networking
    host: str = "127.0.0.1"
    port: int = 8000
    app_password: str = ""
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # Faster-Whisper Settings (CPU int8 default for non-GPU machines)
    whisper_model: str = Field(
        default="small",
        validation_alias=AliasChoices("whisper_model", "whisper_model_size"),
        description="Whisper model size ('tiny', 'base', 'small', 'medium', 'turbo')",
    )
    whisper_language: str | None = Field(
        default="auto",
        description="Optional language override code ('en', 'es', etc.). None for auto-detection.",
    )
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_vad_threshold: float = Field(default=0.35, ge=0.0, le=1.0)
    whisper_vad_min_silence_ms: int = Field(default=2000, ge=0)
    whisper_vad_speech_pad_ms: int = Field(default=400, ge=0)

    # Upload and clip settings
    max_upload_size_mb: int = 2048
    clip_padding_seconds: float = 0.2
    ffmpeg_timeout_seconds: int = 1800
    yt_max_height: int = Field(default=1080, ge=144, le=4320)
    yt_max_duration_min: int = Field(default=120, ge=1, le=1440)
    yt_cookies_from_browser: str = ""
    yt_download_timeout_seconds: int = Field(default=1800, ge=30, le=86400)
    yt_test_url: str = ""
    deno_path: str = ""
    source_retention_days: int = Field(default=7, ge=1, le=3650)
    low_disk_space_gb: float = Field(default=10, gt=0)
    vertical_fit_mode: str = "fill"
    face_sample_fps: float = 3.0
    face_score_threshold: float = 0.65
    face_dead_zone: float = 0.035
    face_max_pan_per_second: float = 420.0
    face_zoom_fraction: float = 0.92
    face_vertical_position: float = 0.38
    layout_sample_fps: float = 1.5
    layout_corner_sample_fps: float = 3.0
    layout_analysis_width: int = 256
    layout_large_face_area_threshold: float = 0.08
    layout_min_large_face_sample_fraction: float = 0.5
    layout_screen_static_motion_threshold: float = 0.012
    layout_screen_text_edge_threshold: float = 0.18
    layout_edge_low_threshold: int = 80
    layout_edge_high_threshold: int = 160
    layout_facecam_min_area_fraction: float = 0.0008
    layout_facecam_max_area_fraction: float = 0.04
    layout_facecam_stability_radius: float = 0.035
    layout_facecam_corner_fraction: float = 0.35
    layout_facecam_min_sample_fraction: float = 0.55
    layout_facecam_upscale: int = 3
    layout_facecam_crop_fraction: float = 0.35
    layout_default_facecam_x: float = 0.04
    layout_default_facecam_y: float = 0.55
    layout_default_facecam_w: float = 0.32
    layout_default_facecam_h: float = 0.4
    layout_facecam_crop_scale: float = 3.0
    layout_main_min_width_fraction: float = 0.35

    # Storage paths
    storage_dir: Path = Path("storage")

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def uploads_path(self) -> Path:
        """Path to user uploaded raw videos."""
        path = self.storage_dir / "uploads"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def work_path(self) -> Path:
        """Path for temporary processing files."""
        path = self.storage_dir / "work"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def outputs_path(self) -> Path:
        """Path for completed 9:16 clips ready for download."""
        path = self.storage_dir / "outputs"
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    """Singleton getter for application settings."""
    return Settings()
