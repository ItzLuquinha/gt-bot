from types import SimpleNamespace

import pytest

import config
from utility_access import (
    manual_verified_role_id,
    member_has_utility_permission,
)


def _member(guild, member_id, roles=(), *, administrator=False):
    return SimpleNamespace(
        id=member_id,
        guild=guild,
        roles=list(roles),
        guild_permissions=SimpleNamespace(administrator=administrator),
    )


def test_utility_access_is_admin_or_explicit_setup_role(tmp_path, monkeypatch):
    db = tmp_path / "gt_bot.sqlite3"
    monkeypatch.setenv("GT_BOT_DATABASE_PATH", str(db))
    config.initialize()
    guild = SimpleNamespace(id=100, owner_id=101)
    config.save_settings(100, 200)
    configured_role = SimpleNamespace(id=300)
    config.save_utility_command_role(config.UtilityCommandRole(
        role_id=300,
        can_roblox_status=True,
        can_manual_verify=False,
        can_blackticket=True,
    ))

    delegated = _member(guild, 400, [configured_role])
    admin = _member(guild, 401, administrator=True)
    ordinary = _member(guild, 402)

    assert member_has_utility_permission(guild, delegated, "roblox_status")
    assert not member_has_utility_permission(guild, delegated, "manual_verify")
    assert member_has_utility_permission(guild, delegated, "blackticket")
    assert member_has_utility_permission(guild, admin, "manual_verify")
    assert member_has_utility_permission(guild, _member(guild, 101), "roblox_status")
    assert not member_has_utility_permission(guild, ordinary, "roblox_status")


def test_manual_verify_target_role_comes_from_security_setup(tmp_path, monkeypatch):
    from security_store import save_security
    monkeypatch.setenv("GT_BOT_DATABASE_PATH", str(tmp_path / "studio.sqlite3"))
    config.initialize()
    assert manual_verified_role_id() is None
    save_security(verify_channel_id=10, verified_role_id=20, honeypot_channel_id=None)
    assert manual_verified_role_id() == 20


def test_discord_command_registration_exposes_both_prefix_and_slash_commands(tmp_path, monkeypatch):
    discord = pytest.importorskip("discord")
    from discord.ext import commands
    from admin_utility_commands import register_commands

    db = tmp_path / "gt_bot.sqlite3"
    monkeypatch.setenv("GT_BOT_DATABASE_PATH", str(db))
    config.initialize()
    config.save_settings(100, 200)
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    register_commands(bot)
    assert bot.get_command("robloxstatus") is not None
    assert bot.get_command("verify") is not None
    guild_ref = discord.Object(id=100)
    assert bot.tree.get_command("robloxstatus", guild=guild_ref) is not None
    assert bot.tree.get_command("verify", guild=guild_ref) is not None


def test_manual_verification_only_requires_bot_above_the_role_being_granted():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "admin_utility_commands.py").read_text(encoding="utf-8")
    assert "role >= bot_member.top_role" in source
    assert "fresh_target.top_role >= bot_member.top_role" not in source

