"""Merging several images into ONE real PDF document (organize page).

Each image becomes exactly one page, in the order chosen by the user. Options:

 * page size: "auto" (page = image size at 72 dpi, 1 px = 1 pt) or a fixed
   format (A4, Letter) on which every image is scaled to fit;
 * orientation: "auto" (portrait page for portrait images, landscape
   otherwise), or forced portrait / landscape for fixed formats;
 * margins: none / small (24 pt) / medium (48 pt) / large (72 pt) — the image
   is centered inside the printable area, without distortion;
 * quality: JPEG sources are always embedded untouched; other formats are
   re-encoded to JPEG at the requested quality (100 = lossless, everything is
   embedded as-is). A re-encode is always reported through a warning.

Nothing is discarded silently: a unreadable image fails the job with a
translated error instead of producing a hole in the document.
"""
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

from app.core.config import get_settings
from app.core.errors import AppError

PAGE_SIZES_PT = {"a4": (595.28, 841.89), "letter": (612.0, 792.0)}
MARGINS_PT = {"none": 0.0, "small": 24.0, "medium": 48.0, "large": 72.0}


def _pixel_size(src: Path) -> tuple[int, int]:
    """Displayed pixel size of the image (EXIF rotation applied), with guards."""
    Image.MAX_IMAGE_PIXELS = get_settings().max_image_pixels
    try:
        with Image.open(src) as img:
            transposed = ImageOps.exif_transpose(img)
            return transposed.size
    except Image.DecompressionBombError:
        raise AppError("image_too_large", 413)
    except Exception as exc:
        raise AppError("invalid_image", 422) from exc


def _payload_for(src: Path, fmt: str, quality: int, warns: list[str]) -> bytes:
    """Bytes to embed: JPEG (and every format at quality 100) goes in untouched;
    the other formats are flattened on white and re-encoded to JPEG at the
    requested quality. Every re-encode is announced with a warning."""
    raw = src.read_bytes()
    if fmt == "jpg" or quality >= 100:
        return raw
    try:
        with Image.open(src) as img:
            img.load()
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                flattened = Image.new("RGB", img.size, (255, 255, 255))
                rgba = img.convert("RGBA")
                flattened.paste(rgba, mask=rgba.split()[-1])
            else:
                flattened = img.convert("RGB")
            buffer = BytesIO()
            flattened.save(buffer, format="JPEG", quality=int(quality), optimize=True)
    except AppError:
        raise
    except Exception as exc:
        raise AppError("invalid_image", 422) from exc
    warns.append("images_reencoded")
    return buffer.getvalue()


def merge_images(job, metas: list[dict], page_size: str = "auto", orientation: str = "auto",
                 margin: str = "none", quality: int = 92):
    """Merge image files into ONE PDF (never a ZIP): one page per image."""
    import pymupdf

    from app.core.formats import MIME
    from app.utils import storage

    if page_size not in ("auto", *PAGE_SIZES_PT):
        raise AppError("invalid_request", 422)
    if margin not in MARGINS_PT or orientation not in ("auto", "portrait", "landscape"):
        raise AppError("invalid_request", 422)
    quality = min(max(int(quality), 1), 100)

    warns: list[str] = []
    total_size = sum(int(m["size"]) for m in metas)
    out_dir = storage.dir_for(job.id, create=True)
    out = out_dir / "images-merged.pdf"
    margin_pt = MARGINS_PT[margin]
    result_doc = pymupdf.open()
    images_info: list[dict] = []
    try:
        for index, meta in enumerate(metas, 1):
            src = storage.source_path(meta)
            px_w, px_h = _pixel_size(src)
            payload = _payload_for(src, meta["format"], quality, warns)
            if page_size == "auto":
                # the page follows the image exactly; margins pad around a 1:1 image
                page_w, page_h = px_w + 2 * margin_pt, px_h + 2 * margin_pt
                rect = pymupdf.Rect(margin_pt, margin_pt, margin_pt + px_w, margin_pt + px_h)
            else:
                base_w, base_h = PAGE_SIZES_PT[page_size]
                if orientation == "portrait":
                    portrait = True
                elif orientation == "landscape":
                    portrait = False
                else:  # auto: the page turns with the image
                    portrait = px_h >= px_w
                page_w, page_h = (base_w, base_h) if portrait else (base_h, base_w)
                avail_w, avail_h = page_w - 2 * margin_pt, page_h - 2 * margin_pt
                if avail_w <= 0 or avail_h <= 0:
                    raise AppError("image_margin_too_large", 422)
                scale = min(avail_w / px_w, avail_h / px_h)
                draw_w, draw_h = px_w * scale, px_h * scale
                x0, y0 = (page_w - draw_w) / 2, (page_h - draw_h) / 2
                rect = pymupdf.Rect(x0, y0, x0 + draw_w, y0 + draw_h)
            page = result_doc.new_page(width=page_w, height=page_h)
            page.insert_image(rect, stream=payload)
            images_info.append({"filename": meta["original_name"], "format": meta["format"],
                                "pixels": [px_w, px_h], "page": [round(page_w), round(page_h)]})
            job.set_progress(0.9 * index / len(metas))
        if len(result_doc) > get_settings().max_pdf_pages:
            raise AppError("too_many_pages", 422, max=get_settings().max_pdf_pages)
        result_doc.save(str(out), garbage=3, deflate=True)
    finally:
        result_doc.close()
    size = out.stat().st_size
    result = {"kind": "document", "compressible": True, "warnings": list(dict.fromkeys(warns)),
              "filename": "images-merged.pdf", "original_name": "images-merged.pdf", "format": "pdf",
              "mime": MIME["pdf"], "size": size, "original_size": total_size,
              "saved_bytes": total_size - size,
              "saved_percent": round((total_size - size) / total_size * 100, 1) if total_size else 0.0,
              "previewable": True,
              "details": {"files": len(metas), "pages": len(metas), "images": images_info,
                          "page_size": page_size, "orientation": orientation,
                          "margin": margin, "quality": quality}}
    return out, result
