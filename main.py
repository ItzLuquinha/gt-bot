"""GT Bot · minimalist single-server Discord moderation bot."""

from __future__ import annotations

import logging
import os

import discord
from discord.ext import commands
from dotenv import load_dotenv

import config
from moderation import register_commands
from announcements import register_commands as register_announcement_commands
from update_posts import register_commands as register_update_post_commands
from quarantine import register_commands as register_quarantine_commands
from message_audit import register_listeners as register_audit_listeners
from mention_guard import register_listeners as register_guard_listeners
from community import register_commands as register_community_commands
from tickets import register_listeners as register_ticket_listeners
from security import register_listeners as register_security_listeners
from security_store import get_security
from rpg_pause import disable_saved_panel as disable_saved_rpg_panel
from godseyes import register_listeners as register_godseyes
from slash_commands import register_commands as register_slash_commands, sync_guild
from roblox_updates import register_listeners as register_roblox_update_listeners
from admin_utility_commands import register_commands as register_admin_utility_commands
from music import register_commands as register_music_commands

LOG = logging.getLogger("gt_bot")


def create_bot() -> commands.Bot:
    config.initialize()
    LOG.info("GT Bot clean release 5.7.3 • GT Studios edition")
    LOG.info('GT Bot persistence active; SQLite path: %s', config.database_path())
    intents = discord.Intents.default()
    intents.message_content = True
    intents.members = True
    bot = commands.Bot(
        command_prefix="!",
        help_command=None,            # Only explicitly requested commands are public.
        intents=intents,
        case_insensitive=False,
        allowed_mentions=discord.AllowedMentions.none(),
    )
    moderation = register_commands(bot)
    announcements = register_announcement_commands(bot)
    register_update_post_commands(bot)
    quarantine = register_quarantine_commands(bot)
    audit = register_audit_listeners(bot)
    register_guard_listeners(bot, quarantine, audit)
    community = register_community_commands(bot, audit)
    register_slash_commands(bot, moderation, announcements, quarantine, community)
    register_ticket_listeners(bot)
    register_security_listeners(bot, quarantine, audit)
    register_roblox_update_listeners(bot)
    LOG.info("Roblox Update Tracker registered (Windows/macOS/Android/iOS).")
    register_admin_utility_commands(bot)
    register_music_commands(bot)
    LOG.info("GT Bot Music commands registered for same-voice-channel listeners.")
    LOG.info("The Pure Run RPG is paused; RPG listeners and scheduler are not registered.")
    register_godseyes(bot, audit)
    bot.add_listener(community.reconcile_locks, "on_ready")

    rpg_pause_attempted = False

    @bot.event
    async def setup_hook() -> None:
        # Runs once per process boot; on_ready may fire repeatedly on reconnect.
        await sync_guild(bot)

    @bot.tree.error
    async def on_app_command_error(interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
        LOG.error("Slash command failed", exc_info=(type(error), error, error.__traceback__))
        response = "✕ Command failed. See the GT Bot console for details."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(response, allowed_mentions=discord.AllowedMentions.none())
            else:
                await interaction.response.send_message(response, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Cannot report slash-command error")

    @bot.event
    async def on_ready() -> None:
        nonlocal rpg_pause_attempted
        settings = config.get_settings()
        if settings is None:
            LOG.warning("GT Bot connected as %s. LOCKED: run python setup.py.", bot.user)
        else:
            LOG.info("GT Bot connected as %s. Authorized guild ID: %s", bot.user, settings.guild_id)
            guild = bot.get_guild(settings.guild_id)
            if guild is None:
                LOG.warning("Authorized guild not currently available to bot.")
            else:
                member = guild.me
                if member and member.nick != 'GT Bot':
                    try:
                        if member.guild_permissions.change_nickname or member.guild_permissions.manage_nicknames:
                            await member.edit(nick='GT Bot', reason='GT Bot rebrand')
                    except (discord.Forbidden, discord.HTTPException):
                        LOG.warning('Cannot change server nickname; set bot name manually in Discord.')
        if not rpg_pause_attempted:
            rpg_pause_attempted = True
            await disable_saved_rpg_panel(bot)

    @bot.event
    async def on_message(message: discord.Message) -> None:
        # No GT Bot command may be executed in the honeypot. The independent
        # honeypot listener still receives this message and handles quarantine.
        if message.guild is not None and message.channel.id == get_security().honeypot_channel_id:
            return
        await bot.process_commands(message)

    @bot.event
    async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.CommandNotFound):
            return  # Unknown commands are silent, as requested.
        LOG.error("Unexpected command-dispatch failure: %r", error, exc_info=error)
        try:
            await ctx.send("✕ Command failed.", allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Cannot report dispatch failure in Discord")

    return bot


def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=os.environ.get("GT_BOT_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("DISCORD_TOKEN missing. Set it in .env or hosting environment.")
    bot = create_bot()
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
