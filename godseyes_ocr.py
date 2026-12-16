"""Tesseract-backed OCR: strictly local, bounded, no cloud and no remote APIs."""
from __future__ import annotations

import io
import shutil
import subprocess

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES=4_000_000
MAX_IMAGE_PIXELS=10_000_000


def available() -> bool:
    return bool(shutil.which('tesseract'))


def extract_text(data: bytes) -> str:
    """Scan one PNG/JPG/WebP image with locally installed Tesseract, if present.

    Always returns empty text when OCR cannot safely run. Caller should display
    'OCR unavailable' instead of pretending the attachment was scanned.
    """
    if not available() or not data or len(data)>MAX_IMAGE_BYTES:
        return ''
    Image.MAX_IMAGE_PIXELS=MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as img:
            width,height=img.size
            if width*height>MAX_IMAGE_PIXELS or min(width,height)<8:
                return ''
            image=ImageOps.grayscale(img.convert('RGB'))
            output=io.BytesIO()
            image.save(output,'PNG')
        result=subprocess.run(['tesseract','stdin','stdout','-l','eng','--psm','6'],
                              input=output.getvalue(),stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,timeout=6,check=False)
        if result.returncode:
            return ''
        return result.stdout.decode('utf-8','replace')[:4000]
    except (OSError, ValueError, UnidentifiedImageError, subprocess.TimeoutExpired):
        return ''
