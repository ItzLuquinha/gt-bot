"""Discord moderation commands, permission checks, DMs, and audit logging."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import sqlite3
import time
from typing import Any

import discord
from discord.ext import commands

import config
from parsing import InputError, ParsedAction, extract_target, parse_action

LOGGER = logging.getLogger("gt_bot.moderation")
STAFF_AUTH_BUILD = "delegated-staff-2026-11-18-v1"
MUTE_ROUTE_BUILD = "2026-11-18-10s-command-5.2.1"
COOLDOWN_SECONDS = 3.0
REQUIRED_PERMISSIONS = {
    "kick": "kick_members",
    "ban": "ban_members",
    "unban": "ban_members",
    "mute": "moderate_members",
    "unmute": "moderate_members",
}
PAST_TENSE = {"kick": "Kicked", "ban": "Banned", "mute": "Muted", "unmute": "Unmuted", "unban": "Unbanned"}


class UserFacingError(Exception):
    """Safe, concise error to show in a Discord text response."""


class Cooldowns:
    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.last: dict[tuple[int, int, str], float] = {}

    def take(self, guild_id: int, actor_id: int, action: str) -> bool:
        """Record immediately; invalid usage consumes the cooldown too."""
        key = guild_id, actor_id, action
        now = self.clock()
        previous = self.last.get(key)
        if previous is not None and now - previous < COOLDOWN_SECONDS:
            return False
        self.last[key] = now
        # Periodic bounded cleanup, not one timer/task per command.
        if len(self.last) > 2000:
            self.last = {k: v for k, v in self.last.items() if now - v < COOLDOWN_SECONDS}
        return True


def top_configured_role(member: Any, roles: dict[int, config.StaffRole]) -> config.StaffRole | None:
    """Discord role hierarchy, not union of permissions, governs access."""
    matches = [r for r in member.roles if r.id in roles]
    if not matches:
        return None
    highest = max(matches, key=lambda r: (r.position, r.id))
    return roles[highest.id]


def author_allowed(member: Any, action: str, staff_roles: dict[int, config.StaffRole]) -> bool:
    """Authorize commands by saved staff policy, not the actor's Discord powers.

    A configured role delegates permission to ASK GT Bot to perform the
    action. Discord checks the BOT's actual guild permissions when it acts,
    and check_target() enforces both the actor's and the bot's role hierarchy.
    The highest configured role remains authoritative if a member has several.
    """
    if action not in REQUIRED_PERMISSIONS:
        return False
    if getattr(member.guild_permissions, "administrator", False):
        return True
    staff_role = top_configured_role(member, staff_roles)
    return staff_role is not None and staff_role.permits(action)


def protected_staff(member: Any, staff_roles: dict[int, config.StaffRole]) -> bool:
    return any(role.id in staff_roles for role in member.roles)


def check_target(
    guild: Any,
    actor: Any,
    bot_member: Any,
    target: Any,
    action: str,
    staff_roles: dict[int, config.StaffRole],
) -> None:
    """Verify hierarchy independently for moderator AND bot."""
    if target.id == actor.id:
        raise UserFacingError("✕ You cannot moderate yourself.")
    if target.id == bot_member.id:
        raise UserFacingError("✕ Cannot moderate GT Bot.")
    if target.id == guild.owner_id:
        raise UserFacingError("✕ Cannot moderate the server owner.")
    if target.bot:
        raise UserFacingError("✕ Bots cannot be targeted.")
    if protected_staff(target, staff_roles):
        # Conservative default: staff protection also applies to administrators.
        raise UserFacingError("✕ Staff members are protected.")
    if actor.id != guild.owner_id and actor.top_role <= target.top_role:
        raise UserFacingError("✕ Target has an equal or higher role.")
    if bot_member.top_role <= target.top_role:
        raise UserFacingError("✕ GT Bot role is not high enough.")
    if action in {"mute", "unmute"} and target.guild_permissions.administrator:
        raise UserFacingError("✕ Administrators cannot be muted.")


async def try_reply_target(message: discord.Message) -> int | None:
    reference = message.reference
    if not reference or not reference.message_id:
        return None
    resolved = reference.resolved
    if isinstance(resolved, discord.Message):
        return resolved.author.id
    try:
        fetched = await message.channel.fetch_message(reference.message_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return None
    return fetched.author.id


async def _send_dm(user: discord.abc.User, guild_name: str, action: str, reason: str, duration: str | None) -> None:
    # Ban/kick messages are deliberately phrased as an in-progress action, since
    # Discord may refuse the subsequent action even after the DM succeeded.
    description = {
        "kick": "A moderator is kicking you from",
        "ban": "A moderator is banning you from",
        "mute": "You have been muted in",
        "unmute": "Your timeout has been removed in",
        "unban": "You have been unbanned from",
    }[action]
    body = f"GT Bot\n{description} {discord.utils.escape_mentions(guild_name)}.\n"
    if duration:
        body += f"Duration: {duration}\n"
    body += f"Reason: {discord.utils.escape_mentions(reason)}"
    try:
        await user.send(body, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        # Per user decision: never mention failed DMs publicly.
        LOGGER.info("DM unavailable for target %s", user.id)


async def _send_log(
    bot: commands.Bot,
    guild: discord.Guild,
    settings: config.ServerSettings,
    actor: discord.Member,
    target_id: int,
    action: str,
    parsed: ParsedAction,
) -> bool:
    try:
        channel = guild.get_channel(settings.log_channel_id)
        if channel is None:
            channel = await bot.fetch_channel(settings.log_channel_id)
        if getattr(getattr(channel, "guild", None), "id", None) != guild.id:
            raise ValueError("Configured logging channel does not belong to authorized server")
        embed = discord.Embed(title=f"{PAST_TENSE[action]} · GT Bot", color=0x25282B,
                              timestamp=discord.utils.utcnow())
        embed.add_field(name="Moderator", value=f"<@{actor.id}>", inline=True)
        embed.add_field(name="Target", value=f"<@{target_id}>", inline=True)
        embed.add_field(name="Reason", value=discord.utils.escape_markdown(parsed.reason), inline=False)
        if parsed.duration_display:
            embed.add_field(name="Duration", value=parsed.duration_display, inline=False)
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        return True
    except Exception:
        # Failure here must never turn an already-completed punishment into an error.
        LOGGER.exception("Failed to deliver moderation log for %s %s", action, target_id)
        return False


class ModerationService:
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.cooldowns = Cooldowns()
        self.target_locks: dict[tuple[int, int], asyncio.Lock] = {}

    async def _respond(self, ctx: commands.Context, content: str) -> None:
        try:
            await ctx.send(content, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Cannot send command response")

    async def execute(self, ctx: commands.Context, action: str, arguments: str) -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await self._respond(ctx, "✕ Server-only command.")
            return
        guild = ctx.guild
        actor = ctx.author
        # No await before this point: concurrent invocations cannot bypass the cooldown.
        if not self.cooldowns.take(guild.id, actor.id, action):
            await self._respond(ctx, "✕ Command cooldown: 3s.")
            return

        try:
            settings = config.get_settings()
            if settings is None:
                raise UserFacingError("✕ Server not configured.")
            if guild.id != settings.guild_id:
                raise UserFacingError("✕ Unauthorized server.")
            staff_roles = config.get_staff_roles()  # Fresh for every command.
            if not author_allowed(actor, action, staff_roles):
                raise UserFacingError("✕ Insufficient permissions.")

            # Resolve explicit targets first so a reply is never fetched unnecessarily.
            explicit_id, _ = extract_target(arguments)
            reply_id = None if explicit_id is not None else await try_reply_target(ctx.message)
            parsed = parse_action(action, arguments, reply_id)
            if parsed.target_id == actor.id:
                raise UserFacingError("✕ You cannot moderate yourself.")
            if parsed.target_id == guild.owner_id:
                raise UserFacingError("✕ Cannot moderate the server owner.")
            if self.bot.user and parsed.target_id == self.bot.user.id:
                raise UserFacingError("✕ Cannot moderate GT Bot.")

            bot_member = guild.me
            if bot_member is None and self.bot.user is not None:
                bot_member = await guild.fetch_member(self.bot.user.id)
            if bot_member is None or not getattr(bot_member.guild_permissions, REQUIRED_PERMISSIONS[action], False):
                raise UserFacingError("✕ GT Bot lacks required permissions.")

            lock_key = guild.id, parsed.target_id
            lock = self.target_locks.setdefault(lock_key, asyncio.Lock())
            async with lock:
                # The invoker may have lost their staff role since receiving the
                # command event. Revalidate live permissions and hierarchy too.
                try:
                    actor = await guild.fetch_member(ctx.author.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    raise UserFacingError("✕ Cannot verify your current roles.") from None
                staff_roles = config.get_staff_roles()
                if not author_allowed(actor, action, staff_roles):
                    raise UserFacingError("✕ Insufficient permissions.")
                # Query current membership *inside* the lock, not merely cache, so
                # stale roles are never trusted for hierarchy or staff protection.
                if action == "unban":
                    member = None  # An unban is verified against guild.fetch_ban instead.
                else:
                    try:
                        member = await guild.fetch_member(parsed.target_id)
                    except discord.NotFound:
                        member = None
                if member is None and action not in {"ban", "unban"}:
                    raise UserFacingError("✕ Member not found.")
                if member is not None:
                    check_target(guild, actor, bot_member, member, action, staff_roles)
                    recipient: discord.abc.User = member
                elif action == "ban":
                    # Off-server ban is allowed only after verifying user is real and human.
                    try:
                        recipient = await self.bot.fetch_user(parsed.target_id)
                    except discord.NotFound:
                        raise UserFacingError("✕ User not found.") from None
                    if recipient.bot:
                        raise UserFacingError("✕ Bots cannot be targeted.")
                    if action == "ban":
                        # Distinguish a new ban from an existing one. A NotFound is expected.
                        try:
                            await guild.fetch_ban(discord.Object(id=parsed.target_id))
                        except discord.NotFound:
                            pass
                        else:
                            raise UserFacingError("✕ User already banned.")

                if action == "unban":
                    # Unbans are not member actions. Discord's ban list is the source
                    # of truth, including users whose profiles cannot be fetched.
                    try:
                        ban_entry = await guild.fetch_ban(discord.Object(id=parsed.target_id))
                    except discord.NotFound:
                        raise UserFacingError("✕ User is not banned.") from None
                    recipient = ban_entry.user
                    if getattr(recipient, "bot", False):
                        raise UserFacingError("✕ Bots cannot be targeted.")

                # Check previous ban for current members too (defensive edge case).
                if action == "ban" and member is not None:
                    try:
                        await guild.fetch_ban(discord.Object(id=parsed.target_id))
                    except discord.NotFound:
                        pass
                    else:
                        raise UserFacingError("✕ User already banned.")

                audit_reason = f"GT Bot | Moderator {actor.id}: {parsed.reason}"
                if action in {"kick", "ban"}:
                    await _send_dm(recipient, guild.name, action, parsed.reason, None)

                if action == "kick":
                    await guild.kick(member, reason=audit_reason)
                elif action == "ban":
                    await guild.ban(discord.Object(id=parsed.target_id),
                                    delete_message_seconds=0, reason=audit_reason)
                elif action == "unban":
                    await guild.unban(discord.Object(id=parsed.target_id), reason=audit_reason)
                    await _send_dm(recipient, guild.name, action, parsed.reason, None)
                elif action == "mute":
                    # Editing the expiration replaces an existing timeout.
                    expiry = discord.utils.utcnow() + timedelta(seconds=parsed.duration_seconds)
                    await member.edit(timed_out_until=expiry, reason=audit_reason)
                    await _send_dm(recipient, guild.name, action, parsed.reason, parsed.duration_display)
                elif action == "unmute":
                    # Native Discord timeout removal; not a voice-channel unmute.
                    until = getattr(member, "timed_out_until", None)
                    if until is None or until <= discord.utils.utcnow():
                        raise UserFacingError("✕ This member is not currently timed out.")
                    await member.edit(timed_out_until=None, reason=audit_reason)
                    await _send_dm(recipient, guild.name, action, parsed.reason, None)

                failures = False
                try:
                    config.record_action(action, guild.id, actor.id, parsed.target_id,
                                         parsed.reason, parsed.duration_seconds)
                except Exception:
                    # Preserve successful-action reporting even if audit storage fails.
                    LOGGER.exception("Failed to save moderation history")
                    failures = True
                if not await _send_log(self.bot, guild, settings, actor, parsed.target_id, action, parsed):
                    failures = True

                mention = f"<@{parsed.target_id}>"
                suffix = f" for {parsed.duration_display}" if parsed.duration_display else ""
                message = f"✓ {PAST_TENSE[action]} {mention}{suffix}."
                if failures:
                    message += " ⚠ Log failed."
                await self._respond(ctx, message)

            # Cleanup an idle per-target lock after the critical section.
            # A concurrent waiter may already hold its own reference; deleting the
            # entry can allow a third command to create a second lock, so leave it.
        except (InputError, UserFacingError) as exc:
            await self._respond(ctx, str(exc))
        except discord.Forbidden:
            LOGGER.exception("Discord denied %s action", action)
            await self._respond(ctx, "✕ GT Bot lacks required permissions.")
        except discord.NotFound:
            await self._respond(ctx, "✕ Member not found.")
        except discord.HTTPException:
            LOGGER.exception("Discord API error during %s action", action)
            await self._respond(ctx, "✕ Discord rejected the action.")
        except (sqlite3.Error, OSError):
            LOGGER.exception("Configuration database unavailable")
            await self._respond(ctx, "✕ Configuration unavailable.")
        except Exception:
            LOGGER.exception("Unexpected moderation error")
            await self._respond(ctx, "✕ Command failed.")


def register_commands(bot: commands.Bot) -> None:
    LOGGER.info("GT Bot staff command permissions %s loaded from %s", STAFF_AUTH_BUILD, __file__)
    # Verify the entire command parsing path, not only the isolated duration parser.
    # Log the actual module path so a stale Bot-Hosting.net deployment is obvious.
    try:
        import parsing
        verification = parsing.parse_action("mute", "<@123456789012345678> 10s")
        if verification.duration_seconds != 10 or verification.target_id != 123456789012345678:
            raise ValueError("mute command did not parse a ten-second timeout correctly")
        LOGGER.info("GT Bot !mute READY | route %s | parser %s | accepts 10s | source %s",
                    MUTE_ROUTE_BUILD, parsing.DURATION_PARSER_BUILD, parsing.__file__)
    except Exception:
        LOGGER.exception("GT Bot !mute duration parser is NOT READY — update parsing.py AND moderation.py from the same release")
    service = ModerationService(bot)

    @bot.command(name="kick")
    async def kick(ctx: commands.Context, *, args: str = "") -> None:
        await service.execute(ctx, "kick", args)

    @bot.command(name="ban")
    async def ban(ctx: commands.Context, *, args: str = "") -> None:
        await service.execute(ctx, "ban", args)

    @bot.command(name="mute")
    async def mute(ctx: commands.Context, *, args: str = "") -> None:
        await service.execute(ctx, "mute", args)

    @bot.command(name="unmute")
    async def unmute(ctx: commands.Context, *, args: str = "") -> None:
        await service.execute(ctx, "unmute", args)

    @bot.command(name="unban")
    async def unban(ctx: commands.Context, *, args: str = "") -> None:
        await service.execute(ctx, "unban", args)

    return service
