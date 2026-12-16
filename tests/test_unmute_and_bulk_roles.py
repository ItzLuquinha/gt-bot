"""Safety and persistence checks that run without Discord or a live token."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as S

import pytest

import config
from parsing import parse_action, InputError


ROOT = Path(__file__).resolve().parents[1]
USER = '123456789012345678'
R1 = '234567890123456789'
R2 = '345678901234567890'


def test_unmute_uses_mute_permission_and_has_no_duration(tmp_path):
    db = tmp_path / 'existing.sqlite3'
    config.initialize(db)
    role = config.StaffRole(123, False, False, True, can_role=True)
    assert role.permits('mute')
    assert role.permits('unmute')
    parsed = parse_action('unmute', f'<@{USER}> Appeals accepted')
    assert parsed.target_id == int(USER)
    assert parsed.reason == 'Appeals accepted'
    assert parsed.duration_seconds is None
    assert parsed.duration_display is None
    config.record_action('unmute', 4, 10, int(USER), 'Appeals accepted', db_path=db)
    with config.connect(db) as conn:
        row = conn.execute('SELECT * FROM moderation_unmute_history').fetchone()
        assert row['target_id'] == int(USER)
        assert row['reason'] == 'Appeals accepted'
        assert conn.execute('SELECT COUNT(*) FROM moderation_history').fetchone()[0] == 0
    # Repeated migrations do not drop the previous audit row.
    config.initialize(db)
    with config.connect(db) as conn:
        assert conn.execute('SELECT COUNT(*) FROM moderation_unmute_history').fetchone()[0] == 1


def test_unmute_requires_target():
    with pytest.raises(InputError):
        parse_action('unmute', '')


def test_bulk_role_parsing_and_role_hierarchy_rejections():
    # Exercise community helper with a tiny Discord shim, even in CI where
    # discord.py is absent. This subprocess keeps the shim isolated.
    code = r'''
import sys, types
from types import SimpleNamespace as S
D=types.ModuleType('discord'); E=types.ModuleType('discord.ext'); C=types.ModuleType('discord.ext.commands')
E.commands=C; sys.modules.update({'discord':D,'discord.ext':E,'discord.ext.commands':C})
import community

class Role:
    def __init__(self,ident,position,administrator=False,managed=False,default=False):
        self.id=ident; self.position=position; self.permissions=S(administrator=administrator)
        self.managed=managed; self.default=default
    def __ge__(self,other): return (self.position,self.id)>=(other.position,other.id)
    def __le__(self,other): return (self.position,self.id)<=(other.position,other.id)
    def is_default(self): return self.default

owner=99
actor=S(id=10,top_role=Role(10,60))
bot=S(id=20,top_role=Role(20,100),guild_permissions=S(manage_roles=True))
member=S(id=30,top_role=Role(30,15),bot=False)
guild=S(owner_id=owner)
allowed=Role(40,20)
assert community.role_change_failure(guild,actor,bot,member,[allowed]) is None
assert 'equal or higher' in community.role_change_failure(guild,actor,bot,S(id=32,top_role=Role(32,60),bot=False),[allowed])
assert 'equal to or above' in community.role_change_failure(guild,actor,bot,member,[Role(55,60)])
assert 'higher bot role' in community.role_change_failure(guild,actor,bot,member,[Role(56,100)])
assert 'Protected' in community.role_change_failure(guild,actor,bot,member,[Role(57,10,administrator=True)])
assert 'own' in community.role_change_failure(guild,actor,bot,S(id=10,top_role=Role(10,60),bot=False),[allowed])
assert 'equal or higher' in community.role_change_failure(guild,actor,bot,S(id=33,top_role=Role(33,80),bot=False),[allowed])
assert 'No such' not in str(community.parse_bulk_roles('123456789012345678 +<@&234567890123456789> -345678901234567890'))
uid, ops = community.parse_bulk_roles('123456789012345678 +<@&234567890123456789> -345678901234567890')
assert uid==123456789012345678 and ops==[(234567890123456789,'+'),(345678901234567890,'-')]
assert community.parse_bulk_roles('123456789012345678 <@&234567890123456789>')[1][0][1]=='toggle'
for value in ['123456789012345678 234567890123456789 234567890123456789',
              '123456789012345678 <@&234567890123456789> garbage']:
    try: community.parse_bulk_roles(value)
    except ValueError: pass
    else: raise AssertionError('invalid role operations accepted')
print('PASS: role hierarchy and batch parsing')
'''
    result = subprocess.run([sys.executable,'-c',code],cwd=ROOT,capture_output=True,text=True,timeout=15)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
