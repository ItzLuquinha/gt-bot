"""Validation and message-text rules for GT Bot announcements (no Discord dependency)."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

BANNER_PATH = Path(__file__).resolve().parent / "assets" / "gt_bot-announcement-banner-white.webp"
BANNER_FILENAME = "gt_bot-announcement-banner-white.webp"
GT_BOT_ACCENT = 0xFFFFFF
MAX_TITLE = 100
MAX_BODY = 3000
MAX_IMAGE_BYTES = 7 * 1024 * 1024
EXTENSIONS = {".png": "png", ".jpg": "jpg", ".jpeg": "jpg", ".webp": "webp", ".gif": "gif"}


class AnnouncementInputError(ValueError):
    """Short user-visible error for a rejected announcement field."""


def clean_title(value: str) -> str:
    value = " ".join(value.split()).strip()
    if not value:
        raise AnnouncementInputError("✕ Title required.")
    if len(value) > MAX_TITLE:
        raise AnnouncementInputError(f"✕ Title too long (max {MAX_TITLE} characters).")
    return value


def clean_body(value: str) -> str:
    value = value.strip()
    if not value:
        raise AnnouncementInputError("✕ Message required.")
    if len(value) > MAX_BODY:
        raise AnnouncementInputError(f"✕ Message too long (max {MAX_BODY} characters).")
    return value


def clean_image_url(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    value = value.strip()
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
    except ValueError:
        raise AnnouncementInputError("✕ Invalid image URL.") from None
    if (len(value) > 2000 or parsed.scheme != "https" or not host
            or parsed.username is not None or parsed.password is not None
            or any(ord(ch) < 32 for ch in value) or " " in value):
        raise AnnouncementInputError("✕ Image URL must be a valid HTTPS link.")
    return value


def validate_attachment(filename: str, content_type: str | None, size: int) -> str:
    """Return safe extension for a Discord attachment; reject non-images and huge files."""
    ext = Path(filename).suffix.lower()
    if ext not in EXTENSIONS or not content_type or not content_type.lower().startswith("image/"):
        raise AnnouncementInputError("✕ Attach a PNG, JPG, WEBP, or GIF image.")
    if size <= 0 or size > MAX_IMAGE_BYTES:
        raise AnnouncementInputError("✕ Image must be under 7 MB.")
    return EXTENSIONS[ext]
