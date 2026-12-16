"""Remove obsolete local branding artifacts left by pre-rebrand checkouts.

Only known generated marker files and unused legacy banner assets are removed.
No database, backup, credential, upload, or other user data is touched.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent

_OLD_ANCHOR_NAMES = (".obsolete-db-anchor", ".obsolete-db-anchor.tmp")
_PANEL_STEMS = (
    "verify",
    "honeypot",
    "ticket",
    "update",
    "announcement",
    "community",
    "roblox",
    "game",
)


def cleanup_legacy_artifacts(root: Path = ROOT) -> list[Path]:
    """Delete only obsolete marker/banner paths under *root* and return them."""
    root = Path(root).resolve()
    candidates = [root / name for name in _OLD_ANCHOR_NAMES]
    candidates.extend(
        root / "assets" / f"gt_bot-{stem}-banner.webp" for stem in _PANEL_STEMS
    )

    removed: list[Path] = []
    for candidate in candidates:
        if candidate.is_file() or candidate.is_symlink():
            candidate.unlink()
            removed.append(candidate.relative_to(root))
    return removed


def main() -> int:
    removed = cleanup_legacy_artifacts()
    if removed:
        print("Removed obsolete local artifacts:")
        for path in removed:
            print(f"  - {path.as_posix()}")
    else:
        print("No obsolete local artifacts found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
