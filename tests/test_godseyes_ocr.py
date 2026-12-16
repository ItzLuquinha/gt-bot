"""OCR is fully local and handles missing Tesseract gracefully."""
from __future__ import annotations

import io
from PIL import Image, ImageDraw, ImageFont
import pytest

from godseyes_ocr import available, extract_text
from godseyes_core import detect


def test_rejects_empty_corrupt_and_large_images():
    assert extract_text(b'')==''
    assert extract_text(b'not an actual image')==''
    assert extract_text(b'x'*4_000_001)==''


@pytest.mark.skipif(not available(),reason='Tesseract not installed on test machine')
def test_image_text_is_read_locally_and_reviewed_conservatively():
    im=Image.new('RGB',(860,145),'white')
    draw=ImageDraw.Draw(im)
    try:
        font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',40)
    except OSError:
        pytest.skip('High-contrast font unavailable')
    draw.text((18,35),'YOU ARE A N1GG3R',font=font,fill='black')
    b=io.BytesIO()
    im.save(b,format='PNG')
    ocr=extract_text(b.getvalue())
    assert 'N1GG3R' in ocr.upper()
    assert detect(ocr).disposition=='review'  # bypass requires manual review
