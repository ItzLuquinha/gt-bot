"""Regression checks around Discord interaction failures and RPG panel duplication.

Uses source-level injection to exercise the actual async methods without requiring
network access or a logged-in Discord bot.
"""
from __future__ import annotations
import ast
import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

UI = Path(__file__).resolve().parents[1] / 'pure_run_ui.py'
GAME = Path(__file__).resolve().parents[1] / 'pure_run.py'


def load_function(path, name, parent=None, **symbols):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    scope = next(x for x in tree.body if isinstance(x, ast.ClassDef) and x.name == parent).body if parent else tree.body
    node = next(x for x in scope if isinstance(x, ast.AsyncFunctionDef) and x.name == name)
    executable = compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), str(path), 'exec')
    exec(executable, symbols)
    return symbols[name]


class FakeHTTPException(Exception):
    pass


class FakeForbidden(FakeHTTPException):
    pass


class FakeNotFound(FakeHTTPException):
    pass


class FakeChannel:
    def __init__(self, allowed=True):
        self.id=9001
        self.sent=0
        self.fetched=0
        self.allowed=allowed

    def permissions_for(self, member):
        return SimpleNamespace(send_messages=True, view_channel=True, attach_files=True,
                               read_message_history=self.allowed)

    async def fetch_message(self, mid):
        self.fetched+=1
        raise FakeForbidden('Transient Discord permission error')

    async def send(self, **kwargs):
        self.sent+=1
        raise AssertionError('Should not send a duplicate panel during a fetch error')


def load_panel_checker():
    discord=SimpleNamespace(NotFound=FakeNotFound,Forbidden=FakeForbidden,
                            HTTPException=FakeHTTPException)
    fake_settings={'channel_id':9001,'panel_message_id':4444}
    return load_function(GAME,'ensure_panel',parent='Service',
        BANNER=SimpleNamespace(is_file=lambda:True),
        data=SimpleNamespace(setting=lambda: fake_settings),
        discord=discord, LOG=logging.getLogger('test.rpg'),
        game_channel_id=lambda:9001)


def test_panel_does_not_duplicate_if_existing_message_is_unfetchable():
    method=load_panel_checker()
    channel=FakeChannel()
    service=SimpleNamespace(channel=lambda guild:channel,
                            bot=SimpleNamespace(user=SimpleNamespace(id=888)))
    guild=SimpleNamespace(me=object())
    asyncio.run(method(service,guild))
    assert channel.fetched==1
    assert channel.sent==0


def test_panel_requires_read_history_permission():
    method=load_panel_checker()
    channel=FakeChannel(allowed=False)
    service=SimpleNamespace(channel=lambda guild:channel,
                            bot=SimpleNamespace(user=SimpleNamespace(id=888)))
    asyncio.run(method(service,SimpleNamespace(me=object())))
    assert channel.fetched==0
    assert channel.sent==0


def test_all_rpg_menu_views_use_safe_error_handlers():
    tree=ast.parse(UI.read_text(encoding='utf-8'))
    parents={node.name:[getattr(base,'id',None) for base in node.bases]
             for node in tree.body if isinstance(node,ast.ClassDef)}
    for name in ('RunPanel','ClassView','ItemsView','InventoryView','ConfirmDismantle',
                 'ForgeView','UserPickerView','PvPInviteView','RaidView','FlagView','TradeItemView','TradeView'):
        assert set(parents[name]) & {'RPGView','RPGLayoutView'}


def test_service_uses_embed_only_responses_and_helper_supports_them():
    ui=ast.parse(UI.read_text(encoding='utf-8'))
    f=next(x for x in ui.body if isinstance(x,ast.AsyncFunctionDef) and x.name=='ephemeral')
    assert f.args.args[1].arg=='text' and isinstance(f.args.defaults[0],ast.Constant)
    assert f.args.defaults[0].value is None
    service=ast.parse(GAME.read_text(encoding='utf-8'))
    embed_only=[]
    for n in ast.walk(service):
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='ephemeral':
            if len(n.args)==1 and any(k.arg=='embed' for k in n.keywords):embed_only.append(n)
    assert len(embed_only)>=5, 'Ensure regression coverage includes all embed-only action paths'
