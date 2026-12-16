"""Regression tests for the production interaction reply helper.

Extracting only this async function keeps the test independent of discord.py;
the fake response API mirrors discord.py's optional content argument.
"""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

UI = Path(__file__).resolve().parents[1] / 'pure_run_ui.py'


def load_ephemeral():
    tree = ast.parse(UI.read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'ephemeral')
    code = compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), str(UI), 'exec')
    api = SimpleNamespace(AllowedMentions=SimpleNamespace(none=lambda: 'no-pings'))
    namespace = {'discord': api}
    exec(code, namespace)
    return namespace['ephemeral']


class Reply:
    def __init__(self, done=False):
        self.done = done
        self.sent = []
        self.followups = []
        self.response = SimpleNamespace(is_done=lambda: self.done, send_message=self.send_message)
        self.followup = SimpleNamespace(send=self.send_followup)

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.sent.append((content, kwargs))

    async def send_followup(self, content=None, **kwargs):
        self.followups.append((content, kwargs))


@pytest.mark.parametrize('done', [False, True])
def test_embed_with_image_without_text(done):
    """Warrior selection, Adventure and item inspection all use this signature."""
    async def check():
        interaction = Reply(done=done)
        await load_ephemeral()(interaction, embed='mock-embed', file='mock-image')
        sent = interaction.followups if done else interaction.sent
        assert len(sent) == 1
        assert sent[0][0] is None
        assert sent[0][1] == {'embed': 'mock-embed', 'file': 'mock-image',
                              'ephemeral': True, 'allowed_mentions': 'no-pings'}
    asyncio.run(check())


@pytest.mark.parametrize('done', [False, True])
def test_plain_text_still_works(done):
    async def check():
        interaction = Reply(done=done)
        await load_ephemeral()(interaction, '✓ Done.', view='fake-view')
        sent = interaction.followups if done else interaction.sent
        assert sent[0][0] == '✓ Done.'
        assert sent[0][1]['view'] == 'fake-view'
        assert sent[0][1]['allowed_mentions'] == 'no-pings'
    asyncio.run(check())
