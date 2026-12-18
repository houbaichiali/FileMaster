from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Level = Literal["low", "medium", "high", "maximum"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConvertRequest(Strict):
    file_id: str = Field(min_length=32, max_length=32)
    target: str = Field(min_length=2, max_length=5)


class CompressRequest(Strict):
    file_id: str = Field(min_length=32, max_length=32)
    level: Level = "medium"
    target_size_mb: float | None = Field(None, gt=0, le=10000)
    quality: int | None = Field(None, ge=1, le=100)
    max_width: int | None = Field(None, ge=16, le=20000)
    max_height: int | None = Field(None, ge=16, le=20000)
    output_format: str | None = Field(None, max_length=5)
    bitrate_kbps: int | None = Field(None, ge=8, le=512)
    resolution: int | None = Field(None, ge=144, le=4320)
    codec: Literal["h264", "h265", "vp9"] | None = None
    video_bitrate_kbps: int | None = Field(None, ge=30, le=100000)


class CropBox(Strict):
    x: float = Field(ge=0)
    y: float = Field(ge=0)
    width: float = Field(gt=0, le=40000)
    height: float = Field(gt=0, le=40000)


class ResizeBox(Strict):
    width: int | None = Field(None, ge=1, le=20000)
    height: int | None = Field(None, ge=1, le=20000)


class ImageEditRequest(Strict):
    file_id: str = Field(min_length=32, max_length=32)
    crop: CropBox | None = None
    rotate: float = Field(0.0, ge=-360, le=360)
    flip_h: bool = False
    flip_v: bool = False
    resize: ResizeBox | None = None
    output_format: str | None = Field(None, max_length=5)
    quality: int = Field(92, ge=1, le=100)


class TrimRequest(Strict):
    file_id: str = Field(min_length=32, max_length=32)
    start: float = Field(ge=0, le=10**6)
    end: float = Field(gt=0, le=10**6)
    output_format: str | None = Field(None, max_length=5)
    precise: bool = True


class OrganizeRequest(Strict):
    action: Literal["merge", "split", "extract", "zip", "table_merge", "table_sheets", "table_sheet_files", "table_split", "table_regions"]
    file_ids: list[str] = Field(min_length=1, max_length=50)
    pages: list[int] | None = Field(None, min_length=1, max_length=1000)
    pages_per_file: int = Field(1, ge=1, le=1000)
    output_format: Literal["csv", "tsv", "xls", "xlsx", "ods"] | None = None
    has_header: bool = True
    row_ranges: list[tuple[int, int]] | None = Field(None, min_length=1, max_length=50)
    merge_axis: Literal["rows", "columns"] = "rows"
    blank_separator: bool = False
    allow_mismatched_headers: bool = False
    region_output: Literal["sheets", "files"] = "sheets"

    @model_validator(mode="after")
    def validate_table_options(self):
        if self.action.startswith("table_") and self.output_format is None:
            raise ValueError("output_format is required for spreadsheet organization")
        if self.action == "table_split" and not self.row_ranges:
            raise ValueError("row_ranges is required for table splitting")
        if self.action != "table_split" and self.row_ranges:
            raise ValueError("row_ranges is only valid for table splitting")
        if self.action != "table_merge" and (self.merge_axis != "rows" or self.blank_separator or self.allow_mismatched_headers):
            raise ValueError("merge options are only valid for table merging")
        if self.row_ranges and any(start < 1 or end < start for start, end in self.row_ranges):
            raise ValueError("invalid row range")
        return self


class SpreadsheetInspectRequest(Strict):
    file_ids: list[str] = Field(min_length=2, max_length=50)
    output_format: Literal["csv", "tsv", "xls", "xlsx", "ods"]
    has_header: bool = True


class UploadSessionRequest(Strict):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)
    upload_id: str | None = Field(None, min_length=32, max_length=32)
