"""GT Bot 4.0 private support tickets, persistent Components V2 panel.

The ticket panel is posted once per configured channel, and both persistent
button handlers are registered on every process start. Ticket creation and
closing are transactional to prevent double clicks and duplicate open tickets.
"""
from __future__ import annotations

import asyncio
import io
import logging
from pathlib import Path
import sqlite3

import discord
from discord.ext import commands

import config
import studio_store
import v4_store as store
from panel_recovery import classify_panel
from utility_access import member_has_utility_permission

LOG = logging.getLogger('gt_bot.tickets')
ACCENT = 0xFFFFFF
BANNER = Path(__file__).resolve().parent / 'assets' / 'gt_bot-ticket-banner-white.webp'
BANNER_FILE = 'gt_bot-ticket-banner-white.webp'
MAX_ISSUE=900
MAX_TRANSCRIPT=7_000_000

def transcript_viewer_role_ids(guild_id: int) -> set[int]:
    """Only explicitly configured transcript viewers are approved."""
    settings = config.get_settings()
    if settings is None or settings.guild_id != guild_id:
        return set()
    return store.ticket_log_viewer_role_ids()


def support_member(member, kind="public") -> bool:
    if member.guild_permissions.administrator:
        return True
    ids=studio_store.settings()["staff_support_roles"] if kind=="staff" else store.support_role_ids()
    return any(r.id in ids for r in getattr(member,'roles',()))


def context_ok(interaction) -> bool:
    settings=config.get_settings()
    return bool(settings and interaction.guild and interaction.guild.id==settings.guild_id)


async def respond(interaction,text):
    if interaction.response.is_done():
        await interaction.followup.send(text,ephemeral=True,
                                  allowed_mentions=discord.AllowedMentions.none())
    else:
        await interaction.response.send_message(text,ephemeral=True,
                                  allowed_mentions=discord.AllowedMentions.none())


class TicketModal(discord.ui.Modal, title='GT Bot · Open support ticket'):
    issue=discord.ui.TextInput(label='Describe your issue',
                 placeholder='What can our moderators help you with?',
                 style=discord.TextStyle.paragraph, required=True, min_length=5,
                 max_length=MAX_ISSUE)

    def __init__(self, service, kind="public"):
        super().__init__()
        self.service=service
        self.kind=kind

    async def on_submit(self, interaction: discord.Interaction):
        if not context_ok(interaction):
            await respond(interaction,'✕ Ticket system unavailable.')
            return
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            result=await self.service.open_ticket(interaction.guild,interaction.user,str(self.issue.value), self.kind)
        except Exception:
            LOG.exception('Ticket creation failed unexpectedly')
            result='✕ Unable to open ticket.'
        await interaction.followup.send(result,ephemeral=True,
                                         allowed_mentions=discord.AllowedMentions.none())


class OpenTicketButton(discord.ui.Button):
    def __init__(self, service, kind="public"):
        super().__init__(label='Open Ticket',style=discord.ButtonStyle.primary,
                         emoji='🎫',custom_id='gt_bot:ticket:open:v1' if kind=='public' else 'gt_bot:ticket:staff:v1')
        self.service=service
        self.kind=kind

    async def callback(self, interaction):
        panel_id=studio_store.settings()["staff_panel_channel_id"] if self.kind=="staff" else store.get_community().ticket_panel_channel_id
        if not context_ok(interaction) or interaction.channel_id != panel_id:
            await respond(interaction,'✕ Ticket panel is no longer active here.')
            return
        if self.kind=="staff" and not self.service.staff_request_allowed(interaction.user):
            return await respond(interaction,"✕ Staff access only.")
        await interaction.response.send_modal(TicketModal(self.service,self.kind))


