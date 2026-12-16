"""Offline tests for Roblox update configuration, detection and delivery queue."""
from pathlib import Path
import ast

import pytest

import config
import roblox_updates_store as store
from roblox_update_sources import parse_android_build_record

ROOT = Path(__file__).resolve().parents[1]


def new_db(tmp_path):
    path = tmp_path / "gt_bot.sqlite3"
    config.initialize(path)
    return path


def test_roblox_tracker_defaults_and_settings_roundtrip(tmp_path):
    path = new_db(tmp_path)
    settings = store.get_settings(path)
    assert settings.channel_id is None
    assert settings.enabled_platforms == {"windows", "macos", "android", "ios"}

    store.save_settings(123456, {"windows", "android"}, path)
    settings = store.get_settings(path)
    assert settings.channel_id == 123456
    assert settings.enabled_platforms == {"windows", "android"}

    config.initialize(path)
    assert store.get_settings(path) == settings


def test_roblox_tracker_rejects_invalid_channel_and_platform(tmp_path):
    path = new_db(tmp_path)
    with pytest.raises(ValueError):
        store.save_settings(0, {"windows"}, path)
    with pytest.raises(ValueError):
        store.save_settings(123, {"windows", "xbox"}, path)


def test_first_version_is_silent_and_change_creates_one_pending_event(tmp_path):
    path = new_db(tmp_path)
    assert store.observe_version("windows", "build-a", "0.700.0", "Build: build-a", path) is None
    assert store.pending_events(path) == []

    event_id = store.observe_version("windows", "build-b", "0.701.0", "Build: build-b", path)
    assert isinstance(event_id, int)
    assert store.observe_version("windows", "build-b", "0.701.0", "Build: build-b", path) is None
    pending = store.pending_events(path)
    assert len(pending) == 1
    assert pending[0]["id"] == event_id
    assert pending[0]["old_version"] == "0.700.0"
    assert pending[0]["new_version"] == "0.701.0"

    store.mark_event_sent(event_id, path)
    assert store.pending_events(path) == []


def test_desktop_rebuild_can_announce_even_if_display_version_same(tmp_path):
    path = new_db(tmp_path)
    store.observe_version("macos", "build-1", "0.700.0", "Build: build-1", path)
    event_id = store.observe_version("macos", "build-2", "0.700.0", "Build: build-2", path)
    assert event_id is not None
    assert store.pending_events(path)[0]["details"] == "Build: build-2"


def test_reenable_platform_resets_silent_baseline_and_disable_clears_pending(tmp_path):
    path = new_db(tmp_path)
    store.save_settings(555, {"windows", "ios"}, path)
    store.observe_version("ios", "1.0", "1.0", db_path=path)
    store.observe_version("ios", "1.1", "1.1", db_path=path)
    assert len(store.pending_events(path)) == 1

    store.save_settings(555, {"windows"}, path)
    assert store.pending_events(path) == []
    store.save_settings(555, {"windows", "ios"}, path)
    assert store.current_version("ios", path) is None
    assert store.health_status(path)["ios"]["last_success_at"] is None
    assert store.observe_version("ios", "1.1", "1.1", db_path=path) is None
    assert store.pending_events(path) == []


def test_disabling_channel_clears_pending_events_and_version_baselines(tmp_path):
    path = new_db(tmp_path)
    store.save_settings(333, {"windows"}, path)
    store.observe_version("windows", "build-a", "0.700.0", db_path=path)
    store.observe_version("windows", "build-b", "0.701.0", db_path=path)
    assert store.pending_events(path)

    store.save_settings(None, {"windows"}, path)
    assert store.pending_events(path) == []
    assert store.current_version("windows", path) is None
    assert store.health_status(path)["windows"]["last_success_at"] is None

    store.save_settings(333, {"windows"}, path)
    assert store.observe_version("windows", "build-b", "0.701.0", db_path=path) is None
    assert store.pending_events(path) == []


def test_android_build_feed_parser_uses_identity_display_version_and_code():
    parsed = parse_android_build_record({
        "version": "2.744.1081",
        "displayVersion": "2.744.1081",
        "versionCode": 274410810,
        "releasedAt": "2026-11-18T12:00:00.000Z",
    })
    assert parsed["version_key"] == "2.744.1081:274410810"
    assert parsed["version_label"] == "2.744.1081"
    assert "Version code: 274410810" in parsed["details"]
    assert "rbxoffsets.com" in parsed["details"]


def test_android_build_feed_parser_rejects_missing_version():
    with pytest.raises(ValueError):
        parse_android_build_record({"version": None, "displayVersion": None})


def test_android_health_state_records_success_and_preserves_it_after_failure(tmp_path):
    path = new_db(tmp_path)
    store.record_check("android", success=True, source_url="https://example.test/version", db_path=path)
    success = store.health_status(path)["android"]["last_success_at"]
    assert success
    store.record_check("android", success=False, error="upstream timeout", db_path=path)
    state = store.health_status(path)["android"]
    assert state["last_success_at"] == success
    assert state["last_error"] == "upstream timeout"
    store.record_check("android", success=True, source_url="https://example.test/version", db_path=path)
    assert store.health_status(path)["android"]["last_error"] == ""


def test_main_registers_update_monitor_and_keeps_rpg_paused():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    calls = [node.func.id for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
    assert "roblox_updates" in imports
    assert "register_roblox_update_listeners" in calls
    assert "pure_run" not in imports


def test_setup_wizard_includes_roblox_tracker_configuration():
    tree = ast.parse((ROOT / "setup.py").read_text(encoding="utf-8"))
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert "configure_roblox_updates" in functions
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    assert "configure_roblox_updates" in ast.unparse(main)


def test_setup_wizard_exposes_separate_utility_role_permissions():
    source = (ROOT / "setup.py").read_text(encoding="utf-8")
    assert "Allow /robloxstatus and !robloxstatus?" in source
    assert "Allow /verify and !verify" in source
    tree = ast.parse(source)
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert "configure_utility_command_roles" in functions
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    assert "configure_utility_command_roles" in ast.unparse(main)


def test_main_registers_admin_utility_commands_and_keeps_rpg_paused():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "admin_utility_commands" in source
    assert "register_admin_utility_commands(bot)" in source
    assert "The Pure Run RPG is paused" in source


def test_android_source_uses_json_build_feed_not_google_play_html_parser():
    source = (ROOT / "roblox_updates.py").read_text(encoding="utf-8")
    assert "https://www.rbxoffsets.com/api/v1/android/version" in source
    assert "softwareVersion" not in source
