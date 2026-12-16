"""GT Bot 4.0 storage. Tables are additive; 3.0 history/configuration remain intact.

All locks and ticket state transitions are committed before Discord-side effects.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import sqlite3
from typing import Iterable

import config


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS community_settings (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            welcome_channel_id INTEGER,
            ticket_panel_channel_id INTEGER,
            ticket_category_id INTEGER,
            ticket_log_channel_id INTEGER,
            ticket_panel_message_id INTEGER
        );
        INSERT OR IGNORE INTO community_settings(singleton) VALUES (1);
        CREATE TABLE IF NOT EXISTS lock_targets (
            channel_id INTEGER PRIMARY KEY CHECK(channel_id>0)
        );
        CREATE TABLE IF NOT EXISTS lockdowns (
            channel_id INTEGER PRIMARY KEY,
            state TEXT NOT NULL CHECK(state IN ('locking','locked','unlocking')),
            modified_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lock_overwrites (
            channel_id INTEGER NOT NULL,
            target_id INTEGER NOT NULL,
            target_kind TEXT NOT NULL CHECK(target_kind IN ('role','member')),
            existed INTEGER NOT NULL CHECK(existed IN (0,1)),
            original_allow INTEGER NOT NULL,
            original_deny INTEGER NOT NULL,
            PRIMARY KEY(channel_id, target_id, target_kind)
        );
        CREATE TABLE IF NOT EXISTS support_roles (
            role_id INTEGER PRIMARY KEY CHECK(role_id>0)
        );
        -- Transcript viewers are separate from ticket support roles.  Being able
        -- to read transcripts does not grant access to private ticket channels.
        CREATE TABLE IF NOT EXISTS ticket_log_viewer_roles (
            role_id INTEGER PRIMARY KEY CHECK(role_id>0)
        );
        CREATE TABLE IF NOT EXISTS welcomed_members (
            guild_id INTEGER NOT NULL, member_id INTEGER NOT NULL,
            welcomed_at TEXT NOT NULL, PRIMARY KEY(guild_id,member_id)
        );
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL, owner_id INTEGER NOT NULL,
            channel_id INTEGER UNIQUE, issue TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('creating','open','closing','closed')),
            created_at TEXT NOT NULL, closed_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS tickets_one_active_per_user
            ON tickets(guild_id,owner_id) WHERE state IN ('creating','open','closing');
        CREATE TABLE IF NOT EXISTS ticket_blacklist (
            guild_id INTEGER NOT NULL CHECK(guild_id>0),
            member_id INTEGER NOT NULL CHECK(member_id>0),
            moderator_id INTEGER NOT NULL CHECK(moderator_id>0),
            created_at TEXT NOT NULL,
            PRIMARY KEY(guild_id,member_id)
        );
    """)


@dataclass(frozen=True)
class CommunitySettings:
    welcome_channel_id: int | None = None
    ticket_panel_channel_id: int | None = None
    ticket_category_id: int | None = None
    ticket_log_channel_id: int | None = None
    ticket_panel_message_id: int | None = None


def get_community(db_path=None) -> CommunitySettings:
    with config.connect(db_path) as conn:
        row = conn.execute('SELECT * FROM community_settings WHERE singleton=1').fetchone()
    if row is None:
        return CommunitySettings()
    return CommunitySettings(*(int(row[key]) if row[key] else None for key in
        ('welcome_channel_id','ticket_panel_channel_id','ticket_category_id',
         'ticket_log_channel_id','ticket_panel_message_id')))


def save_community(*, welcome_channel_id=None, ticket_panel_channel_id=None,
                   ticket_category_id=None, ticket_log_channel_id=None, db_path=None) -> None:
    ids = (welcome_channel_id, ticket_panel_channel_id, ticket_category_id, ticket_log_channel_id)
    if any(i is not None and not 0 < i <= config.MAX_SQLITE_ID for i in ids):
        raise ValueError('Invalid Discord channel/category ID')
    with config.connect(db_path) as conn:
        conn.execute('''UPDATE community_settings SET welcome_channel_id=?, ticket_panel_channel_id=?,
                       ticket_category_id=?, ticket_log_channel_id=?, ticket_panel_message_id=NULL
                       WHERE singleton=1''', ids)


def set_panel_message(channel_id: int, message_id: int | None, db_path=None) -> None:
    with config.connect(db_path) as conn:
        conn.execute('''UPDATE community_settings SET ticket_panel_message_id=? WHERE singleton=1
             AND ticket_panel_channel_id=?''', (message_id, channel_id))


def list_lock_targets(db_path=None) -> list[int]:
    with config.connect(db_path) as conn:
        return [int(r['channel_id']) for r in conn.execute('SELECT channel_id FROM lock_targets ORDER BY channel_id')]


def add_lock_target(channel_id: int, db_path=None):
    if not 0 < channel_id <= config.MAX_SQLITE_ID:
        raise ValueError('Invalid channel ID')
    with config.connect(db_path) as conn:
        conn.execute('INSERT OR IGNORE INTO lock_targets VALUES (?)', (channel_id,))


