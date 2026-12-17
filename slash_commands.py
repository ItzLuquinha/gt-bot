"""GT Bot 5.4.2: one-server, closed-by-default slash interfaces with explicit role overrides.

Discord controls *visibility* through default_member_permissions and Integrations.
GT Bot still checks configured staff permissions and hierarchy when executing.
All handlers reuse the existing services instead of maintaining a second ruleset.
No God's Eyes slash command is created, and legacy ! commands are unchanged.
"""
from __future__ import annotations

from types import SimpleNamespace
import logging

import discord
from discord import app_commands

import config
from announcements import can_compose
from community import authorized as community_authorized
from moderation import author_allowed
from quarantine import staff_can_quarantine

LOG = logging.getLogger('gt_bot.slash')
SLASH_BUILD = 'gt_bot-staff-slash-5.4.2-role-overrides'

# An empty default permission set serializes as default_member_permissions="0".
# Discord therefore hides each command from @everyone and permits only admins
# until a server administrator explicitly allows selected staff roles in
# Server Settings -> Integrations -> GT Bot -> Commands. Unlike requiring
# Administrator, this can be overridden for non-admin staff roles. The bot
# still applies the saved GT Bot permission and hierarchy checks below.
# Discord role overrides cannot be written with a bot token; the one-time
# Integrations configuration is required and is documented in this release.
ACTIONS = {
    'kick': 'kick', 'ban': 'ban', 'unban': 'unban',
    'mute': 'mute', 'unmute': 'unmute',
    'purge': 'purge', 'lock': 'lock', 'unlock': 'lock',
    'role': 'role', 'toggle-roles': 'role',
    'quarantine': 'quarantine', 'unquarantine': 'quarantine',
    'embed': 'embed',
}


def can_invoke(interaction: discord.Interaction, action: str) -> bool:
    """Fail closed; Integrations settings only affect command visibility."""
    settings = config.get_settings()
    actor = interaction.user
    if (settings is None or interaction.guild is None or
            interaction.guild.id != settings.guild_id or
            not isinstance(actor, discord.Member)):
        return False
    roles = config.get_staff_roles()
    if action in {'kick', 'ban', 'unban', 'mute', 'unmute'}:
        return author_allowed(actor, action, roles)
    if action in {'purge', 'lock', 'role'}:
        return community_authorized(actor, action)
    if action == 'quarantine':
        return staff_can_quarantine(actor, roles)
    if action == 'embed':
        return can_compose(actor, roles)
    return False


class SlashContext:
    """Minimal text-context adapter allowing one audited implementation per action.

    All slash interactions are acknowledged before any network/DB operations.
    The common services only use guild/author/channel/message/send. The fake
    message has no reference: slash commands must always supply an explicit
    target, and must NEVER depend on an implicit reply target.
    """
    def __init__(self, interaction: discord.Interaction):
        self.interaction = interaction
        self.guild = interaction.guild
        self.author = interaction.user
        self.channel = interaction.channel
        self.message = SimpleNamespace(reference=None, attachments=[])

    async def send(self, content=None, **kwargs):
        kwargs.setdefault('allowed_mentions', discord.AllowedMentions.none())
        if self.interaction.response.is_done():
            return await self.interaction.followup.send(content=content, **kwargs)
        return await self.interaction.response.send_message(content=content, **kwargs)


async def invoke(interaction: discord.Interaction, action: str, handler, *args):
    if not can_invoke(interaction, action):
        # Authorization failures are public per the requested moderation style.
        await interaction.response.send_message('✕ Insufficient permissions.',
            ephemeral=(action == "embed"), allowed_mentions=discord.AllowedMentions.none())
        return
    # Acknowledging immediately avoids "didn't respond in time" on fetch_member,
    # Discord REST calls, bulk purge, or SQLite I/O.
    await interaction.response.defer(thinking=True, ephemeral=(action == "embed"))
    await handler(SlashContext(interaction), *args)


def member_arg(member: discord.abc.User, reason: str = '') -> str:
    return f'<@{member.id}> {reason}'.strip()


def mute_arg(member: discord.Member, duration: str, reason: str = '') -> str:
    return f'<@{member.id}> {duration} {reason}'.strip()


def bulk_arg(member: discord.Member, *roles: discord.Role | None) -> str:
    return ' '.join([f'<@{member.id}>'] + [f'<@&{r.id}>' for r in roles if r is not None])


