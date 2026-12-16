"""Fail-closed quarantine channel enumeration for new Discord channel types.

`Guild.fetch_channels()` in discord.py 2.7 may raise InvalidData as soon as one
channel has a type unknown to the library (observed type=20 in Nov 2026).
Fetching *raw* channel payloads avoids dropping the other channels.  We use
normal discord.py channel objects when available and a minimal REST-backed
adapter for otherwise unknown types, preserving every existing overwrite bit.

No unknown channel is silently ignored. Missing data, inaccessible channels,
failed API writes, and failed verification abort isolation and trigger rollback.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import discord

LOG = logging.getLogger('gt_bot.quarantine.channels')
_SEEN_UNKNOWN_CHANNELS: set[tuple[int, int]] = set()

VIEW_CHANNEL = 1 << 10
MANAGE_ROLES = 1 << 28
ADMINISTRATOR = 1 << 3


class ChannelEnumerationError(RuntimeError):
    """A complete and verifiable quarantine channel roster is unavailable."""


def _role_bits(role) -> int:
    return int(getattr(getattr(role, 'permissions', None), 'value', 0))


def _apply_bits(current: int, deny: int, allow: int) -> int:
    return (current & ~deny) | allow


def _permission_bits(payload: dict, guild, member) -> int:
    """Discord's role/member channel overwrite order, for View/Manage Roles.

    All other permission flags are preserved; we only need these two flags
    during quarantine preflight and verification. Administrator bypasses
    overwrites as it does in Discord.
    """
    if 'permission_overwrites' not in payload or not isinstance(payload['permission_overwrites'], list):
        raise ChannelEnumerationError('Unknown channel has no permission-overwrite data')
    default = guild.default_role
    roles = list(getattr(member, 'roles', ()))
    base = _role_bits(default)
    for role in roles:
        if role.id != default.id:
            base |= _role_bits(role)
    if base & ADMINISTRATOR or getattr(getattr(member, 'guild_permissions', None), 'administrator', False):
        return VIEW_CHANNEL | MANAGE_ROLES

    overwrites = {}
    for record in payload['permission_overwrites']:
        if not all(k in record for k in ('id', 'type', 'allow', 'deny')):
            raise ChannelEnumerationError('Malformed channel permission overwrites')
        overwrites[(int(record['type']), int(record['id']))] = (int(record['allow']), int(record['deny']))
    everyone = overwrites.get((0, default.id))
    if everyone:
        base = _apply_bits(base, everyone[1], everyone[0])
    deny = allow = 0
    for role in roles:
        if role.id == default.id:
            continue
        values = overwrites.get((0, role.id))
        if values:
            allow |= values[0]
            deny |= values[1]
    base = _apply_bits(base, deny, allow)
    specific = overwrites.get((1, member.id))
    if specific:
        base = _apply_bits(base, specific[1], specific[0])
    return base


class RawGuildChannel:
    """Strict, permission-aware adapter for channel types discord.py can't parse."""

    def __init__(self, guild, payload: dict):
        if not isinstance(payload, dict) or 'permission_overwrites' not in payload:
            raise ChannelEnumerationError('Unknown channel lacks overwrite information')
        self.guild = guild
        self.id = int(payload['id'])
        self.type = int(payload['type'])
        self._payload = payload
        # Validate payload *before* making any member/role changes.
        for item in payload['permission_overwrites']:
            if not all(k in item for k in ('id', 'type', 'allow', 'deny')):
                raise ChannelEnumerationError('Unknown channel contains malformed overwrites')

    def permissions_for(self, member):
        bits = _permission_bits(self._payload, self.guild, member)
        return SimpleNamespace(view_channel=bool(bits & VIEW_CHANNEL), manage_roles=bool(bits & MANAGE_ROLES))

    def overwrites_for(self, target):
        kind = 0 if isinstance(target, discord.Role) else 1
        record = next((item for item in self._payload['permission_overwrites']
                       if int(item['type']) == kind and int(item['id']) == target.id), None)
        allow = int(record['allow']) if record else 0
        deny = int(record['deny']) if record else 0
        return discord.PermissionOverwrite.from_pair(discord.Permissions(allow), discord.Permissions(deny))

    async def set_permissions(self, target, *, overwrite, reason=None):
        """Use discord.py's rate-limited HTTP client for unrecognized types.

        We cannot construct a model object for this channel type, so call the
        same Discord API route used by GuildChannel.set_permissions. If the new
        type does not support permission overwrites, Discord rejects the call
        and quarantine rolls back instead of claiming success.
        """
        from discord.http import Route

        kind = 0 if isinstance(target, discord.Role) else 1
        route = Route('PUT' if overwrite is not None else 'DELETE',
                      '/channels/{channel_id}/permissions/{overwrite_id}',
                      channel_id=self.id, overwrite_id=target.id)
        http = self.guild._state.http
        if overwrite is None:
            await http.request(route, reason=reason)
            self._payload['permission_overwrites'] = [item for item in self._payload['permission_overwrites']
                                                      if not (int(item['id']) == target.id and int(item['type']) == kind)]
        else:
            allow, deny = overwrite.pair()
            data = {'allow': str(allow.value), 'deny': str(deny.value), 'type': kind}
            await http.request(route, json=data, reason=reason)
            entries = [item for item in self._payload['permission_overwrites']
                       if not (int(item['id']) == target.id and int(item['type']) == kind)]
            entries.append({'id': str(target.id), 'type': kind, 'allow': data['allow'], 'deny': data['deny']})
            self._payload['permission_overwrites'] = entries


