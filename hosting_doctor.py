"""Read-only disk/dependency diagnostics for constrained Bot-Hosting plans.

Run with `python hosting_doctor.py` even when the bot itself cannot start.
This script never reads .env, Discord tokens, or SQLite record contents.
"""
from __future__ import annotations

from importlib import metadata
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
MIB = 1024 * 1024


def directory_size(path: Path) -> tuple[int, int]:
    """Return (file count, bytes), skipping inaccessible paths safely."""
    count = total = 0
    if not path.exists():
        return count, total
    try:
        for item in path.rglob("*"):
            try:
                if item.is_file():
                    count += 1
                    total += item.stat().st_size
            except OSError:
                continue
    except OSError:
        pass
    return count, total


def format_size(value: int) -> str:
    return f"{value / MIB:.1f} MiB"


def pip_cache_path() -> Path | None:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "cache", "dir"],
            check=False, capture_output=True, text=True, timeout=10,
        )
        candidate = Path(result.stdout.strip()) if result.returncode == 0 else None
        return candidate if candidate and candidate.is_dir() else None
    except (OSError, subprocess.SubprocessError):
        return None


def main() -> int:
    usage = shutil.disk_usage(ROOT)
    used = usage.total - usage.free
    percent = (used / usage.total * 100) if usage.total else 0
    print("GT Bot hosting resource report (read-only)")
    print(f"Project path: {ROOT}")
    print(f"Disk: {format_size(used)} used / {format_size(usage.total)} total ({percent:.1f}%)")
    print(f"Free disk: {format_size(usage.free)}")
    if usage.free < 200 * MIB:
        print("WARNING: Less than 200 MiB is free; dependency replacement may fail on this plan.")

    for label, path in (
        ("Python .local", ROOT / ".local"),
        ("SQLite backups", ROOT / "data" / "backups"),
    ):
        count, size = directory_size(path)
        print(f"{label}: {format_size(size)} across {count} files")

    cache = pip_cache_path()
    if cache:
        count, size = directory_size(cache)
        print(f"pip cache: {format_size(size)} across {count} files ({cache})")
        if size:
            print("Tip: `python -m pip cache purge` clears only pip's download/wheel cache.")
    else:
        print("pip cache: not found or unavailable")

    print("Installed dependency versions:")
    for package in ("discord.py", "PyNaCl", "davey", "imageio-ffmpeg", "aiohttp", "Pillow", "python-dotenv"):
        try:
            version = metadata.version(package)
        except metadata.PackageNotFoundError:
            version = "NOT INSTALLED"
        print(f"  {package}: {version}")

    try:
        imageio_version = metadata.version("imageio-ffmpeg")
    except metadata.PackageNotFoundError:
        imageio_version = None
    if imageio_version == "0.8.1":
        print("PASS: imageio-ffmpeg is on the pinned low-disk version 0.8.1")
    elif imageio_version:
        print(f"WARNING: imageio-ffmpeg {imageio_version} is installed; requirements pin it to 0.8.1")
    else:
        print("WARNING: imageio-ffmpeg is missing; music voice playback will not work")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
