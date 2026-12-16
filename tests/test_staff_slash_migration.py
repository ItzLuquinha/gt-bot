"""Exercise the 5.4.2 slash dispatcher without needing a Discord API connection."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]


class FakeRole:
    def __init__(self, id):
        self.id = id


class FakeMember:
    def __init__(self, id, admin=True):
        self.id = id
        self.guild_permissions = types.SimpleNamespace(administrator=admin)


class FakeResponse:
    def __init__(self, out):
        self.out = out
        self.done = False

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.out.append(('defer', kwargs))
        self.done = True

    async def send_message(self, content=None, **kwargs):
        self.out.append(('response', content, kwargs))
        self.done = True


class FakeFollowup:
    def __init__(self, out):
        self.out = out

    async def send(self, content=None, **kwargs):
        self.out.append(('followup', content, kwargs))


class FakeInteraction:
    def __init__(self, admin=True):
        self.out = []
        self.guild = types.SimpleNamespace(id=987654321098765432)
        self.user = FakeMember(123456789012345678, admin)
        self.channel = types.SimpleNamespace(id=444)
        self.response = FakeResponse(self.out)
        self.followup = FakeFollowup(self.out)


class FakeTree:
    def __init__(self):
        self.commands = {}
        self.sync_count = 0

    def command(self, *, name, description, guild):
        assert guild.id == 987654321098765432

        def deco(func):
            assert getattr(func, '_default_permissions_value', None) == 0
            assert name not in self.commands
            self.commands[name] = func
            return func
        return deco

    async def sync(self, *, guild):
        assert guild.id == 987654321098765432
        self.sync_count += 1
        return list(self.commands)


class FakeService:
    def __init__(self):
        self.calls = []

    async def execute(self, ctx, *args):
        self.calls.append(('execute', *args))
        assert ctx.message.reference is None
        await ctx.send('✓ Done')

    async def role(self, ctx, args):
        self.calls.append(('role', args))
        await ctx.send('✓ Done')

    async def toggle_roles(self, ctx, args):
        self.calls.append(('toggle_roles', args))
        await ctx.send('✓ Done')

    async def purge(self, ctx, amount):
        self.calls.append(('purge', amount))
        await ctx.send('✓ Done')

    async def lockdown(self, ctx, action):
        self.calls.append(('lockdown', action))
        await ctx.send('✓ Done')


def load_slash(monkeypatch):
    discord = types.ModuleType('discord')
    discord.Member = FakeMember
    discord.Role = FakeRole
    discord.User = FakeMember
    discord.Interaction = FakeInteraction
    discord.Object = lambda *, id: types.SimpleNamespace(id=id)
    discord.AllowedMentions = types.SimpleNamespace(none=lambda: 'none')
    discord.HTTPException = type('HTTPException', (Exception,), {})
    discord.Forbidden = type('Forbidden', (Exception,), {})
    discord.abc = types.SimpleNamespace(User=FakeMember)
    app = types.ModuleType('discord.app_commands')

    def default_permissions(**perms):
        # discord.py serializes Permissions(**{}) as the zero bitset.
        assert perms == {}
        def deco(func):
            func._default_permissions_value = 0
            return func
        return deco

    app.default_permissions = default_permissions
    app.Range = type('Range', (), {'__class_getitem__': classmethod(lambda cls, item: int)})
    discord.app_commands = app
    monkeypatch.setitem(sys.modules, 'discord', discord)
    monkeypatch.setitem(sys.modules, 'discord.app_commands', app)

    for name, key, function in (
        ('announcements', 'can_compose', lambda member, roles: member.guild_permissions.administrator),
        ('community', 'authorized', lambda member, action: member.guild_permissions.administrator),
        ('moderation', 'author_allowed', lambda member, action, roles: member.guild_permissions.administrator),
        ('quarantine', 'staff_can_quarantine', lambda member, roles: member.guild_permissions.administrator),
    ):
        fake = types.ModuleType(name)
        setattr(fake, key, function)
        monkeypatch.setitem(sys.modules, name, fake)
    import config
    monkeypatch.setattr(config, 'get_settings', lambda: types.SimpleNamespace(guild_id=987654321098765432))
    monkeypatch.setattr(config, 'get_staff_roles', lambda: {})

    spec = importlib.util.spec_from_file_location('slash_commands_isolated_test', ROOT / 'slash_commands.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_slash_routes_are_guild_only_closed_by_default_and_no_godseyes(monkeypatch):
    module = load_slash(monkeypatch)
    tree = FakeTree()
    bot = types.SimpleNamespace(tree=tree)
    services = [FakeService() for _ in range(4)]
    count = module.register_commands(bot, *services)
    assert count == 13
    assert set(tree.commands) == {
        'kick', 'ban', 'unban', 'mute', 'unmute', 'quarantine',
        'unquarantine', 'purge', 'lock', 'unlock', 'role', 'toggle-roles', 'embed'
    }
    assert all(getattr(fn, '_default_permissions_value', None) == 0 for fn in tree.commands.values())


@pytest.mark.asyncio
async def test_slash_reuses_mute_service_and_acks_publicly(monkeypatch):
    module = load_slash(monkeypatch)
    tree = FakeTree()
    services = [FakeService() for _ in range(4)]
    module.register_commands(types.SimpleNamespace(tree=tree), *services)
    i = FakeInteraction()
    await tree.commands['mute'](i, FakeMember(222222222222222222), '10s', 'Abuse')
    assert i.out[0] == ('defer', {'thinking': True, 'ephemeral': False})
    assert services[0].calls == [('execute', 'mute', '<@222222222222222222> 10s Abuse')]
    assert i.out[-1][:2] == ('followup', '✓ Done')
    assert i.out[-1][2]['allowed_mentions'] == 'none'


@pytest.mark.asyncio
async def test_slash_blocks_unauthorized_even_with_visible_command(monkeypatch):
    module = load_slash(monkeypatch)
    tree = FakeTree()
    services = [FakeService() for _ in range(4)]
    module.register_commands(types.SimpleNamespace(tree=tree), *services)
    i = FakeInteraction(admin=False)
    await tree.commands['kick'](i, FakeMember(222222222222222222))
    assert i.out[0][0] == 'response'
    assert 'Insufficient permissions' in i.out[0][1]
    assert not services[0].calls


@pytest.mark.asyncio
async def test_toggle_5_roles_and_rejects_duplicate_before_changes(monkeypatch):
    module = load_slash(monkeypatch)
    tree = FakeTree()
    services = [FakeService() for _ in range(4)]
    module.register_commands(types.SimpleNamespace(tree=tree), *services)
    i = FakeInteraction()
    member = FakeMember(222222222222222222)
    roles = [FakeRole(300000000000000001 + x) for x in range(5)]
    await tree.commands['toggle-roles'](i, member, *roles)
    assert services[3].calls == [('toggle_roles',
        '<@222222222222222222> ' + ' '.join(f'<@&{r.id}>' for r in roles))]
    bad = FakeInteraction()
    await tree.commands['toggle-roles'](bad, member, roles[0], roles[0])
    assert 'Duplicate role' in bad.out[0][1]
    assert len(services[3].calls) == 1


@pytest.mark.asyncio
async def test_announcement_builder_inherits_legacy_service(monkeypatch):
    module = load_slash(monkeypatch)
    tree = FakeTree()
    services = [FakeService() for _ in range(4)]
    module.register_commands(types.SimpleNamespace(tree=tree), *services)
    i = FakeInteraction()
    await tree.commands['embed'](i)
    assert services[1].calls == [('execute', '')]
    assert i.out[0][0] == 'defer'


@pytest.mark.asyncio
async def test_sync_runs_for_target_guild_without_global_command_sync(monkeypatch):
    module = load_slash(monkeypatch)
    tree = FakeTree()
    await module.sync_guild(types.SimpleNamespace(tree=tree))
    assert tree.sync_count == 1


def test_non_admin_staff_role_can_pass_saved_permission_gate(monkeypatch):
    module = load_slash(monkeypatch)
    i = FakeInteraction(admin=False)
    i.user.allowed_actions = {"mute"}
    monkeypatch.setattr(module, "author_allowed",
                        lambda member, action, roles: action in member.allowed_actions)
    assert module.can_invoke(i, "mute") is True
    assert module.can_invoke(i, "ban") is False


def test_prefix_commands_and_no_godseyes_slash_are_retained():
    main = (ROOT / 'main.py').read_text()
    assert 'await bot.process_commands(message)' in main
    assert 'register_godseyes(bot, audit)' in main
    assert 'register_slash_commands(bot, moderation, announcements, quarantine, community)' in main
    assert '@bot.event\n    async def setup_hook()' in main
    assert 'await sync_guild(bot)' in main
    slash = (ROOT / 'slash_commands.py').read_text()
    assert "name='godseyes'" not in slash
