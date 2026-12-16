"""5.0.3 regressions: Discord in-channel private responses, legacy helper
compatibility, and no unsolicited RPG DMs after background job/restart.

No Discord token, gateway, or installed discord.py needed.
"""
from __future__ import annotations
import ast
import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
GAME=ROOT/'pure_run.py'
UI=ROOT/'pure_run_ui.py'


def extract_async(path, name, parent=None, **symbols):
    tree=ast.parse(path.read_text(encoding='utf8'))
    scope=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name==parent).body if parent else tree.body
    node=next(x for x in scope if isinstance(x,ast.AsyncFunctionDef) and x.name==name)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(path),'exec'),symbols)
    return symbols[name]


def test_service_reply_survives_old_helper_signature():
    calls=[]
    async def old_helper(interaction, text, **kwargs):
        calls.append((text,kwargs))
    handler=extract_async(GAME,'ephemeral',_ui_ephemeral=old_helper)
    asyncio.run(handler('interaction',embed='embed-only',file='art'))
    assert calls==[(None,{'embed':'embed-only','file':'art'})]


def test_both_ui_helper_paths_are_private_and_not_dms():
    sent=[]
    async def first(content=None,**kwargs):sent.append(('initial',content,kwargs))
    async def follow(content=None,**kwargs):sent.append(('follow',content,kwargs))
    fake_discord=SimpleNamespace(AllowedMentions=SimpleNamespace(none=lambda:'none'))
    handler=extract_async(UI,'ephemeral',discord=fake_discord)
    for done in (False,True):
        response=SimpleNamespace(is_done=lambda:done,send_message=first)
        ix=SimpleNamespace(response=response,followup=SimpleNamespace(send=follow))
        asyncio.run(handler(ix,embed='private-image',file='monster.png'))
    assert [x[0] for x in sent]==['initial','follow']
    assert all(x[1] is None for x in sent)
    assert all(x[2]['ephemeral'] is True for x in sent)
    assert all(x[2]['allowed_mentions']=='none' for x in sent)


def test_no_user_dm_calls_in_rpg_source():
    tree=ast.parse(GAME.read_text(encoding='utf8'))
    calls=[node.lineno for node in ast.walk(tree)
           if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute)
           and node.func.attr=='send' and isinstance(node.func.value,ast.Name)
           and node.func.value.id in ('member','user')]
    assert not calls, f'Unexpected RPG DM sends at {calls}'


def test_background_adventure_does_not_dm_when_ephemeral_watcher_is_gone():
    class UnusedDiscordException(Exception):pass
    discord=SimpleNamespace(NotFound=UnusedDiscordException,Forbidden=UnusedDiscordException,
                            HTTPException=UnusedDiscordException,AllowedMentions=SimpleNamespace(none=lambda:None))
    method=extract_async(GAME,'update_battle',parent='Service',discord=discord,
                         combat_embed=lambda b:None,LOG=logging.getLogger('test.private'))
    service=SimpleNamespace(watched={})
    battle={'id':313,'state':'done','mode':'adventure','message_id':None,
            'channel_id':None,'player_a':101,'report':'Victory!'}
    guild=SimpleNamespace(get_member=lambda _: (_ for _ in ()).throw(AssertionError('Never DM')))
    asyncio.run(method(service,guild,battle))


def test_character_and_raid_menus_recover_saved_results():
    tree=ast.parse(GAME.read_text(encoding='utf8'))
    node=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=='Service')
    f=next(x for x in node.body if isinstance(x,ast.AsyncFunctionDef) and x.name=='panel_action')
    source=ast.get_source_segment(GAME.read_text(encoding='utf8'),f)
    assert "name='Last adventure'" in source
    assert 'Your latest raid' in source
    assert 'with config.connect() as conn' in source
