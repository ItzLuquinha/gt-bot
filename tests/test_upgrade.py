"""Migration tests run against a real pre-2.0 DB: never erase staff settings/history."""

import sqlite3

import config
from parsing import parse_action


def test_legacy_database_upgrade_retains_all_information(tmp_path):
    db = tmp_path / "gt_bot.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE server_settings (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                guild_id INTEGER NOT NULL, log_channel_id INTEGER NOT NULL
            );
            CREATE TABLE staff_roles (
                role_id INTEGER PRIMARY KEY,
                can_kick INTEGER NOT NULL, can_ban INTEGER NOT NULL, can_mute INTEGER NOT NULL
            );
            CREATE TABLE moderation_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL CHECK (action IN ('kick','ban','mute')),
                guild_id INTEGER NOT NULL, moderator_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL, reason TEXT NOT NULL,
                duration_seconds INTEGER, created_at TEXT NOT NULL
            );
            INSERT INTO server_settings VALUES (1, 111111111111111111, 222222222222222222);
            INSERT INTO staff_roles VALUES (333333333333333333, 1, 1, 0);
            INSERT INTO moderation_history VALUES
              (12,'ban',111111111111111111,444444444444444444,555555555555555555,
               'Reason preserved', NULL,'2026-11-17T17:00:00+00:00');
        """)

    config.initialize(db)
    config.initialize(db)
    assert config.get_settings(db).guild_id == 111111111111111111
    role = config.get_staff_roles(db)[333333333333333333]
    assert role.can_ban and role.can_kick and not role.can_mute
    assert role.can_embed is False  # Old staff don't silently gain announcements.
    assert role.permits("unban")
    assert not role.permits("embed")
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT * FROM moderation_history WHERE id = 12").fetchone()
        assert row[1] == "ban"
        assert row[5] == "Reason preserved"
    config.record_action("unban", 111111111111111111, 444444444444444444,
                         555555555555555555, "Appeal accepted", db_path=db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM moderation_history").fetchone()[0] == 2


def test_embed_permission_independent_of_ban(tmp_path):
    db = tmp_path / "gt_bot.sqlite3"
    config.initialize(db)
    config.save_staff_role(config.StaffRole(101, True, False, False, True), db)
    role = config.get_staff_roles(db)[101]
    assert role.permits("embed") and role.permits("kick")
    assert not role.permits("ban") and not role.permits("unban")
    config.save_staff_role(config.StaffRole(101, False, True, True, False), db)
    role = config.get_staff_roles(db)[101]
    assert not role.permits("embed") and role.permits("unban")


def test_unban_parsed_like_ban():
    item = parse_action("unban", "123456789012345678 Appeal approved")
    assert item.target_id == 123456789012345678
    assert item.reason == "Appeal approved"
    assert item.duration_seconds is None
