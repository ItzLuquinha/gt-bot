"""Plain-text human message audit logs with a bounded, volatile message cache.

No message bodies are written to SQLite. Raw gateway events handle cache misses.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
import logging
import re
import time
from typing import Any

import discord

import config
import studio_store

LOG = logging.getLogger('gt_bot.message_audit')
MAX_CACHED = 6000
CACHE_TTL = 2 * 60 * 60
MAX_TEXT = 1100
MAX_ATTACHMENTS = 5
DISCORD_TEXT_LIMIT = 1900
ANSI_RESET = '\x1b[0m'
ANSI_REMOVED = '\x1b[9;31m'  # red + strikethrough
ANSI_ADDED = '\x1b[4;32m'    # green + underline
MAX_EDIT_CONTENT = 260
MAX_EDIT_DIFF = 760
MAX_DELETE_CONTENT = 850


def clip(value: str, maximum: int) -> str:
    """Cut by UTF-16 code units because Discord's 2000-character limit uses them."""
    if len(value.encode('utf-16-le')) <= maximum * 2:
        return value
    return value.encode('utf-16-le')[:(maximum - 1) * 2].decode('utf-16-le', 'ignore') + '…'


def safe(value: Any, maximum: int = MAX_TEXT) -> str:
    """Never ping users/roles/everyone or let raw content masquerade as log fields."""
    clean = str(value or '').replace('\r', ' ').replace('\x00', '').replace('\x1b', '').strip()
    clean = discord.utils.escape_mentions(clean)
    # Indent embedded newlines so user content cannot impersonate log metadata.
    clean = clean.replace('```', 'ˋˋˋ')
    clean = clean.replace('\n', '\n│ ')
    clean = clip(clean, maximum)
    return clean or '(empty)'


def attachment_lines(attachments) -> tuple[str, ...]:
    lines = []
    for item in list(attachments or [])[:MAX_ATTACHMENTS]:
        filename = safe(getattr(item, 'filename', '') if not isinstance(item, dict) else item.get('filename', ''), 110)
        url = (getattr(item, 'url', '') if not isinstance(item, dict) else item.get('url', '')) or ''
        # URL is supplied by Discord. Still prevent arbitrary content injection.
        lines.append(f'{filename}: {safe(url, 210)}')
    if len(attachments or []) > MAX_ATTACHMENTS:
        lines.append(f'+{len(attachments) - MAX_ATTACHMENTS} more')
    return tuple(lines)


def stamp() -> str:
    return studio_store.stamp()


@dataclass(frozen=True)
class Snapshot:
    guild_id: int
    channel_id: int
    message_id: int
    author_id: int
    is_bot: bool
    content: str
    attachments: tuple[str, ...]
    observed: float



def ansi_deleted(value: str, maximum: int = MAX_DELETE_CONTENT) -> str:
    """Render a deleted message as red, struck-through text for Discord ANSI blocks."""
    text = safe(value, maximum)
    return f'{ANSI_REMOVED}{text}{ANSI_RESET}' if text else '(empty)'


def ansi_diff(before: str, after: str, maximum: int = MAX_EDIT_DIFF) -> str:
    """Render removed words red/struck-through and inserted words green/underlined."""
    old_tokens = re.findall(r'\s+|\S+', before)
    new_tokens = re.findall(r'\s+|\S+', after)
    matcher = SequenceMatcher(a=old_tokens, b=new_tokens, autojunk=False)
    pieces: list[str] = []
    used = 0

    def units(value: str) -> int:
        return len(value.encode('utf-16-le')) // 2

    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == 'equal':
            segments = ((token, '') for token in old_tokens[old_start:old_end])
        elif tag == 'delete':
            segments = ((token, ANSI_REMOVED if not token.isspace() else '')
                        for token in old_tokens[old_start:old_end])
        elif tag == 'insert':
            segments = ((token, ANSI_ADDED if not token.isspace() else '')
                        for token in new_tokens[new_start:new_end])
        else:  # A replacement is shown as a removal followed by an insertion.
            segments = iter(
                [(token, ANSI_REMOVED if not token.isspace() else '')
                 for token in old_tokens[old_start:old_end]] +
                [(token, ANSI_ADDED if not token.isspace() else '')
                 for token in new_tokens[new_start:new_end]]
            )

        for token, style in segments:
            rendered = f'{style}{token}{ANSI_RESET}' if style else token
            if used + units(rendered) > maximum:
                overhead = units(style) + units(ANSI_RESET) if style else 0
                remaining = max(1, maximum - used - overhead)
                clipped_token = clip(token, remaining)
                pieces.append(f'{style}{clipped_token}{ANSI_RESET}' if style else clipped_token)
                return ''.join(pieces) + ANSI_RESET
            pieces.append(rendered)
            used += units(rendered)

    result = ''.join(pieces)
    return result + (ANSI_RESET if '\x1b[' in result else '')


def _attachment_summary(lines: tuple[str, ...], maximum: int = 160) -> str:
    return clip('; '.join(lines), maximum) if lines else ''


