"""GT Bot moderation utilities, multi-role actions and first-join welcome."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import re
from pathlib import Path

import discord
from discord.ext import commands

import config
import studio_store
import v4_store as store
from moderation import Cooldowns, top_configured_role

LOG = logging.getLogger('gt_bot.community')
GT_BOT_ACCENT = 0xFFFFFF
WELCOME_BANNER = Path(__file__).resolve().parent / 'assets' / 'gt_bot-community-banner-white.webp'
WELCOME_BANNER_NAME = 'gt_bot-community-banner-white.webp'
MAX_PURGE = 5000
MAX_SCAN = 100_000
USER_ID = re.compile(r'^<@!?(\d{15,20})>$|^(\d{15,20})$')
ROLE_ID = re.compile(r'^<@&(\d{15,20})>$|^(\d{15,20})$')
ROLE_OPERATION = re.compile(r'^([+-]?)(?:<@&(\d{15,20})>|(\d{15,20}))$')
MAX_ROLE_OPERATIONS = 20
REQUIRED = {'purge':'manage_messages','lock':'manage_channels','role':'manage_roles'}


def authorized(actor, action: str) -> bool:
    """Delegate configured bot commands without granting native Discord powers."""
    if action not in REQUIRED:
        return False
    if getattr(actor.guild_permissions, "administrator", False):
        return True
    role = top_configured_role(actor, config.get_staff_roles())
    return bool(role and role.permits(action))


def read_ids(arguments: str) -> tuple[int,int] | None:
    parts = arguments.strip().split()
    if len(parts) != 2:
        return None
    user, role = USER_ID.fullmatch(parts[0]), ROLE_ID.fullmatch(parts[1])
    if user is None or role is None:
        return None
    return int(user.group(1) or user.group(2)), int(role.group(1) or role.group(2))


def parse_bulk_roles(arguments: str) -> tuple[int, list[tuple[int, str]]]:
    """Parse !toggle roles @member [+|-]@role, with no partial applications.

    Bare roles toggle their membership. +role always adds; -role always removes.
    """
    tokens = arguments.strip().split()
    if not 2 <= len(tokens) <= MAX_ROLE_OPERATIONS + 1:
        raise ValueError('✕ Usage: !toggle roles @member @role1 +@role2 -@role3 (max 20 roles).')
    member = USER_ID.fullmatch(tokens[0])
    if member is None:
        raise ValueError('✕ First argument must be a member mention or user ID.')
    target_id = int(member.group(1) or member.group(2))
    operations = []
    seen = set()
    for token in tokens[1:]:
        match = ROLE_OPERATION.fullmatch(token)
        if match is None:
            raise ValueError('✕ Roles must be mentions or IDs, optionally prefixed by + or -.')
        role_id = int(match.group(2) or match.group(3))
        if role_id in seen:
            raise ValueError('✕ Duplicate role in the same command.')
        seen.add(role_id)
        operations.append((role_id, match.group(1) or 'toggle'))
    return target_id, operations


def role_change_failure(guild, actor, bot_member, member, requested_roles, quarantine_role_id=None):
    """Enforce actor AND bot hierarchy on BOTH target and changed roles.

    A configured staff command grants no privilege to alter someone of equal
    or higher rank. The Discord owner may bypass actor hierarchy, but GT Bot
    can never bypass its own hierarchy. No self-role escalation is possible.
    """
    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        return '✕ GT Bot needs Manage Roles.'
    if member.id == guild.owner_id or member.id == getattr(bot_member, 'id', None):
        return '✕ Cannot modify the server owner or GT Bot.'
    if member.id == actor.id:
        return '✕ You cannot change your own roles.'
    if getattr(member, 'bot', False):
        return '✕ Cannot change bot roles.'
    if member.top_role >= bot_member.top_role:
        return '✕ GT Bot cannot modify a member at or above its rank.'
    if actor.id != guild.owner_id and member.top_role >= actor.top_role:
        return '✕ Target has an equal or higher role than you.'
    for role in requested_roles:
        if (role.is_default() or role.managed or role.id == quarantine_role_id or
                role >= bot_member.top_role or role.permissions.administrator):
            return '✕ Protected, managed, administrator or higher bot role cannot be changed.'
        if actor.id != guild.owner_id and role >= actor.top_role:
            return '✕ You cannot change a role equal to or above your highest role.'
    return None


def snapshot(channel, target) -> tuple[int,str,bool,int,int]:
    existed = target in channel.overwrites
    overwrite = channel.overwrites_for(target)
    allow, deny = overwrite.pair()
    kind = 'role' if isinstance(target, discord.Role) else 'member'
    return target.id, kind, existed, allow.value, deny.value


def original_overwrite(row):
    if not row['existed']:
        return None
    return discord.PermissionOverwrite.from_pair(discord.Permissions(row['original_allow']),
                                                  discord.Permissions(row['original_deny']))


def targets_for_lock(guild, channel, staff_ids, saved_ids=frozenset()):
    """Modify only necessary overwrites, minimizing Discord API operations.

    A deny on @everyone blocks normal typing unless a role/member overwrite
    explicitly allows it. Configured staff must receive a role-level allow.
    """
    everyone=guild.default_role
    targets=[(everyone,False)]
    for role in guild.roles:
        if role.id in (everyone.id,guild.me.top_role.id) or role.permissions.administrator:
            continue
        previous=channel.overwrites_for(role).send_messages
        if role.id in staff_ids or previous is True or ('role',role.id) in saved_ids:
            targets.append((role,role.id in staff_ids))
    for target in channel.overwrites:
        if isinstance(target,discord.Member):
            staff=target.guild_permissions.administrator or any(r.id in staff_ids for r in target.roles)
            previous=channel.overwrites_for(target).send_messages
            if (staff and previous is not True) or (not staff and previous is True) or ('member',target.id) in saved_ids:
                targets.append((target,bool(staff)))
    return targets


class CommunityService:
    def __init__(self, bot, audit):
        self.bot = bot
        self.audit = audit
        self.cooldowns = Cooldowns()
        self.lock = asyncio.Lock()
        self.role_locks = {}

    async def tell(self, ctx, message):
        try:
            await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception('Cannot send response')

    async def check(self, ctx, command):
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await self.tell(ctx, '✕ Server-only command.')
            return False
        if not self.cooldowns.take(ctx.guild.id, ctx.author.id, command):
            await self.tell(ctx, '✕ Command cooldown: 3s.')
            return False
        settings = config.get_settings()
        if settings is None or settings.guild_id != ctx.guild.id:
            await self.tell(ctx, '✕ Server not configured.')
            return False
        action = 'lock' if command == 'unlock' else command
        if not authorized(ctx.author, action):
            await self.tell(ctx, '✕ Insufficient permissions.')
            return False
        return True

    async def purge(self, ctx, args):
        if not await self.check(ctx, 'purge'):
            return
        if not args.strip().isascii() or not args.strip().isdecimal():
            await self.tell(ctx, '✕ Usage: !purge 1000')
            return
        count = int(args.strip())
        if not 1 <= count <= MAX_PURGE:
            await self.tell(ctx, '✕ Purge limit: 1–5000.')
            return
        st = config.get_settings()
        community = store.get_community()
        if ctx.channel.id in {st.log_channel_id, community.ticket_log_channel_id}:
            await self.tell(ctx, '✕ Logging channels are protected.')
            return
        if not ctx.channel.permissions_for(ctx.guild.me).manage_messages:
            await self.tell(ctx, '✕ GT Bot lacks Manage Messages.')
            return
        targets = []
        try:
            checked = 0
            async for msg in ctx.channel.history(limit=None):
                checked += 1
                if not msg.pinned:
                    targets.append(msg)
                    if len(targets) == count:
                        break
                if checked >= MAX_SCAN:
                    break
        except (discord.Forbidden, discord.HTTPException):
            await self.tell(ctx, '✕ Could not read channel history.')
            return
        # Intentionally include the command message when it is unpinned.
        cutoff = discord.utils.utcnow() - timedelta(days=14, minutes=-1)
        newer = [m for m in targets if m.created_at > cutoff]
        older = [m for m in targets if m.created_at <= cutoff]
        succeeded = 0
        failed = 0
        # Suppress audit-per-message events for the requested purge. One summary only.
        self.audit.suppress((m.id for m in targets), ttl=7200)
        async def delete_one(m):
            nonlocal succeeded, failed
            try:
                await m.delete()
                succeeded += 1
            except (discord.Forbidden, discord.HTTPException):
                failed += 1
                self.audit.unsuppress([m.id])

        for index in range(0, len(newer), 100):
            batch = newer[index:index+100]
            if len(batch) == 1:
                await delete_one(batch[0])
            else:
                try:
                    await ctx.channel.delete_messages(batch)
                    succeeded += len(batch)
                except (discord.Forbidden, discord.HTTPException):
                    # Individual fallback enables accurate counts even after a bulk failure.
                    for m in batch:
                        await delete_one(m)
        for m in older:
            await delete_one(m)
        text = (f'Purge · Moderator: <@{ctx.author.id}> · Channel: <#{ctx.channel.id}>\n'
                f'Deleted: {succeeded} · Failed: {failed} · Pinned protected · '
                f'Time: {studio_store.stamp()}')
        if not await self.audit._send(ctx.guild, text):
            LOG.warning('Purge audit summary could not be delivered')
        await self.tell(ctx, f'✓ Purged {succeeded} messages.' +
                        (f' ✕ {failed} failed.' if failed else ''))

    async def role(self, ctx, args):
        """Legacy !role command stays available for older setup permissions.

        Unlike toggling, bare role mentions in !role explicitly ADD roles.
        """
        await self.change_roles(ctx, args, legacy_add=True)

    async def toggle_roles(self, ctx, args):
        await self.change_roles(ctx, args, legacy_add=False)

    async def change_roles(self, ctx, args, *, legacy_add=False):
        if not await self.check(ctx, 'role'):
            return
        try:
            member_id, operations = parse_bulk_roles(args)
        except ValueError as exc:
            await self.tell(ctx, str(exc))
            return
        if legacy_add:
            operations = [(role_id, 'add' if op == 'toggle' else op)
                          for role_id, op in operations]
        guild = ctx.guild
        roles = []
        for role_id, operation in operations:
            role = guild.get_role(role_id)
            if role is None:
                await self.tell(ctx, '✕ Role not found.' if legacy_add else
                                f'✕ Role `{role_id}` not found. No roles changed.')
                return
            roles.append((role, operation))
        bot_member = guild.me
        if bot_member is None and self.bot.user:
            try:
                bot_member = await guild.fetch_member(self.bot.user.id)
            except (discord.Forbidden, discord.HTTPException, discord.NotFound):
                pass
        # Lock serializes concurrent commands targeting the same member.
        lock = self.role_locks.setdefault((guild.id, member_id), asyncio.Lock())
        async with lock:
            try:
                actor = await guild.fetch_member(ctx.author.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await self.tell(ctx, '✕ Cannot verify your current roles. No roles changed.')
                return
            if not authorized(actor, 'role'):
                await self.tell(ctx, '✕ Insufficient permissions. No roles changed.')
                return
            try:
                member = await guild.fetch_member(member_id)  # latest membership
            except discord.NotFound:
                await self.tell(ctx, '✕ Member not found.')
                return
            except (discord.Forbidden, discord.HTTPException):
                await self.tell(ctx, '✕ Cannot fetch member.')
                return
            error = role_change_failure(guild, actor, bot_member, member,
                                        [r for r, _ in roles],
                                        config.get_settings().quarantine_role_id)
            if error:
                await self.tell(ctx, error + ' No roles changed.')
                return
            new_roles = {role.id: role for role in member.roles if not role.is_default()}
            added, removed = [], []
            for role, operation in roles:
                is_present = role.id in new_roles
                should_add = (not is_present if operation == 'toggle'
                              else operation in ('+', 'add'))
                if should_add and not is_present:
                    new_roles[role.id] = role
                    added.append(role.id)
                elif not should_add and is_present:
                    new_roles.pop(role.id)
                    removed.append(role.id)
            if not added and not removed:
                if legacy_add and len(roles) == 1:
                    await self.tell(ctx, '✕ Member already has that role.')
                else:
                    await self.tell(ctx, '✓ No role changes were necessary.')
                return
            # One PATCH reduces partial application risk compared with individually
            # adding/removing roles. All permissions and roles were validated first.
            try:
                await member.edit(roles=list(new_roles.values()),
                                  reason=f'GT Bot | Roles changed by moderator {ctx.author.id}')
            except (discord.Forbidden, discord.HTTPException):
                LOG.exception('Bulk role update denied for user %s', member_id)
                await self.tell(ctx, '✕ Discord rejected the role update. No success reported.')
                return
            summary = (f'Added: {", ".join(studio_store.role_text(guild, i) for i in added) or "None"}\n'
                       f'Removed: {", ".join(studio_store.role_text(guild, i) for i in removed) or "None"}')
            if legacy_add and len(roles) == 1:
                await self.tell(ctx, f'✓ Added {studio_store.role_text(guild, roles[0][0].id)} to <@{member_id}>.')
            else:
                await self.tell(ctx, f'✓ Updated roles for <@{member_id}>.\n{summary}')
            try:
                await self.audit._send(guild, 'Bulk role update\n'
                           f'Moderator: <@{ctx.author.id}>\nMember: <@{member_id}>\n'
                           f'{summary}\nTime: {studio_store.stamp()}')
            except Exception:
                LOG.exception('Bulk role audit failed; Discord role update already succeeded')

    async def restore(self, guild, channel, channel_id):
        """Restore FULL original overwrites. Keep recovery data on failures."""
        rows = store.saved_overwrites(channel_id)
        failed=[]
        for row in rows:
            target = guild.get_role(row['target_id']) if row['target_kind']=='role' else guild.get_member(row['target_id'])
            if target is None:
                # Target was deleted; no overwrite can be restored. Ignore safely.
                continue
            try:
                await channel.set_permissions(target, overwrite=original_overwrite(row),
                                              reason='GT Bot | Restore channel lockdown permissions')
            except (discord.Forbidden, discord.HTTPException):
                failed.append(row['target_id'])
        if not failed:
            store.finish_unlock(channel_id)
        return failed

    async def lock_one(self, guild, channel):
        channel_id=channel.id
        state=store.lock_state(channel_id)
        if state is not None:
            return ('already' if state=='locked' else 'recovery', [])
        bot_permissions = channel.permissions_for(guild.me)
        if not (bot_permissions.manage_channels and bot_permissions.manage_roles):
            return ('failed', [])
        # Hierarchy prevents editing a higher role's overrides. Refuse rather
        # than reporting a partial isolation that still lets members type.
        if any(r >= guild.me.top_role and not r.permissions.administrator
               and channel.overwrites_for(r).send_messages is True
               for r in guild.roles if r.id not in (guild.default_role.id, guild.me.top_role.id)):
            return ('failed', [])
        roles = config.get_staff_roles()
        pairs = targets_for_lock(guild, channel, set(roles))
        originals = [snapshot(channel, target) for target, _ in pairs]
        try:
            store.prepare_lock(channel_id, originals)
        except (ValueError, OSError):
            return ('failed', [])
        try:
            for target, staff in pairs:
                overwrite=channel.overwrites_for(target)
                if overwrite.send_messages is bool(staff):
                    continue
                overwrite.send_messages=bool(staff)
                await channel.set_permissions(target, overwrite=overwrite,
                          reason='GT Bot | Server-wide channel lockdown')
            store.mark_lock(channel_id, 'locked')
            return ('locked', [])
        except (discord.Forbidden, discord.HTTPException, OSError):
            LOG.exception('Failed to lock %s; restoring channel', channel_id)
            failed=await self.restore(guild,channel,channel_id)
            return ('failed' if not failed else 'recovery', failed)

    async def unlock_one(self, guild, channel):
        channel_id=channel.id
        if store.lock_state(channel_id) is None:
            return 'already'
        store.mark_lock(channel_id, 'unlocking')
        failed=await self.restore(guild,channel,channel_id)
        return 'failed' if failed else 'unlocked'

    async def lockdown(self, ctx, action):
        if not await self.check(ctx, action):
            return
        ids = store.list_lock_targets()
        if not ids:
            await self.tell(ctx, '✕ No lock channels configured.')
            return
        successes, failures, already = [], [], []
        async with self.lock:
            for cid in ids:
                channel = ctx.guild.get_channel(cid)
                if channel is None or not isinstance(channel, discord.TextChannel):
                    failures.append(cid)
                    continue
                try:
                    if action=='lock':
                        result,_ = await self.lock_one(ctx.guild, channel)
                    else:
                        result=await self.unlock_one(ctx.guild, channel)
                    if result in ('locked','unlocked'):
                        successes.append(cid)
                    elif result=='already':
                        already.append(cid)
                    else:
                        failures.append(cid)
                except Exception:
                    LOG.exception('Lock transition failed for channel %s',cid)
                    failures.append(cid)
        verb = 'Locked' if action=='lock' else 'Unlocked'
        await self.audit._send(ctx.guild, f'Lockdown {action}\nModerator: <@{ctx.author.id}>\n'
                               f'Completed: {len(successes)} · Failed: {len(failures)}\n'
                               f'Time: {studio_store.stamp()}')
        await self.tell(ctx, f'✓ {verb} {len(successes)} channel(s).'
                       + (f' ⚠ Failed: {", ".join(f"<#{x}>" for x in failures)[:1500]}' if failures else '')
                       + (f' Already: {len(already)}.' if already else ''))

    async def member_joined(self, member):
        if member.bot:
            return
        settings=config.get_settings()
        community=store.get_community()
        if not settings or member.guild.id!=settings.guild_id or not community.welcome_channel_id:
            return
        if not store.first_welcome(member.guild.id, member.id):
            return
        channel=member.guild.get_channel(community.welcome_channel_id)
        if not channel:
            store.undo_welcome(member.guild.id, member.id)
            return
        embed=discord.Embed(description=f'Welcome! <@{member.id}> hope you enjoy your stay :)',
                            color=GT_BOT_ACCENT)
        embed.set_footer(text='GT Bot')
        bot_member = getattr(member.guild, 'me', None)
        can_attach = bool(bot_member and channel.permissions_for(bot_member).attach_files)
        attach_banner = WELCOME_BANNER.is_file() and can_attach
        if attach_banner:
            embed.set_thumbnail(url=f'attachment://{WELCOME_BANNER_NAME}')
        try:
            send_options = {'embed': embed,
                            'allowed_mentions': discord.AllowedMentions(users=True, roles=False, everyone=False)}
            if attach_banner:
                send_options['file'] = discord.File(WELCOME_BANNER, filename=WELCOME_BANNER_NAME)
            await channel.send(**send_options)
        except (discord.Forbidden, discord.HTTPException):
            store.undo_welcome(member.guild.id,member.id)
            LOG.exception('Failed to send first-join welcome')

    async def enforce_locked_channel(self, guild, channel):
        """Maintain lock against later permission or role changes."""
        if store.lock_state(channel.id)!='locked':
            return
        originals={(r['target_kind'],r['target_id']) for r in store.saved_overwrites(channel.id)}
        targets=targets_for_lock(guild,channel,set(config.get_staff_roles()),originals)
        for target, staff in targets:
            current=channel.overwrites_for(target)
            if current.send_messages is bool(staff):
                continue
            if (isinstance(target,discord.Role) and target >= guild.me.top_role and
                target.id != guild.default_role.id):
                LOG.error('Cannot enforce lockdown on high role %s in %s',target.id,channel.id)
                continue
            try:
                store.add_lock_overwrite(channel.id,snapshot(channel,target))
                current.send_messages=bool(staff)
                await channel.set_permissions(target,overwrite=current,
                                reason='GT Bot | Maintain channel lockdown')
            except (discord.Forbidden,discord.HTTPException,OSError):
                LOG.exception('Cannot maintain lockdown in %s for %s',channel.id,target.id)

    async def channel_updated(self, before, after):
        settings=config.get_settings()
        if not settings or after.guild.id!=settings.guild_id or store.lock_state(after.id)!='locked':
            return
        if not isinstance(after,discord.TextChannel):
            return
        async with self.lock:
            await self.enforce_locked_channel(after.guild,after)

    async def role_updated(self, *args):
        role=args[-1]
        guild=role.guild
        settings=config.get_settings()
        if not settings or guild.id!=settings.guild_id:
            return
        async with self.lock:
            for cid,state in store.all_lock_states().items():
                channel=guild.get_channel(cid)
                if state=='locked' and isinstance(channel,discord.TextChannel):
                    await self.enforce_locked_channel(guild,channel)

    async def reconcile_locks(self):
        st=config.get_settings()
        guild=self.bot.get_guild(st.guild_id) if st else None
        if not guild:
            return
        # Incomplete transitions are visible to administrators and can be resumed.
        # Never discard original ACL data on process restart.
        for cid, state in store.all_lock_states().items():
            channel=guild.get_channel(cid)
            if channel is None:
                LOG.error('Locked channel %s missing; retained snapshot for recovery',cid)
                continue
            if state in ('locking','unlocking'):
                async with self.lock:
                    failed=await self.restore(guild,channel,cid)
                if failed:
                    LOG.error('Cannot recover incomplete lockdown %s (%s)',cid,failed)
            elif state=='locked':
                async with self.lock:
                    await self.enforce_locked_channel(guild,channel)


def register_commands(bot, audit):
    service=CommunityService(bot,audit)

    @bot.command(name='purge')
    async def purge(ctx:commands.Context, *, args:str=''):
        await service.purge(ctx,args)

    @bot.command(name='role')
    async def role(ctx:commands.Context, *, args:str=''):
        await service.role(ctx,args)

    @bot.group(name='toggle',invoke_without_command=True)
    async def toggle(ctx:commands.Context):
        await service.tell(ctx,'Usage: !toggle roles @member @role1 +@role2 -@role3')

    @toggle.command(name='roles')
    async def toggle_roles(ctx:commands.Context, *, args:str=''):
        await service.toggle_roles(ctx,args)

    @bot.command(name='lock')
    async def lock(ctx:commands.Context):
        await service.lockdown(ctx,'lock')

    @bot.command(name='unlock')
    async def unlock(ctx:commands.Context):
        await service.lockdown(ctx,'unlock')

    bot.add_listener(service.member_joined,'on_member_join')
    bot.add_listener(service.channel_updated,'on_guild_channel_update')
    bot.add_listener(service.role_updated,'on_guild_role_create')
    bot.add_listener(service.role_updated,'on_guild_role_update')
    return service
