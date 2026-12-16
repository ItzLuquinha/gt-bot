"""Exercise actual GT Bot command authorization without optional discord.py dependency.

A child process isolates the minimal Discord stub from the rest of the test
suite. CI additionally runs test_moderation.py against real discord.py.
"""
from pathlib import Path
import subprocess
import sys


def test_setup_flags_delegate_all_command_families_without_native_permission():
    root = Path(__file__).resolve().parents[1]
    code = r'''
from types import SimpleNamespace as S
import sys, types, tempfile, os
D=types.ModuleType('discord')
E=types.ModuleType('discord.ext')
C=types.ModuleType('discord.ext.commands')
E.commands=C
sys.modules.update({'discord':D,'discord.ext':E,'discord.ext.commands':C})
import config, moderation, quarantine, community
with tempfile.TemporaryDirectory() as t:
    os.environ['GT_BOT_DATABASE_PATH'] = t + '/gt_bot.sqlite3'
    config.initialize()
    config.save_settings(101, 202)
    role_id=345
    config.save_staff_role(config.StaffRole(role_id,True,True,True,True,True,True,True,True))
    roles=config.get_staff_roles()
    member=S(roles=[S(id=role_id,position=20)],
             guild_permissions=S(administrator=False,kick_members=False,
                ban_members=False,moderate_members=False,manage_roles=False,
                manage_messages=False,manage_channels=False))
    for command in ['kick','ban','mute','unban']:
        assert moderation.author_allowed(member, command, roles), command
    for command in ['purge','lock','role']:
        assert community.authorized(member, command), command
    assert quarantine.staff_can_quarantine(member,roles)
    # Revocation must take effect immediately, regardless of Discord's native grants.
    config.save_staff_role(config.StaffRole(role_id,False,False,False,False,False,False,False,False))
    roles=config.get_staff_roles()
    assert not moderation.author_allowed(member,'kick',roles)
    assert not community.authorized(member,'purge')
    assert not quarantine.staff_can_quarantine(member,roles)
    # Higher configured role takes precedence; no unintended union of permissions.
    config.save_staff_role(config.StaffRole(role_id,True,False,False))
    config.save_staff_role(config.StaffRole(678,False,True,False))
    member.roles.append(S(id=678,position=50))
    roles=config.get_staff_roles()
    assert moderation.author_allowed(member,'ban',roles)
    assert not moderation.author_allowed(member,'kick',roles)
    # Administrators retain access even with no configured staff roles.
    admin=S(roles=[],guild_permissions=S(administrator=True))
    assert moderation.author_allowed(admin,'ban',{})
    assert community.authorized(admin,'purge')
    assert quarantine.staff_can_quarantine(admin,{})
print('PASS: delegated staff role commands, live revocations, role priority and admin bypass')
'''
    outcome = subprocess.run([sys.executable, '-c', code], cwd=root,
                             capture_output=True, text=True, timeout=15)
    assert outcome.returncode == 0, outcome.stdout + '\n' + outcome.stderr
    assert 'PASS: delegated staff role commands' in outcome.stdout
