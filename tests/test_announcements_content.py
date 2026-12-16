from pathlib import Path
import pytest

from announcement_content import (
    BANNER_PATH, AnnouncementInputError, MAX_IMAGE_BYTES,
    clean_body, clean_image_url, clean_title, validate_attachment,
)


def test_announcement_banner_is_webp():
    assert BANNER_PATH.is_file()
    assert BANNER_PATH.read_bytes().startswith(b"RIFF") and BANNER_PATH.read_bytes()[8:12] == b"WEBP"


@pytest.mark.parametrize("input_value,expected", [
    ("  SERVER   NEWS  ", "SERVER NEWS"),
    ("A title", "A title"),
    ("Title\nTwo", "Title Two"),
])
def test_title_normalizes_whitespace(input_value, expected):
    assert clean_title(input_value) == expected


@pytest.mark.parametrize("bad", ["", "  ", "a" * 101])
def test_title_required_and_bounded(bad):
    with pytest.raises(AnnouncementInputError):
        clean_title(bad)


def test_body_preserves_discord_markdown():
    assert clean_body("\n **Hello**\n<@123456789012345678>  ") == "**Hello**\n<@123456789012345678>"


@pytest.mark.parametrize("bad", ["", "  ", "z" * 3001])
def test_body_required_and_bounded(bad):
    with pytest.raises(AnnouncementInputError):
        clean_body(bad)


@pytest.mark.parametrize("good", ["https://example.org/a.png", "https://cdn.example.org/funny.webp?x=3"])
def test_https_image_url(good):
    assert clean_image_url(good) == good


@pytest.mark.parametrize("bad", ["http://example.org/i.png", "file:///secret", "javascript:alert(1)",
                                "https://user:pass@example.org/x.png", "https://", "https://example.org/a b.png"])
def test_bad_image_urls_rejected(bad):
    with pytest.raises(AnnouncementInputError):
        clean_image_url(bad)


def test_blank_image_url_optional():
    assert clean_image_url("") is None
    assert clean_image_url("    ") is None
    assert clean_image_url(None) is None


@pytest.mark.parametrize("name,mime", [
    ("image.png", "image/png"), ("banner.JPEG", "image/jpeg"),
    ("image.gif", "image/gif"), ("picture.webp", "image/webp"),
])
def test_image_types(name, mime):
    assert validate_attachment(name, mime, MAX_IMAGE_BYTES) in {"png", "jpg", "gif", "webp"}


@pytest.mark.parametrize("name,mime,size", [
    ("payload.exe", "application/octet-stream", 100),
    ("nope.png", "application/zip", 100),
    ("big.webp", "image/webp", MAX_IMAGE_BYTES + 1),
    ("empty.png", "image/png", 0),
])
def test_invalid_image_attachment(name, mime, size):
    with pytest.raises(AnnouncementInputError):
        validate_attachment(name, mime, size)