def register_commands(bot, moderation, announcements, quarantine, community) -> int:
    """Register guild-scoped slash commands once; main.setup_hook syncs each boot."""
    st = config.get_settings()
    if st is None:
        LOG.warning('Slash commands unavailable until GT Bot setup is completed; restart after setup')
        return 0
    guild = discord.Object(id=st.guild_id)

    # All options are native Discord pickers where practical. /unban needs a
    # user ID because banned accounts don't necessarily resolve in guild pickers.
    @bot.tree.command(name='kick', description='Remove a member from the server.', guild=guild)
    @app_commands.default_permissions()
    async def kick(i: discord.Interaction, member: discord.Member, reason: str = 'No reason provided.'):
        await invoke(i, 'kick', moderation.execute, 'kick', member_arg(member, reason))

    @bot.tree.command(name='ban', description='Ban a user from the server.', guild=guild)
    @app_commands.default_permissions()
    async def ban(i: discord.Interaction, user: discord.User, reason: str = 'No reason provided.'):
        await invoke(i, 'ban', moderation.execute, 'ban', member_arg(user, reason))

    @bot.tree.command(name='unban', description='Remove a Discord ban by user ID.', guild=guild)
    @app_commands.default_permissions()
    async def unban(i: discord.Interaction, user_id: str, reason: str = 'No reason provided.'):
        await invoke(i, 'unban', moderation.execute, 'unban', f'{user_id} {reason}')

    @bot.tree.command(name='mute', description='Timeout a member (1s, 10m, 2h, 7d, 1w).', guild=guild)
    @app_commands.default_permissions()
    async def mute(i: discord.Interaction, member: discord.Member, duration: str,
                   reason: str = 'No reason provided.'):
        await invoke(i, 'mute', moderation.execute, 'mute', mute_arg(member, duration, reason))

    @bot.tree.command(name='unmute', description='Remove a member timeout.', guild=guild)
    @app_commands.default_permissions()
    async def unmute(i: discord.Interaction, member: discord.Member, reason: str = 'No reason provided.'):
        await invoke(i, 'unmute', moderation.execute, 'unmute', member_arg(member, reason))

    @bot.tree.command(name='quarantine', description='Isolate a member for 24 hours.', guild=guild)
    @app_commands.default_permissions()
    async def quarantine_cmd(i: discord.Interaction, member: discord.Member,
                             reason: str = 'No reason provided.'):
        await invoke(i, 'quarantine', quarantine.execute, 'quarantine', member_arg(member, reason))

    @bot.tree.command(name='unquarantine', description='Release a quarantined member.', guild=guild)
    @app_commands.default_permissions()
    async def unquarantine_cmd(i: discord.Interaction, member: discord.Member,
                               reason: str = 'No reason provided.'):
        await invoke(i, 'quarantine', quarantine.execute, 'unquarantine', member_arg(member, reason))

    @bot.tree.command(name='purge', description='Delete 1–5000 recent unpinned messages.', guild=guild)
    @app_commands.default_permissions()
    async def purge(i: discord.Interaction, amount: app_commands.Range[int, 1, 5000]):
        await invoke(i, 'purge', community.purge, str(amount))

    @bot.tree.command(name='lock', description='Lock all configured lockdown channels.', guild=guild)
    @app_commands.default_permissions()
    async def lock(i: discord.Interaction):
        await invoke(i, 'lock', community.lockdown, 'lock')

    @bot.tree.command(name='unlock', description='Unlock all configured lockdown channels.', guild=guild)
    @app_commands.default_permissions()
    async def unlock(i: discord.Interaction):
        await invoke(i, 'lock', community.lockdown, 'unlock')

    @bot.tree.command(name='role', description='Add one role to a lower-ranked member.', guild=guild)
    @app_commands.default_permissions()
    async def role(i: discord.Interaction, member: discord.Member, role: discord.Role):
        await invoke(i, 'role', community.role, bulk_arg(member, role))

    @bot.tree.command(name='toggle-roles', description='Toggle up to five roles on a lower-ranked member.', guild=guild)
    @app_commands.default_permissions()
    async def toggle_roles(i: discord.Interaction, member: discord.Member,
                           role1: discord.Role, role2: discord.Role | None = None,
                           role3: discord.Role | None = None, role4: discord.Role | None = None,
                           role5: discord.Role | None = None):
        roles = [r for r in (role1, role2, role3, role4, role5) if r is not None]
        if len({r.id for r in roles}) != len(roles):
            await i.response.send_message('✕ Duplicate role selected. No roles changed.',
                allowed_mentions=discord.AllowedMentions.none())
            return
        await invoke(i, 'role', community.toggle_roles, bulk_arg(member, *roles))

    @bot.tree.command(name='embed', description='Open the GT Bot announcement builder.', guild=guild)
    @app_commands.default_permissions()
    async def embed(i: discord.Interaction):
        await invoke(i, 'embed', announcements.execute, '')

    LOG.info('%s: registered %s staff slash commands for guild %s (God\'s Eyes text-only)',
             SLASH_BUILD, len(ACTIONS), guild.id)
    return len(ACTIONS)


async def sync_guild(bot) -> None:
    """Sync every process restart, never on every Gateway READY/reconnect."""
    settings = config.get_settings()
    if settings is None:
        return
    guild = discord.Object(id=settings.guild_id)
    try:
        synced = await bot.tree.sync(guild=guild)
    except (discord.HTTPException, discord.Forbidden):
        LOG.exception('Slash sync failed for guild %s; existing ! commands are unaffected', guild.id)
        return
    LOG.info('%s: synced %d guild-only slash commands for %s', SLASH_BUILD, len(synced), guild.id)
