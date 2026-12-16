"""Static deployment checks also work where discord.py isn't installed."""
from pathlib import Path
import ast

ROOT=Path(__file__).resolve().parents[1]


def tree(name):
    return ast.parse((ROOT/name).read_text(encoding='utf-8'))


def test_godseyes_loaded_into_bot_without_replacing_old_listeners():
    source=(ROOT/'main.py').read_text(encoding='utf-8')
    assert 'register_godseyes(bot, audit)' in source
    assert 'disable_saved_rpg_panel(bot)' in source
    assert 'RPG listeners and scheduler are not registered' in source
    assert 'register_ticket_listeners(bot)' in source
    assert 'register_security_listeners(bot, quarantine, audit)' in source
    tree('main.py')


def test_migration_is_additive_and_default_disabled():
    source=(ROOT/'config.py').read_text(encoding='utf-8')
    assert 'godseyes_store.initialize(conn)' in source
    assert 'enabled INTEGER NOT NULL DEFAULT 0' in (ROOT/'godseyes_store.py').read_text()


def test_gemini_only_called_by_admin_synthetic_test():
    module=tree('godseyes.py')
    method=next(x for x in module.body if isinstance(x,ast.AsyncFunctionDef)
                and x.name=='gemini_synthetic_test')
    body=ast.unparse(method)
    assert '_synthetic_prompt()' in body
    assert 'msg.content' not in body
    assert 'message.content' not in body
    assert 'attachments' not in body
    assert 'GEMINI_API_KEY' in body


def test_user_dm_not_sent_by_godseyes():
    source=(ROOT/'godseyes.py').read_text(encoding='utf-8')
    assert 'msg.author.send(' not in source
    assert 'member.send(' not in source
    assert 'user.send(' not in source


def test_all_new_sources_parse_under_python312():
    for name in ('godseyes.py','godseyes_core.py','godseyes_store.py','godseyes_ocr.py'):
        tree(name)
