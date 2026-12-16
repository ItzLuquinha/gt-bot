"""GT Bot 4.1 verification / honeypot settings, without disturbing earlier tables.

Verification challenges live ONLY in memory. Cooldowns, panel IDs and security
channel configuration are durable. No member message bodies or codes are stored.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

import config


@dataclass(frozen=True)
class SecuritySettings:
    verify_channel_id: int | None = None
    verified_role_id: int | None = None
    verify_panel_message_id: int | None = None
    honeypot_channel_id: int | None = None
    honeypot_warning_message_id: int | None = None


def initialize(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS security_settings (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            verify_channel_id INTEGER,
            verified_role_id INTEGER,
            verify_panel_message_id INTEGER,
            honeypot_channel_id INTEGER,
            honeypot_warning_message_id INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS verification_cooldowns (
            guild_id INTEGER NOT NULL,
            member_id INTEGER NOT NULL,
            expires_at TEXT NOT NULL,
            PRIMARY KEY(guild_id, member_id)
        )
    """)
    conn.execute("INSERT OR IGNORE INTO security_settings(singleton) VALUES(1)")


def get_security(db_path: Path | str | None = None) -> SecuritySettings:
    with config.connect(db_path) as conn:
        row = conn.execute("SELECT * FROM security_settings WHERE singleton=1").fetchone()
    if row is None:
        return SecuritySettings()
    return SecuritySettings(*(int(row[k]) if row[k] else None for k in (
        'verify_channel_id', 'verified_role_id', 'verify_panel_message_id',
        'honeypot_channel_id', 'honeypot_warning_message_id'
    )))


def _check_id(value: int | None) -> None:
    if value is not None and (type(value) is not int or not 0 < value <= config.MAX_SQLITE_ID):
        raise ValueError('Invalid Discord ID')


def save_security(*, verify_channel_id: int | None, verified_role_id: int | None,
                  honeypot_channel_id: int | None,
                  db_path: Path | str | None = None) -> None:
    for value in (verify_channel_id, verified_role_id, honeypot_channel_id):
        _check_id(value)
    if verify_channel_id and honeypot_channel_id and verify_channel_id == honeypot_channel_id:
        raise ValueError('Verification and honeypot cannot use the same channel')
    with config.connect(db_path) as conn:
        old = conn.execute("SELECT * FROM security_settings WHERE singleton=1").fetchone()
        if old is None:
            conn.execute('INSERT INTO security_settings(singleton) VALUES(1)')
            old = conn.execute("SELECT * FROM security_settings WHERE singleton=1").fetchone()
        reset_verification = old['verify_channel_id'] != verify_channel_id
        reset_honeypot = old['honeypot_channel_id'] != honeypot_channel_id
        conn.execute("""
            UPDATE security_settings SET verify_channel_id=?, verified_role_id=?,
            honeypot_channel_id=?,
            verify_panel_message_id=CASE WHEN ? THEN NULL ELSE verify_panel_message_id END,
            honeypot_warning_message_id=CASE WHEN ? THEN NULL ELSE honeypot_warning_message_id END
            WHERE singleton=1
        """, (verify_channel_id, verified_role_id, honeypot_channel_id,
              int(reset_verification), int(reset_honeypot)))


def set_panel_message(channel_id: int, message_id: int, db_path: Path | str | None = None) -> None:
    _check_id(channel_id); _check_id(message_id)
    with config.connect(db_path) as conn:
        conn.execute('UPDATE security_settings SET verify_panel_message_id=? WHERE singleton=1 AND verify_channel_id=?',
                     (message_id, channel_id))


def set_warning_message(channel_id: int, message_id: int, db_path: Path | str | None = None) -> None:
    _check_id(channel_id); _check_id(message_id)
    with config.connect(db_path) as conn:
        conn.execute('UPDATE security_settings SET honeypot_warning_message_id=? WHERE singleton=1 AND honeypot_channel_id=?',
                     (message_id, channel_id))


def cooldown_remaining(guild_id: int, member_id: int, *, now: datetime | None = None,
                       db_path: Path | str | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    with config.connect(db_path) as conn:
        row = conn.execute('SELECT expires_at FROM verification_cooldowns WHERE guild_id=? AND member_id=?',
                           (guild_id, member_id)).fetchone()
        if not row:
            return 0
        until = datetime.fromisoformat(row['expires_at'])
        seconds = max(0, int((until - now).total_seconds() + 0.9999))
        if not seconds:
            conn.execute('DELETE FROM verification_cooldowns WHERE guild_id=? AND member_id=?',
                         (guild_id, member_id))
        return seconds


def save_cooldown(guild_id: int, member_id: int, expires_at: datetime,
                  db_path: Path | str | None = None) -> None:
    with config.connect(db_path) as conn:
        conn.execute("""
            INSERT INTO verification_cooldowns(guild_id, member_id, expires_at)
            VALUES(?,?,?) ON CONFLICT(guild_id,member_id)
            DO UPDATE SET expires_at=excluded.expires_at
        """, (guild_id, member_id, expires_at.astimezone(timezone.utc).isoformat()))