def remove_lock_target(channel_id: int, db_path=None):
    with config.connect(db_path) as conn:
        state = conn.execute('SELECT state FROM lockdowns WHERE channel_id=?',(channel_id,)).fetchone()
        if state:
            raise ValueError('Unlock the channel before removing it from the lock list')
        conn.execute('DELETE FROM lock_targets WHERE channel_id=?', (channel_id,))


def support_role_ids(db_path=None) -> set[int]:
    with config.connect(db_path) as conn:
        return {int(r['role_id']) for r in conn.execute('SELECT role_id FROM support_roles')}


def add_support_role(role_id: int, db_path=None):
    if not 0 < role_id <= config.MAX_SQLITE_ID:
        raise ValueError('Invalid role ID')
    with config.connect(db_path) as conn:
        conn.execute('INSERT OR IGNORE INTO support_roles VALUES (?)',(role_id,))


def remove_support_role(role_id: int, db_path=None):
    with config.connect(db_path) as conn:
        conn.execute('DELETE FROM support_roles WHERE role_id=?',(role_id,))


def ticket_log_viewer_role_ids(db_path=None) -> set[int]:
    """Additional roles explicitly trusted to read PRIVATE ticket transcripts.

    The support roles remain allowed automatically. This list does not grant
    any ticket support powers, role assignment, or ticket-channel access.
    """
    with config.connect(db_path) as conn:
        return {int(r['role_id']) for r in conn.execute(
            'SELECT role_id FROM ticket_log_viewer_roles')}


def add_ticket_log_viewer_role(role_id: int, db_path=None) -> None:
    if not 0 < role_id <= config.MAX_SQLITE_ID:
        raise ValueError('Invalid role ID')
    settings = config.get_settings(db_path)
    if settings and role_id == settings.guild_id:
        raise ValueError('@everyone can never be a private transcript viewer')
    with config.connect(db_path) as conn:
        conn.execute('INSERT OR IGNORE INTO ticket_log_viewer_roles VALUES (?)',
                     (role_id,))


def remove_ticket_log_viewer_role(role_id: int, db_path=None) -> None:
    with config.connect(db_path) as conn:
        conn.execute('DELETE FROM ticket_log_viewer_roles WHERE role_id=?',
                     (role_id,))


def ticket_blacklist_entry(guild_id: int, member_id: int, db_path=None):
    """Return the persisted ticket blacklist record, if present."""
    with config.connect(db_path) as conn:
        row = conn.execute(
            'SELECT guild_id,member_id,moderator_id,created_at FROM ticket_blacklist '
            'WHERE guild_id=? AND member_id=?', (guild_id, member_id)
        ).fetchone()
    return dict(row) if row else None


def is_ticket_blacklisted(guild_id: int, member_id: int, db_path=None) -> bool:
    return ticket_blacklist_entry(guild_id, member_id, db_path) is not None


def blacklist_ticket_user(guild_id: int, member_id: int, moderator_id: int, db_path=None) -> bool:
    """Persist a member's ticket-opening restriction; return True if newly added."""
    ids = (guild_id, member_id, moderator_id)
    if any(type(value) is not int or not 0 < value <= config.MAX_SQLITE_ID for value in ids):
        raise ValueError('Invalid guild, member, or moderator ID')
    with config.connect(db_path) as conn:
        cursor = conn.execute(
            'INSERT OR IGNORE INTO ticket_blacklist(guild_id,member_id,moderator_id,created_at) '
            'VALUES(?,?,?,?)', (*ids, now())
        )
        return cursor.rowcount == 1


def unblacklist_ticket_user(guild_id: int, member_id: int, db_path=None) -> bool:
    """Remove a ticket-opening restriction; return True when a record existed."""
    with config.connect(db_path) as conn:
        cursor = conn.execute(
            'DELETE FROM ticket_blacklist WHERE guild_id=? AND member_id=?',
            (guild_id, member_id)
        )
        return cursor.rowcount == 1


def first_welcome(guild_id: int, member_id: int, db_path=None) -> bool:
    with config.connect(db_path) as conn:
        cur = conn.execute('INSERT OR IGNORE INTO welcomed_members VALUES (?,?,?)',
                           (guild_id, member_id, now()))
        return cur.rowcount == 1


def undo_welcome(guild_id: int, member_id: int, db_path=None) -> None:
    with config.connect(db_path) as conn:
        conn.execute('DELETE FROM welcomed_members WHERE guild_id=? AND member_id=?',(guild_id,member_id))


def lock_state(channel_id: int, db_path=None) -> str | None:
    with config.connect(db_path) as conn:
        row=conn.execute('SELECT state FROM lockdowns WHERE channel_id=?',(channel_id,)).fetchone()
    return row['state'] if row else None


def prepare_lock(channel_id: int, overwrites: Iterable[tuple[int,str,bool,int,int]], db_path=None):
    """Snapshot original exact ACL, including absent overwrites, before any REST edit."""
    with config.connect(db_path) as conn:
        if conn.execute('SELECT 1 FROM lockdowns WHERE channel_id=?',(channel_id,)).fetchone():
            raise ValueError('Channel already locked or mid-transition')
        conn.execute('INSERT INTO lockdowns VALUES (?,?,?)',(channel_id,'locking',now()))
        conn.executemany('INSERT INTO lock_overwrites VALUES (?,?,?,?,?,?)',
                         ((channel_id,tid,kind,int(exists),allow,deny)
                          for tid,kind,exists,allow,deny in overwrites))