def format_edit(before: Snapshot | None, after: Snapshot) -> str:
    previous = safe(before.content, MAX_EDIT_CONTENT) if before else 'Previous content unavailable'
    current = safe(after.content, MAX_EDIT_CONTENT)
    lines = [
        'Message edited',
        f'Author: <@{after.author_id}>',
        f'Channel: <#{after.channel_id}>',
        f'Before: {previous}',
        f'After: {current}',
    ]
    if before and before.attachments:
        lines.append('Attachments before: ' + _attachment_summary(before.attachments))
    if after.attachments:
        lines.append('Attachments after: ' + _attachment_summary(after.attachments))

    if before is None:
        lines.append('Diff unavailable: previous content was not cached')
    elif before.content == after.content:
        lines.append('Text unchanged; attachment change only')
    elif previous == current:
        lines.append('Diff unavailable: changes occur beyond the displayed preview')
    else:
        lines.extend(('Changes:', '```ansi', ansi_diff(previous, current), '```'))

    lines.append(f'Time: {stamp()}')
    return clip('\n'.join(lines), DISCORD_TEXT_LIMIT)


def format_delete(snapshot: Snapshot, attribution: str = 'Unknown') -> str:
    content = ansi_deleted(snapshot.content)
    lines = [
        'Message deleted',
        f'Author: <@{snapshot.author_id}>',
        f'Channel: <#{snapshot.channel_id}>',
        'Content:',
        '```ansi',
        content,
        '```',
    ]
    if snapshot.attachments:
        lines.append('Attachments: ' + _attachment_summary(snapshot.attachments, 250))
    lines.extend((f'Deleted by: {attribution}', f'Time: {stamp()}'))
    return clip('\n'.join(lines), DISCORD_TEXT_LIMIT)


