"""Persistent quarantine state and minimal permission-overwrite checkpoints.

No message contents are written to SQLite. The DB is on the persistent hosting volume.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json

import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class Quarantine:
    guild_id: int
    member_id: int
    actor_id: int
    reason: str
    original_roles: tuple[int, ...]
    original_joined_at: str | None
    started_at: datetime
    expires_at: datetime
    eligible: bool
    status: str


def _parse(row) -> Quarantine:
    return Quarantine(
        row['guild_id'], row['member_id'], row['actor_id'], row['reason'],
        tuple(json.loads(row['original_roles'])), row['original_joined_at'],
        datetime.fromisoformat(row['started_at']), datetime.fromisoformat(row['expires_at']),
        bool(row['eligible']), row['status']
    )


def get(guild_id: int, member_id: int) -> Quarantine | None:
    with config.connect() as conn:
        row = conn.execute('SELECT * FROM quarantine_records WHERE guild_id=? AND member_id=?',
                           (guild_id, member_id)).fetchone()
        return _parse(row) if row else None


def list_records(guild_id: int | None = None) -> list[Quarantine]:
    with config.connect() as conn:
        rows = (conn.execute('SELECT * FROM quarantine_records') if guild_id is None else
                conn.execute('SELECT * FROM quarantine_records WHERE guild_id=?', (guild_id,)))
        return [_parse(row) for row in rows.fetchall()]


def insert(guild_id: int, member_id: int, actor_id: int, reason: str,
           roles: list[int], joined_at: str | None, expires_at: datetime) -> None:
    now = stamp(utcnow())
    with config.connect() as conn:
        conn.execute('''INSERT INTO quarantine_records
            (guild_id,member_id,actor_id,reason,original_roles,original_joined_at,
             started_at,expires_at,eligible,status,updated_at)
            VALUES(?,?,?,?,?,?,?,?,1,'applying',?)''',
            (guild_id, member_id, actor_id, reason, json.dumps(roles),
             joined_at, now, stamp(expires_at), now))


def update(guild_id: int, member_id: int, *, status: str | None = None,
           expires_at: datetime | None = None, eligible: bool | None = None) -> None:
    fields = ['updated_at=?']
    params: list = [stamp(utcnow())]
    if status is not None:
        fields.append('status=?'); params.append(status)
    if expires_at is not None:
        fields.append('expires_at=?'); params.append(stamp(expires_at))
    if eligible is not None:
        fields.append('eligible=?'); params.append(int(eligible))
    params.extend((guild_id, member_id))
    with config.connect() as conn:
        conn.execute(f"UPDATE quarantine_records SET {','.join(fields)} WHERE guild_id=? AND member_id=?", params)


def delete(guild_id: int, member_id: int) -> None:
    with config.connect() as conn:
        conn.execute('DELETE FROM quarantine_records WHERE guild_id=? AND member_id=?',
                     (guild_id, member_id))


def save_overwrite(guild_id: int, channel_id: int, kind: str, target_id: int,
                   original_view: bool | None) -> None:
    assert kind in ('role', 'member')
    value = -1 if original_view is None else int(original_view)
    with config.connect() as conn:
        conn.execute('''INSERT INTO quarantine_overwrites
                     (guild_id,channel_id,kind,target_id,original_view) VALUES(?,?,?,?,?)
                     ON CONFLICT(guild_id,channel_id,kind,target_id)
                     DO UPDATE SET original_view=excluded.original_view''',
                     (guild_id,channel_id,kind,target_id,value))


def get_overwrites(guild_id: int, kind: str, target_id: int) -> list[tuple[int, bool | None]]:
    with config.connect() as conn:
        rows = conn.execute('''SELECT channel_id, original_view FROM quarantine_overwrites
                         WHERE guild_id=? AND kind=? AND target_id=?''',
                         (guild_id, kind, target_id)).fetchall()
        return [(int(row['channel_id']), None if row['original_view'] == -1
                 else bool(row['original_view'])) for row in rows]


def remove_overwrite(guild_id: int, channel_id: int, kind: str, target_id: int) -> None:
    with config.connect() as conn:
        conn.execute('''DELETE FROM quarantine_overwrites
                        WHERE guild_id=? AND channel_id=? AND kind=? AND target_id=?''',
                     (guild_id, channel_id, kind, target_id))


def active_count(guild_id: int, *, except_member: int | None = None) -> int:
    with config.connect() as conn:
        if except_member is None:
            return conn.execute('''SELECT COUNT(*) FROM quarantine_records
                WHERE guild_id=? AND status IN ('active','applying','releasing','rollback_pending')''',
                (guild_id,)).fetchone()[0]
        return conn.execute('''SELECT COUNT(*) FROM quarantine_records
                WHERE guild_id=? AND member_id<>?
                  AND status IN ('active','applying','releasing','rollback_pending')''',
                (guild_id, except_member)).fetchone()[0]
