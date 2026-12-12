"""
Unified high-speed image I/O & RAW preview extraction for PhotoRank AI v2.0.
Fixes v1 bug where passing RAW file paths to PIL.Image.open failed.
"""
from __future__ import annotations

import io
import logging
import mimetypes
import os
from datetime import datetime
from typing import Optional, Tuple

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

RAW_EXTENSIONS = {
    ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2",
}

STANDARD_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".avif", ".tiff", ".tif", ".bmp", ".heic",
}

ALLOWED_IMAGE_EXTENSIONS = STANDARD_EXTENSIONS | RAW_EXTENSIONS


def is_raw_path(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in RAW_EXTENSIONS


def validate_image_path(path: str) -> Optional[str]:
    """
    Validate that a path points to a real allowed image file.
    Returns an error string if invalid, None if OK.
    """
    if not path:
        return "Empty path"
    resolved = os.path.realpath(path)
    if not os.path.isfile(resolved):
        return f"File not found: {path}"
    ext = os.path.splitext(resolved)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return f"Not an allowed image type: {ext}"
    return None


def extract_capture_time(path: str) -> float:
    """
    Extract EXIF DateTimeOriginal timestamp (Unix seconds).
    Falls back to file mtime if EXIF is unavailable.
    """
    try:
        if not is_raw_path(path):
            with Image.open(path) as img:
                exif = img.getexif()
                if exif:
                    # 36867 = DateTimeOriginal, 306 = DateTime
                    dt_str = exif.get(36867) or exif.get(306)
                    if isinstance(dt_str, str) and dt_str.strip():
                        dt = datetime.strptime(dt_str.strip()[:19], "%Y:%m:%d %H:%M:%S")
                        return dt.timestamp()
    except Exception:
        pass

    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def load_image_from_bytes(data: bytes) -> Image.Image:
    """Load a PIL RGB Image from raw bytes with EXIF orientation applied."""
    img = Image.open(io.BytesIO(data))
    return ImageOps.exif_transpose(img).convert("RGB")


def _load_raw_preview_pil(path: str) -> Image.Image:
    """Extract embedded JPEG/bitmap preview from a RAW file via rawpy (10x+ faster than full decode)."""
    import rawpy

    with rawpy.imread(path) as raw:
        try:
            thumb = raw.extract_thumb()
            if thumb.format == rawpy.ThumbFormat.JPEG:
                img = Image.open(io.BytesIO(thumb.data))
                return ImageOps.exif_transpose(img).convert("RGB")
            if thumb.format == rawpy.ThumbFormat.BITMAP:
                return Image.fromarray(thumb.data).convert("RGB")
        except rawpy.LibRawNoThumbnailError:
            pass
        except Exception as e:
            logger.debug(f"RAW thumb extract fallback for {path}: {e}")

        rgb = raw.postprocess(half_size=True, use_camera_wb=True)
        return Image.fromarray(rgb).convert("RGB")


def load_image_fast(path: str, max_side: int = 1280) -> Image.Image:
    """
    Fast RGB image loader supporting both standard images and camera RAW files.
    Resizes down to `max_side` while preserving aspect ratio for rapid scoring/analysis.
    """
    if is_raw_path(path):
        img = _load_raw_preview_pil(path)
    else:
        with Image.open(path) as raw_img:
            img = ImageOps.exif_transpose(raw_img).convert("RGB")

    if max_side and max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return img


def load_image_fullres(path: str) -> Image.Image:
    """
    Full-resolution RGB image loader for deterministic Tier 0 retouching & high-res compositing.
    Never downscales original pixels.
    """
    if is_raw_path(path):
        import rawpy

        with rawpy.imread(path) as raw:
            rgb = raw.postprocess(use_camera_wb=True, output_bps=8)
            return Image.fromarray(rgb).convert("RGB")

    with Image.open(path) as raw_img:
        return ImageOps.exif_transpose(raw_img).convert("RGB")


def get_preview_payload(path: str, max_side: int = 1920) -> Tuple[Optional[bytes], str, bool]:
    """
    Return preview data for `/api/preview`.
    Returns (bytes_or_none, mime_type, serve_file_directly).
    For standard non-HEIC images, returns (None, mime_type, True) so FastAPI can FileResponse directly.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext not in RAW_EXTENSIONS and ext != ".heic":
        mime_type = mimetypes.guess_type(path)[0] or "image/jpeg"
        return None, mime_type, True

    if ext in RAW_EXTENSIONS:
        import rawpy

        with rawpy.imread(path) as raw:
            try:
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    return thumb.data, "image/jpeg", False
            except rawpy.LibRawNoThumbnailError:
                pass

            rgb = raw.postprocess(half_size=True, use_camera_wb=True)
            img = Image.fromarray(rgb)
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=88)
            return buf.getvalue(), "image/jpeg", False

    # Fallback for uncommon formats (e.g., HEIC if pillow-heif installed)
    img = load_image_fast(path, max_side=max_side)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue(), "image/jpeg", False
