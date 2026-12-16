"""Durable configuration, version baselines, and retryable Roblox update events."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import sqlite3

import config

PLATFORMS = ("windows", "macos", "android", "ios")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize(conn: sqlite3.Connection) -> None:
    """Add update-tracker storage without modifying existing GT Bot tables."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS roblox_update_settings (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            channel_id INTEGER CHECK (channel_id IS NULL OR channel_id > 0)
        );
        INSERT OR IGNORE INTO roblox_update_settings(singleton, channel_id) VALUES (1, NULL);

        CREATE TABLE IF NOT EXISTS roblox_update_platforms (
            platform TEXT PRIMARY KEY CHECK (platform IN ('windows','macos','android','ios')),
            enabled INTEGER NOT NULL CHECK (enabled IN (0,1))
        );

        CREATE TABLE IF NOT EXISTS roblox_update_versions (
            platform TEXT PRIMARY KEY CHECK (platform IN ('windows','macos','android','ios')),
            version_key TEXT NOT NULL,
            version_label TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            observed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS roblox_update_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL CHECK (platform IN ('windows','macos','android','ios')),
            old_version TEXT NOT NULL,
            new_version TEXT NOT NULL,
            new_version_key TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            detected_at TEXT NOT NULL,
            sent_at TEXT,
            UNIQUE(platform, new_version_key)
        );

        CREATE TABLE IF NOT EXISTS roblox_update_health (
            platform TEXT PRIMARY KEY CHECK (platform IN ('windows','macos','android','ios')),
            last_attempt_at TEXT,
            last_success_at TEXT,
            last_error TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT ''
        );
    """)
    # New installations track all four platforms by default. Existing choices are
    # never overwritten during repeated startup migrations.
    conn.executemany(
        "INSERT OR IGNORE INTO roblox_update_platforms(platform, enabled) VALUES (?, 1)",
        ((platform,) for platform in PLATFORMS),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO roblox_update_health(platform) VALUES (?)",
        ((platform,) for platform in PLATFORMS),
    )


@dataclass(frozen=True)
class RobloxUpdateSettings:
    channel_id: int | None
    enabled_platforms: frozenset[str]


def get_settings(db_path=None) -> RobloxUpdateSettings:
    with config.connect(db_path) as conn:
        row = conn.execute(
            "SELECT channel_id FROM roblox_update_settings WHERE singleton=1"
        ).fetchone()
        enabled = {
            str(r["platform"]) for r in conn.execute(
                "SELECT platform FROM roblox_update_platforms WHERE enabled=1"
            )
        }
    channel_id = int(row["channel_id"]) if row and row["channel_id"] else None
    return RobloxUpdateSettings(channel_id, frozenset(enabled))


def save_settings(channel_id: int | None, enabled_platforms, db_path=None) -> None:
    if channel_id is not None and not 0 < int(channel_id) <= config.MAX_SQLITE_ID:
        raise ValueError("Roblox update channel must be a valid Discord channel ID.")
    selected = set(enabled_platforms)
    unknown = selected.difference(PLATFORMS)
    if unknown:
        raise ValueError(f"Unknown Roblox update platform(s): {', '.join(sorted(unknown))}")
    with config.connect(db_path) as conn:
        was_enabled = {
            str(row["platform"]) for row in conn.execute(
                "SELECT platform FROM roblox_update_platforms WHERE enabled=1"
            )
        }
        conn.execute(
            "UPDATE roblox_update_settings SET channel_id=? WHERE singleton=1",
            (channel_id,),
        )
        if channel_id is None:
            # An explicit channel disable pauses the whole tracker, clears
            # undelivered alerts, and drops baselines so re-enabling starts silently.
            conn.execute("DELETE FROM roblox_update_events WHERE sent_at IS NULL")
            conn.execute("DELETE FROM roblox_update_versions")
            conn.execute("UPDATE roblox_update_health SET last_attempt_at=NULL, last_success_at=NULL, last_error='', source_url=''")
        conn.executemany(
            "UPDATE roblox_update_platforms SET enabled=? WHERE platform=?",
            ((int(platform in selected), platform) for platform in PLATFORMS),
        )
        # Re-enabling a platform starts a fresh silent baseline. Disabling it
        # discards undelivered events so an old queued alert cannot surprise the
        # owner after they explicitly turn that platform off.
        for platform in selected - was_enabled:
            conn.execute("DELETE FROM roblox_update_versions WHERE platform=?", (platform,))
        for platform in was_enabled - selected:
            conn.execute(
                "DELETE FROM roblox_update_events WHERE platform=? AND sent_at IS NULL",
                (platform,),
            )
            conn.execute(
                "UPDATE roblox_update_health SET last_attempt_at=NULL, last_success_at=NULL, last_error='', source_url='' WHERE platform=?",
                (platform,),
            )


def current_version(platform: str, db_path=None) -> dict | None:
    _validate_platform(platform)
    with config.connect(db_path) as conn:
        row = conn.execute(
            "SELECT platform, version_key, version_label, details, observed_at "
            "FROM roblox_update_versions WHERE platform=?", (platform,)
        ).fetchone()
    return dict(row) if row else None


def observe_version(platform: str, version_key: str, version_label: str,
                    details: str = "", db_path=None) -> int | None:
    """Save a baseline or record one pending event when the platform changes.

    Returns the durable event ID for a change; first observations are silent.
    """
    _validate_platform(platform)
    key = str(version_key).strip()
    label = str(version_label).strip()
    if not key or not label:
        raise ValueError("A Roblox version key and display label are required.")
    with config.connect(db_path) as conn:
        row = conn.execute(
            "SELECT version_key, version_label FROM roblox_update_versions WHERE platform=?",
            (platform,),
        ).fetchone()
        now = _now()
        if row is None:
            conn.execute(
                "INSERT INTO roblox_update_versions(platform,version_key,version_label,details,observed_at) "
                "VALUES (?,?,?,?,?)", (platform, key, label, details, now),
            )
            return None
        if row["version_key"] == key:
            conn.execute(
                "UPDATE roblox_update_versions SET version_label=?, details=?, observed_at=? WHERE platform=?",
                (label, details, now, platform),
            )
            return None

        old_label = str(row["version_label"])
        cur = conn.execute(
            "INSERT OR IGNORE INTO roblox_update_events "
            "(platform,old_version,new_version,new_version_key,details,detected_at) "
            "VALUES (?,?,?,?,?,?)",
            (platform, old_label, label, key, details, now),
        )
        event_id = int(cur.lastrowid) if cur.rowcount else None
        conn.execute(
            "UPDATE roblox_update_versions SET version_key=?,version_label=?,details=?,observed_at=? "
            "WHERE platform=?", (key, label, details, now, platform),
        )
        return event_id


def pending_events(db_path=None) -> list[dict]:
    with config.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id,platform,old_version,new_version,details,detected_at "
            "FROM roblox_update_events WHERE sent_at IS NULL ORDER BY id"
        ).fetchall()
    return [dict(row) for row in rows]


def mark_event_sent(event_id: int, db_path=None) -> None:
    with config.connect(db_path) as conn:
        conn.execute(
            "UPDATE roblox_update_events SET sent_at=? WHERE id=? AND sent_at IS NULL",
            (_now(), int(event_id)),
        )


def record_check(platform: str, *, success: bool, error: str = "",
                 source_url: str = "", db_path=None) -> None:
    """Persist the most recent fetch result for /robloxstatus diagnostics."""
    _validate_platform(platform)
    now = _now()
    clean_error = str(error or "").strip()[:1000]
    clean_source = str(source_url or "").strip()[:500]
    with config.connect(db_path) as conn:
        conn.execute(
            """INSERT INTO roblox_update_health
               (platform,last_attempt_at,last_success_at,last_error,source_url)
               VALUES(?,?,?,?,?)
               ON CONFLICT(platform) DO UPDATE SET
                 last_attempt_at=excluded.last_attempt_at,
                 last_success_at=CASE WHEN ? THEN excluded.last_success_at ELSE roblox_update_health.last_success_at END,
                 last_error=excluded.last_error,
                 source_url=CASE WHEN excluded.source_url!='' THEN excluded.source_url ELSE roblox_update_health.source_url END
            """,
            (platform, now, now if success else None, "" if success else clean_error,
             clean_source, int(bool(success))),
        )


def health_status(db_path=None) -> dict[str, dict]:
    with config.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT platform,last_attempt_at,last_success_at,last_error,source_url "
            "FROM roblox_update_health"
        ).fetchall()
    return {str(row["platform"]): dict(row) for row in rows}


def _validate_platform(platform: str) -> None:
    if platform not in PLATFORMS:
        raise ValueError(f"Unsupported Roblox platform: {platform}")
