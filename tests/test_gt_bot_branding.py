from __future__ import annotations

import ast
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
RETIRED = tuple(bytes.fromhex(x).decode() for x in ('6b79626572','676f6c64','707572616c6973','70756c61726973'))


def test_no_retired_brand_strings():
    for path in ROOT.rglob('*'):
        if not path.is_file() or any(part in {'.git','__pycache__','.pytest_cache','.venv','venv','data'} for part in path.parts):
            continue
        assert not any(term in path.name.casefold() for term in RETIRED)
        if path.suffix in {'.py','.md','.txt','.ini','.yaml','.yml','.json'} or path.name in {'.env.example','.gitignore','.dockerignore','Dockerfile'}:
            assert not any(term in path.read_text(encoding='utf-8').casefold() for term in RETIRED), path


def test_each_panel_has_white_foreground_transparent_banner_asset():
    names = [
        "gt_bot-verify-banner-white.webp", "gt_bot-honeypot-banner-white.webp",
        "gt_bot-ticket-banner-white.webp", "gt_bot-update-banner-white.webp",
        "gt_bot-announcement-banner-white.webp", "gt_bot-community-banner-white.webp",
        "gt_bot-roblox-banner-white.webp", "gt_bot-game-banner-white.webp",
    ]
    for name in names:
        path = ROOT / "assets" / name
        assert path.is_file(), f"Missing panel artwork: {name}"
        with Image.open(path) as source:
            image = source.convert("RGBA")
            assert image.size == (512, 512)
            assert image.getchannel("A").getextrema() == (0, 255), (
                f"{name} must have transparent and visible pixels"
            )
            visible = (pixel for pixel in image.get_flattened_data() if pixel[3] > 0)
            assert all(pixel[:3] == (255, 255, 255) for pixel in visible), (
                f"{name} must contain only pure-white visible artwork"
            )


def test_each_panel_module_points_at_its_own_banner():
    expectations = {
        "security.py": ("gt_bot-verify-banner-white.webp", "gt_bot-honeypot-banner-white.webp"),
        "tickets.py": ("gt_bot-ticket-banner-white.webp",),
        "update_posts.py": ("gt_bot-update-banner-white.webp",),
        "announcement_content.py": ("gt_bot-announcement-banner-white.webp",),
        "community.py": ("gt_bot-community-banner-white.webp",),
        "roblox_updates.py": ("gt_bot-roblox-banner-white.webp",),
        "pure_run.py": ("gt_bot-game-banner-white.webp",),
    }
    for filename, required in expectations.items():
        source = (ROOT / filename).read_text(encoding="utf-8")
        for asset in required:
            assert asset in source, f"{filename} does not reference {asset}"


def test_setup_and_startup_names_are_gt_bot_branded():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    setup = (ROOT / "setup.py").read_text(encoding="utf-8")
    assert "GT Bot clean release 5.7.3" in main
    assert "GT Bot · server setup" in setup


def test_panel_accent_colours_are_pure_white():
    expectations = {
        "security.py": ("GT_BOT_ACCENT = 0xFFFFFF", "accent_colour=0xFFFFFF"),
        "tickets.py": ("ACCENT = 0xFFFFFF",),
        "update_posts.py": ("BRAND_ACCENT = 0xFFFFFF",),
        "announcement_content.py": ("GT_BOT_ACCENT = 0xFFFFFF",),
        "community.py": ("GT_BOT_ACCENT = 0xFFFFFF",),
        "roblox_updates.py": ("discord.Colour(0xFFFFFF)",),
        "pure_run_ui.py": ("COLOR=0xFFFFFF",),
    }
    for filename, markers in expectations.items():
        source = (ROOT / filename).read_text(encoding="utf-8")
        for marker in markers:
            assert marker in source, f"{filename} is missing white UI accent: {marker}"


def test_old_black_mixed_panel_banner_assets_are_not_shipped():
    for stem in ("verify", "honeypot", "ticket", "update", "announcement", "community", "roblox", "game"):
        legacy = ROOT / "assets" / f"gt_bot-{stem}-banner.webp"
        assert not legacy.exists(), f"Legacy black/mixed banner still bundled: {legacy.name}"
