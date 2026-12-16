"""Discord-free GT Bot 4.0 integration harness.

Run python tests/offline_v4_integration.py. REST actions are simulated; tests must
also be repeated in a real private Discord guild before production deployment.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import types

# Reuse the established 3.0 fake Discord runtime; do not execute its tests.
import offline_v3_integration as baseline

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
discord=baseline.discord

class RichPermissions:
    def __init__(self,value=0): self.value=value

class RichOverwrite:
    def __init__(self,send_messages=None,view_channel=None,**kwargs):
        self.send_messages=send_messages
        self.view_channel=view_channel
        self.other=kwargs
    def pair(self):
        allow=(1 if self.send_messages else 0)+(4 if self.view_channel else 0)
        deny=(1 if self.send_messages is False else 0)+(4 if self.view_channel is False else 0)
        return RichPermissions(allow),RichPermissions(deny)
    @classmethod
    def from_pair(cls,allow,deny):
        return cls(send_messages=True if allow.value & 1 else False if deny.value & 1 else None,
                   view_channel=True if allow.value & 4 else False if deny.value & 4 else None)

discord.Permissions=RichPermissions
discord.PermissionOverwrite=RichOverwrite
baseline.FakeRole.permissions=property(lambda self:types.SimpleNamespace(administrator=False))

class AllowedMentions:
    def __init__(self,**kw):self.options=kw
    @staticmethod
    def none():return AllowedMentions()
discord.AllowedMentions=AllowedMentions

class FakeEmbed:
    def __init__(self,*a,**kw):
        self.description=kw.get('description')
        self.color=kw.get('color')
    def set_footer(self,**kw):self.footer=kw
    def set_image(self,**kw):self.image=kw
    def set_thumbnail(self,**kw):self.thumbnail=kw

discord.Embed=FakeEmbed

class UIItem:
    def __init__(self,*a,**kw):self._items=[]
    def add_item(self,x):self._items.append(x)
    def __init_subclass__(cls,**kwargs): pass

class UI:
    Modal=UIItem
    TextInput=UIItem
    View=UIItem
    Button=UIItem
    LayoutView=UIItem
    Container=UIItem
    Section=UIItem
    Thumbnail=UIItem
    MediaGallery=UIItem
    MediaGalleryItem=UIItem
    TextDisplay=UIItem
    Separator=UIItem
    ActionRow=UIItem
    @staticmethod
    def button(*a,**kw): return lambda f:f

discord.ui=UI
discord.MediaGalleryItem=UIItem
discord.TextStyle=types.SimpleNamespace(paragraph=1)
discord.ButtonStyle=types.SimpleNamespace(primary=1,danger=2,secondary=3)
discord.File=lambda source,filename=None:types.SimpleNamespace(source=source,filename=filename)

class TestChannel:
    def __init__(self,guild,channel_id,*,is_log=False,topic=None):
        self.guild=guild
        self.id=channel_id
        self.overwrites={}
        self.is_log=is_log
        self.topic=topic
        self.messages=[]
        self.sent=[]
        self.fail_permission=False
        self.fail_transcript=False
        self.deleted=False
        self.next_id=channel_id*10
    def permissions_for(self,target):
        admin=getattr(getattr(target,'guild_permissions',None),'administrator',False)
        if target==self.guild.default_role:
            return types.SimpleNamespace(view_channel=not self.is_log,send_messages=True,
                         manage_channels=True,manage_roles=True,manage_messages=True,attach_files=True)
        if isinstance(target,baseline.FakeRole) and target.id!=self.guild.me.top_role.id:
            return types.SimpleNamespace(view_channel=(target.id==self.guild.support_role.id),
                         send_messages=True,manage_channels=True,manage_roles=True,
                         manage_messages=True,attach_files=True)
        return types.SimpleNamespace(view_channel=True,send_messages=True,
                read_message_history=True,manage_channels=True,manage_roles=True,
                manage_messages=True,attach_files=True)
    def overwrites_for(self,target):
        old=self.overwrites.get(target)
        return RichOverwrite(send_messages=old.send_messages if old else None,
                             view_channel=old.view_channel if old else None)
    async def set_permissions(self,target,*,overwrite,reason=''):
        if self.fail_permission:
            self.fail_permission=False
            raise baseline.Forbidden('cannot overwrite')
        if overwrite is None:
            self.overwrites.pop(target,None)
        else:
            self.overwrites[target]=RichOverwrite(overwrite.send_messages,overwrite.view_channel)
    async def send(self,content=None,**kwargs):
        if self.fail_transcript and kwargs.get('file'):
            raise baseline.Forbidden('cannot upload')
        self.sent.append((content,kwargs))
        self.next_id+=1
        uploaded = []
        single_file = kwargs.get('file')
        if single_file is not None:
            uploaded.append(types.SimpleNamespace(filename=getattr(single_file, 'filename', None)))
        for file_obj in (kwargs.get('files') or []):
            uploaded.append(types.SimpleNamespace(filename=getattr(file_obj, 'filename', None)))
        msg=types.SimpleNamespace(id=self.next_id,author=self.guild.me,
            content=content or '',flags=types.SimpleNamespace(components_v2=True),
            created_at=datetime.now(timezone.utc),attachments=uploaded)
        async def edit(**edit_kwargs):
            replacement = edit_kwargs.get('attachments')
            if replacement is not None:
                msg.attachments = [types.SimpleNamespace(filename=getattr(item, 'filename', None))
                                   for item in replacement]
            if 'view' in edit_kwargs:
                msg.view = edit_kwargs['view']
            return msg
        msg.edit = edit
        async def pin(**pin_kwargs):
            msg.pinned = True
        msg.pin = pin
        self.messages.insert(0,msg)
        return msg
    async def fetch_message(self,message_id):
        for m in self.messages:
            if m.id==message_id:return m
        raise baseline.NotFound()
    async def delete(self,reason=''):
        self.deleted=True
        self.guild.channels=[ch for ch in self.guild.channels if ch is not self]
    def history(self,*,limit=None,oldest_first=False):
        async def generator():
            result=self.messages[::-1] if oldest_first else self.messages
            for msg in result[:limit if limit is not None else None]:yield msg
        return generator()
    async def delete_messages(self,msgs):
        for msg in msgs:await msg.delete()

class TestCategory:
    def __init__(self,guild,id):self.guild=guild;self.id=id

discord.TextChannel=TestChannel
discord.CategoryChannel=TestCategory

class TestGuild:
    def __init__(self):
        self.id=100
        self.owner_id=999
        self.default_role=baseline.FakeRole(100,0,default=True)
        self.staff_role=baseline.FakeRole(200,60)
        self.basic_role=baseline.FakeRole(201,20)
        self.support_role=baseline.FakeRole(202,30)
        self.bot_role=baseline.FakeRole(203,100)
        self.new_role=baseline.FakeRole(204,25)
        self.roles=[self.default_role,self.staff_role,self.basic_role,self.support_role,self.bot_role,self.new_role]
        self.me=baseline.FakeMember(self,900,[self.bot_role],bot=True,manage_roles=True)
        self.me.guild_permissions.manage_channels=True
        self.me.guild_permissions.manage_messages=True
        self.members={self.me.id:self.me}
        self.channels=[TestChannel(self,301),TestChannel(self,302,is_log=True),
                       TestChannel(self,303),TestChannel(self,304,is_log=True),
                       TestChannel(self,305,is_log=True),TestCategory(self,306)]
        self.text_channels=[c for c in self.channels if isinstance(c,TestChannel)]
        self._next_channel_id=600
    def get_role(self,id):return next((r for r in self.roles if r.id==id),None)
    def get_channel(self,id):return next((c for c in self.channels if c.id==id),None)
    async def fetch_member(self,mid):
        if mid not in self.members:raise baseline.NotFound()
        return self.members[mid]
    async def create_text_channel(self,name,*,category,overwrites,topic,reason):
        self._next_channel_id+=1
        channel=TestChannel(self,self._next_channel_id,topic=topic)
        channel.name=name
        channel.overwrites=overwrites
        self.channels.append(channel)
        self.text_channels.append(channel)
        return channel

class TestBot:
    def __init__(self,guild):
        self.guild=guild;self.user=guild.me
        self.views=[]
        self.events={}
    def add_view(self,view,*,message_id=None):self.views.append(view)
    def add_listener(self,f,name):self.events.setdefault(name,[]).append(f)
    def get_guild(self,id):return self.guild if self.guild.id==id else None

class Audit:
    def __init__(self):self.suppressed=set();self.group=[]
    def suppress(self,ids,ttl=180):self.suppressed.update(ids)
    def unsuppress(self,ids):self.suppressed.difference_update(ids)
    async def _send(self,guild,text):self.group.append(text);return True

class TestMessage:
    def __init__(self,channel,mid,*,old=False,pinned=False):
        self.channel=channel
        self.id=mid
        self.pinned=pinned
        self.created_at=datetime.now(timezone.utc)-timedelta(days=15 if old else 1)
        self.content=f'message {mid}'
        self.attachments=[]
        self.author=channel.guild.me
        self.deleted=False
    async def delete(self):self.deleted=True

import config
import v4_store as store
from community import CommunityService, read_ids
from tickets import TicketService, channel_overwrites


def case_setup():
    guild=TestGuild()
    actor=baseline.FakeMember(guild,801,[guild.staff_role],manage_roles=True)
    actor.guild_permissions.manage_channels=True
    actor.guild_permissions.manage_messages=True
    member=baseline.FakeMember(guild,802,[guild.basic_role])
    guild.members.update({801:actor,802:member})
    config.initialize()
    config.save_settings(100,302)
    config.save_staff_role(config.StaffRole(200,False,False,False,False,False,True,True,True))
    store.add_lock_target(301)
    store.add_lock_target(303)
    store.add_support_role(202)
    store.save_community(welcome_channel_id=303,ticket_panel_channel_id=301,
                         ticket_category_id=306,ticket_log_channel_id=304)
    return guild,actor,member


def ctx(guild,member,channel):
    outputs=[]
    async def send(text,**kw):outputs.append(text)
    return types.SimpleNamespace(guild=guild,author=member,channel=channel,send=send),outputs


async def test_purge():
    guild,actor,member=case_setup()
    channel=guild.get_channel(301)
    msgs=[TestMessage(channel,i,old=i>60,pinned=i in (1,75)) for i in range(1,121)]
    channel.messages=msgs
    svc=CommunityService(TestBot(guild),Audit())
    context,out=ctx(guild,actor,channel)
    await svc.purge(context,'100')
    assert sum(m.deleted for m in msgs)==100
    assert all(not m.deleted for m in msgs if m.pinned)
    assert out[-1]=='✓ Purged 100 messages.'
    assert any('Deleted: 100' in line for line in svc.audit.group)
    assert read_ids('<@123456789012345678> <@&234567890123456789>')==(123456789012345678,234567890123456789)
    # Protected log channel always refuses purge.
    context2,out2=ctx(guild,actor,guild.get_channel(302))
    svc2=CommunityService(TestBot(guild),Audit())
    await svc2.purge(context2,'5')
    assert out2[-1]=='✕ Logging channels are protected.'


async def test_partial_lock_and_restore():
    guild,actor,member=case_setup()
    first=guild.get_channel(301)
    second=guild.get_channel(303)
    first.overwrites[guild.basic_role]=RichOverwrite(send_messages=True,view_channel=True)
    second.fail_permission=True
    svc=CommunityService(TestBot(guild),Audit())
    context,out=ctx(guild,actor,first)
    await svc.lockdown(context,'lock')
    assert store.lock_state(301)=='locked'
    assert store.lock_state(303) is None
    assert first.overwrites[guild.default_role].send_messages is False
    assert first.overwrites[guild.basic_role].send_messages is False
    assert first.overwrites[guild.staff_role].send_messages is True
    assert 'Locked 1 channel(s).' in out[-1]
    assert '<#303>' in out[-1]
    assert first.overwrites[guild.basic_role].view_channel is True
    context2,out2=ctx(guild,actor,first)
    svc2=CommunityService(TestBot(guild),Audit())
    await svc2.lockdown(context2,'unlock')
    assert store.lock_state(301) is None
    assert first.overwrites[guild.basic_role].send_messages is True
    assert guild.default_role not in first.overwrites
    assert guild.staff_role not in first.overwrites
    assert 'Unlocked 1 channel(s).' in out2[-1]


async def test_role():
    guild,actor,member=case_setup()
    async def add_roles(role,reason=None):member.roles.append(role)
    member.add_roles=add_roles
    svc=CommunityService(TestBot(guild),Audit())
    c,output=ctx(guild,actor,guild.get_channel(301))
    # Assign valid elevated role below both role hierarchies.
    await svc.role(c, f'{member.id:018d} <@&{987654321012345678}>')
    # This fake role ID is small: actual role lookup will intentionally fail.
    assert output[-1]=='✕ Role not found.'
    guild.new_role.id=234567890123456789
    c2,out2=ctx(guild,actor,guild.get_channel(301))
    svc2=CommunityService(TestBot(guild),Audit())
    await svc2.role(c2,f'<@{member.id:018d}> <@&{guild.new_role.id}>')
    assert out2[-1]==f'✓ Added <@&{guild.new_role.id}> to <@{member.id}>.'
    assert guild.new_role in member.roles


async def test_welcome_once():
    guild,actor,member=case_setup()
    svc=CommunityService(TestBot(guild),Audit())
    await svc.member_joined(member)
    await svc.member_joined(member)
    channel=guild.get_channel(303)
    assert len(channel.sent)==1
    assert channel.sent[0][1]['embed'].description=='Welcome! <@802> hope you enjoy your stay :)'


async def test_tickets():
    guild,actor,member=case_setup()
    bot=TestBot(guild)
    ticket=TicketService(bot)
    assert len(bot.views)==2
    assert ticket.configured(guild) is not None
    status=await ticket.open_ticket(guild,member,'I need some assistance')
    assert status.startswith('✓ Ticket opened:')
    active=store.active_tickets()
    assert len(active)==1 and active[0]['state']=='open'
    assert 'gt_bot-ticket:' in guild.get_channel(active[0]['channel_id']).topic
    assert await ticket.open_ticket(guild,member,'A second ticket')=='✕ You already have an open ticket.'
    interaction=types.SimpleNamespace(guild=guild,user=member)
    result=await ticket.close_ticket(interaction,active[0]['channel_id'])
    assert result=='✓ Ticket closed.'
    assert store.get_ticket(active[0]['channel_id'])['state']=='closed'
    logs=guild.get_channel(304)
    assert len(logs.sent)==1
    assert logs.sent[0][1]['file'].filename.startswith('gt_bot-ticket-')
    assert (await ticket.open_ticket(guild,member,'New issue after closure')).startswith('✓ Ticket opened:')


async def test_transcript_failure_still_closes():
    guild,actor,member=case_setup()
    ticket=TicketService(TestBot(guild))
    await ticket.open_ticket(guild,member,'Cannot log this ticket')
    active=store.active_tickets()[0]
    guild.get_channel(304).fail_transcript=True
    result=await ticket.close_ticket(types.SimpleNamespace(guild=guild,user=member),active['channel_id'])
    assert 'Transcript failed' in result
    assert store.get_ticket(active['channel_id'])['state']=='closed'
    assert any('transcript could not be saved' in text for text,kwargs in guild.get_channel(304).sent)


async def test_transcript_viewer_role_approval():
    guild,actor,member=case_setup()
    logs=guild.get_channel(304)
    original=logs.permissions_for

    # Reproduce the reported startup error: an extra (non-support) role
    # can view the transcript channel.
    def with_additional_viewer(target):
        if target is guild.basic_role:
            return types.SimpleNamespace(view_channel=True, send_messages=True,
                                         attach_files=True)
        return original(target)
    logs.permissions_for=with_additional_viewer
    ticket=TicketService(TestBot(guild))
    assert ticket.configured(guild) is None
    store.add_ticket_log_viewer_role(guild.basic_role.id)
    assert ticket.configured(guild) is not None
    assert not any(r.id==guild.basic_role.id for r in ticket.configured(guild)[-1]), \
        'Transcript view access must never grant access to private ticket channels'
    store.remove_ticket_log_viewer_role(guild.basic_role.id)
    assert ticket.configured(guild) is None


async def test_configured_staff_role_is_transcript_only_and_ticket_panel_publishes():
    guild,actor,member=case_setup()
    # A new studio explicitly approves its own transcript viewer.
    guild.id=100001
    config.save_settings(guild.id,302)
    staff_role=baseline.FakeRole(100002,50)
    guild.roles.append(staff_role)

    logs=guild.get_channel(304)
    original=logs.permissions_for
    def with_deployment_staff_viewer(target):
        if target is staff_role:
            return types.SimpleNamespace(view_channel=True,send_messages=True,
                                         attach_files=True)
        return original(target)
    logs.permissions_for=with_deployment_staff_viewer
    store.add_ticket_log_viewer_role(staff_role.id)

    bot=TestBot(guild)
    ticket=TicketService(bot)
    details=ticket.configured(guild)
    assert details is not None, 'The logged Staff transcript viewer must not block panel startup'
    support_roles=details[-1]
    assert all(role.id != staff_role.id for role in support_roles), \
        'Transcript viewer must not become a ticket support role'
    overwrites=channel_overwrites(guild,member,support_roles)
    assert staff_role not in overwrites, \
        'Transcript viewer must not receive access to private ticket channels'

    await ticket.startup()
    panel=guild.get_channel(301)
    assert len(panel.sent)==1, 'Startup should publish the create-ticket panel'
    assert store.get_community().ticket_panel_message_id is not None


async def run_test(name,fn):
    with tempfile.TemporaryDirectory(prefix='gt_bot-v4-') as folder:
        os.environ['GT_BOT_DATABASE_PATH']=str(Path(folder)/'gt_bot.sqlite3')
        await fn()
        print('PASS',name)


async def main():
    for name,fn in [
        ('purge 100 with pinned, old messages, log protection',test_purge),
        ('partial lock, ACL snapshot and exact unlock',test_partial_lock_and_restore),
        ('role assignment respecting hierarchy',test_role),
        ('first-join welcome only once',test_welcome_once),
        ('ticket opening, duplicates, transcript and closure',test_tickets),
        ('failed transcript still closes and alerts',test_transcript_failure_still_closes),
        ('extra transcript viewer requires explicit approval',test_transcript_viewer_role_approval),
        ('deployment Staff role is transcript-only and ticket panel publishes',test_configured_staff_role_is_transcript_only_and_ticket_panel_publishes),
    ]:
        await run_test(name,fn)

if __name__=='__main__':asyncio.run(main())
