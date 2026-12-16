from pathlib import Path
import ast
import pytest

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize("module,constructor", [
    ("security.py", "VerificationPanel"), ("security.py", "HoneypotWarningPanel"),
    ("tickets.py", "TicketPanel"), ("rpg_pause.py", "RPGPausedPanel"),
    ("pure_run_ui.py", "RunPanel"), ("announcements.py", "announcement_container"),
    ("update_posts.py", "update_container"),
])
def test_native_section_thumbnail(module, constructor):
    tree = ast.parse((ROOT / module).read_text(encoding="utf-8"))
    target = next(n for n in tree.body if getattr(n, "name", None) == constructor)
    calls = [n for n in ast.walk(target) if isinstance(n, ast.Call)]
    sections = [n for n in calls if ast.unparse(n.func) == "discord.ui.Section"]
    assert any(any(k.arg == "accessory" and isinstance(k.value, ast.Call) and ast.unparse(k.value.func) == "discord.ui.Thumbnail" for k in s.keywords) for s in sections)
    if module != "announcements.py":
        assert not any(ast.unparse(n.func) == "discord.ui.MediaGallery" for n in calls)

@pytest.mark.parametrize("module", ["community.py", "roblox_updates.py"])
def test_classic_embed_brand_uses_thumbnail(module):
    source = (ROOT / module).read_text(encoding="utf-8")
    assert "embed.set_thumbnail(" in source
    assert "embed.set_image(" not in source
