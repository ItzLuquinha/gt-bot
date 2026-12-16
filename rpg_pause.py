"""One-time startup pause for The Pure Run RPG.

The game listeners and scheduler are not registered while the RPG is paused.
If a public RPG panel was previously posted, replace its controls with a static
notice so members are not left with buttons that no longer have handlers.
All RPG rows remain untouched in SQLite.
"""
from __future__ import annotations

import logging
from pathlib import Path

import discord

import config
import pure_run_data

LOG = logging.getLogger('gt_bot.rpg_pause')
GAME_BANNER = Path(__file__).resolve().parent / 'assets' / 'gt_bot-game-banner-white.webp'
GAME_BANNER_NAME = 'gt_bot-game-banner-white.webp'


class RPGPausedPanel(discord.ui.LayoutView):
    def __init__(self, artwork=True):
        super().__init__(timeout=None)
        heading = discord.ui.TextDisplay('## The Pure Run is temporarily paused')
        if artwork:
            heading = discord.ui.Section(heading, accessory=discord.ui.Thumbnail(
                f'attachment://{GAME_BANNER_NAME}', description='GT Bot logo'))
        self.add_item(discord.ui.Container(
            heading,
            discord.ui.Separator(visible=False),
            discord.ui.TextDisplay(
                'The RPG is unavailable for now. Existing characters, items, and progress are preserved.'),
            discord.ui.TextDisplay('-# GT Bot • RPG temporarily disabled'),
        ))


async def disable_saved_panel(bot) -> None:
    """Replace the saved RPG panel controls once; never create or delete messages."""
    settings = config.get_settings()
    saved = pure_run_data.setting()
    if not settings or not saved or not saved['channel_id'] or not saved['panel_message_id']:
        return

    guild = bot.get_guild(settings.guild_id)
    if guild is None:
        LOG.warning('RPG is disabled, but its old panel cannot be updated: configured guild is unavailable')
        return
    channel = guild.get_channel(saved['channel_id'])
    if not isinstance(channel, discord.TextChannel):
        LOG.warning('RPG is disabled, but saved panel channel %s is missing or inaccessible',
                    saved['channel_id'])
        return

    try:
        message = await channel.fetch_message(saved['panel_message_id'])
    except discord.NotFound:
        LOG.info('RPG is disabled; its saved panel message %s no longer exists', saved['panel_message_id'])
        return
    except (discord.Forbidden, discord.HTTPException):
        LOG.exception('RPG is disabled, but the existing panel could not be fetched')
        return

    if not bot.user or message.author.id != bot.user.id:
        LOG.error('RPG is disabled; refusing to edit saved panel %s because it is not bot-authored',
                  message.id)
        return

    try:
        if GAME_BANNER.is_file():
            await message.edit(
                view=RPGPausedPanel(),
                attachments=[discord.File(GAME_BANNER, filename=GAME_BANNER_NAME)],
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            LOG.warning('GT Bot game banner is missing; updating the paused notice without artwork.')
            await message.edit(view=RPGPausedPanel(artwork=False),
                               attachments=[], allowed_mentions=discord.AllowedMentions.none())
        LOG.info('RPG panel %s replaced with a GT Bot paused notice; RPG data was preserved', message.id)
    except (discord.Forbidden, discord.HTTPException, ValueError, TypeError):
        LOG.exception('RPG is disabled, but its existing panel could not be changed to the paused notice')
