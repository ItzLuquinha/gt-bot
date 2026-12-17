"""Additive studio features; no destructive migration of saved server data."""
import config
from datetime import datetime, timezone, timedelta
import json


def initialize(conn):
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS studio_settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1), entry_role_id INTEGER, verify_remove_role_id INTEGER, staff_panel_channel_id INTEGER, staff_category_id INTEGER, staff_log_channel_id INTEGER, staff_panel_message_id INTEGER, staff_request_roles TEXT NOT NULL DEFAULT '[]', staff_support_roles TEXT NOT NULL DEFAULT '[]');
    INSERT OR IGNORE INTO studio_settings(singleton) VALUES(1);
    CREATE TABLE IF NOT EXISTS log_exceptions(guild_id INTEGER NOT NULL,user_id INTEGER NOT NULL,PRIMARY KEY(guild_id,user_id));
    CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY AUTOINCREMENT,guild_id INTEGER NOT NULL,channel_id INTEGER NOT NULL,owner_id INTEGER NOT NULL,ping_id INTEGER,message TEXT NOT NULL,next_at INTEGER NOT NULL,repeat_mode TEXT NOT NULL,weekdays TEXT NOT NULL DEFAULT '[]',active INTEGER NOT NULL DEFAULT 1,failures INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS announcement_menus(id INTEGER PRIMARY KEY AUTOINCREMENT,guild_id INTEGER NOT NULL,options TEXT NOT NULL);
    ''')
    if 'panel_kind' not in {r[1] for r in conn.execute('PRAGMA table_info(tickets)')}:
        conn.execute("ALTER TABLE tickets ADD COLUMN panel_kind TEXT NOT NULL DEFAULT 'public'")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS tickets_one_active_per_panel ON tickets(guild_id,owner_id,panel_kind) WHERE state IN ('creating','open','closing')")
    conn.execute('DROP INDEX IF EXISTS tickets_one_active_per_user')


def settings(db_path=None):
    with config.connect(db_path) as c:
        row=dict(c.execute('SELECT * FROM studio_settings WHERE singleton=1').fetchone())
    for k in ('staff_request_roles','staff_support_roles'): row[k]=set(json.loads(row[k]))
    return row


def excluded(guild_id,user_id,db_path=None):
    with config.connect(db_path) as c:
        return c.execute('SELECT 1 FROM log_exceptions WHERE guild_id=? AND user_id=?',(guild_id,user_id)).fetchone() is not None


def private_staff_channel(guild_id, channel_id, db_path=None):
    with config.connect(db_path) as c:
        row=c.execute('SELECT staff_panel_channel_id,staff_log_channel_id FROM studio_settings WHERE singleton=1').fetchone()
        if row and channel_id in (row[0],row[1]): return True
        return c.execute("SELECT 1 FROM tickets WHERE guild_id=? AND channel_id=? AND panel_kind='staff'",(guild_id,channel_id)).fetchone() is not None


def stamp(dt=None):
    ts=int((dt or datetime.now(timezone.utc)).timestamp())
    return f'<t:{ts}:D> • <t:{ts}:t>'


def role_text(guild, role_id):
    role=guild.get_role(role_id)
    name=str(getattr(role,'name','Unknown role')).replace('`','ˋ').replace('\n',' ')
    return f'`@{name}` (`{role_id}`)'


def next_occurrence(previous, mode, weekdays, now):
    if mode=='once': return None
    dt=datetime.fromtimestamp(previous,timezone.utc)
    current=datetime.fromtimestamp(now,timezone.utc)
    if mode=='hourly':
        return previous + (max(0,(now-previous)//3600)+1)*3600
    if mode=='weekly':
        return previous + (max(0,(now-previous)//604800)+1)*604800
    candidate=current.replace(hour=dt.hour,minute=dt.minute,second=dt.second,microsecond=0)
    if candidate<=current: candidate+=timedelta(days=1)
    if mode=='days':
        if not weekdays: raise ValueError('Choose weekdays')
        while candidate.weekday() not in weekdays: candidate+=timedelta(days=1)
    elif mode!='daily': raise ValueError('Unknown repeat mode')
    return int(candidate.timestamp())
