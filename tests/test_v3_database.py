"""3.0 SQL migrations must never discard data owned by 2.0."""
from datetime import timedelta
import sqlite3

import config
import quarantine_store as store


def test_upgrade_v2_and_new_quarantine_permission(tmp_path):
    path = tmp_path / 'gt_bot.sqlite3'
    config.initialize(path)
    config.save_settings(111, 222, path)
    config.save_staff_role(config.StaffRole(333, True, True, False, True), path)
    config.record_action('ban', 111, 777, 888, 'old', db_path=path)
    config.initialize(path)
    assert config.get_settings(path) == config.ServerSettings(111, 222)
    assert not config.get_staff_roles(path)[333].can_quarantine
    config.save_quarantine_role(444, path)
    assert config.get_settings(path).quarantine_role_id == 444
    role = config.StaffRole(333, True, True, False, True, True)
    config.save_staff_role(role, path)
    assert config.get_staff_roles(path)[333].permits('unquarantine')
    assert config.get_staff_roles(path)[333].permits('quarantine')
    config.record_action('quarantine', 111, 777, 888, 'new', 86400, path)
    config.record_action('unquarantine', 111, 777, 888, 'released', None, path)
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT action FROM moderation_history ORDER BY id').fetchall() == [
            ('ban',), ('quarantine',), ('unquarantine',)]


def test_v2_schema_with_no_new_columns_retains_history(tmp_path):
    path = tmp_path / 'old.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.executescript('''
            CREATE TABLE server_settings(singleton INTEGER PRIMARY KEY, guild_id INTEGER, log_channel_id INTEGER);
            INSERT INTO server_settings VALUES(1,123,234);
            CREATE TABLE staff_roles(role_id INTEGER PRIMARY KEY,can_kick INTEGER,can_ban INTEGER,can_mute INTEGER,can_embed INTEGER);
            INSERT INTO staff_roles VALUES(345,1,1,0,1);
            CREATE TABLE moderation_history(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL CHECK (action IN ('kick','ban','mute','unban')),
                guild_id INTEGER,moderator_id INTEGER,target_id INTEGER,reason TEXT,
                duration_seconds INTEGER,created_at TEXT);
            INSERT INTO moderation_history VALUES(15,'unban',123,345,456,'preserved',NULL,'2026-11-17T18:00:00+00:00');
        ''')
    config.initialize(path)
    config.initialize(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT id,reason FROM moderation_history').fetchone() == (15, 'preserved')
    assert config.get_staff_roles(path)[345].can_quarantine is False
    assert config.get_settings(path).quarantine_role_id is None


def test_quarantine_sqlite_record_survives_restart_and_preserves_first_roles(tmp_path, monkeypatch):
    path = tmp_path / 'gt_bot.sqlite3'
    monkeypatch.setenv('GT_BOT_DATABASE_PATH', str(path))
    config.initialize()
    expiry = store.utcnow() + timedelta(days=1)
    store.insert(101, 202, 303, 'rule', [404, 505], '2026-11-17T18:00:00+00:00', expiry)
    store.update(101, 202, status='active')
    store.update(101, 202, expires_at=expiry + timedelta(days=1))
    saved = store.get(101, 202)
    assert saved.original_roles == (404, 505)
    assert saved.status == 'active'
    assert saved.expires_at == expiry + timedelta(days=1)
    assert saved.eligible
    store.update(101, 202, eligible=False)
    assert store.get(101, 202).eligible is False
    store.delete(101, 202)
    assert store.get(101, 202) is None


def test_overwrite_snapshots_record_and_update_admin_changes(tmp_path, monkeypatch):
    monkeypatch.setenv('GT_BOT_DATABASE_PATH', str(tmp_path/'gt_bot.sqlite3'))
    config.initialize()
    store.save_overwrite(1, 2, 'member', 3, None)
    assert store.get_overwrites(1, 'member', 3) == [(2, None)]
    store.save_overwrite(1, 2, 'member', 3, True)
    assert store.get_overwrites(1, 'member', 3) == [(2, True)]
    store.remove_overwrite(1, 2, 'member', 3)
    assert store.get_overwrites(1, 'member', 3) == []
