"""Safe, additive protection for GT Bot' SQLite database.

Never reinitializes a configured database, does not log personal records, and
keeps an untracked path anchor outside data/ so losing only the SQLite file
cannot silently create a new empty game. Backups use SQLite's online backup API.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sqlite3

LOGGER = logging.getLogger('gt_bot.persistence')
ROOT = Path(__file__).resolve().parent
ANCHOR = ROOT / '.gt_bot-db-anchor'
MAX_BACKUPS = 3


def anchor_for(path: Path) -> Path:
    """Keep each isolated SQLite deployment's marker in its own location.

    The default repository DB and the common Docker /data mount get a separate
    project-root anchor, so a missing data/ directory cannot hide previous use.
    """
    path = path.resolve()
    if path == (ROOT / 'data' / 'gt_bot.sqlite3').resolve() or path == Path('/data/gt_bot.sqlite3'):
        return ANCHOR
    if path.is_relative_to(ROOT):
        return ANCHOR
    return path.parent / '.gt_bot-db-anchor'


def _write_anchor(path: Path, anchor: Path) -> None:
    """Atomically bind the configured database to its current deployment path."""
    anchor.parent.mkdir(parents=True, exist_ok=True)
    temp = anchor.with_name(anchor.name + '.tmp')
    temp.write_text(str(path.resolve()) + '\n', encoding='utf-8')
    os.replace(temp, anchor)


def _is_relocatable_gt_bot_database(path: Path) -> bool:
    """Only permit a path change when this exact file is a healthy configured DB.

    A project ZIP can move between Windows, containers and hosting providers. Its
    old path anchor is machine-specific, but a valid GT Bot database travels with
    it. Re-anchoring an existing configured DB is safe; creating a replacement or
    accepting an unrelated/empty SQLite file is not.
    """
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        with sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10) as conn:
            check = conn.execute('PRAGMA quick_check').fetchone()
            if not check or check[0] != 'ok':
                return False
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'server_settings', 'community_settings', 'support_roles'}.issubset(tables):
                return False
            return conn.execute(
                'SELECT 1 FROM server_settings WHERE singleton=1').fetchone() is not None
    except (OSError, sqlite3.Error):
        return False


def assert_existing_database(path: Path, anchor: Path | None = None) -> None:
    path = path.resolve()
    if anchor is None:
        anchor = anchor_for(path)
    if anchor.exists():
        expected = anchor.read_text(encoding='utf-8').strip()
        if expected != str(path):
            if _is_relocatable_gt_bot_database(path):
                _write_anchor(path, anchor)
                LOGGER.warning(
                    'GT Bot database moved from %s to %s; integrity and configured '
                    'server settings verified, so the local path anchor was updated.',
                    expected, path)
                return
            raise RuntimeError('GT Bot database location changed since the last configured start. '
                               f'Current path: {path}. Restore the old location or a valid configured backup first.')
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError('GT Bot refuses to create a blank database where configured data '
                               f'previously existed: {path}. Restore your backup before starting.')


def mark_configured(path: Path, anchor: Path | None = None) -> None:
    """Write only an absolute path; never store tokens or player data."""
    path = path.resolve()
    if anchor is None:
        anchor = anchor_for(path)
    assert_existing_database(path, anchor)
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError('Cannot protect a missing SQLite database')
    _write_anchor(path, anchor)
    LOGGER.info('Configured SQLite state is protected at %s',path)


def validated_backup(path: Path, backup_dir: Path | None = None, *, limit: int = MAX_BACKUPS) -> Path | None:
    """Create a consistent SQLite snapshot; never overwrite the live file.

    Reject a corrupt DB before starting the bot. Do not make backups for an
    unconfigured installation or non-existing DB.
    """
    path = path.resolve()
    if not path.is_file():
        return None
    destination = (backup_dir or path.parent / 'backups').resolve()
    destination.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(destination, 0o700)
    except OSError:
        pass
    with sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10) as source:
        check=source.execute('PRAGMA quick_check').fetchone()
        if not check or check[0] != 'ok':
            raise RuntimeError('GT Bot SQLite integrity check failed. Restore a good backup.')
        tables = {row[0] for row in source.execute('SELECT name FROM sqlite_master WHERE type=\'table\'')}
        if 'server_settings' not in tables:
            # A newly created, unconfigured DB should not be backed up here.
            return None
        if not source.execute('SELECT 1 FROM server_settings WHERE singleton=1').fetchone():
            return None
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        target=destination / f'gt_bot-{stamp}.sqlite3'
        try:
            with sqlite3.connect(target) as output:
                source.backup(output)
            os.chmod(target, 0o600)
        except Exception:
            target.unlink(missing_ok=True)
            raise
    LOGGER.info('GT Bot startup database backup created: %s',target)
    backups=sorted(destination.glob('gt_bot-*.sqlite3'),reverse=True)
    for old in backups[max(1,limit):]:
        old.unlink(missing_ok=True)
    return target
