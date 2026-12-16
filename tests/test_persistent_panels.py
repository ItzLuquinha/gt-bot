"""Regression tests for real saved Components V2 messages (no Discord login)."""
from __future__ import annotations
import ast
import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace as S
import panel_recovery as recovery

ROOT=Path(__file__).resolve().parents[1]

class Forbidden(Exception): pass
class NotFound(Exception): pass
class HTTPException(Exception): pass
class TextChannel: pass

class Channel(TextChannel):
    def __init__(self, message):
        self.id=9001
        self.message=message
        self.sent=[]
    def permissions_for(self,user):
        return S(send_messages=True,view_channel=True,attach_files=True,
                 read_message_history=True)
    async def fetch_message(self, message_id):
        return self.message
    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return S(id=855)

class Bot:
    def __init__(self):
        self.user=S(id=555)
        self.bound=[]
    def add_view(self, view, message_id=None):
        self.bound.append((view,message_id))

class StubView:
    def __init__(self, *args): pass

class Message:
    def __init__(self, ids, banner):
        self.id=777
        self.author=S(id=555)
        self.flags=S(components_v2=True)
        self.attachments=[S(filename=banner)]
        self.components=[S(children=[S(children=[S(custom_id=key) for key in ids])])]
        self.deleted=False
    async def delete(self): self.deleted=True


def extract_method(file, classname, method, extra):
    tree=ast.parse((ROOT/file).read_text())
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==classname)
    f=next(n for n in cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name==method)
    code=compile(ast.fix_missing_locations(ast.Module(body=[f],type_ignores=[])),file,'exec')
    exec(code,extra)
    return extra[method]


def common():
    return {'discord':S(TextChannel=TextChannel,Forbidden=Forbidden,NotFound=NotFound,
                        HTTPException=HTTPException,File=lambda *a,**k:'image',
                        AllowedMentions=S(none=lambda:None)),
            'LOG':logging.getLogger('panel.test'),
            'classify_panel':recovery.classify_panel}


def test_nested_component_ids_detected_and_old_ids_rejected():
    obj=Message(['gt_bot:ticket:open:v1'],'gt_bot-ticket-banner-white.webp')
    assert recovery.component_custom_ids(obj)=={'gt_bot:ticket:open:v1'}
    assert recovery.classify_panel(obj,555,{'gt_bot:ticket:open:v1'},
                                   'gt_bot-ticket-banner-white.webp')=='current'
    assert recovery.classify_panel(obj,555,{'gt_bot:verify:open:v1'},
                                   'gt_bot-ticket-banner-white.webp')=='stale'


def test_ticket_panel_rebinds_existing_message_without_posting():
    bot=Bot(); msg=Message(['gt_bot:ticket:open:v1'],'gt_bot-ticket-banner-white.webp')
    channel=Channel(msg)
    community=S(ticket_panel_message_id=777)
    details=(community,channel,None,None,None)
    method=extract_method('tickets.py','TicketService','startup',{
        **common(),'config':S(get_settings=lambda:S(guild_id=2)),
        'store':S(reconcile_tickets=lambda guild:None),
        'TicketPanel':StubView,
        'BANNER_FILE':'gt_bot-ticket-banner-white.webp'})
    svc=S(startup_lock=asyncio.Lock(),lock=asyncio.Lock(),bot=S(get_guild=lambda id:S(id=2),user=bot.user,
          add_view=bot.add_view),configured=lambda guild:details)
    asyncio.run(method(svc))
    assert channel.sent==[]
    assert bot.bound[0][1]==777


def test_verification_panel_rebinds_existing_message():
    bot=Bot();msg=Message(['gt_bot:verify:open:v1'],'gt_bot-verify-banner-white.webp')
    ch=Channel(msg)
    method=extract_method('security.py','SecurityService','ensure_panel',{
        **common(),'store':S(get_security=lambda:S(verify_channel_id=9001,verified_role_id=7,verify_panel_message_id=777)),
        'VerificationPanel':StubView,'BANNER_NAME':'gt_bot-verify-banner-white.webp',
        'BANNER':S(is_file=lambda:True)})
    svc=S(bot=bot,verify_role=lambda guild:S(id=7))
    guild=S(id=2,me=S(),default_role=S(),get_channel=lambda id:ch)
    asyncio.run(method(svc,guild))
    assert ch.sent==[]
    assert bot.bound[0][1]==777


