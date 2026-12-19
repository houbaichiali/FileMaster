"""Application configuration, driven by environment variables (prefix FILEMASTER_)."""
import tempfile
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FILEMASTER_", env_file=".env", extra="ignore")

    max_queued_jobs: int = Field(16, ge=1, le=256)
    work_dir: str = ""
    file_ttl_minutes: int = Field(60, ge=1)
    cleanup_interval_s: int = Field(300, ge=5)
    ffmpeg_timeout_s: int = Field(900, ge=5)
    max_workers: int = Field(2, ge=1, le=16)
    max_image_pixels: int = 100_000_000
    ocr_langs: str = "fra+eng+ara"  # intersected with the Tesseract languages actually installed
    ocr_dpi: int = Field(300, ge=100, le=600)
    ocr_max_pages: int = Field(100, ge=1)
    max_pdf_pages: int = Field(1000, ge=1, le=10000)
    max_pdf_image_pixels: int = Field(40_000_000, ge=1_000_000, le=200_000_000)
    spreadsheet_stream_mb: int = Field(8, ge=0)  # larger spreadsheets are converted in values-only streaming mode
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    soffice_path: str = "soffice"  # LibreOffice: higher-fidelity DOC/RTF/ODT handling when installed
    soffice_timeout_s: int = Field(300, ge=5)
    max_structured_mb: int = Field(512, ge=1)  # full in-memory parse guard for JSON/XML operations
    max_office_mb: int = Field(512, ge=1)  # in-memory DOM guard for DOCX/ODT document trees
    static_dir: str = ""  # optional: serve a built frontend from the API container

    @property
    def root(self) -> Path:
        return Path(self.work_dir) if self.work_dir else Path(tempfile.gettempdir()) / "filemaster"

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