async def enumerate_quarantine_channels(guild):
    """Return a complete, fresh guild-channel roster or fail closed.

    The raw REST endpoint can return Discord types unknown to the installed
    discord.py version. Never treat an unknown channel as absent or safe.
    """
    http = getattr(getattr(guild, '_state', None), 'http', None)
    if http is None or not hasattr(http, 'get_all_guild_channels'):
        # Support legacy test guilds; discord.py normally has the raw API.
        if not hasattr(guild, 'fetch_channels'):
            raise ChannelEnumerationError('Cannot enumerate guild channels')
        channels = await guild.fetch_channels()
        cached_ids = {int(c.id) for c in guild.channels}
        if not cached_ids.issubset({int(c.id) for c in channels}):
            raise ChannelEnumerationError('Discord returned an incomplete channel list')
        return channels

    raw = await http.get_all_guild_channels(guild.id)
    if not isinstance(raw, list) or any(not isinstance(c, dict) or 'id' not in c or 'type' not in c for c in raw):
        raise ChannelEnumerationError('Discord returned invalid channel metadata')
    raw_ids = [int(c['id']) for c in raw]
    if len(raw_ids) != len(set(raw_ids)):
        raise ChannelEnumerationError('Discord returned duplicate channel entries')
    cached_ids = {int(c.id) for c in guild.channels}
    if not cached_ids.issubset(set(raw_ids)):
        # HTTP can omit channels invisible to the bot. That cannot be called
        # complete isolation. In this case grant the bot VIEW_CHANNEL on all
        # server channels instead of weakening the safety check.
        raise ChannelEnumerationError('GT Bot cannot inspect every server channel')
    channels = []
    for data in raw:
        channel = guild.get_channel(int(data['id']))
        if channel is None:
            channel = RawGuildChannel(guild, data)
            identity = (guild.id, int(data['id']))
            if identity not in _SEEN_UNKNOWN_CHANNELS:
                LOG.warning('Discord channel type %s (ID %s) not modeled by discord.py; using guarded REST permissions',
                            data['type'], data['id'])
                _SEEN_UNKNOWN_CHANNELS.add(identity)
        channels.append(channel)
    return channels