class TicketPanel(discord.ui.LayoutView):
    def __init__(self, service, kind="public"):
        super().__init__(timeout=None)
        # Components V2 layout order: thumbnail beside heading.
        self.add_item(discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay('## Staff Support' if kind=='staff' else '## Support Center'),
                discord.ui.TextDisplay('Open a confidential ticket with senior staff.' if kind=='staff' else 'Need help? Open a private ticket to speak with our moderation team.'),
                accessory=discord.ui.Thumbnail(f'attachment://{BANNER_FILE}', description='GT Bot logo')),
            discord.ui.Separator(visible=False),
            discord.ui.TextDisplay('-# GT Bot • Private support'),
            discord.ui.ActionRow(OpenTicketButton(service,kind)),
            accent_colour=ACCENT,
        ))


class ConfirmClose(discord.ui.View):
    def __init__(self, service, channel_id, actor_id):
        super().__init__(timeout=120)
        self.service=service
        self.channel_id=channel_id
        self.actor_id=actor_id
        self.used=False

    @discord.ui.button(label='Confirm Close',style=discord.ButtonStyle.danger)
    async def confirm(self,interaction,button):
        if interaction.user.id != self.actor_id:
            await respond(interaction,'✕ Not your confirmation.')
            return
        if self.used:
            await respond(interaction,'✕ Already processing.')
            return
        self.used=True
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            result=await self.service.close_ticket(interaction,self.channel_id)
        except Exception:
            LOG.exception('Ticket close failed unexpectedly')
            result='✕ Unable to close ticket.'
        await interaction.followup.send(result,ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        if interaction.user.id != self.actor_id:
            await respond(interaction,'✕ Not your confirmation.')
            return
        self.used=True
        await interaction.response.edit_message(content='✓ Close canceled.',view=None)


class CloseButton(discord.ui.Button):
    def __init__(self,service):
        super().__init__(label='Close Ticket',style=discord.ButtonStyle.danger,
                         custom_id='gt_bot:ticket:close:v1',emoji='🔒')
        self.service=service

    async def callback(self,interaction):
        if not context_ok(interaction):
            await respond(interaction,'✕ Ticket system unavailable.')
            return
        row=store.get_ticket(interaction.channel_id)
        if not row or row['state']!='open':
            await respond(interaction,'✕ This is not an open ticket.')
            return
        if not (interaction.user.id==row['owner_id'] or support_member(interaction.user,row.get("panel_kind","public"))):
            await respond(interaction,'✕ Insufficient permissions.')
            return
        await interaction.response.send_message('Close this ticket? A transcript will be saved.',
               view=ConfirmClose(self.service,interaction.channel_id,interaction.user.id),
               ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class CloseView(discord.ui.View):
    def __init__(self,service):
        super().__init__(timeout=None)
        self.add_item(CloseButton(service))


def channel_overwrites(guild, member, roles):
    result={
        guild.default_role:discord.PermissionOverwrite(view_channel=False),
        guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,
                     read_message_history=True,manage_channels=True,manage_messages=True),
        member:discord.PermissionOverwrite(view_channel=True,send_messages=True,
                     read_message_history=True,attach_files=True),
    }
    for role in roles:
        result[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,
                       read_message_history=True,attach_files=True)
    return result


async def transcript_parts(channel, record):
    """Yield complete TXT transcript chunks (never silently drop older messages).

    Each chunk stays below default Discord upload limits. If a later upload
    fails, the ticket still closes and an alert is posted per owner preference.
    """
    result=io.BytesIO()
    header=(f'GT Bot Support Transcript · Ticket #{record["id"]:03d}\n'
            f'Owner: {record["owner_id"]}\nIssue: {record["issue"]}\n'
            f'Opened: {record["created_at"]}\nChannel: {channel.id}\n\n')
    result.write(header.encode('utf-8',errors='replace'))
    async for m in channel.history(limit=None,oldest_first=True):
        attachments=', '.join(f'{a.filename} ({a.url})' for a in m.attachments)
        row=(f'[{m.created_at.isoformat()}] {m.author} ({m.author.id}):\n'
             f'{m.content or "[no text]"}\n'
             + (f'Attachments: {attachments}\n' if attachments else '')+'\n')
        encoded=row.encode('utf-8',errors='replace')
        if result.tell()+len(encoded)>MAX_TRANSCRIPT and result.tell()>0:
            result.seek(0)
            yield result
            result=io.BytesIO()
        result.write(encoded)
    result.seek(0)
    yield result


class TicketService:
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()
        self.startup_lock=asyncio.Lock()
        self.blacklist_locks = {}
        self.panel_creation_attempted=False
        self.panel_stale_checked=set()
        self.panel_bound_message_id=None
        bot.add_view(TicketPanel(self))
        bot.add_view(TicketPanel(self,"staff"))
        bot.add_view(CloseView(self))

    def configured(self,guild):
        st=config.get_settings()
        if st is None:
            LOG.error('Ticket panel unavailable: run setup.py and configure the server first')
            return None
        if st.guild_id != guild.id:
            LOG.error('Ticket panel unavailable: connected guild %s does not match configured guild %s',
                      guild.id, st.guild_id)
            return None

        c=store.get_community()
        missing = [name for name, value in (
            ('ticket panel channel', c.ticket_panel_channel_id),
            ('ticket category', c.ticket_category_id),
            ('private ticket transcript channel', c.ticket_log_channel_id),
        ) if not value]
        if missing:
            LOG.error('Ticket panel unavailable: missing configuration for %s', ', '.join(missing))
            return None

        panel=guild.get_channel(c.ticket_panel_channel_id)
        category=guild.get_channel(c.ticket_category_id)
        logs=guild.get_channel(c.ticket_log_channel_id)
        if not isinstance(panel,discord.TextChannel):
            LOG.error('Ticket panel channel %s is missing, inaccessible, or not a text channel',
                      c.ticket_panel_channel_id)
            return None
        if not isinstance(category,discord.CategoryChannel):
            LOG.error('Ticket category %s is missing, inaccessible, or not a category',
                      c.ticket_category_id)
            return None
        if not isinstance(logs,discord.TextChannel):
            LOG.error('Ticket transcript channel %s is missing, inaccessible, or not a text channel',
                      c.ticket_log_channel_id)
            return None
        if guild.me is None:
            LOG.error('Ticket panel unavailable: Discord has not exposed the bot member in this guild yet')
            return None

        panel_perms=panel.permissions_for(guild.me)
        missing_panel_perms=[name for name in
            ('view_channel','send_messages','attach_files','read_message_history')
            if not getattr(panel_perms,name,False)]
        if missing_panel_perms:
            LOG.error('Ticket panel channel %s is missing bot permissions: %s',
                      panel.id, ', '.join(missing_panel_perms))
            return None
        if not getattr(guild.me.guild_permissions, 'manage_channels', False):
            LOG.error('Ticket system requires the bot to have Manage Channels to create private tickets')
            return None

        configured_role_ids=store.support_role_ids()
        role_map={role_id:guild.get_role(role_id) for role_id in configured_role_ids}
        missing_roles=[role_id for role_id, role in role_map.items() if role is None]
        roles=[role for role in role_map.values() if role is not None]
        if missing_roles:
            LOG.warning('Configured ticket support roles no longer exist in this guild: %s', missing_roles)
        if not roles or any(r.is_default() for r in roles):
            LOG.error('Ticket support role configuration invalid (no valid support role; never use @everyone)')
            return None

        # Transcript viewers may include explicitly trusted archive/audit roles
        # distinct from support agents. Never treat extra viewers as ticket staff.
        # Continue blocking every unapproved role, including @everyone.
        extra_viewers = transcript_viewer_role_ids(guild.id)
        if guild.default_role.id in extra_viewers:
            LOG.error('The @everyone role cannot be approved for private transcripts')
            return None
        allowed_roles = {r.id for r in roles} | extra_viewers | {guild.me.top_role.id}
        for role in guild.roles:
            if role.id in allowed_roles or role.permissions.administrator:
                continue
            if logs.permissions_for(role).view_channel:
                LOG.error(
                    'Ticket-log channel %s is visible to unapproved role "%s" (%s). '
                    'Remove its View Channel access, or explicitly approve the role '
                    'as a transcript viewer in setup.py if it is trusted staff.',
                    logs.id, getattr(role, 'name', str(role.id)), role.id)
                return None
        # Existing user-specific allows must also not leak the private transcript log.
        for target in logs.overwrites:
            if isinstance(target, discord.Member) and not (target.guild_permissions.administrator or support_member(target)):
                if logs.permissions_for(target).view_channel:
                    LOG.error('Ticket log has an unauthorized member overwrite: %s', target.id)
                    return None
        log_perms=logs.permissions_for(guild.me)
        if not log_perms.send_messages or not log_perms.attach_files:
            LOG.error('Ticket log channel %s needs bot Send Messages and Attach Files permissions', logs.id)
            return None
        return c,panel,category,logs,roles

    def staff_request_allowed(self, member):
        ids=studio_store.settings()['staff_request_roles']
        return member.guild_permissions.administrator or any(r.id in ids for r in member.roles)

    def staff_configured(self,guild):
        st=config.get_settings(); c=studio_store.settings(); public=store.get_community()
        if not st or guild.id!=st.guild_id or not guild.me: return None
        panel,category,logs=(guild.get_channel(c[k]) if c[k] else None for k in ('staff_panel_channel_id','staff_category_id','staff_log_channel_id'))
        if not isinstance(panel,discord.TextChannel) or not isinstance(category,discord.CategoryChannel) or not isinstance(logs,discord.TextChannel): return None
        if panel.id==public.ticket_panel_channel_id or logs.id==public.ticket_log_channel_id: return None
        ids=c['staff_support_roles']; request=c['staff_request_roles']
        if not ids or not request or guild.default_role.id in ids|request or ids & request: return None
        roles=[guild.get_role(r) for r in ids]
        if any(r is None for r in roles): return None
        if not guild.me.guild_permissions.manage_channels: return None
        if not all(getattr(panel.permissions_for(guild.me),p,False) for p in ('view_channel','send_messages','attach_files','read_message_history')): return None
        if not all(getattr(logs.permissions_for(guild.me),p,False) for p in ('view_channel','send_messages','attach_files')): return None
        bot_role_ids={r.id for r in guild.me.roles if getattr(getattr(r,'tags',None),'bot_id',None)==guild.me.id}
        for role in guild.roles:
            if role.id not in ids|bot_role_ids and not role.permissions.administrator and logs.permissions_for(role).view_channel: return None
        for target in logs.overwrites:
            if isinstance(target,discord.Member) and target.id!=guild.me.id and not support_member(target,'staff') and logs.permissions_for(target).view_channel: return None
        return c,panel,category,logs,roles

    async def staff_startup(self):
        async with self.startup_lock:
            st=config.get_settings(); guild=self.bot.get_guild(st.guild_id) if st else None
            if not guild: return
            details=self.staff_configured(guild)
            if not details: return
            c,panel,_,_,_=details
            mid=c['staff_panel_message_id']
            try:
                if mid:
                    try:
                        msg=await panel.fetch_message(mid)
                        if msg.author.id!=self.bot.user.id: return
                        self.bot.add_view(TicketPanel(self,'staff'),message_id=msg.id)
                        return
                    except discord.NotFound: pass
                msg=await panel.send(view=TicketPanel(self,'staff'),file=discord.File(BANNER,filename=BANNER_FILE),allowed_mentions=discord.AllowedMentions.none())
                with config.connect() as conn:
                    conn.execute('UPDATE studio_settings SET staff_panel_message_id=? WHERE singleton=1 AND staff_panel_channel_id=?',(msg.id,panel.id))
                self.bot.add_view(TicketPanel(self,'staff'),message_id=msg.id)
            except discord.HTTPException: LOG.exception('Staff ticket panel unavailable')

    async def startup(self):
        async with self.startup_lock:
            st=config.get_settings()
            guild=self.bot.get_guild(st.guild_id) if st else None
            if not guild:
                return
            store.reconcile_tickets(guild)
            details=self.configured(guild)
            if not details:
                LOG.info('Ticket system not fully configured; panel not posted')
                return
            c,panel,category,logs,roles=details
            async with self.lock:
                if c.ticket_panel_message_id:
                    try:
                        msg=await panel.fetch_message(c.ticket_panel_message_id)
                        panel_state = classify_panel(msg, self.bot.user.id,
                                                     {'gt_bot:ticket:open:v1'}, BANNER_FILE)
                        if panel_state in ('current', 'unreadable'):
                            # Bind the *existing* Components V2 message after restart.
                            if getattr(self,'panel_bound_message_id',None)!=msg.id:
                                self.bot.add_view(TicketPanel(self), message_id=msg.id)
                                self.panel_bound_message_id=msg.id
                            LOG.info('Ticket buttons restored on saved message %s (%s)',
                                     msg.id, panel_state)
                            return
                        # Repair in place. Deleting the posted message creates a
                        # feedback loop with panel recovery and other services.
                        if msg.author.id != self.bot.user.id:
                            LOG.error('Saved ticket panel %s belongs to another author; preserving it',msg.id)
                            return
                        if getattr(self,'panel_bound_message_id',None)!=msg.id:
                            self.bot.add_view(TicketPanel(self),message_id=msg.id)
                            self.panel_bound_message_id=msg.id
                        if msg.id not in self.panel_stale_checked:
                            self.panel_stale_checked.add(msg.id)
                            try:
                                await msg.edit(view=TicketPanel(self),
                                    attachments=[discord.File(BANNER, filename=BANNER_FILE)],
                                    allowed_mentions=discord.AllowedMentions.none())
                                LOG.warning('Stale ticket panel %s repaired IN PLACE.',msg.id)
                            except (discord.Forbidden,discord.HTTPException,ValueError,TypeError):
                                LOG.exception('Could not repair ticket panel %s; preserving existing post',msg.id)
                        return
                    except discord.NotFound:
                        LOG.info('Saved ticket panel was deleted; publishing a fresh one')
                    except (discord.Forbidden, discord.HTTPException):
                        LOG.exception('Could not check ticket panel; will retry without duplicating it')
                        return
                if self.panel_creation_attempted:
                    LOG.debug('Ticket panel creation suppressed; already attempted this process')
                    return
                try:
                    if not BANNER.is_file():
                        LOG.error('Missing GT Bot banner %s',BANNER)
                        return
                    self.panel_creation_attempted=True
                    msg=await panel.send(view=TicketPanel(self),
                        file=discord.File(BANNER,filename=BANNER_FILE),
                        allowed_mentions=discord.AllowedMentions.none())
                    store.set_panel_message(panel.id,msg.id)
                    self.bot.add_view(TicketPanel(self), message_id=msg.id)
                    self.panel_bound_message_id=msg.id
                    LOG.info('Ticket panel published and buttons bound in %s, message %s',panel.id,msg.id)
                except (discord.Forbidden,discord.HTTPException):
                    LOG.exception('Cannot publish ticket panel')

    async def open_ticket(self,guild,member,issue,kind="public"):
        if not isinstance(member,discord.Member):
            return '✕ Server members only.'
        if kind=='staff' and not self.staff_request_allowed(member):
            return '✕ Staff access only.'
        details=self.staff_configured(guild) if kind=='staff' else self.configured(guild)
        if details is None:
            return '✕ Ticket system not configured.'
        _,_,category,_,roles=details
        if store.is_ticket_blacklisted(guild.id, member.id):
            return '✕ You are blacklisted from opening support tickets. Please contact server staff.'
        if not 5 <= len(issue.strip()) <= MAX_ISSUE:
            return '✕ Describe your issue (5–900 characters).'
        async with self.lock:
            # Recheck inside the same lock used by blacklist changes to prevent a
            # request racing a moderator's blacklist action.
            if store.is_ticket_blacklisted(guild.id, member.id):
                return '✕ You are blacklisted from opening support tickets. Please contact server staff.'
            try:
                ticket_id=store.open_ticket(guild.id,member.id,issue.strip(),panel_kind=kind)
            except sqlite3.IntegrityError:
                return '✕ You already have an open ticket.'
            except sqlite3.Error:
                LOG.exception('Ticket creation database failed')
                return '✕ Ticket system unavailable.'
            channel=None
            deletion_success=False
            try:
                channel=await guild.create_text_channel(
                    name=f'{"staff" if kind=="staff" else "ticket"}-{ticket_id:03d}',category=category,
                    overwrites=channel_overwrites(guild,member,roles),
                    topic=f'gt_bot-ticket:{ticket_id}:owner:{member.id}',
                    reason=f'GT Bot | Support ticket #{ticket_id} opened by {member.id}')
                # Commit channel ID ASAP so a restart can reconcile active tickets.
                store.mark_ticket_open(ticket_id,channel.id)
                mentions=' '.join(f'<@&{r.id}>' for r in roles)
                await channel.send(
                    f'{mentions}\n**Ticket #{ticket_id:03d}** · Opened by <@{member.id}>\n'
                    f'Issue: {discord.utils.escape_mentions(issue.strip())[:MAX_ISSUE]}',
                    view=CloseView(self),
                    allowed_mentions=discord.AllowedMentions(everyone=False,users=True,roles=roles))
                return f'✓ Ticket opened: <#{channel.id}>.'
            except (discord.Forbidden,discord.HTTPException,sqlite3.Error,ValueError):
                LOG.exception('Ticket #%s creation failed',ticket_id)
                if channel:
                    try:
                        await channel.delete(reason='GT Bot | Failed ticket setup cleanup')
                        deletion_success=True
                    except (discord.Forbidden,discord.HTTPException):
                        LOG.exception('Orphan ticket channel %s needs manual cleanup',channel.id)
                # If channel deletion failed, leave open record for staff recovery.
                if channel is None or deletion_success:
                    if store.get_ticket(channel.id if channel else 0):
                        with config.connect() as conn:
                            conn.execute('UPDATE tickets SET state="closed",closed_at=? WHERE id=?',
                                         (store.now(),ticket_id))
                    else:
                        store.remove_unfinished(ticket_id)
                return '✕ Could not create ticket.'

    async def change_ticket_blacklist(self, guild, actor, target, *, blacklisted: bool) -> str:
        """Add/remove ticket-opening restrictions for an authorized moderator."""
        settings = config.get_settings()
        if guild is None or settings is None or guild.id != settings.guild_id:
            return '✕ This command is only available in the configured GT Bot server.'
        if not isinstance(actor, discord.Member) or not isinstance(target, discord.Member):
            return '✕ Select a server member.'

        try:
            fresh_actor = await guild.fetch_member(actor.id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return '✕ Unable to verify your permissions.'
        if not member_has_utility_permission(guild, fresh_actor, 'blackticket'):
            return '✕ You are not authorized to manage the ticket blacklist. Configure this permission in setup.py.'

        try:
            fresh_target = await guild.fetch_member(target.id)
        except discord.NotFound:
            return '✕ That member is no longer in this server.'
        except (discord.Forbidden, discord.HTTPException):
            return '✕ Unable to verify the target member.'

        if fresh_target.bot:
            return '✕ Bots cannot be added to the ticket blacklist.'
        if fresh_target.id == guild.owner_id:
            return '✕ The server owner cannot be added to the ticket blacklist.'
        if fresh_target.id == fresh_actor.id:
            return '✕ You cannot change your own ticket blacklist status.'
        if (fresh_actor.id != guild.owner_id and
                not fresh_actor.guild_permissions.administrator and
                fresh_target.top_role >= fresh_actor.top_role):
            return '✕ You cannot manage the ticket blacklist for a member with an equal or higher role.'

        lock = self.blacklist_locks.setdefault((guild.id, fresh_target.id), asyncio.Lock())
        async with lock:
            # open_ticket shares self.lock, so serialize the actual state change
            # with ticket creation to avoid a blacklist/open race.
            async with self.lock:
                try:
                    if blacklisted:
                        changed = store.blacklist_ticket_user(
                            guild.id, fresh_target.id, fresh_actor.id
                        )
                    else:
                        changed = store.unblacklist_ticket_user(guild.id, fresh_target.id)
                except sqlite3.Error:
                    LOG.exception('Ticket blacklist database operation failed for member %s', fresh_target.id)
                    return '✕ Ticket blacklist storage is unavailable. No change was made.'

        name = discord.utils.escape_markdown(fresh_target.display_name)
        if blacklisted:
            if not changed:
                return f'ℹ️ {name} is already blacklisted from opening tickets.'
            result = f'✅ {name} is now blacklisted from opening tickets.'
        else:
            if not changed:
                return f'ℹ️ {name} is not currently blacklisted from opening tickets.'
            result = f'✅ {name} is no longer blacklisted from opening tickets.'

        await self._log_ticket_blacklist(guild, fresh_actor, fresh_target, blacklisted)
        LOG.info('Ticket blacklist %s: member=%s moderator=%s guild=%s',
                 'added' if blacklisted else 'removed', fresh_target.id, fresh_actor.id, guild.id)
        return result

    async def _log_ticket_blacklist(self, guild, actor, target, blacklisted: bool) -> None:
        settings = config.get_settings()
        if settings is None:
            return
        channel = guild.get_channel(settings.log_channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(settings.log_channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                LOG.warning('Could not fetch moderation log channel for ticket blacklist event')
                return
        if getattr(getattr(channel, 'guild', None), 'id', None) != guild.id:
            return
        action = 'Blacklisted from opening tickets' if blacklisted else 'Removed from ticket blacklist'
        try:
            embed = discord.Embed(
                title=f'Ticket Access · {action}',
                colour=discord.Colour.from_rgb(190, 75, 75) if blacklisted else discord.Colour.from_rgb(80, 170, 115),
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(name='Member', value=f'{target} (`{target.id}`)', inline=False)
            embed.add_field(name='Moderator', value=f'{actor} (`{actor.id}`)', inline=False)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception('Could not log ticket blacklist change for member %s', target.id)

    async def alert_transcript_failure(self,guild,ticket_id,channel_id):
        st=config.get_settings()
        c=store.get_community()
        for cid in (c.ticket_log_channel_id,st.log_channel_id if st else None):
            channel=guild.get_channel(cid) if cid else None
            if channel:
                try:
                    await channel.send(f'⚠ Ticket #{ticket_id:03d} closed, but the transcript could not be saved. '
                             f'Channel ID: {channel_id}',
                             allowed_mentions=discord.AllowedMentions.none())
                    return
                except (discord.Forbidden,discord.HTTPException):
                    pass
        LOG.error('Transcript failure for ticket %s; staff alert also failed',ticket_id)

    async def close_ticket(self,interaction,channel_id):
        if not context_ok(interaction):
            return '✕ Ticket system unavailable.'
        guild=interaction.guild
        row=store.get_ticket(channel_id)
        if not row or row['state']!='open':
            return '✕ Ticket is not open.'
        if not (interaction.user.id==row['owner_id'] or support_member(interaction.user,row.get("panel_kind","public"))):
            return '✕ Insufficient permissions.'
        async with self.lock:
            if not store.ticket_state(row['id'],'open','closing'):
                return '✕ Ticket is already closing.'
            channel=guild.get_channel(channel_id)
            if channel is None:
                store.ticket_state(row['id'],'closing','closed')
                return '✓ Ticket already removed.'
            transcript_saved=False
            try:
                details=self.staff_configured(guild) if row.get("panel_kind")=="staff" else self.configured(guild)
                if details is None:
                    raise RuntimeError('Ticket log misconfigured')
                _,_,_,logs,_=details
                part=0
                async for chunk in transcript_parts(channel,row):
                    part += 1
                    await logs.send(
                        f'Ticket #{row["id"]:03d} · <@{row["owner_id"]}> · '
                        f'Closed by <@{interaction.user.id}> · Part {part}',
                        file=discord.File(chunk,filename=f'gt_bot-ticket-{row["id"]:03d}-part-{part}.txt'),
                        allowed_mentions=discord.AllowedMentions.none())
                transcript_saved=True
            except Exception:
                LOG.exception('Transcript failed for ticket #%s',row['id'])
                if row.get('panel_kind')!='staff':
                    await self.alert_transcript_failure(guild,row['id'],channel_id)
                else:
                    LOG.error('Staff ticket transcript failed; leaving private ticket open')
                    store.ticket_state(row['id'],'closing','open')
                    return '✕ Staff transcript could not be saved; ticket remains open.'
            try:
                await channel.delete(reason=f'GT Bot | Ticket #{row["id"]} closed by {interaction.user.id}')
            except (discord.Forbidden,discord.HTTPException):
                store.ticket_state(row['id'],'closing','open')
                return '✕ Cannot delete ticket channel.'
            store.ticket_state(row['id'],'closing','closed')
            return '✓ Ticket closed.' + (' ⚠ Transcript failed.' if not transcript_saved else '')


def register_listeners(bot):
    service = TicketService(bot)
    bot.add_listener(service.startup, 'on_ready')
    bot.add_listener(service.staff_startup, 'on_ready')
    settings = config.get_settings()
    guild_ref = discord.Object(id=settings.guild_id) if settings else None

    @bot.command(name='blackticket', help='Blacklist a member from opening support tickets.')
    @commands.guild_only()
    async def blackticket_prefix(ctx: commands.Context, member: discord.Member):
        result = await service.change_ticket_blacklist(
            ctx.guild, ctx.author, member, blacklisted=True
        )
        await ctx.send(result, allowed_mentions=discord.AllowedMentions.none())

    @bot.command(name='unblackticket', help='Remove a member from the support ticket blacklist.')
    @commands.guild_only()
    async def unblackticket_prefix(ctx: commands.Context, member: discord.Member):
        result = await service.change_ticket_blacklist(
            ctx.guild, ctx.author, member, blacklisted=False
        )
        await ctx.send(result, allowed_mentions=discord.AllowedMentions.none())

    if guild_ref is not None:
        @bot.tree.command(name='blackticket', description='Blacklist a member from opening support tickets.', guild=guild_ref)
        @discord.app_commands.guild_only()
        async def blackticket_slash(interaction: discord.Interaction, member: discord.Member):
            if (interaction.guild is None or not isinstance(interaction.user, discord.Member) or
                    not member_has_utility_permission(interaction.guild, interaction.user, 'blackticket')):
                await interaction.response.send_message(
                    '✕ Insufficient permissions. Configure ticket blacklist access in setup.py.',
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            await interaction.response.defer(ephemeral=False, thinking=True)
            result = await service.change_ticket_blacklist(
                interaction.guild, interaction.user, member, blacklisted=True
            )
            await interaction.followup.send(
                result, allowed_mentions=discord.AllowedMentions.none()
            )

        @bot.tree.command(name='unblackticket', description='Remove a member from the support ticket blacklist.', guild=guild_ref)
        @discord.app_commands.guild_only()
        async def unblackticket_slash(interaction: discord.Interaction, member: discord.Member):
            if (interaction.guild is None or not isinstance(interaction.user, discord.Member) or
                    not member_has_utility_permission(interaction.guild, interaction.user, 'blackticket')):
                await interaction.response.send_message(
                    '✕ Insufficient permissions. Configure ticket blacklist access in setup.py.',
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            await interaction.response.defer(ephemeral=False, thinking=True)
            result = await service.change_ticket_blacklist(
                interaction.guild, interaction.user, member, blacklisted=False
            )
            await interaction.followup.send(
                result, allowed_mentions=discord.AllowedMentions.none()
            )

    LOG.info('Registered /blackticket, !blackticket, /unblackticket and !unblackticket; '
             'access is controlled by administrator status or setup.py utility roles.')
    return service