def saved_overwrites(channel_id: int, db_path=None):
    with config.connect(db_path) as conn:
        return [dict(row) for row in conn.execute('SELECT * FROM lock_overwrites WHERE channel_id=?', (channel_id,))]


def add_lock_overwrite(channel_id: int, row: tuple[int,str,bool,int,int], db_path=None):
    """Remember newly introduced overrides while a lockdown remains active."""
    target_id,kind,existed,allow,deny=row
    with config.connect(db_path) as conn:
        if conn.execute('SELECT state FROM lockdowns WHERE channel_id=?',(channel_id,)).fetchone() is None:
            raise ValueError('Channel is not locked')
        conn.execute('INSERT OR IGNORE INTO lock_overwrites VALUES (?,?,?,?,?,?)',
                     (channel_id,target_id,kind,int(existed),allow,deny))


def mark_lock(channel_id: int, state: str, db_path=None):
    if state not in {'locking','locked','unlocking'}: raise ValueError('Invalid state')
    with config.connect(db_path) as conn:
        conn.execute('UPDATE lockdowns SET state=?, modified_at=? WHERE channel_id=?',
                     (state,now(),channel_id))


def finish_unlock(channel_id: int, db_path=None):
    with config.connect(db_path) as conn:
        conn.execute('DELETE FROM lock_overwrites WHERE channel_id=?',(channel_id,))
        conn.execute('DELETE FROM lockdowns WHERE channel_id=?',(channel_id,))


def all_lock_states(db_path=None):
    with config.connect(db_path) as conn:
        return {int(r['channel_id']):r['state'] for r in conn.execute('SELECT * FROM lockdowns')}


def open_ticket(guild_id: int, owner_id: int, issue: str, db_path=None) -> int:
    with config.connect(db_path) as conn:
        cur=conn.execute('INSERT INTO tickets (guild_id,owner_id,issue,state,created_at) VALUES (?,?,?,?,?)',
                         (guild_id,owner_id,issue,'creating',now()))
        return int(cur.lastrowid)


def mark_ticket_open(ticket_id: int, channel_id: int, db_path=None) -> None:
    with config.connect(db_path) as conn:
        conn.execute("UPDATE tickets SET state='open',channel_id=? WHERE id=? AND state='creating'",
                     (channel_id,ticket_id))


def get_ticket(channel_id: int, db_path=None):
    with config.connect(db_path) as conn:
        row=conn.execute('SELECT * FROM tickets WHERE channel_id=?',(channel_id,)).fetchone()
    return dict(row) if row else None


def active_tickets(db_path=None):
    with config.connect(db_path) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tickets WHERE state IN ('creating','open','closing')")]


def ticket_state(ticket_id: int, old: str, new: str, db_path=None) -> bool:
    if (old,new) not in {('open','closing'),('closing','open'),('closing','closed')}:
        raise ValueError('Invalid transition')
    with config.connect(db_path) as conn:
        cur=conn.execute('UPDATE tickets SET state=?, closed_at=CASE WHEN ?="closed" THEN ? ELSE closed_at END WHERE id=? AND state=?',
                         (new,new,now(),ticket_id,old))
        return cur.rowcount == 1


def remove_unfinished(ticket_id: int, db_path=None) -> None:
    with config.connect(db_path) as conn:
        conn.execute("DELETE FROM tickets WHERE id=? AND state='creating'",(ticket_id,))


def reconcile_tickets(guild, db_path=None) -> None:
    """Recover tickets after restarts, including an in-flight create_text_channel.

    The topic is written atomically with channel creation. It lets us reconnect
    an otherwise orphaned channel if the bot crashed before committing its ID.
    """
    candidates={}
    for channel in getattr(guild, 'text_channels', []):
        topic=getattr(channel,'topic',None) or ''
        if topic.startswith('gt_bot-ticket:'):
            try:
                candidate_id=int(topic.split(':')[1])
                candidates[candidate_id]=channel.id
            except (IndexError,ValueError):
                continue
    with config.connect(db_path) as conn:
        rows=conn.execute("SELECT id,channel_id,state FROM tickets WHERE state IN ('creating','open','closing')").fetchall()
        for row in rows:
            channel_id=row['channel_id'] or candidates.get(row['id'])
            if row['state']=='creating':
                if channel_id and guild.get_channel(channel_id):
                    conn.execute("UPDATE tickets SET state='open',channel_id=? WHERE id=?",(channel_id,row['id']))
                else:
                    conn.execute('DELETE FROM tickets WHERE id=?',(row['id'],))
            elif channel_id and guild.get_channel(channel_id) is None:
                conn.execute("UPDATE tickets SET state='closed',closed_at=? WHERE id=?",(now(),row['id']))
            elif row['state']=='closing':
                conn.execute("UPDATE tickets SET state='open' WHERE id=?",(row['id'],))
