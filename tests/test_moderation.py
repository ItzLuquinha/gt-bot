"""Real discord.py imported; network calls mocked. Tests skip only if dependency absent."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest

discord = pytest.importorskip("discord")
pytest.importorskip("pytest_asyncio")

import config
import moderation


class Role:
    def __init__(self, role_id, position):
        self.id, self.position = role_id, position

    def __le__(self, other):
        return (self.position, self.id) <= (other.position, other.id)


class Member:
    def __init__(self, mid, roles=None, *, admin=False, bot=False, perms=True):
        self.id, self.bot = mid, bot
        self.roles = [Role(0, 0)] + (roles or [])
        self.top_role = max(self.roles, key=lambda r: (r.position, r.id))
        self.guild_permissions = NS(
            kick_members=perms, ban_members=perms, moderate_members=perms, administrator=admin
        )
        self.edit = AsyncMock()
        self.send = AsyncMock()


class MockNotFound(Exception):
    pass


class Guild:
    def __init__(self, actor, bot_member, target=None):
        self.id, self.owner_id, self.name = 123456789012345678, 999999999999999999, "Test Server"
        self.me = bot_member
        self.actor = actor
        self.target = target
        self.kick = AsyncMock()
        self.ban = AsyncMock()
        self.unban = AsyncMock()
        self.fetch_ban = AsyncMock(side_effect=MockNotFound())
        self.get_channel = lambda _channel_id: None

    async def fetch_member(self, mid):
        if mid == self.actor.id:
            return self.actor
        if self.target and mid == self.target.id:
            return self.target
        raise MockNotFound()


class Context:
    def __init__(self, guild, actor):
        self.guild, self.author = guild, actor
        self.message = NS(reference=None)
        self.responses = []

    async def send(self, content, **kwargs):
        self.responses.append(content)


@pytest.fixture
def service(monkeypatch, tmp_path):
    db = tmp_path / "gt_bot.sqlite3"
    monkeypatch.setenv("GT_BOT_DATABASE_PATH", str(db))
    config.initialize()
    config.save_settings(123456789012345678, 222222222222222222)
    # make isinstance(ctx.author, discord.Member) accept the fake Member class
    monkeypatch.setattr(moderation.discord, "Member", Member)
    monkeypatch.setattr(moderation.discord, "NotFound", MockNotFound)
    monkeypatch.setattr(moderation, "_send_dm", AsyncMock())
    monkeypatch.setattr(moderation, "_send_log", AsyncMock(return_value=True))
    actor = Member(333333333333333333, [Role(111111111111111111, 30)])
    bot_member = Member(444444444444444444, [Role(555555555555555555, 90)], bot=True)
    target = Member(666666666666666666, [Role(777777777777777777, 10)])
    guild = Guild(actor, bot_member, target)
    bot = NS(user=bot_member, fetch_user=AsyncMock(return_value=NS(id=target.id, bot=False, send=AsyncMock())))
    ctx = Context(guild, actor)
    config.save_staff_role(config.StaffRole(111111111111111111, True, True, True))
    return moderation.ModerationService(bot), ctx, guild, target


@pytest.mark.asyncio
async def test_kick_success(service):
    bot, ctx, guild, target = service
    await bot.execute(ctx, "kick", f"{target.id} violation")
    assert ctx.responses == [f"✓ Kicked <@{target.id}>."]
    guild.kick.assert_awaited_once()


@pytest.mark.asyncio
async def test_mute_replaces_expiration(service):
    bot, ctx, _, target = service
    await bot.execute(ctx, "mute", f"<@{target.id}> 30m violation")
    assert ctx.responses == [f"✓ Muted <@{target.id}> for 30m."]
    assert target.edit.await_args.kwargs["timed_out_until"].tzinfo is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("duration,expected_seconds,display", [
    ("1s", 1, "1s"),
    ("1000s", 1000, "1000s"),
    ("100000s", 100000, "100000s"),
    ("10 mins", 600, "10m"),
    ("1d", 86400, "1d"),
    ("1w", 604800, "1w"),
    ("1h30m", 5400, "1h30m"),
    ("4w", 2419200, "4w"),
])
async def test_mute_new_duration_formats_apply_expected_timeout(service, duration, expected_seconds, display):
    from datetime import timedelta

    bot, ctx, _, target = service
    before = moderation.discord.utils.utcnow()
    await bot.execute(ctx, "mute", f"<@{target.id}> {duration} rule violation")
    after = moderation.discord.utils.utcnow()
    target.edit.assert_awaited_once()
    until = target.edit.await_args.kwargs["timed_out_until"]
    assert before + timedelta(seconds=expected_seconds - 1) <= until
    assert until <= after + timedelta(seconds=expected_seconds + 1)
    assert ctx.responses == [f"✓ Muted <@{target.id}> for {display}."]


@pytest.mark.asyncio
async def test_mute_rejects_oversized_timeout_without_punishment(service):
    bot, ctx, _, target = service
    await bot.execute(ctx, "mute", f"<@{target.id}> 5w rule violation")
    target.edit.assert_not_awaited()
    assert "28d" in ctx.responses[0]


@pytest.mark.asyncio
async def test_ban_zero_deleted_messages(service):
    bot, ctx, guild, target = service
    await bot.execute(ctx, "ban", f"{target.id} rule violation")
    assert guild.ban.await_args.kwargs["delete_message_seconds"] == 0
    assert ctx.responses[0] == f"✓ Banned <@{target.id}>."


@pytest.mark.asyncio
async def test_ban_user_who_left(service):
    bot, ctx, guild, target = service
    guild.target = None
    await bot.execute(ctx, "ban", f"{target.id} investigation")
    guild.ban.assert_awaited_once()
    assert ctx.responses[0].startswith("✓ Banned")


@pytest.mark.asyncio
async def test_reject_already_banned(service):
    bot, ctx, guild, target = service
    guild.target = None
    guild.fetch_ban = AsyncMock(return_value=object())
    await bot.execute(ctx, "ban", str(target.id))
    guild.ban.assert_not_awaited()
    assert ctx.responses == ["✕ User already banned."]


@pytest.mark.asyncio
async def test_refuses_protected_staff(service):
    bot, ctx, guild, target = service
    config.save_staff_role(config.StaffRole(target.roles[-1].id, True, False, True))
    await bot.execute(ctx, "kick", str(target.id))
    assert ctx.responses == ["✕ Staff members are protected."]
    guild.kick.assert_not_awaited()


@pytest.mark.asyncio
async def test_refuses_higher_role(service):
    bot, ctx, guild, target = service
    target.top_role = Role(123123123123123123, 40)
    await bot.execute(ctx, "kick", str(target.id))
    assert "equal or higher role" in ctx.responses[0]


@pytest.mark.asyncio
async def test_refuses_bot_target(service):
    bot, ctx, guild, target = service
    target.bot = True
    await bot.execute(ctx, "ban", str(target.id))
    assert ctx.responses == ["✕ Bots cannot be targeted."]


@pytest.mark.asyncio
async def test_refuses_admin_timeout(service):
    bot, ctx, guild, target = service
    target.guild_permissions.administrator = True
    await bot.execute(ctx, "mute", f"{target.id} 1h")
    assert ctx.responses == ["✕ Administrators cannot be muted."]


@pytest.mark.asyncio
async def test_cooldown_starts_on_invalid_usage(service):
    bot, ctx, guild, target = service
    await bot.execute(ctx, "mute", "")
    await bot.execute(ctx, "mute", f"{target.id} 5m")
    assert ctx.responses == ["✕ Member required.", "✕ Command cooldown: 3s."]
    target.edit.assert_not_awaited()


@pytest.mark.asyncio
async def test_log_failure_warns_but_action_succeeds(service, monkeypatch):
    bot, ctx, guild, target = service
    monkeypatch.setattr(moderation, "_send_log", AsyncMock(return_value=False))
    await bot.execute(ctx, "kick", str(target.id))
    assert ctx.responses == [f"✓ Kicked <@{target.id}>. ⚠ Log failed."]
    guild.kick.assert_awaited_once()


@pytest.mark.asyncio
async def test_unconfigured_locks_commands(service):
    bot, ctx, guild, target = service
    with config.connect() as conn:
        conn.execute("DELETE FROM server_settings")
    await bot.execute(ctx, "kick", str(target.id))
    assert ctx.responses == ["✕ Server not configured."]
    guild.kick.assert_not_awaited()


def test_highest_role_determines_permissions():
    staff = {
        101: config.StaffRole(101, False, True, False),
        202: config.StaffRole(202, True, False, False),
    }
    member = Member(123, [Role(101, 30), Role(202, 70)])
    assert moderation.top_configured_role(member, staff).role_id == 202
    assert moderation.author_allowed(member, "kick", staff)
    assert not moderation.author_allowed(member, "ban", staff)


def test_configured_role_delegates_without_actor_native_discord_permission():
    staff = {101: config.StaffRole(101, True, True, True)}
    member = Member(123, [Role(101, 80)], perms=False)
    assert moderation.author_allowed(member, "kick", staff)
    assert moderation.author_allowed(member, "ban", staff)
    assert moderation.author_allowed(member, "mute", staff)
    assert moderation.author_allowed(member, "unban", staff)


def test_configured_role_cannot_use_ungranted_action_even_with_native_permission():
    staff = {101: config.StaffRole(101, True, False, False)}
    member = Member(123, [Role(101, 80)], perms=True)
    assert moderation.author_allowed(member, "kick", staff)
    assert not moderation.author_allowed(member, "ban", staff)
    assert not moderation.author_allowed(member, "mute", staff)


@pytest.mark.asyncio
async def test_delegated_kick_calls_bot_without_actor_kick_members_permission(service):
    bot, ctx, guild, target = service
    ctx.author.guild_permissions.kick_members = False
    await bot.execute(ctx, "kick", str(target.id))
    guild.kick.assert_awaited_once()
    assert ctx.responses[0].startswith("✓ Kicked")


@pytest.mark.asyncio
async def test_unban_success_uses_ban_permission(service):
    bot, ctx, guild, target = service
    guild.fetch_ban = AsyncMock(return_value=NS(user=NS(id=target.id, bot=False, send=AsyncMock())))
    await bot.execute(ctx, "unban", f"{target.id} Appeal accepted")
    guild.unban.assert_awaited_once()
    assert ctx.responses == [f"✓ Unbanned <@{target.id}>."]
    assert guild.ban.await_count == 0


@pytest.mark.asyncio
async def test_unban_non_banned_returns_specific_error(service):
    bot, ctx, guild, target = service
    await bot.execute(ctx, "unban", str(target.id))
    assert ctx.responses == ["✕ User is not banned."]
    guild.unban.assert_not_awaited()


@pytest.mark.asyncio
async def test_unban_rejects_banned_bot(service):
    bot, ctx, guild, target = service
    guild.fetch_ban = AsyncMock(return_value=NS(user=NS(id=target.id, bot=True)))
    await bot.execute(ctx, "unban", str(target.id))
    assert ctx.responses == ["✕ Bots cannot be targeted."]
    guild.unban.assert_not_awaited()


@pytest.mark.asyncio
async def test_unban_denied_when_ban_permission_absent(service):
    bot, ctx, guild, target = service
    config.save_staff_role(config.StaffRole(ctx.author.roles[-1].id, True, False, True, True))
    await bot.execute(ctx, "unban", str(target.id))
    assert ctx.responses == ["✕ Insufficient permissions."]
    guild.unban.assert_not_awaited()


@pytest.mark.asyncio
async def test_unmute_shares_mute_permission_and_removes_native_timeout(service):
    from datetime import timedelta
    bot, ctx, guild, target = service
    target.timed_out_until = discord.utils.utcnow() + timedelta(hours=1)
    await bot.execute(ctx, "unmute", f"<@{target.id}> Appeal accepted")
    target.edit.assert_awaited_once()
    assert target.edit.await_args.kwargs["timed_out_until"] is None
    assert ctx.responses == [f"✓ Unmuted <@{target.id}>."]


@pytest.mark.asyncio
async def test_unmute_refuses_equal_or_higher_target(service):
    from datetime import timedelta
    bot, ctx, guild, target = service
    target.top_role = Role(888888888888888888, 99)
    target.timed_out_until = discord.utils.utcnow() + timedelta(hours=1)
    await bot.execute(ctx, "unmute", f"<@{target.id}>")
    target.edit.assert_not_awaited()
    assert "equal or higher role" in ctx.responses[0]
