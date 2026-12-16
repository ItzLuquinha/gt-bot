"""Additive SQLite persistence for God's Eyes. Never changes existing RPG data."""
from __future__ import annotations

from dataclasses import dataclass
import time

import config

REVIEW_DELAY = 60
EVIDENCE_TTL = 7 * 24 * 3600

@dataclass(frozen=True)
class Settings:
    enabled: bool
    review_channel_id: int | None
    channels: frozenset[int]


def initialize(conn):
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS ge_settings (
            guild_id INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
            review_channel_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS ge_channels (
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            PRIMARY KEY (guild_id,channel_id)
        );
        CREATE TABLE IF NOT EXISTS ge_rules (
            guild_id INTEGER NOT NULL,
            variant TEXT NOT NULL,
            approved_by INTEGER NOT NULL,
            approved_ts REAL NOT NULL,
            PRIMARY KEY(guild_id,variant)
        );
        CREATE TABLE IF NOT EXISTS ge_cases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            author_id INTEGER NOT NULL,
            original TEXT,
            latest TEXT,
            reason TEXT NOT NULL,
            masked TEXT NOT NULL,
            confidence TEXT NOT NULL,
            source TEXT NOT NULL,
            state TEXT NOT NULL,
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL,
            due_ts REAL,
            UNIQUE (guild_id,message_id)
        );
        CREATE INDEX IF NOT EXISTS ge_cases_due ON ge_cases(state,due_ts);
        CREATE TABLE IF NOT EXISTS ge_violations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            created_ts REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ge_viols_user ON ge_violations(guild_id,user_id,created_ts);
        CREATE TABLE IF NOT EXISTS ge_streaks (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            count INTEGER NOT NULL, last_ts REAL NOT NULL,
            PRIMARY KEY(guild_id,user_id)
        );
        CREATE TABLE IF NOT EXISTS ge_totals (
            guild_id INTEGER PRIMARY KEY,
            expired_violations INTEGER NOT NULL DEFAULT 0
        );
    ''')
    columns={row['name'] for row in conn.execute('PRAGMA table_info(ge_cases)')}
    if 'staff_channel_id' not in columns:
        conn.execute('ALTER TABLE ge_cases ADD COLUMN staff_channel_id INTEGER')
    if 'staff_message_id' not in columns:
        conn.execute('ALTER TABLE ge_cases ADD COLUMN staff_message_id INTEGER')


class Store:
    def __init__(self, db_path=None):
        self.db_path = db_path

    def connect(self):
        return config.connect(self.db_path)

    def settings(self, guild_id: int) -> Settings:
        with self.connect() as c:
            row = c.execute('SELECT * FROM ge_settings WHERE guild_id=?',(guild_id,)).fetchone()
            channels = frozenset(int(r[0]) for r in c.execute(
                'SELECT channel_id FROM ge_channels WHERE guild_id=?',(guild_id,)))
        return Settings(bool(row['enabled']) if row else False,
                        int(row['review_channel_id']) if row and row['review_channel_id'] else None,
                        channels)

    def enabled(self,guild_id: int,on: bool):
        with self.connect() as c:
            c.execute('INSERT INTO ge_settings(guild_id,enabled) VALUES(?,?) '
                      'ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled',(guild_id,int(on)))

    def review_channel(self,guild_id: int,channel_id: int):
        with self.connect() as c:
            c.execute('INSERT INTO ge_settings(guild_id,review_channel_id) VALUES(?,?) '
                      'ON CONFLICT(guild_id) DO UPDATE SET review_channel_id=excluded.review_channel_id',
                      (guild_id,channel_id))

    def channel(self,guild_id: int, channel_id: int, add: bool):
        with self.connect() as c:
            if add:
                c.execute('INSERT OR IGNORE INTO ge_channels(guild_id,channel_id) VALUES(?,?)',(guild_id,channel_id))
            else:
                c.execute('DELETE FROM ge_channels WHERE guild_id=? AND channel_id=?',(guild_id,channel_id))

    def approved(self,guild_id: int) -> set[str]:
        with self.connect() as c:
            return {str(r[0]) for r in c.execute('SELECT variant FROM ge_rules WHERE guild_id=?',(guild_id,))}

    def approve(self,guild_id: int, variant: str, admin_id: int):
        with self.connect() as c:
            c.execute('INSERT INTO ge_rules VALUES(?,?,?,?) ON CONFLICT(guild_id,variant) '
                      'DO UPDATE SET approved_by=excluded.approved_by,approved_ts=excluded.approved_ts',
                      (guild_id,variant,admin_id,time.time()))

    def record_case(self, guild_id: int, message_id: int, channel_id: int, author_id: int,
                    evidence: str, reason: str, masked: str, confidence: str,
                    source: str, *, state='queued', now=None) -> int:
        now = time.time() if now is None else now
        with self.connect() as c:
            c.execute('''INSERT INTO ge_cases
                (guild_id,message_id,channel_id,author_id,original,latest,reason,masked,confidence,
                 source,state,created_ts,updated_ts,due_ts)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(guild_id,message_id) DO UPDATE SET
                 latest=excluded.latest, reason=excluded.reason,masked=excluded.masked,
                 confidence=excluded.confidence,source=excluded.source,
                 updated_ts=excluded.updated_ts,
                 state=CASE WHEN ge_cases.state='confirmed' THEN 'confirmed' ELSE excluded.state END,
                 due_ts=CASE WHEN ge_cases.state='confirmed' THEN NULL ELSE excluded.due_ts END''',
                (guild_id,message_id,channel_id,author_id,evidence[:1500],evidence[:1500],
                 reason,masked,confidence,source,state,now,now,now+REVIEW_DELAY if state=='queued' else None))
            row=c.execute('SELECT id FROM ge_cases WHERE guild_id=? AND message_id=?',
                          (guild_id,message_id)).fetchone()
            return int(row['id'])

    def case_for_message(self,guild_id: int,message_id: int):
        with self.connect() as c:
            return c.execute('SELECT * FROM ge_cases WHERE guild_id=? AND message_id=?',
                             (guild_id,message_id)).fetchone()

    def set_latest(self, guild_id: int, message_id: int, latest: str, *, due_reset=False):
        with self.connect() as c:
            if due_reset:
                c.execute('UPDATE ge_cases SET latest=?,updated_ts=?,due_ts=? WHERE guild_id=? '
                          'AND message_id=? AND state=\'queued\'',
                          (latest[:1500],time.time(),time.time()+REVIEW_DELAY,guild_id,message_id))
            else:
                c.execute('UPDATE ge_cases SET latest=?,updated_ts=? WHERE guild_id=? AND message_id=?',
                          (latest[:1500],time.time(),guild_id,message_id))

    def due(self,now=None,limit=25):
        now=time.time() if now is None else now
        with self.connect() as c:
            return c.execute('SELECT * FROM ge_cases WHERE state=\'queued\' AND due_ts<=? '
                             'ORDER BY due_ts LIMIT ?',(now,limit)).fetchall()

    def mark(self,case_id: int,status: str):
        assert status in ('review','confirmed','closed','queued')
        with self.connect() as c:
            c.execute('UPDATE ge_cases SET state=?,due_ts=NULL,updated_ts=? WHERE id=?',
                      (status,time.time(),case_id))

    def next_violation(self,guild_id: int,user_id: int,*,now=None) -> int:
        now=time.time() if now is None else now
        with self.connect() as c:
            row=c.execute('SELECT count,last_ts FROM ge_streaks WHERE guild_id=? AND user_id=?',
                          (guild_id,user_id)).fetchone()
        if row and now-float(row['last_ts'])<=EVIDENCE_TTL:
            return int(row['count'])+1
        return 1

    def violation(self,guild_id: int,user_id: int,action: str,*,now=None):
        now=time.time() if now is None else now
        with self.connect() as c:
            previous=c.execute('SELECT count,last_ts FROM ge_streaks WHERE guild_id=? AND user_id=?',
                               (guild_id,user_id)).fetchone()
            count=int(previous['count'])+1 if previous and now-float(previous['last_ts'])<=EVIDENCE_TTL else 1
            c.execute('INSERT INTO ge_streaks(guild_id,user_id,count,last_ts) VALUES(?,?,?,?) '
                      'ON CONFLICT(guild_id,user_id) DO UPDATE SET count=excluded.count,last_ts=excluded.last_ts',
                      (guild_id,user_id,count,now))
            c.execute('INSERT INTO ge_violations(guild_id,user_id,action,created_ts) VALUES(?,?,?,?)',
                      (guild_id,user_id,action,now))

    def note_log(self,case_id:int,channel_id:int,message_id:int):
        with self.connect() as c:
            c.execute('UPDATE ge_cases SET staff_channel_id=?,staff_message_id=? WHERE id=?',
                      (channel_id,message_id,case_id))

    def expired_logs(self, now=None, limit=50):
        cutoff=(time.time() if now is None else now)-EVIDENCE_TTL
        with self.connect() as c:
            return c.execute('SELECT * FROM ge_cases WHERE created_ts<? AND staff_message_id IS NOT NULL '
                             'ORDER BY created_ts LIMIT ?', (cutoff,limit)).fetchall()

    def clearstrikes(self,guild_id: int,user_id: int) -> int:
        with self.connect() as c:
            result=c.execute('DELETE FROM ge_violations WHERE guild_id=? AND user_id=?',
                             (guild_id,user_id))
            count=c.execute('DELETE FROM ge_streaks WHERE guild_id=? AND user_id=?',
                            (guild_id,user_id)).rowcount
            return max(result.rowcount, count)

    def purge(self, now=None):
        now=time.time() if now is None else now
        cutoff=now-EVIDENCE_TTL
        with self.connect() as c:
            # Keep non-sensitive aggregate enforcement totals, never old user IDs.
            for row in c.execute('SELECT guild_id, COUNT(*) AS qty FROM ge_violations '
                                 'WHERE created_ts<? GROUP BY guild_id',(cutoff,)).fetchall():
                c.execute('INSERT INTO ge_totals(guild_id,expired_violations) VALUES(?,?) '
                          'ON CONFLICT(guild_id) DO UPDATE SET '
                          'expired_violations=expired_violations+excluded.expired_violations',
                          (row['guild_id'],row['qty']))
            c.execute('DELETE FROM ge_violations WHERE created_ts<?',(cutoff,))
            c.execute('DELETE FROM ge_streaks WHERE last_ts<?',(cutoff,))
            c.execute('DELETE FROM ge_cases WHERE created_ts<?',(cutoff,))
