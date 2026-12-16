"""Check deployed source has the command registration and parser self-test."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_mute_command_routes_through_moderation_service():
    tree = ast.parse((ROOT / "moderation.py").read_text(encoding="utf-8"))
    funcs = [x for x in ast.walk(tree) if isinstance(x, ast.AsyncFunctionDef) and x.name == "mute"]
    assert len(funcs) == 1
    assert any(isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
               and isinstance(n.value.func, ast.Attribute)
               and n.value.func.attr == "execute" and len(n.value.args) >= 2
               and isinstance(n.value.args[1], ast.Constant) and n.value.args[1].value == "mute"
               for n in ast.walk(funcs[0]))


def test_mute_startup_log_and_diagnostics_have_same_build_marker():
    a = (ROOT / "moderation.py").read_text(encoding="utf-8")
    b = (ROOT / "mute_doctor.py").read_text(encoding="utf-8")
    assert "2026-11-18-10s-command-5.2.1" in a
    assert "2026-11-18-10s-command-5.2.1" in b