def test_rpg_panel_rebinds_existing_message():
    bot=Bot()
    names=('adventure','inventory','forge','pvp','character','raid','flag','trade')
    msg=Message([f'gt_bot:run:{name}:v1' for name in names],'gt_bot-game-banner-white.webp')
    channel=Channel(msg)
    st={'channel_id':9001,'panel_message_id':777}
    method=extract_method('pure_run.py','Service','ensure_panel',{
        **common(),'BANNER':S(is_file=lambda:True),'RunPanel':StubView,
        'data':S(setting=lambda:st,save_channel=lambda id:None,save_panel=lambda id,mid:None),
        'game_channel_id':lambda:9001})
    svc=S(bot=bot,channel=lambda guild:channel)
    asyncio.run(method(svc,S(me=object())))
    assert channel.sent==[]
    assert bot.bound[0][1]==777

class MissingPanelChannel(Channel):
    """Simulate an external moderator or service repeatedly deleting a panel."""
    async def fetch_message(self, message_id):
        raise NotFound('message no longer exists')


def test_rpg_missing_panel_cannot_spam_after_repeated_recovery_events():
    bot=Bot()
    channel=MissingPanelChannel(None)
    st={'channel_id':9001,'panel_message_id':777}
    persisted=[]
    method=extract_method('pure_run.py','Service','ensure_panel',{
        **common(),'BANNER':S(is_file=lambda:True),'RunPanel':StubView,
        'data':S(setting=lambda:st,save_channel=lambda id:None,
                 save_panel=lambda cid,mid:persisted.append((cid,mid))),
        'game_channel_id':lambda:9001})
    svc=S(bot=bot,channel=lambda guild:channel,
          panel_creation_attempted=False,panel_stale_checked=set())
    for _ in range(25):
        asyncio.run(method(svc,S(me=object())))
    assert len(channel.sent)==1
    assert len(persisted)==1
    assert svc.panel_creation_attempted is True


def test_verification_missing_panel_cannot_spam_after_repeated_recovery_events():
    bot=Bot()
    channel=MissingPanelChannel(None)
    saved=[]
    method=extract_method('security.py','SecurityService','ensure_panel',{
        **common(),'store':S(
            get_security=lambda:S(verify_channel_id=9001,verified_role_id=7,verify_panel_message_id=777),
            set_panel_message=lambda cid,mid:saved.append((cid,mid))),
        'VerificationPanel':StubView,
        'BANNER_NAME':'gt_bot-verify-banner-white.webp','BANNER':S(is_file=lambda:True)})
    svc=S(bot=bot,verify_role=lambda guild:S(id=7),
          verify_panel_creation_attempted=False,verify_stale_checked=set())
    guild=S(id=2,me=S(),default_role=S(),get_channel=lambda id:channel)
    for _ in range(25):
        asyncio.run(method(svc,guild))
    assert len(channel.sent)==1
    assert len(saved)==1
    assert svc.verify_panel_creation_attempted is True


def test_stale_existing_panels_are_never_deleted_or_reposted():
    bot=Bot()
    original=Message(['old:unknown:button'],'gt_bot-verify-banner-white.webp')
    original.edits=[]
    async def edit(**kwargs):
        original.edits.append(kwargs)
        return original
    original.edit=edit
    channel=Channel(original)
    st={'channel_id':9001,'panel_message_id':777}
    game=extract_method('pure_run.py','Service','ensure_panel',{
        **common(),'BANNER':S(is_file=lambda:True),'RunPanel':StubView,
        'data':S(setting=lambda:st),
        'game_channel_id':lambda:9001})
    svc=S(bot=bot,channel=lambda guild:channel,
          panel_creation_attempted=False,panel_stale_checked=set())
    for _ in range(12):
        asyncio.run(game(svc,S(me=object())))
    assert original.deleted is False
    assert channel.sent==[]
    assert len(original.edits)==1
    assert bot.bound


def test_ticket_panel_posts_once_when_no_message_is_saved():
    bot=Bot()
    channel=Channel(None)
    community=S(ticket_panel_message_id=None)
    details=(community,channel,None,None,None)
    saved=[]
    method=extract_method('tickets.py','TicketService','startup',{
        **common(),
        'config':S(get_settings=lambda:S(guild_id=2)),
        'store':S(reconcile_tickets=lambda guild:None,
                  set_panel_message=lambda channel_id,message_id:saved.append((channel_id,message_id))),
        'TicketPanel':StubView,
        'BANNER':S(is_file=lambda:True),
        'BANNER_FILE':'gt_bot-ticket-banner-white.webp'})
    guild=S(id=2)
    svc=S(startup_lock=asyncio.Lock(),lock=asyncio.Lock(),
          bot=S(get_guild=lambda guild_id:guild,user=bot.user,add_view=bot.add_view),
          configured=lambda guild:details,panel_creation_attempted=False,
          panel_stale_checked=set(),panel_bound_message_id=None)

    asyncio.run(method(svc))

    assert len(channel.sent)==1
    assert saved==[(channel.id,855)]
    assert bot.bound[-1][1]==855
    assert svc.panel_creation_attempted is True
