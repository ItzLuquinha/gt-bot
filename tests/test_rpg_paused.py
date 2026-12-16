"""The RPG must stay paused without unregistering unrelated bot features."""
from pathlib import Path
import ast

ROOT=Path(__file__).resolve().parents[1]


def test_main_does_not_register_rpg_service_or_scheduler():
    tree=ast.parse((ROOT/'main.py').read_text())
    imported=[]
    calls=[]
    for node in ast.walk(tree):
        if isinstance(node,ast.ImportFrom):
            imported.append(node.module)
        elif isinstance(node,ast.Call):
            if isinstance(node.func,ast.Name):
                calls.append(node.func.id)
            elif isinstance(node.func,ast.Attribute):
                calls.append(node.func.attr)
    assert 'pure_run' not in imported
    assert 'register_rpg_listeners' not in calls
    assert 'disable_saved_rpg_panel' in calls


def test_paused_panel_contains_no_interactive_controls():
    source=(ROOT/'rpg_pause.py').read_text()
    assert 'class RPGPausedPanel' in source
    assert 'The Pure Run is temporarily paused' in source
    assert 'discord.ui.Button' not in source
    assert 'timeout=None' in source
    assert 'gt_bot-game-banner-white.webp' in source
    assert 'discord.ui.Thumbnail' in source


def test_ticket_listener_remains_registered():
    tree=ast.parse((ROOT/'main.py').read_text())
    imports=[node for node in ast.walk(tree) if isinstance(node,ast.ImportFrom)]
    assert any(node.module=='tickets' and any(alias.name=='register_listeners' for alias in node.names)
               for node in imports)
