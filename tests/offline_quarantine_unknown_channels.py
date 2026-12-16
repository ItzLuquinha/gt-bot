"""Simulate discord.py not knowing a guild channel type (type 20).

Runs with the project's offline Discord fakes; no token/network access required.
Execute: python tests/offline_quarantine_unknown_channels.py
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import types

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_v3_integration as v3

from quarantine import QuarantineService, UserFacingError
import config
import quarantine_store as store
import quarantine_channels as channels


class Permissions:
    def __init__(self, value=0):
        self.value = int(value)


class Overwrite:
    def __init__(self, view_channel=None, allow=0, deny=0):
        self._allow = int(allow)
        self._deny = int(deny)
        self._view = None
        if view_channel is not None:
            self.view_channel = view_channel
        else:
            self._view = (False if self._deny & channels.VIEW_CHANNEL else
                          (True if self._allow & channels.VIEW_CHANNEL else None))

    @property
    def view_channel(self):
        return self._view

    @view_channel.setter
    def view_channel(self, value):
        self._view = value
        self._allow &= ~channels.VIEW_CHANNEL
        self._deny &= ~channels.VIEW_CHANNEL
        if value is True:
            self._allow |= channels.VIEW_CHANNEL
        elif value is False:
            self._deny |= channels.VIEW_CHANNEL

    @classmethod
    def from_pair(cls, allow, deny):
        if not hasattr(allow, 'value'):
            return cls(view_channel=allow)
        return cls(allow=allow.value, deny=deny.value)

    def pair(self):
        return Permissions(self._allow), Permissions(self._deny)

    def is_empty(self):
        return not (self._allow or self._deny)


class Route:
    def __init__(self, method, url, *, channel_id, overwrite_id):
        self.method, self.url = method, url
        self.channel_id, self.overwrite_id = channel_id, overwrite_id


class Http:
    def __init__(self, guild):
        self.guild = guild
        self.raw = [dict(id=str(ch.id), type=0, permission_overwrites=[]) for ch in guild.channels]
        self.unknown = dict(id='900020', type=20, permission_overwrites=[])
        self.raw.append(self.unknown)
        self.calls = []
        self.reject = False
        self.reject_write_number = None
        self.omit = False

    async def get_all_guild_channels(self, guild_id):
        assert guild_id == self.guild.id
        return deepcopy(self.raw[1:] if self.omit else self.raw)

    async def request(self, route, **kwargs):
        self.calls.append((route.method, route.channel_id, route.overwrite_id, kwargs))
        if self.reject or (self.reject_write_number is not None and
                           len(self.calls) == self.reject_write_number):
            raise v3.Forbidden('Cannot edit unknown channel')
        data = next(i for i in self.raw if int(i['id']) == route.channel_id)
        data['permission_overwrites'] = [o for o in data['permission_overwrites']
                                         if int(o['id']) != route.overwrite_id]
        if route.method == 'PUT':
            body = kwargs['json']
            data['permission_overwrites'].append(dict(id=str(route.overwrite_id), type=body['type'],
                                                      allow=body['allow'], deny=body['deny']))


async def prepare():
    guild, actor, member, bot = v3.setup_case()
    # Fully editable bot role, but normal members initially see the new type 20.
    guild.default_role.permissions = Permissions(channels.VIEW_CHANNEL)
    guild.bot_role.permissions = Permissions(channels.MANAGE_ROLES | channels.VIEW_CHANNEL)
    guild.original_role.permissions = Permissions(0)
    guild.quarantine_role.permissions = Permissions(0)
    guild.staff_role.permissions = Permissions(0)
    http = Http(guild)
    guild._state = types.SimpleNamespace(http=http)
    return guild, actor, member, bot, http


async def cases():
    with tempfile.TemporaryDirectory() as temp:
        os.environ['GT_BOT_DATABASE_PATH'] = str(Path(temp) / 'data.sqlite3')
        # Keep the fake discord module's interface fully compatible with the
        # real discord.py PermissionOverwrite API, including .pair().
        v3.discord.Permissions = Permissions
        v3.discord.PermissionOverwrite = Overwrite
        v3.discord.http = types.ModuleType('discord.http')
        v3.discord.http.Route = Route
        sys.modules['discord.http'] = v3.discord.http

        guild, actor, member, bot, http = await prepare()
        s = QuarantineService(bot)
        assert await s.isolate(guild, member, actor_id=actor.id, reason='honeypot')
        raw = next(o for o in http.raw if int(o['id']) == 900020)
        assert len(raw['permission_overwrites']) == 2, raw
        assert http.calls and all(call[1] == 900020 for call in http.calls)
        check = channels.RawGuildChannel(guild, raw)
        assert not check.permissions_for(member).view_channel
        assert store.get(guild.id, member.id).status == 'active'
        saved, missing = await s.release(guild, member.id, actor_id=actor.id)
        assert saved and not missing, missing
        assert raw['permission_overwrites'] == []
        assert store.get(guild.id, member.id) is None
        assert member.roles[1].id == guild.original_role.id
        print('PASS type 20: quarantine, verification, restart-safe release and original roles')

        guild, actor, member, bot, http = await prepare()
        http.reject = True
        service = QuarantineService(bot)
        try:
            await service.isolate(guild, member, actor_id=actor.id, reason='honeypot')
        except UserFacingError:
            pass
        else:
            raise AssertionError('Permission write failure was incorrectly treated as safe quarantine')
        assert store.get(guild.id, member.id) is None
        assert member.roles[1].id == guild.original_role.id
        print('PASS unknown channel refuses overwrite: rollback and original roles')

        guild, actor, member, bot, http = await prepare()
        http.reject_write_number = 2  # role overwrite succeeded; member overwrite fails
        service = QuarantineService(bot)
        try:
            await service.isolate(guild, member, actor_id=actor.id, reason='honeypot')
        except UserFacingError:
            pass
        else:
            raise AssertionError('Partial isolation must not report success')
        assert store.get(guild.id, member.id) is None
        assert http.unknown['permission_overwrites'] == []
        assert {r.id for r in member.roles} == {guild.default_role.id, guild.original_role.id}
        print('PASS partial unknown-channel write is fully rolled back')

        guild, actor, member, bot, http = await prepare()
        http.unknown.pop('permission_overwrites')
        service = QuarantineService(bot)
        try:
            await service.isolate(guild, member, actor_id=actor.id, reason='honeypot')
        except UserFacingError as exc:
            assert 'isolation' in str(exc)
        else:
            raise AssertionError('Missing permissions metadata bypassed safety preflight')
        assert store.get(guild.id, member.id) is None
        assert member.roles[1].id == guild.original_role.id
        print('PASS unknown channel missing data: safe refusal without changing member')

        guild, actor, member, bot, http = await prepare()
        http.omit = True
        service = QuarantineService(bot)
        try:
            await service.isolate(guild, member, actor_id=actor.id, reason='honeypot')
        except UserFacingError as exc:
            assert 'isolation' in str(exc)
        else:
            raise AssertionError('Incomplete channels were incorrectly accepted')
        assert store.get(guild.id, member.id) is None
        print('PASS raw REST channel omission: safe refusal without changed roles')

        # Verify member-specific denial overrides role permissions on raw channel.
        guild, actor, member, bot, http = await prepare()
        raw = http.unknown
        raw['permission_overwrites'] = [
            {'id': str(guild.original_role.id), 'type': 0, 'allow': str(channels.VIEW_CHANNEL), 'deny':'0'},
            {'id': str(member.id), 'type': 1, 'allow': '0', 'deny': str(channels.VIEW_CHANNEL)},
        ]
        assert not channels.RawGuildChannel(guild, raw).permissions_for(member).view_channel
        print('PASS raw permission computation honors explicit member denies')

        # Existing unrelated permission flags are preserved across isolation.
        guild, actor, member, bot, http = await prepare()
        unrelated_allow = 1 << 11
        unrelated_deny = 1 << 12
        http.unknown['permission_overwrites'] = [
            {'id': str(member.id), 'type': 1, 'allow': str(unrelated_allow), 'deny': str(unrelated_deny)}
        ]
        service = QuarantineService(bot)
        assert await service.isolate(guild, member, actor_id=actor.id, reason='honeypot')
        checkpoint = next(x for x in http.unknown['permission_overwrites'] if x['type'] == 1)
        assert int(checkpoint['allow']) & unrelated_allow
        assert int(checkpoint['deny']) & unrelated_deny
        assert int(checkpoint['deny']) & channels.VIEW_CHANNEL
        await service.release(guild, member.id, actor_id=actor.id)
        restored = next(x for x in http.unknown['permission_overwrites'] if x['type'] == 1)
        assert restored['allow'] == str(unrelated_allow) and restored['deny'] == str(unrelated_deny)
        print('PASS unrelated permission overwrite bits remain intact after release')


if __name__ == '__main__':
    asyncio.run(cases())