class MessageAuditService:
    def __init__(self, bot):
        self.bot = bot
        self.cache: OrderedDict[int, Snapshot] = OrderedDict()
        self.suppressed: dict[int, float] = {}  # Bot cleanup gets grouped logs instead.
        self.seen_deleted: dict[int, float] = {}  # De-duplicate raw and bulk deletes.

    def authorized(self, guild_id: int | None) -> bool:
        settings = config.get_settings()
        return bool(settings and settings.guild_id == guild_id)

    def _expire(self):
        now = time.monotonic()
        while self.cache and (len(self.cache) > MAX_CACHED or
                              now - next(iter(self.cache.values())).observed > CACHE_TTL):
            self.cache.popitem(last=False)
        for d in (self.suppressed, self.seen_deleted):
            if len(d) > 1000:
                for key, until in list(d.items()):
                    if until <= now:
                        d.pop(key, None)

    def remember(self, message) -> Snapshot | None:
        if not message.guild or not self.authorized(message.guild.id):
            return None
        if studio_store.excluded(message.guild.id, message.author.id) or studio_store.private_staff_channel(message.guild.id,message.channel.id):
            return None
        snap = Snapshot(message.guild.id, message.channel.id, message.id, message.author.id,
                        message.author.bot, message.content,
                        attachment_lines(message.attachments), time.monotonic())
        self.cache[message.id] = snap
        self.cache.move_to_end(message.id)
        self._expire()
        return snap

    def get(self, message_id: int) -> Snapshot | None:
        self._expire()
        return self.cache.get(message_id)

    def suppress(self, ids, ttl: float = 180):
        until = time.monotonic() + ttl
        for message_id in ids:
            self.suppressed[message_id] = until

    def unsuppress(self, ids):
        for message_id in ids:
            self.suppressed.pop(message_id, None)

    async def _send(self, guild, text: str) -> bool:
        try:
            settings = config.get_settings()
            if settings is None or settings.guild_id != guild.id:
                return False
            channel = guild.get_channel(settings.log_channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(settings.log_channel_id)
            if getattr(getattr(channel, 'guild', None), 'id', None) != guild.id:
                return False
            await channel.send(clip(text, DISCORD_TEXT_LIMIT), allowed_mentions=discord.AllowedMentions.none())
            return True
        except Exception:
            LOG.exception('Cannot send plain-text audit log')
            return False

    async def on_message(self, message):
        if getattr(message, 'guild', None) and self.authorized(message.guild.id):
            self.remember(message)

    async def on_raw_edit(self, payload):
        if not self.authorized(payload.guild_id):
            return
        if studio_store.private_staff_channel(payload.guild_id,payload.channel_id):
            return
        data = getattr(payload, 'data', {})
        # Embed-only/flag-only gateway updates are not text edits.
        if 'content' not in data and 'attachments' not in data:
            return
        old = self.get(payload.message_id)
        cached = getattr(payload, 'cached_message', None)
        if old is None and cached is not None and getattr(cached, 'guild', None):
            old = Snapshot(payload.guild_id, payload.channel_id, payload.message_id,
                           cached.author.id, cached.author.bot, cached.content,
                           attachment_lines(cached.attachments), time.monotonic())
        author = getattr(cached, 'author', None)
        if author is None and old is None:
            # Raw edits sometimes omit author. Fetch the edited message for filtering.
            guild = self.bot.get_guild(payload.guild_id)
            channel = guild.get_channel(payload.channel_id) if guild else None
            if channel:
                try:
                    current = await channel.fetch_message(payload.message_id)
                    author = current.author
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    return
        if old is None and author is None:
            raw_author = data.get('author') or {}
            if raw_author.get('id'):
                author = type('Author', (), {'id': int(raw_author['id']),
                                             'bot': bool(raw_author.get('bot', False))})()
        author_id = old.author_id if old else getattr(author, 'id', None)
        is_bot = old.is_bot if old else getattr(author, 'bot', True)
        if author_id is None or is_bot or studio_store.excluded(payload.guild_id, author_id):
            return
        content = data.get('content', old.content if old else '')
        attachments = (attachment_lines(data['attachments']) if 'attachments' in data
                       else old.attachments if old else ())
        updated = Snapshot(payload.guild_id, payload.channel_id, payload.message_id,
                           author_id, False, content, attachments, time.monotonic())
        self.cache[payload.message_id] = updated
        self.cache.move_to_end(payload.message_id)
        self._expire()
        if old is not None and old.content == updated.content and old.attachments == updated.attachments:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild:
            await self._send(guild, format_edit(old, updated))

    async def _attribution(self, guild, snap):
        """Audit deletes do not map 1:1 to message IDs. Never assert certainty."""
        try:
            me = guild.me
            if me is None or not me.guild_permissions.view_audit_log:
                return 'Unknown'
            candidates = []
            cutoff = datetime.now(timezone.utc).timestamp() - 20
            async for entry in guild.audit_logs(limit=8, action=discord.AuditLogAction.message_delete):
                if (entry.created_at.timestamp() >= cutoff and
                    getattr(getattr(entry, 'target', None), 'id', None) == snap.author_id and
                    getattr(getattr(entry.extra, 'channel', None), 'id', None) == snap.channel_id):
                    candidates.append(entry)
            if len(candidates) == 1 and getattr(candidates[0], 'user', None):
                return f'Possible moderator: <@{candidates[0].user.id}>'
        except (discord.Forbidden, discord.HTTPException):
            pass
        except Exception:
            LOG.exception('Audit attribution unavailable')
        return 'Unknown'

    async def _deleted(self, guild_id: int, message_id: int, channel_id: int, cached=None):
        if not self.authorized(guild_id):
            return
        now = time.monotonic()
        if self.seen_deleted.get(message_id, 0) > now:
            return
        self.seen_deleted[message_id] = now + 180
        snap = self.cache.pop(message_id, None)
        if snap is None and cached is not None and getattr(cached, 'guild', None):
            snap = Snapshot(guild_id, channel_id, message_id, cached.author.id,
                            cached.author.bot, cached.content,
                            attachment_lines(cached.attachments), time.monotonic())
        if self.suppressed.pop(message_id, 0) > now:
            return
        # Author unknown => cannot establish it's a human; do not log bots by accident.
        if snap is None or snap.is_bot or studio_store.excluded(guild_id, snap.author_id) or studio_store.private_staff_channel(guild_id,channel_id):
            return
        guild = self.bot.get_guild(guild_id)
        if guild:
            attribution = await self._attribution(guild, snap)
            await self._send(guild, format_delete(snap, attribution))

    async def on_raw_delete(self, payload):
        if payload.guild_id:
            await self._deleted(payload.guild_id, payload.message_id, payload.channel_id,
                                getattr(payload, 'cached_message', None))

    async def on_raw_bulk_delete(self, payload):
        if not payload.guild_id:
            return
        cached = {m.id: m for m in (getattr(payload, 'cached_messages', None) or [])}
        for mid in payload.message_ids:
            await self._deleted(payload.guild_id, mid, payload.channel_id, cached.get(mid))

    async def report_group(self, guild, snapshots: list[Snapshot]) -> None:
        """Group successful GT Bot spam cleanup; other deletions log individually."""
        snapshots = [s for s in snapshots if not studio_store.excluded(guild.id, s.author_id) and not studio_store.private_staff_channel(guild.id,s.channel_id)]
        if not snapshots:
            return
        header = f'Mention-spam messages deleted · {len(snapshots)}\nTime: {stamp()}'
        chunks = [header]
        for snap in snapshots:
            detail = (f'\nMessage {snap.message_id} · <@{snap.author_id}> · <#{snap.channel_id}>\n'
                      f'Content:\n```ansi\n{ansi_deleted(snap.content, 260)}\n```')
            if snap.attachments:
                detail += '\nAttachments: ' + '; '.join(snap.attachments)[:220]
            if len(chunks[-1]) + len(detail) > DISCORD_TEXT_LIMIT:
                chunks.append(header + '\n' + detail)
            else:
                chunks[-1] += detail
        for chunk in chunks:
            await self._send(guild, chunk)


def register_listeners(bot) -> MessageAuditService:
    service = MessageAuditService(bot)
    bot.add_listener(service.on_message, 'on_message')
    bot.add_listener(service.on_raw_edit, 'on_raw_message_edit')
    bot.add_listener(service.on_raw_delete, 'on_raw_message_delete')
    bot.add_listener(service.on_raw_bulk_delete, 'on_raw_bulk_message_delete')
    return service
