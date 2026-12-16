"""Offline async integration harness for GT Bot 3.0.

Run: python tests/offline_v3_integration.py
No discord.py install or Discord token needed. Stubs simulate observable REST state.
Real Discord API integration MUST still be tested in a private server.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import types
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Supply fake Discord library in THIS PROCESS ONLY (not in production modules).
discord = types.ModuleType('discord')
commands = types.ModuleType('discord.ext.commands')
ext = types.ModuleType('discord.ext')

class Forbidden(Exception): pass
class NotFound(Exception): pass
class HTTPException(Exception): pass
class MemberBase: pass

class AllowedMentions:
    @staticmethod
    def none(): return object()

class FakeOverwrite:
    def __init__(self, view_channel=None): self.view_channel = view_channel
    @classmethod
    def from_pair(cls, allow, deny): return cls(allow)
    def pair(self): return (self.view_channel, None)
    def is_empty(self): return self.view_channel is None

class FakeEmbed:
    def __init__(self, **kwargs): self.fields=[]
    def add_field(self, **kwargs): self.fields.append(kwargs)

class FakeRole:
    def __init__(self, role_id, position=0, *, managed=False, default=False):
        self.id, self.position, self.managed, self.default = role_id, position, managed, default
    def is_default(self): return self.default
    def __le__(self, other): return (self.position,self.id) <= (other.position,other.id)
    def __ge__(self, other): return (self.position,self.id) >= (other.position,other.id)
    def __hash__(self): return self.id

class FakeMember(MemberBase):
    def __init__(self, guild, mid, roles, *, admin=False, bot=False, joined=None, manage_roles=False):
        self.guild,self.id,self.bot = guild,mid,bot
        self.roles=[guild.default_role]+roles
        self.joined_at=joined or datetime(2026,11,17,tzinfo=timezone.utc)
        self.guild_permissions=types.SimpleNamespace(administrator=admin, manage_roles=manage_roles,view_audit_log=False)
        self.sent=[]
        self.edit_fails=False
    @property
    def top_role(self): return max(self.roles, key=lambda r:(r.position,r.id))
    async def edit(self, *, roles, reason=None):
        if self.edit_fails: raise Forbidden('no permission')
        self.roles=[self.guild.default_role]+list(roles)
        return self
    async def send(self, body, **kwargs): self.sent.append(body)

class FakeChannel:
    def __init__(self, guild, cid, name):
        self.guild,self.id,self.name = guild,cid,name
        self.overwrites={}
        self.sent=[]
        self.messages={}
        self.fail_member_once=False
    def overwrites_for(self, target):
        val=self.overwrites.get(target.id)
        return FakeOverwrite(val.view_channel if val else None)
    async def set_permissions(self, target, *, overwrite, reason=None):
        if self.fail_member_once and isinstance(target,FakeMember) and overwrite and overwrite.view_channel is False:
            self.fail_member_once=False
            raise Forbidden('mock member overwrite denied')
        if overwrite is None: self.overwrites.pop(target.id,None)
        else: self.overwrites[target.id]=FakeOverwrite(overwrite.view_channel)
    def permissions_for(self, member):
        if member.bot:
            return types.SimpleNamespace(manage_roles=True, view_channel=True, manage_messages=True)
        # Per-member overwrite takes precedence over role denies.
        view=None
        role_deny=False
        for role in member.roles:
            ow=self.overwrites.get(role.id)
            if ow and ow.view_channel is False: role_deny=True
        if role_deny: view=False
        my_ow=self.overwrites.get(member.id)
        if my_ow and my_ow.view_channel is not None: view=my_ow.view_channel
        return types.SimpleNamespace(view_channel=True if view is None else view,
                                     manage_roles=True,manage_messages=True)
    async def send(self, text=None, **kwargs):
        self.sent.append((text,kwargs))
    async def fetch_message(self, mid):
        if mid not in self.messages: raise NotFound()
        return self.messages[mid]

class FakeGuild:
    def __init__(self):
        self.id,self.owner_id,self.name=101,999,'Mock GT Bot Server'
        self.default_role=FakeRole(101,0,default=True)
        self.original_role=FakeRole(301,20)
        self.staff_role=FakeRole(302,50)
        self.quarantine_role=FakeRole(303,5)
        self.bot_role=FakeRole(304,100)
        self.roles={r.id:r for r in [self.default_role,self.original_role,self.staff_role,self.quarantine_role,self.bot_role]}
        self.channels=[FakeChannel(self,201,'general'),FakeChannel(self,202,'logs')]
        self.threads=[]
        self.me=FakeMember(self,900,[self.bot_role],bot=True,manage_roles=True)
        self.members={self.me.id:self.me}
    def get_role(self,rid): return self.roles.get(rid)
    def get_channel(self,cid): return next((x for x in self.channels if x.id == cid),None)
    get_channel_or_thread=get_channel
    async def fetch_channels(self): return self.channels[:]
    async def fetch_member(self,mid):
        if mid not in self.members: raise NotFound()
        return self.members[mid]

class FakeBot:
    def __init__(self,guild):
        self.guild=guild
        self.user=self.guild.me
        self.handlers={}
        self.commands={}
    def add_listener(self,fn,name): self.handlers.setdefault(name,[]).append(fn)
    def command(self,*,name):
        def dec(fn):self.commands[name]=fn;return fn
        return dec
    def get_guild(self,gid):return self.guild if gid==self.guild.id else None
    async def fetch_channel(self,cid):return self.guild.get_channel(cid)
    async def wait_until_ready(self): pass
    def is_closed(self): return True

class FakeMessage:
    def __init__(self,guild,channel,member,mid,mentions,content=None):
        self.guild,self.channel,self.author,self.id=guild,channel,member,mid
        self.mentions=[types.SimpleNamespace(id=x) for x in mentions]
        self.content=content if content is not None else ('message ' + str(mid) + ' ' + ' '.join(f'<@{uid}>' for uid in mentions))
        self.attachments=[]
        self.deleted=False
        self.reference=None
        channel.messages[mid]=self
    async def reply(self,text,**kwargs): await self.channel.send(text,**kwargs)
    async def delete(self):
        self.deleted=True
        self.channel.messages.pop(self.id,None)

utils=types.SimpleNamespace(utcnow=lambda:datetime.now(timezone.utc),
                            escape_mentions=lambda s:s.replace('@everyone','@\\u200beveryone').replace('@here','@\\u200bhere'))
discord.Forbidden=Forbidden
discord.NotFound=NotFound
discord.HTTPException=HTTPException
discord.Member=FakeMember
discord.Role=FakeRole
discord.PermissionOverwrite=FakeOverwrite
discord.AllowedMentions=AllowedMentions
discord.Embed=FakeEmbed
discord.utils=utils
discord.abc=types.SimpleNamespace(User=FakeMember)
discord.AuditLogAction=types.SimpleNamespace(message_delete=1)
commands.Bot=FakeBot
commands.Context=object
commands.CommandError=Exception
commands.CommandNotFound=Exception
ext.commands=commands
sys.modules.update({'discord':discord,'discord.ext':ext,'discord.ext.commands':commands})

import config
import quarantine_store
from quarantine import QuarantineService, UserFacingError
from mention_guard import MentionGuard
from message_audit import MessageAuditService, Snapshot, format_edit, format_delete


def setup_case():
    guild=FakeGuild()
    actor=FakeMember(guild,801,[guild.staff_role],manage_roles=True)
    member=FakeMember(guild,802,[guild.original_role])
    guild.members[actor.id]=actor
    guild.members[member.id]=member
    bot=FakeBot(guild)
    config.initialize()
    config.save_settings(guild.id,202)
    config.save_quarantine_role(guild.quarantine_role.id)
    config.save_staff_role(config.StaffRole(guild.staff_role.id,False,False,False,False,True))
    return guild,actor,member,bot


async def case_quarantine_and_release():
    guild,actor,member,bot=setup_case()
    service=QuarantineService(bot)
    assert await service.isolate(guild,member,actor_id=actor.id,reason='test')
    record=quarantine_store.get(guild.id,member.id)
    assert record and record.original_roles == (guild.original_role.id,)
    assert record.status=='active' and len(member.roles)==2
    assert all(not ch.permissions_for(member).view_channel for ch in guild.channels)
    expiry=record.expires_at
    await service.isolate(guild,member,actor_id=actor.id,reason='repeat')
    record2=quarantine_store.get(guild.id,member.id)
    assert record2.original_roles == record.original_roles and record2.expires_at >= expiry
    sent, missing=await service.release(guild,member.id,actor_id=actor.id)
    assert sent and not missing
    assert {r.id for r in member.roles}=={guild.default_role.id,guild.original_role.id}
    assert all(ch.permissions_for(member).view_channel for ch in guild.channels)
    assert quarantine_store.get(guild.id,member.id) is None


async def case_failure_rolls_back():
    guild,actor,member,bot=setup_case()
    guild.channels[0].fail_member_once=True
    service=QuarantineService(bot)
    try:
        await service.isolate(guild,member,actor_id=actor.id,reason='test')
    except UserFacingError:
        pass
    else:
        raise AssertionError('mid-operation failure falsely reported success')
    assert quarantine_store.get(guild.id,member.id) is None
    assert {r.id for r in member.roles}=={guild.default_role.id,guild.original_role.id}
    assert all(ch.permissions_for(member).view_channel for ch in guild.channels)


async def case_rejoin_does_not_get_old_roles():
    guild,actor,member,bot=setup_case()
    service=QuarantineService(bot)
    await service.isolate(guild,member,actor_id=actor.id,reason='test')
    await service.member_left(member)
    guild.members.pop(member.id)
    rejoined=FakeMember(guild,member.id,[],joined=datetime(2026,11,18,tzinfo=timezone.utc))
    guild.members[member.id]=rejoined
    await service.member_joined(rejoined)
    assert {r.id for r in rejoined.roles}=={guild.default_role.id,guild.quarantine_role.id}
    assert not quarantine_store.get(guild.id,member.id).eligible
    await service.release(guild,member.id,actor_id=actor.id)
    assert {r.id for r in rejoined.roles}=={guild.default_role.id}


async def case_guard_counts_warns_deletes_groups():
    guild,actor,member,bot=setup_case()
    service=QuarantineService(bot)
    audit=MessageAuditService(bot)
    guard=MentionGuard(bot,service,audit)
    channel=guild.channels[0]
    for i in range(10):
        msg=FakeMessage(guild,channel,member,1000+i,[111111111111111111+i])
        audit.remember(msg)
        await guard.on_message(msg)
    assert len([s for s,_ in channel.sent if isinstance(s,str) and s.startswith('⚠')])==1
    assert quarantine_store.get(guild.id,member.id) is None
    last=FakeMessage(guild,channel,member,1100,[111111111111111999])
    audit.remember(last)
    await guard.on_message(last)
    assert quarantine_store.get(guild.id,member.id) is not None
    assert all(x.deleted for x in list(channel.messages.values()))  # channel messages have been removed
    assert guard.ledger.total(member.id)==0
    assert any(s and s.startswith('✓ Quarantined') for s,_ in channel.sent)
    assert any(s and 'Mention-spam messages deleted · 11' in s for s,_ in guild.channels[1].sent)


async def case_manual_commands_and_permissions():
    guild, actor, old_member, bot = setup_case()
    member = FakeMember(guild, 123456789012345678, [guild.original_role])
    guild.members[member.id] = member
    service = QuarantineService(bot)
    replies = []
    async def send(txt, **kwargs): replies.append(txt)
    ctx = types.SimpleNamespace(guild=guild, author=actor, message=types.SimpleNamespace(reference=None), send=send)
    await service.execute(ctx, 'quarantine', f'<@{member.id}> rule break')
    assert replies == [f'✓ Quarantined <@{member.id}> for 24h.']
    await service.execute(ctx, 'unquarantine', f'{member.id} appealed')
    assert replies[-1] == f'✓ Released <@{member.id}> from quarantine.'
    assert quarantine_store.get(guild.id, member.id) is None
    # Staff role still exists but the highest configured permission may be false.
    config.save_staff_role(config.StaffRole(guild.staff_role.id, False, False, False, False, False))
    another = FakeMember(guild, 234567890123456789, [guild.original_role])
    guild.members[another.id] = another
    locked = QuarantineService(bot)
    await locked.execute(ctx, 'quarantine', f'{another.id}')
    assert replies[-1] == '✕ Insufficient permissions.'
    assert quarantine_store.get(guild.id, another.id) is None


async def case_guard_edit_recount_and_delete():
    guild,actor,member,bot=setup_case()
    audit=MessageAuditService(bot)
    guard=MentionGuard(bot,QuarantineService(bot),audit)
    channel=guild.channels[0]
    ids=[111111111111111110+i for i in range(5)]
    msg=FakeMessage(guild,channel,member,4400,ids[:2])
    await guard.on_message(msg)
    assert guard.ledger.total(member.id)==2
    msg.mentions=[types.SimpleNamespace(id=x) for x in ids]
    msg.content='edited ' + ' '.join(f'<@{x}>' for x in ids)
    await guard.on_raw_edit(types.SimpleNamespace(guild_id=guild.id,
                             channel_id=channel.id,message_id=msg.id,data={'content':'edited'}))
    assert guard.ledger.total(member.id)==5
    assert len([t for t,_ in channel.sent if t and t.startswith('⚠')])==1
    msg.mentions=[types.SimpleNamespace(id=ids[0])]
    msg.content=f'edited again <@{ids[0]}>'
    await guard.on_raw_edit(types.SimpleNamespace(guild_id=guild.id,
                             channel_id=channel.id,message_id=msg.id,data={'content':'edited again'}))
    assert guard.ledger.total(member.id)==1
    await guard.on_raw_delete(types.SimpleNamespace(guild_id=guild.id,message_id=msg.id))
    assert guard.ledger.total(member.id)==0


async def case_staff_exempt_and_unmanageable_role():
    guild,actor,member,bot=setup_case()
    guard=MentionGuard(bot,QuarantineService(bot),MessageAuditService(bot))
    for mid in range(2500,2512):
        await guard.on_message(FakeMessage(guild,guild.channels[0],actor,mid,[111111111111111111]))
    assert guard.ledger.total(actor.id)==0
    assert quarantine_store.get(guild.id,actor.id) is None
    guild.original_role.managed=True
    service=QuarantineService(bot)
    try:
        await service.isolate(guild,member,actor_id=actor.id,reason='unmanageable')
    except UserFacingError as exc:
        assert 'cannot be safely removed' in str(exc)
    else:
        raise AssertionError('Unmanageable role accepted')
    assert quarantine_store.get(guild.id,member.id) is None


async def case_audit_content():
    guild,actor,member,bot=setup_case()
    audit=MessageAuditService(bot)
    msg=FakeMessage(guild,guild.channels[0],member,4900,[],'@everyone hello')
    audit.remember(msg)
    payload=types.SimpleNamespace(guild_id=guild.id,channel_id=msg.channel.id,message_id=msg.id,
                                  cached_message=msg,data={'content':'hello edited'})
    await audit.on_raw_edit(payload)
    edit_log = guild.channels[1].sent[-1][0]
    assert edit_log.startswith('Message edited')
    assert 'Before:' in edit_log and 'After:' in edit_log
    assert '```ansi' in edit_log

    # The ANSI diff should mirror the reference: removed words red/struck-through,
    # inserted words green/underlined.
    original = 'The quick brown fox jumps over the lazy dog'
    revised = 'The quick brown fox jumps above the lazy dog'
    before = Snapshot(guild.id, msg.channel.id, 6001, member.id, False, original, (), 0.0)
    after = Snapshot(guild.id, msg.channel.id, 6001, member.id, False, revised, (), 0.0)
    diff_log = format_edit(before, after)
    assert '\x1b[9;31mover\x1b[0m' in diff_log
    assert '\x1b[4;32mabove\x1b[0m' in diff_log

    delete_log = format_delete(before)
    assert '```ansi' in delete_log
    assert '\x1b[9;31m' in delete_log and 'The quick brown fox' in delete_log

    payload=types.SimpleNamespace(guild_id=guild.id,channel_id=msg.channel.id,message_id=msg.id,cached_message=None)
    await audit.on_raw_delete(payload)
    deleted_log = guild.channels[1].sent[-1][0]
    assert deleted_log.startswith('Message deleted')
    assert '```ansi' in deleted_log
    assert 'Deleted by: Unknown' in deleted_log


async def run_case(name, fn):
    with tempfile.TemporaryDirectory(prefix='gt_bot-v3-stub-') as tmp:
        os.environ['GT_BOT_DATABASE_PATH']=str(Path(tmp)/'gt_bot.sqlite3')
        await fn()
    print('PASS:',name)

async def main():
    for name, fn in [
        ('isolate, reset expiry, and restore roles',case_quarantine_and_release),
        ('mid-operation API failure rolls back',case_failure_rolls_back),
        ('leave/rejoin forfeits original roles',case_rejoin_does_not_get_old_roles),
        ('5 warning and 11 auto-quarantine with grouped cleanup',case_guard_counts_warns_deletes_groups),
        ('raw edit/delete plain-text audit',case_audit_content),
        ('manual commands and staff authorization',case_manual_commands_and_permissions),
        ('edit recount and deletion subtract',case_guard_edit_recount_and_delete),
        ('staff exemption and unmanageable role guard',case_staff_exempt_and_unmanageable_role),
    ]:
        await run_case(name,fn)

if __name__ == '__main__':
    asyncio.run(main())
