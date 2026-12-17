"""Authorized Roblox diagnostics and manual verification commands.

Both slash and prefix commands share the same setup.py role permissions and
runtime authorization checks. The manual verifier only grants the configured
fixed Verified role; it never changes any other member roles.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import logging

import discord
from discord import app_commands
from discord.ext import commands

import config
import studio_store
import verification_roles
import quarantine_store
import roblox_updates_store
from utility_access import manual_verified_role_id, member_has_utility_permission

LOG = logging.getLogger("gt_bot.admin_utilities")

PLATFORM_LABELS = {
    "windows": ("Windows", "🪟"),
    "macos": ("macOS", "🍎"),
    "android": ("Android", "🤖"),
    "ios": ("iOS", "📱"),
}

# A Verified role must never grant administrative or moderation powers.
PROTECTED_ROLE_PERMISSIONS = (
    "administrator", "manage_guild", "manage_roles", "manage_channels",
    "ban_members", "kick_members", "moderate_members", "manage_webhooks",
    "manage_messages", "mention_everyone", "manage_permissions",
)


def _format_time(value: str | None) -> str:
    if not value:
        return "Not checked yet"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return f"<t:{int(dt.timestamp())}:R>"
    except (TypeError, ValueError, OverflowError):
        return str(value)[:80]


def build_roblox_status_embed() -> discord.Embed:
    """Create a diagnostics view from persisted check and version state."""
    settings = roblox_updates_store.get_settings()
    versions = {platform: roblox_updates_store.current_version(platform)
                for platform in roblox_updates_store.PLATFORMS}
    health = roblox_updates_store.health_status()

    embed = discord.Embed(
        title="Roblox Update Tracker · Status",
        colour=discord.Colour.from_rgb(72, 125, 191),
        description=(
            f"**Announcement channel:** {f'<#{settings.channel_id}>' if settings.channel_id else 'Not configured'}\n"
            f"**Polling interval:** 90 seconds\n"
            "A first successful check creates a silent baseline; only later version changes are announced."
        ),
        timestamp=discord.utils.utcnow(),
    )

    for platform, (label, emoji) in PLATFORM_LABELS.items():
        enabled = platform in settings.enabled_platforms
        current = versions.get(platform)
        check = health.get(platform, {})
        lines = [f"**Monitoring:** {'Enabled' if enabled else 'Disabled'}"]
        if current:
            lines.append(f"**Current version:** `{current['version_label']}`")
        elif enabled and settings.channel_id:
            lines.append("**Current version:** Waiting for first successful check")
        else:
            lines.append("**Current version:** Not available")
        lines.append(f"**Last attempt:** {_format_time(check.get('last_attempt_at'))}")
        lines.append(f"**Last successful check:** {_format_time(check.get('last_success_at'))}")
        if check.get("last_error"):
            lines.append(f"**Last error:** {discord.utils.escape_markdown(str(check['last_error']))[:350]}")
        source = str(check.get("source_url") or "").strip()
        if not source and platform == "android":
            source = "https://www.rbxoffsets.com/api/v1/android/version"
        if source:
            source_label = "Version source (third-party)" if platform == "android" else "Version source"
            lines.append(f"[{source_label}]({source})")
        embed.add_field(name=f"{emoji} {label}", value="\n".join(lines), inline=False)

    embed.set_footer(text="GT Bot · Roblox Update Tracker")
    return embed


class AdminUtilityCommands:
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.verify_locks: dict[tuple[int, int], asyncio.Lock] = {}

    async def _fresh_actor(self, guild: discord.Guild, actor_id: int) -> discord.Member | None:
        try:
            return await guild.fetch_member(actor_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None

    async def manual_verify(self, guild: discord.Guild | None, actor: discord.Member,
                            target: discord.Member) -> str:
        if guild is None:
            return "✕ Server-only command."
        settings = config.get_settings()
        if settings is None or guild.id != settings.guild_id:
            return "✕ This server is not configured for GT Bot."

        # Refetch the caller and target so stale member-role caches cannot grant access.
        fresh_actor = await self._fresh_actor(guild, actor.id)
        if fresh_actor is None or not member_has_utility_permission(guild, fresh_actor, "manual_verify"):
            return "✕ Insufficient permissions."
        try:
            fresh_target = await guild.fetch_member(target.id)
        except discord.NotFound:
            return "✕ That member is no longer in this server."
        except (discord.Forbidden, discord.HTTPException):
            return "✕ Unable to verify the target member."

        if fresh_target.bot:
            return "✕ Bots cannot be verified."
        if fresh_target.id == fresh_actor.id:
            return "✕ You cannot manually verify yourself."

        verified_role_id = manual_verified_role_id()
        if verified_role_id is None:
            return "✕ No Verified role is configured. Run setup.py first."
        role = guild.get_role(verified_role_id)
        if role is None:
            return f"✕ Verified role `{verified_role_id}` was not found in this server."
        if role.is_default() or role.managed or any(
            getattr(role.permissions, name, False) for name in PROTECTED_ROLE_PERMISSIONS
        ):
            return "✕ The configured Verified role is managed or has protected permissions."

        bot_member = guild.me
        if bot_member is None and self.bot.user is not None:
            try:
                bot_member = await guild.fetch_member(self.bot.user.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                bot_member = None
        if (bot_member is None or not bot_member.guild_permissions.manage_roles or
                role >= bot_member.top_role):
            return "✕ GT Bot needs Manage Roles and its highest role must be above the Verified role."

        if (fresh_actor.id != guild.owner_id and
                not fresh_actor.guild_permissions.administrator and
                fresh_target.top_role >= fresh_actor.top_role):
            return "✕ Target has an equal or higher role than you."

        quarantine_role_id = settings.quarantine_role_id
        try:
            quarantine_record = quarantine_store.get(guild.id, fresh_target.id)
        except Exception:
            LOG.exception("Could not verify quarantine state for manual verification target %s", fresh_target.id)
            return "✕ Unable to verify the member's quarantine status. No role was changed."
        if ((quarantine_role_id and any(r.id == quarantine_role_id for r in fresh_target.roles)) or
                quarantine_record is not None):
            return "✕ Quarantined members cannot be manually verified."

        try:
            already = verification_roles.complete(fresh_target,role)
        except ValueError as exc:
            return str(exc)
        if already:
            return f"{discord.utils.escape_markdown(fresh_target.display_name)} is already verified."

        lock = self.verify_locks.setdefault((guild.id, fresh_target.id), asyncio.Lock())
        async with lock:
            # Re-check the only mutable precondition that can change while queued.
            try:
                already = verification_roles.complete(fresh_target,role)
            except ValueError as exc:
                return str(exc)
            if already:
                return f"{discord.utils.escape_markdown(fresh_target.display_name)} is already verified."
            try:
                await verification_roles.apply(
                    fresh_target, role,
                    reason=f"Manual GT Bot verification by {fresh_actor} ({fresh_actor.id})",
                )
            except ValueError as exc:
                return str(exc)
            except discord.Forbidden:
                LOG.exception("Discord rejected manual Verified-role grant for %s", fresh_target.id)
                return "✕ Discord denied the role assignment. Check GT Bot role hierarchy and Manage Roles."
            except discord.HTTPException:
                LOG.exception("Manual Verified-role grant failed for %s", fresh_target.id)
                return "✕ Discord could not complete the role assignment. Try again."

        LOG.info("Member %s manually verified by %s in guild %s (role %s)",
                 fresh_target.id, fresh_actor.id, guild.id, role.id)
        await self._log_manual_verification(guild, fresh_actor, fresh_target, role.id)
        return f"✅ {discord.utils.escape_markdown(fresh_target.display_name)} was successfully verified."

    async def _log_manual_verification(self, guild: discord.Guild,
                                       actor: discord.Member, target: discord.Member, verified_role_id: int) -> None:
        settings = config.get_settings()
        if settings is None:
            return
        try:
            channel = guild.get_channel(settings.log_channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(settings.log_channel_id)
            if getattr(getattr(channel, "guild", None), "id", None) != guild.id:
                return
            embed = discord.Embed(
                title="Manual Verification · GT Bot",
                colour=discord.Colour.from_rgb(80, 170, 115),
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(name="Moderator", value=f"{actor} (`{actor.id}`)", inline=False)
            embed.add_field(name="Member", value=f"{target} (`{target.id}`)", inline=False)
            embed.add_field(name="Role granted", value=studio_store.role_text(guild,verified_role_id), inline=False)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            LOG.exception("Could not log manual verification for member %s", target.id)

    async def _deny_status(self, ctx_or_interaction, *, interaction: bool) -> bool:
        guild = ctx_or_interaction.guild
        actor = ctx_or_interaction.user if interaction else ctx_or_interaction.author
        if guild is None or not isinstance(actor, discord.Member):
            message = "✕ Server-only command."
        else:
            # Slash interactions include Discord's current role snapshot. This
            # check is intentionally synchronous so the initial response never
            # misses Discord's three-second interaction acknowledgement window.
            if not member_has_utility_permission(guild, actor, "roblox_status"):
                message = "✕ Insufficient permissions."
            else:
                return False
        if interaction:
            await ctx_or_interaction.response.send_message(
                message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
        else:
            await ctx_or_interaction.send(message, allowed_mentions=discord.AllowedMentions.none())
        return True

    def register(self) -> int:
        settings = config.get_settings()
        if settings is None:
            LOG.warning("Utility commands unavailable until setup.py configures the server")
            return 0
        guild_ref = discord.Object(id=settings.guild_id)

        @self.bot.command(name="robloxstatus", help="Show Roblox update tracker health (admin/configured role).")
        @commands.guild_only()
        async def robloxstatus_prefix(ctx: commands.Context):
            if await self._deny_status(ctx, interaction=False):
                return
            await ctx.send(embed=build_roblox_status_embed(),
                           allowed_mentions=discord.AllowedMentions.none())

        @self.bot.command(name="verify", help="Manually grant the Verified role to a member.")
        @commands.guild_only()
        async def verify_prefix(ctx: commands.Context, member: discord.Member):
            if ctx.guild is None or not isinstance(ctx.author, discord.Member):
                await ctx.send("✕ Server-only command.", allowed_mentions=discord.AllowedMentions.none())
                return
            result = await self.manual_verify(ctx.guild, ctx.author, member)
            await ctx.send(result, allowed_mentions=discord.AllowedMentions.none())

        @self.bot.tree.command(name="robloxstatus", description="Show Roblox update tracker health.", guild=guild_ref)
        @app_commands.guild_only()
        async def robloxstatus_slash(interaction: discord.Interaction):
            if await self._deny_status(interaction, interaction=True):
                return
            await interaction.response.send_message(
                embed=build_roblox_status_embed(), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )

        @self.bot.tree.command(name="verify", description="Manually grant the Verified role to a member.", guild=guild_ref)
        @app_commands.guild_only()
        async def verify_slash(interaction: discord.Interaction, member: discord.Member):
            if interaction.guild is None or not isinstance(interaction.user, discord.Member):
                await interaction.response.send_message(
                    "✕ Server-only command.", ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            if not member_has_utility_permission(interaction.guild, interaction.user, "manual_verify"):
                await interaction.response.send_message(
                    "✕ Insufficient permissions.", ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            await interaction.response.defer(ephemeral=False, thinking=True)
            result = await self.manual_verify(interaction.guild, interaction.user, member)
            await interaction.followup.send(result, allowed_mentions=discord.AllowedMentions.none())

        LOG.info("Registered /robloxstatus, !robloxstatus, /verify and !verify for guild %s; "
                 "role grants are controlled by setup.py", settings.guild_id)
        return 4


def register_commands(bot: commands.Bot) -> AdminUtilityCommands:
    service = AdminUtilityCommands(bot)
    service.register()
    return service
