"""GT Bot 3.0 manual/automatic quarantine with SQLite-backed recovery.

Channel isolation is checked against Discord's effective permissions. No bot can
promise zero visibility between an external channel creation and its gateway event.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import sqlite3

import discord
from discord.ext import commands

import config
import quarantine_store as store
from quarantine_channels import enumerate_quarantine_channels, ChannelEnumerationError
from moderation import Cooldowns, UserFacingError, check_target, try_reply_target, top_configured_role
from parsing import extract_target, InputError, MAX_REASON_CHARS

LOG = logging.getLogger('gt_bot.quarantine')
QUARANTINE_CHANNEL_FIX = 'type20-guarded-rest-2026-11-19-v1'
LOG.info('GT Bot quarantine channel compatibility %s active', QUARANTINE_CHANNEL_FIX)
DURATION = timedelta(hours=24)
RECONCILE_SECONDS = 60


def joined_marker(member) -> str | None:
    value = getattr(member, 'joined_at', None)
    return store.stamp(value) if value is not None else None


def parse_quarantine_target(arguments: str, reply_id: int | None) -> tuple[int, str]:
    explicit_id, rest = extract_target(arguments)
    target = explicit_id if explicit_id is not None else reply_id
    if target is None:
        raise InputError('✕ Member required.')
    if not 0 < target <= config.MAX_SQLITE_ID:
        raise InputError('✕ Invalid member ID.')
    reason = rest.strip() or 'No reason provided.'
    if len(reason) > MAX_REASON_CHARS:
        raise InputError(f'✕ Reason too long (max {MAX_REASON_CHARS} characters).')
    return target, reason


def staff_can_quarantine(actor, staff_roles: dict) -> bool:
    """The staff-role setting grants command access; GT Bot enforces isolation.

    Only the bot needs Discord's Manage Roles permission. Target hierarchy and
    safe role-removal checks still run in QuarantineService.
    """
    if getattr(actor.guild_permissions, 'administrator', False):
        return True
    role = top_configured_role(actor, staff_roles)
    return role is not None and role.can_quarantine


def cannot_manage(member, bot_member, quarantine_role) -> str | None:
    if (quarantine_role.is_default() or quarantine_role.managed or
            quarantine_role >= bot_member.top_role or
            getattr(getattr(quarantine_role, 'permissions', None), 'administrator', False)):
        return '✕ GT Bot cannot manage the quarantine role.'
    for role in member.roles:
        if role.is_default() or role.id == quarantine_role.id:
            continue
        if role.managed or role >= bot_member.top_role:
            return '✕ A member role cannot be safely removed.'
    return None


class QuarantineService:
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.cooldowns = Cooldowns()
        # Global lock also protects shared quarantine-role channel overwrites.
        self.lock = asyncio.Lock()
        self.worker: asyncio.Task | None = None
        self._reconcile_queued = False

    def configured(self, guild) -> tuple[config.ServerSettings, discord.Role]:
        settings = config.get_settings()
        if settings is None:
            raise UserFacingError('✕ Server not configured.')
        if guild.id != settings.guild_id:
            raise UserFacingError('✕ Unauthorized server.')
        if not settings.quarantine_role_id:
            raise UserFacingError('✕ Quarantine role not configured.')
        role = guild.get_role(settings.quarantine_role_id)
        if role is None:
            raise UserFacingError('✕ Quarantine role not found.')
        return settings, role

    async def _member(self, guild, member_id):
        try:
            return await guild.fetch_member(member_id)
        except discord.NotFound:
            return None

    async def _bot_member(self, guild):
        own = guild.me
        if own is None and self.bot.user:
            own = await guild.fetch_member(self.bot.user.id)
        if own is None or not own.guild_permissions.manage_roles:
            raise UserFacingError('✕ GT Bot lacks required permissions.')
        return own

    async def _notify(self, guild, text: str, *, action: str | None = None,
                      actor_id: int = 0, member_id: int = 0, reason: str = '') -> bool:
        """Existing moderation logs remain EMBEDS; edit/deletion logs are plain text."""
        try:
            settings = config.get_settings()
            if settings is None or settings.guild_id != guild.id:
                return False
            channel = guild.get_channel(settings.log_channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(settings.log_channel_id)
            if getattr(getattr(channel, 'guild', None), 'id', None) != guild.id:
                raise ValueError('Invalid log channel')
            embed = discord.Embed(title='Quarantine · GT Bot', color=0x25282B,
                                  timestamp=discord.utils.utcnow())
            embed.add_field(name='Event', value=discord.utils.escape_mentions(text)[:1024], inline=False)
            if member_id:
                embed.add_field(name='Target', value=f'<@{member_id}>', inline=True)
            if actor_id:
                embed.add_field(name='Moderator', value=f'<@{actor_id}>', inline=True)
            if reason:
                embed.add_field(name='Reason', value=discord.utils.escape_mentions(reason)[:1024], inline=False)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return True
        except Exception:
            LOG.exception('Could not deliver quarantine log: %s', text)
            return False

    async def _record(self, guild, action, actor_id, member_id, reason) -> bool:
        try:
            config.record_action(action, guild.id, actor_id, member_id, reason,
                                 int(DURATION.total_seconds()) if action in {'quarantine','auto_quarantine'} else None)
            return True
        except Exception:
            LOG.exception('Could not save quarantine history')
            return False

    async def _preflight(self, guild, member, role, bot_member):
        failure = cannot_manage(member, bot_member, role)
        if failure:
            raise UserFacingError(failure)
        # Use raw REST channel metadata so an unknown Discord channel type
        # (e.g. type 20) does not crash guild.fetch_channels(). The helper
        # refuses incomplete rosters and unsupported permission semantics.
        try:
            channels = await enumerate_quarantine_channels(guild)
        except ChannelEnumerationError as exc:
            raise UserFacingError(f'✕ Cannot verify channel isolation: {exc}.') from exc
        for channel in channels:
            permissions = channel.permissions_for(bot_member)
            if not permissions.manage_roles or not permissions.view_channel:
                raise UserFacingError(
                    f'✕ GT Bot requires View Channel and Manage Roles in channel {channel.id} '
                    'to guarantee isolation.'
                )
        return channels

    async def _deny(self, channel, target, kind: str, guild_id: int):
        prior = channel.overwrites_for(target)
        if prior.view_channel is False:
            return
        store.save_overwrite(guild_id, channel.id, kind, target.id, prior.view_channel)
        updated = discord.PermissionOverwrite.from_pair(*prior.pair())
        updated.view_channel = False
        await channel.set_permissions(target, overwrite=updated, reason='GT Bot quarantine isolation')

    async def _apply(self, guild, member, role, bot_member, *, preflight: bool = True):
        channels = await self._preflight(guild, member, role, bot_member) if preflight else await enumerate_quarantine_channels(guild)
        # Never leave unmanageable non-quarantine roles in place.
        failure = cannot_manage(member, bot_member, role)
        if failure:
            raise UserFacingError(failure)
        if {r.id for r in member.roles if not r.is_default()} != {role.id}:
            await member.edit(roles=[role], reason='GT Bot quarantine: isolate roles')
        for channel in channels:
            await self._deny(channel, role, 'role', guild.id)
            await self._deny(channel, member, 'member', guild.id)
        # Fresh REST state rather than stale gateway cache for verification.
        fresh_member = await guild.fetch_member(member.id)
        if {r.id for r in fresh_member.roles if not r.is_default()} != {role.id}:
            raise UserFacingError('✕ Cannot safely isolate this member.')
        current_channels = await enumerate_quarantine_channels(guild)
        for channel in current_channels:
            if channel.permissions_for(fresh_member).view_channel:
                LOG.error('Quarantine verification failed in channel %s (type %s) for member %s',
                          channel.id, getattr(channel, 'type', 'cached'), fresh_member.id)
                raise UserFacingError('✕ Cannot safely isolate this member.')
        for thread in getattr(guild, 'threads', []):
            if thread.permissions_for(fresh_member).view_channel:
                raise UserFacingError('✕ Cannot safely isolate this member.')
        return fresh_member

    async def _restore_overwrites(self, guild, kind, target_id, target, *, allow_missing=False):
        """Restore ONLY View Channel, and only if still equal to our applied deny."""
        failures = []
        snapshots = store.get_overwrites(guild.id, kind, target_id)
        if not snapshots:
            return failures
        # Unknown Discord channel types must be restored too; never silently
        # throw away their saved permission state during release/rollback.
        try:
            available = {channel.id: channel for channel in await enumerate_quarantine_channels(guild)}
        except Exception:
            LOG.exception('Cannot inspect channels to restore quarantine overwrites')
            return [channel_id for channel_id, _ in snapshots]
        for channel_id, original in snapshots:
            channel = available.get(channel_id)
            if channel is None:
                # REST can omit channels GT Bot cannot view. A missing entry
                # does NOT prove deletion; preserve the overwrite checkpoint
                # for later reconciliation rather than losing restore data.
                LOG.error('Cannot locate saved quarantine overwrite channel %s; keeping checkpoint', channel_id)
                failures.append(channel_id)
                continue
            if target is None:
                failures.append(channel_id)
                continue
            try:
                prior = channel.overwrites_for(target)
                if prior.view_channel is False:
                    restore = discord.PermissionOverwrite.from_pair(*prior.pair())
                    restore.view_channel = original
                    await channel.set_permissions(target, overwrite=restore if not restore.is_empty() else None,
                                                  reason='GT Bot quarantine release')
                # If admin changed the View Channel field, do not overwrite admin.
                store.remove_overwrite(guild.id, channel_id, kind, target_id)
            except (discord.Forbidden, discord.HTTPException, OSError):
                LOG.exception('Failed restoring %s overwrite %s/%s', kind, channel_id, target_id)
                failures.append(channel_id)
        return failures

    async def _restore_shared_role(self, guild, role, *, except_member=None):
        if store.active_count(guild.id, except_member=except_member):
            return []
        return await self._restore_overwrites(guild, 'role', role.id, role)

    async def _rollback(self, guild, member, role, record):
        """On any incomplete rollback keep a durable recovery marker."""
        store.update(guild.id, record.member_id, status='rollback_pending')
        faults = []
        if member is not None:
            try:
                roles = [r for rid in record.original_roles if (r := guild.get_role(rid)) is not None]
                await member.edit(roles=roles, reason='GT Bot quarantine rollback')
            except (discord.Forbidden, discord.HTTPException):
                faults.append('roles')
        else:
            faults.append('member unavailable')
        faults += [f'overwrite:{x}' for x in await self._restore_overwrites(guild, 'member', record.member_id, member)]
        faults += [f'role:{x}' for x in await self._restore_shared_role(guild, role, except_member=record.member_id)]
        if not faults:
            store.delete(guild.id, record.member_id)
        return faults

    async def isolate(self, guild, member, *, actor_id: int, reason: str,
                      automatic: bool = False, reset_expiry: bool = True,
                      announce: bool = True) -> bool:
        """Apply/renew under one lock; only return True after verified isolation."""
        async with self.lock:
            settings, role = self.configured(guild)
            bot_member = await self._bot_member(guild)
            existing = store.get(guild.id, member.id)
            if existing is not None and existing.status not in {'active', 'applying'}:
                raise UserFacingError('✕ Quarantine recovery in progress.')
            if existing is None:
                # Preflight before writing the checkpoint; role changes occur AFTER save.
                try:
                    await self._preflight(guild, member, role, bot_member)
                except Exception as exc:
                    if isinstance(exc, UserFacingError):
                        details = str(exc)
                    elif isinstance(exc, discord.Forbidden):
                        details = 'Discord denied channel access; check GT Bot role permissions.'
                    elif isinstance(exc, discord.HTTPException):
                        details = 'Discord channel API request failed; retry when API is available.'
                    else:
                        details = f'Unable to inspect all server channels ({type(exc).__name__}).'
                    await self._notify(guild, 'Quarantine refused: ' + details[:700],
                                       actor_id=actor_id, member_id=member.id, reason=reason)
                    raise
                store.insert(guild.id, member.id, actor_id, reason,
                             [r.id for r in member.roles if not r.is_default()],
                             joined_marker(member), store.utcnow() + DURATION)
            else:
                if (not joined_marker(member) or not existing.original_joined_at or
                        joined_marker(member) != existing.original_joined_at):
                    store.update(guild.id, member.id, eligible=False)
                store.update(guild.id, member.id, status='applying')
            record = store.get(guild.id, member.id)
            try:
                await self._apply(guild, member, role, bot_member)
            except Exception:
                LOG.exception('Cannot isolate %s in %s; recovering', member.id, guild.id)
                if existing is None:
                    faults = await self._rollback(guild, member, role, record)
                    await self._notify(guild,
                                       'URGENT: Isolation failed; rollback incomplete: ' + ', '.join(faults)
                                       if faults else 'Isolation failed; changes rolled back',
                                       actor_id=actor_id, member_id=member.id, reason=reason)
                else:
                    # Existing quarantine must not lose its snapshot or silently expire.
                    store.update(guild.id, member.id, status='active')
                    await self._notify(guild, 'URGENT: Could not reverify active quarantine', member_id=member.id)
                raise UserFacingError('✕ Cannot safely isolate this member.') from None
            new_expiry = store.utcnow() + DURATION if reset_expiry else record.expires_at
            store.update(guild.id, member.id, status='active', expires_at=new_expiry)
        if not announce:
            return True
        action = 'auto_quarantine' if automatic else 'quarantine'
        persisted = await self._record(guild, action, actor_id, member.id, reason)
        logged = await self._notify(guild, 'Automatic 24h quarantine' if automatic else 'Manual 24h quarantine',
                                    action=action, actor_id=actor_id, member_id=member.id, reason=reason)
        try:
            await member.send(f'GT Bot\nYou have been quarantined in {discord.utils.escape_mentions(guild.name)} for 24h.\nReason: {discord.utils.escape_mentions(reason)}',
                              allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            pass
        return logged and persisted

    async def release(self, guild, member_id: int, *, actor_id: int = 0,
                      reason: str = '24-hour quarantine completed', expired: bool = False) -> tuple[bool, list[str]]:
        """Restore roles on continuous membership only; retry incomplete removals."""
        async with self.lock:
            record = store.get(guild.id, member_id)
            if record is None:
                raise UserFacingError('✕ Member is not quarantined.')
            settings, role = self.configured(guild)
            store.update(guild.id, member_id, status='releasing')
            member = await self._member(guild, member_id)
            missing = []
            continuity = bool(member and record.eligible and record.original_joined_at and
                              joined_marker(member) == record.original_joined_at)
            if member is not None:
                restore_roles = []
                if continuity:
                    bot_member = await self._bot_member(guild)
                    for rid in record.original_roles:
                        original_role = guild.get_role(rid)
                        if original_role is None or original_role.managed or original_role >= bot_member.top_role:
                            missing.append(f'role:{rid}')
                        else:
                            restore_roles.append(original_role)
                try:
                    await member.edit(roles=restore_roles, reason='GT Bot quarantine release')
                except (discord.Forbidden, discord.HTTPException):
                    store.update(guild.id, member_id, status='releasing')
                    raise UserFacingError('✕ Could not remove quarantine role.') from None
            else:
                # No historical roles may be restored after leaving; retain state
                # until rejoin so member overwrites can be safely cleaned.
                store.update(guild.id, member_id, eligible=False, status='releasing')
                return False, ['member absent; awaiting cleanup on rejoin']
            faults = await self._restore_overwrites(guild, 'member', member_id, member)
            if faults:
                store.update(guild.id, member_id, status='releasing')
                raise UserFacingError('✕ Could not restore channel permissions.')
            shared = await self._restore_shared_role(guild, role, except_member=member_id)
            if shared:
                store.update(guild.id, member_id, status='releasing')
                raise UserFacingError('✕ Could not restore quarantine channel restrictions.')
            store.delete(guild.id, member_id)
        action = 'quarantine_expired' if expired else 'unquarantine'
        persisted = await self._record(guild, action, actor_id, member_id, reason)
        logged = await self._notify(guild, '24h quarantine expired' if expired else 'Quarantine released',
                                    actor_id=actor_id, member_id=member_id,
                                    reason=reason + (f' | Partial restoration: {missing}' if missing else ''))
        return logged and persisted, missing

    async def execute(self, ctx, action: str, arguments: str):
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send('✕ Server-only command.', allowed_mentions=discord.AllowedMentions.none())
            return
        actor = ctx.author
        if not self.cooldowns.take(ctx.guild.id, actor.id, action):
            await ctx.send('✕ Command cooldown: 3s.', allowed_mentions=discord.AllowedMentions.none())
            return
        try:
            settings, role = self.configured(ctx.guild)
            roles = config.get_staff_roles()
            if not staff_can_quarantine(actor, roles):
                raise UserFacingError('✕ Insufficient permissions.')
            explicit, _ = extract_target(arguments)
            reply = None if explicit is not None else await try_reply_target(ctx.message)
            target_id, reason = parse_quarantine_target(arguments, reply)
            if target_id == actor.id:
                raise UserFacingError('✕ You cannot moderate yourself.')
            if target_id == ctx.guild.owner_id:
                raise UserFacingError('✕ Cannot moderate the server owner.')
            if self.bot.user and target_id == self.bot.user.id:
                raise UserFacingError('✕ Cannot moderate GT Bot.')
            # A member may have lost the delegated staff role after sending
            # the command; refresh the actor before comparing role hierarchy.
            try:
                actor = await ctx.guild.fetch_member(ctx.author.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                raise UserFacingError('✕ Cannot verify your current roles.') from None
            roles = config.get_staff_roles()
            if not staff_can_quarantine(actor, roles):
                raise UserFacingError('✕ Insufficient permissions.')
            member = await self._member(ctx.guild, target_id)
            if action == 'quarantine':
                if member is None:
                    raise UserFacingError('✕ Member not found.')
                bot_member = await self._bot_member(ctx.guild)
                check_target(ctx.guild, actor, bot_member, member, 'quarantine', roles)
                logged = await self.isolate(ctx.guild, member, actor_id=actor.id, reason=reason)
                result = f'✓ Quarantined <@{target_id}> for 24h.'
            else:
                if member is None:
                    raise UserFacingError('✕ Member not found.')
                bot_member = await self._bot_member(ctx.guild)
                check_target(ctx.guild, actor, bot_member, member, 'quarantine', roles)
                logged, missing = await self.release(ctx.guild, target_id, actor_id=actor.id,
                                                     reason=reason, expired=False)
                result = f'✓ Released <@{target_id}> from quarantine.'
                if missing:
                    result += ' ⚠ Partial role restoration.'
            if not logged:
                result += ' ⚠ Log failed.'
            await ctx.send(result, allowed_mentions=discord.AllowedMentions.none())
        except (InputError, UserFacingError) as exc:
            await ctx.send(str(exc), allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception('Discord denied quarantine command')
            await ctx.send('✕ GT Bot lacks required permissions.', allowed_mentions=discord.AllowedMentions.none())
        except (sqlite3.Error, OSError):
            LOG.exception('Database failure in quarantine command')
            await ctx.send('✕ Configuration unavailable.', allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            LOG.exception('Unexpected quarantine error')
            await ctx.send('✕ Command failed.', allowed_mentions=discord.AllowedMentions.none())

    async def member_left(self, member):
        settings = config.get_settings()
        if settings and member.guild.id == settings.guild_id and store.get(member.guild.id, member.id):
            store.update(member.guild.id, member.id, eligible=False)

    async def member_joined(self, member):
        settings = config.get_settings()
        if settings is None or member.guild.id != settings.guild_id:
            return
        record = store.get(member.guild.id, member.id)
        if record is None:
            return
        store.update(member.guild.id, member.id, eligible=False)
        if record.expires_at <= store.utcnow() or record.status == 'releasing':
            try:
                await self.release(member.guild, member.id, expired=True)
            except Exception:
                LOG.exception('Failed quarantine release on rejoin')
            return
        try:
            await self.isolate(member.guild, member, actor_id=record.actor_id,
                               reason=record.reason, automatic=True, reset_expiry=False,
                               announce=False)
        except Exception:
            LOG.exception('URGENT: Cannot reapply quarantine on rejoin %s', member.id)
            await self._notify(member.guild, 'URGENT: Rejoined member could not be isolated', member_id=member.id)

    async def reconcile(self):
        settings = config.get_settings()
        if settings is None or not settings.quarantine_role_id:
            return
        guild = self.bot.get_guild(settings.guild_id)
        if guild is None:
            return
        for record in store.list_records(guild.id):
            try:
                member = await self._member(guild, record.member_id)
                if member is not None and (not joined_marker(member) or
                        not record.original_joined_at or joined_marker(member) != record.original_joined_at):
                    store.update(guild.id, record.member_id, eligible=False)
                if record.status == 'rollback_pending':
                    async with self.lock:
                        role = guild.get_role(settings.quarantine_role_id)
                        if role:
                            await self._rollback(guild, member, role, record)
                    continue
                if record.status == 'releasing' or record.expires_at <= store.utcnow():
                    await self.release(guild, record.member_id, expired=True)
                elif member is not None:
                    # Idempotent enforcement after reconnect, channel permission changes,
                    # or incomplete applying checkpoint; DO NOT reset duration.
                    await self.isolate(guild, member, actor_id=record.actor_id,
                                       reason=record.reason, reset_expiry=False,
                                       announce=False)
            except Exception:
                LOG.exception('URGENT: Could not reconcile quarantine for %s', record.member_id)
                await self._notify(guild, 'URGENT: Quarantine reconciliation failed', member_id=record.member_id)

    async def _periodic(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await self.reconcile()
            except Exception:
                LOG.exception('Quarantine scheduled reconciliation failed')
            await asyncio.sleep(RECONCILE_SECONDS)

    async def ready(self):
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._periodic(), name='gt_bot-quarantine-reconciler')

    async def member_updated(self, before, after):
        if ({r.id for r in before.roles} != {r.id for r in after.roles} and
                store.get(after.guild.id, after.id) is not None):
            await self.schedule_reconcile()

    async def schedule_reconcile(self, *args):
        if self._reconcile_queued:
            return
        self._reconcile_queued = True
        try:
            await asyncio.sleep(1)
            await self.reconcile()
        finally:
            self._reconcile_queued = False


def register_commands(bot: commands.Bot) -> QuarantineService:
    service = QuarantineService(bot)

    @bot.command(name='quarantine')
    async def quarantine(ctx: commands.Context, *, args: str = ''):
        await service.execute(ctx, 'quarantine', args)

    @bot.command(name='unquarantine')
    async def unquarantine(ctx: commands.Context, *, args: str = ''):
        await service.execute(ctx, 'unquarantine', args)

    bot.add_listener(service.ready, 'on_ready')
    bot.add_listener(service.member_left, 'on_member_remove')
    bot.add_listener(service.member_joined, 'on_member_join')
    bot.add_listener(service.schedule_reconcile, 'on_guild_channel_create')
    bot.add_listener(service.schedule_reconcile, 'on_guild_channel_update')
    bot.add_listener(service.schedule_reconcile, 'on_guild_role_update')
    bot.add_listener(service.schedule_reconcile, 'on_thread_create')
    bot.add_listener(service.schedule_reconcile, 'on_thread_update')
    bot.add_listener(service.member_updated, 'on_member_update')
    return service
