import sqlite3

import pytest

import config


def test_init_idempotent(tmp_path):
    path = tmp_path / "nested" / "gt_bot.sqlite3"
    config.initialize(path)
    config.initialize(path)
    assert path.exists()
    assert config.get_settings(path) is None
    assert config.ready(path) is False


def test_server_settings_roundtrip(tmp_path):
    path = tmp_path / "gt_bot.sqlite3"
    config.initialize(path)
    config.save_settings(123456789012345678, 987654321098765432, path)
    assert config.ready(path)
    assert config.get_settings(path) == config.ServerSettings(123456789012345678, 987654321098765432)
    config.save_settings(123456789012345678, 888888888888888888, path)
    assert config.get_settings(path).log_channel_id == 888888888888888888


def test_staff_roles_roundtrip(tmp_path):
    path = tmp_path / "gt_bot.sqlite3"
    config.initialize(path)
    role = config.StaffRole(111111111111111111, True, False, True)
    config.save_staff_role(role, path)
    assert config.get_staff_roles(path)[role.role_id] == role
    assert role.permits("kick")
    assert not role.permits("ban")
    assert not role.permits("unban")
    config.save_staff_role(config.StaffRole(role.role_id, False, True, False), path)
    assert config.get_staff_roles(path)[role.role_id].can_ban
    config.delete_staff_role(role.role_id, path)
    assert not config.get_staff_roles(path)


def test_utility_command_roles_roundtrip_separately_from_moderation_roles(tmp_path):
    path = tmp_path / "gt_bot.sqlite3"
    config.initialize(path)
    role = config.UtilityCommandRole(
        role_id=123456789012345678,
        can_roblox_status=True,
        can_manual_verify=True,
        can_blackticket=True,
    )
    config.save_utility_command_role(role, path)
    saved = config.get_utility_command_roles(path)[role.role_id]
    assert saved.can_roblox_status is True
    assert saved.can_manual_verify is True
    assert saved.permits("roblox_status")
    assert saved.permits("manual_verify")
    assert saved.can_blackticket is True
    assert saved.permits("blackticket")
    assert role.role_id not in config.get_staff_roles(path)


def test_history_persists(tmp_path):
    path = tmp_path / "gt_bot.sqlite3"
    config.initialize(path)
    config.record_action("mute", 123, 456, 789, "rule violation", 3600, path)
    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT action, target_id, reason, duration_seconds, created_at FROM moderation_history").fetchone()
    assert row[:4] == ("mute", 789, "rule violation", 3600)
    assert row[4].endswith("+00:00")


def test_reject_invalid_values(tmp_path):
    path = tmp_path / "gt_bot.sqlite3"
    config.initialize(path)
    with pytest.raises(ValueError):
        config.save_settings(0, 33, path)
    with pytest.raises(ValueError):
        config.save_staff_role(config.StaffRole(-1, True, True, True), path)
    with pytest.raises(ValueError):
        config.record_action("embed", 1, 2, 3, "no", None, path)


def test_sqlite_id_overflow_rejected(tmp_path):
    path = tmp_path / "gt_bot.sqlite3"
    config.initialize(path)
    with pytest.raises(ValueError):
        config.save_settings(2**64 - 1, 99, path)
    with pytest.raises(ValueError):
        config.save_staff_role(config.StaffRole(2**64 - 1, True, False, False), path)


def test_existing_utility_role_table_migrates_blackticket_permission_without_reset(tmp_path):
    path = tmp_path / "legacy-utility.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE utility_command_roles (
            role_id INTEGER PRIMARY KEY CHECK(role_id>0),
            can_roblox_status INTEGER NOT NULL DEFAULT 0,
            can_manual_verify INTEGER NOT NULL DEFAULT 0
        )""")
        conn.execute("INSERT INTO utility_command_roles VALUES (123456789,1,1)")
    config.initialize(path)
    role = config.get_utility_command_roles(path)[123456789]
    assert role.can_roblox_status is True
    assert role.can_manual_verify is True
    assert role.can_blackticket is False
    config.save_utility_command_role(config.UtilityCommandRole(
        role_id=123456789, can_roblox_status=True, can_manual_verify=True,
        can_blackticket=True,
    ), path)
    assert config.get_utility_command_roles(path)[123456789].permits("blackticket")
