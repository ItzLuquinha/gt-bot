"""GT Bot 3.0 five-minute, in-memory anti-mention system.

Thresholds: warn at 5, quarantine at 11. Deletions remove contributions,
including messages GT Bot removes during its own cleanup.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import os
import re
import time

import discord

import config
from message_audit import MessageAuditService, Snapshot
from moderation import protected_staff
from quarantine import QuarantineService
from security_store import get_security

LOG = logging.getLogger('gt_bot.mention_guard')
MENTION_GUARD_BUILD = 'reply-safe-threshold-2026-11-18' 
from mention_ledger import (MentionLedger, explicit_mentions_from_message, WINDOW,
                            WARNING_THRESHOLD, QUARANTINE_THRESHOLD)


class MentionGuard:
    def __init__(self, bot, quarantine: QuarantineService, audit: MessageAuditService):
        self.bot, self.quarantine, self.audit = bot, quarantine, audit
        self.ledger = MentionLedger()
        self.locks: dict[int, asyncio.Lock] = {}
        self.live_messages: dict[int, object] = {}

    def exempt(self, member) -> bool:
        guild = member.guild
        if (member.bot or member.id == guild.owner_id or
                getattr(member.guild_permissions, 'administrator', False)):
            return True
        return protected_staff(member, config.get_staff_roles())

    async def _observe(self, message, mentions: set[int]):
        settings = config.get_settings()
        if (settings is None or message.guild.id != settings.guild_id or
                message.author.bot or not isinstance(message.author, discord.Member)):
            return
        author = message.author
        if self.exempt(author):
            return
        lock = self.locks.setdefault(author.id, asyncio.Lock())
        async with lock:
            total = self.ledger.put(author.id, message.channel.id, message.id, mentions)
            if mentions:
                self.live_messages[message.id] = message
            else:
                self.live_messages.pop(message.id, None)
            if len(self.live_messages) > 6500:
                active_ids = set(self.ledger.messages)
                self.live_messages = {mid: m for mid, m in self.live_messages.items() if mid in active_ids}
            # Crucial: a reply/edit that adds ZERO deliberate mentions must
            # never be the action that triggers a warning or quarantine, even
            # if earlier messages already reached the rolling threshold.
            if not mentions:
                return
            if total >= QUARANTINE_THRESHOLD and author.id not in self.ledger.quarantined:
                try:
                    await self.quarantine.isolate(message.guild, author, actor_id=self.bot.user.id,
                                                  reason='Excessive user mentions (11 within 5 minutes)',
                                                  automatic=True)
                except Exception:
                    LOG.exception('Could not auto-quarantine %s', author.id)
                    return
                self.ledger.quarantined.add(author.id)
                LOG.warning('MentionGuard %s quarantine guild=%s user=%s message=%s added=%s total=%s', MENTION_GUARD_BUILD, message.guild.id, author.id, message.id, len(mentions), total)
                await self._reply(message, f'✓ Quarantined <@{author.id}> for 24h.')
                await self._cleanup(message.guild, author.id)
            elif total >= WARNING_THRESHOLD and author.id not in self.ledger.warned:
                self.ledger.warned.add(author.id)
                LOG.warning('MentionGuard %s warning guild=%s user=%s message=%s added=%s total=%s', MENTION_GUARD_BUILD, message.guild.id, author.id, message.id, len(mentions), total)
                await self._reply(message, f'⚠ <@{author.id}>, please avoid excessive mentions.')

    async def _reply(self, message, text: str):
        try:
            await message.reply(text, mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            try:
                await message.channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                LOG.warning('Could not send anti-mention notice in %s', message.channel.id)

    async def _cleanup(self, guild, author_id: int):
        contributing = list(self.ledger.contributing(author_id))
        self.audit.suppress(c.message_id for c in contributing)
        deleted: list[Snapshot] = []
        failed = []
        for c in contributing:
            channel = guild.get_channel_or_thread(c.channel_id)
            if channel is None:
                failed.append(c.message_id)
                continue
            bot_member = guild.me
            if bot_member is None or not channel.permissions_for(bot_member).manage_messages:
                failed.append(c.message_id)
                continue
            msg = self.live_messages.get(c.message_id)
            if msg is None:
                try:
                    msg = await channel.fetch_message(c.message_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    failed.append(c.message_id)
                    continue
            snap = self.audit.get(c.message_id)
            if snap is None:
                snap = self.audit.remember(msg)
            try:
                await msg.delete()  # Message.delete() has no audit-log reason parameter
                if snap is not None:
                    deleted.append(snap)
                self.ledger.remove(c.message_id)
                self.live_messages.pop(c.message_id, None)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                failed.append(c.message_id)
        self.audit.unsuppress(failed)
        await self.audit.report_group(guild, deleted)

    async def on_message(self, message):
        if getattr(message, 'guild', None) is None:
            return
        # Honeypot triggers are handled solely by the security service; never
        # post an anti-mention warning there or duplicate its punishment.
        if message.channel.id == get_security().honeypot_channel_id:
            return
        # Reply pings can appear in Message.mentions even when the author was
        # not tagged in content. Count only explicit in-message user mentions.
        await self._observe(message, explicit_mentions_from_message(message))

    async def on_raw_edit(self, payload):
        settings = config.get_settings()
        if settings is None or payload.guild_id != settings.guild_id:
            return
        if payload.channel_id == get_security().honeypot_channel_id:
            return
        data = getattr(payload, 'data', {})
        if 'content' not in data and 'mentions' not in data:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        channel = guild.get_channel_or_thread(payload.channel_id)
        if channel is None:
            return
        try:
            message = await channel.fetch_message(payload.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
        await self._observe(message, explicit_mentions_from_message(message))

    async def on_raw_delete(self, payload):
        if payload.guild_id and self.audit.authorized(payload.guild_id):
            self.ledger.remove(payload.message_id)
            self.live_messages.pop(payload.message_id, None)

    async def on_raw_bulk_delete(self, payload):
        if payload.guild_id and self.audit.authorized(payload.guild_id):
            for mid in payload.message_ids:
                self.ledger.remove(mid)
                self.live_messages.pop(mid, None)


def register_listeners(bot, quarantine: QuarantineService, audit: MessageAuditService) -> MentionGuard:
    LOG.info('GT Bot MentionGuard %s loaded from %s', MENTION_GUARD_BUILD, __file__)
    service = MentionGuard(bot, quarantine, audit)
    if os.getenv('GT_BOT_MENTION_GUARD_ENABLED', '1').strip().lower() in ('0', 'off', 'false', 'no'):
        LOG.warning('GT Bot MentionGuard intentionally disabled by GT_BOT_MENTION_GUARD_ENABLED')
        return service
    bot.add_listener(service.on_message, 'on_message')
    bot.add_listener(service.on_raw_edit, 'on_raw_message_edit')
    bot.add_listener(service.on_raw_delete, 'on_raw_message_delete')
    bot.add_listener(service.on_raw_bulk_delete, 'on_raw_bulk_message_delete')
    return service
