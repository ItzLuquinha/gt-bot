"""GT Bot RPG balance, persistence and anti-dupe tests (no Discord dependency)."""
from __future__ import annotations
from datetime import datetime
from zoneinfo import ZoneInfo
import os
import random
import sqlite3

import pytest
import config
import pure_run_data as d
from pure_run_engine import Engine,GameError
from pure_run_events import Events

@pytest.fixture
def setup_game(tmp_path,monkeypatch):
    path=tmp_path/'existing.sqlite3'
    monkeypatch.setenv('GT_BOT_DATABASE_PATH',str(path))
    config.initialize()
    config.save_settings(900,901)
    clock=[1_799_000_000.0]
    e=Engine(random.Random(61),lambda:clock[0])
    e.create(900,10,'Warrior')
    e.create(900,20,'Mage')
    return e,clock


def item(c,user,rarity='Common',category='Weapon'):
    return d.add_item(c,900,user,*d.roll_item(random.Random(user+len(d.list_items(c,900,user))),category,rarity))


def test_migration_and_character(setup_game):
    e,clock=setup_game
    p=e.get_profile(900,10)
    assert p['class']=='Warrior' and p['hp']>p['def'] and p['adventures']==0
    with pytest.raises(GameError,match='already exists'):
        e.create(900,10,'Mage')
    assert config.get_settings().guild_id==900
    assert d.setting()['channel_id'] is None
    d.save_channel(919)
    assert d.setting()['channel_id']==919


def test_adventure_five_daily_and_turn_spacing(setup_game):
    e,clock=setup_game
    bid=e.adventure(900,10)
    assert e.tick_battles()==[]
    clock[0]+=3
    u=e.tick_battles()
    assert len(u)==1 and u[0]['turn']==1
    assert e.battle(bid)['turn']==1
    while e.battle(bid)['state']=='running':
        clock[0]+=3
        e.tick_battles()
    assert e.battle(bid)['state']=='done'
    # Attempts are consumed on start, even when defeated.
    for _ in range(4):
        bid=e.adventure(900,10)
        clock[0]+=300
        e.tick_battles()
    assert e.get_profile(900,10)['adventures']==5
    with pytest.raises(GameError,match='Daily limit'):
        e.adventure(900,10)
    clock[0]+=86400
    assert e.get_profile(900,10)['adventures']==0


def test_crystals_forge_unlocks_and_overflow(setup_game):
    e,clock=setup_game
    with config.connect() as c:
        c.execute('UPDATE run_players SET crystals=200 WHERE user_id=10')
    with pytest.raises(GameError,match='level'):
        e.forge(900,10,'Weapon',2)
    out=e.forge(900,10,'Weapon',1)
    assert out['cost']==20 and out['rarity']=='Common'
    with config.connect() as c:
        for _ in range(29):item(c,10)
        assert len(d.list_items(c,900,10,'bag'))==30
        for _ in range(5):item(c,10)
        assert len(d.list_items(c,900,10,'overflow'))==5
        before=d.player(c,900,10)['crystals']
        assert item(c,10)=='crystals'
        after=d.player(c,900,10)['crystals']
        assert after-before==2


def test_pvp_consent_and_total_forfeit_with_safe_crystals(setup_game):
    e,clock=setup_game
    with config.connect() as c:
        for _ in range(10):item(c,20)
        for _ in range(3):item(c,10)
        c.execute('UPDATE run_players SET crystals=133 WHERE user_id=20')
    bid=e.challenge(900,10,20,919)
    with pytest.raises(GameError,match='Only the challenged'):
        e.respond_challenge(900,bid,10,True)
    assert e.respond_challenge(900,bid,20,True)=='accepted'
    with config.connect() as c:
        # Force a one-hit victory and step just one attack.
        c.execute('UPDATE run_battles SET hp_b=1,atk_a=800 WHERE id=?',(bid,))
    clock[0]+=3
    result=e.tick_battles()
    assert result and result[0]['state']=='done'
    assert e.battle(bid)['winner']==10
    with config.connect() as c:
        assert not d.list_items(c,900,20)
        assert d.player(c,900,20)['crystals']==133
        assert 7<=len(d.list_items(c,900,10))<=8  # 3 old + about 30–50% of 10
    with pytest.raises(GameError,match='once every 24 hours'):
        e.challenge(900,10,20,919)


def test_trade_requires_two_confirmations_atomic(setup_game):
    e,clock=setup_game
    with config.connect() as c:
        item(c,10)
        item(c,20,'Rare','Armor')
        aid=d.list_items(c,900,10)[0]['id'];bid=d.list_items(c,900,20)[0]['id']
    tid=e.offer_trade(900,10,20,aid)
    assert e.respond_trade(900,tid,20,'choose',bid)=='selected'
    assert e.respond_trade(900,tid,20,'confirm')=='waiting'
    with config.connect() as c:
        assert c.execute('SELECT owner_id FROM run_items WHERE id=?',(aid,)).fetchone()[0]==10
    assert e.respond_trade(900,tid,10,'confirm')=='completed'
    with config.connect() as c:
        assert c.execute('SELECT owner_id FROM run_items WHERE id=?',(aid,)).fetchone()[0]==20
        assert c.execute('SELECT owner_id FROM run_items WHERE id=?',(bid,)).fetchone()[0]==10
    with pytest.raises(GameError,match='expired or unavailable'):
        e.respond_trade(900,tid,10,'confirm')


def test_events_new_york_windows_and_flag_one_battle(setup_game):
    e,clock=setup_game
    events=Events(e)
    ny=ZoneInfo('America/New_York')
    clock[0]=datetime(2026,11,17,12,0,tzinfo=ny).timestamp() # Tuesday
    assert events.start_for_today(900)==['flag']
    assert events.claim_flag(900,10).startswith('Flag claimed')
    with pytest.raises(GameError,match='already held'):
        events.claim_flag(900,20)
    fight=events.attack_flag(900,20)
    assert fight['battle_id']
    with pytest.raises(GameError,match='One flag attempt'):
        events.attack_flag(900,20)
    with config.connect() as c:
        c.execute('UPDATE run_battles SET hp_b=1,atk_a=800 WHERE id=?',(fight['battle_id'],))
    clock[0]+=3
    e.tick_battles()
    assert events.status(900,'flag')['holder_id']==20
    with pytest.raises(GameError,match='One flag attempt'):
        events.attack_flag(900,10)
    clock[0]=datetime(2026,11,17,14,1,tzinfo=ny).timestamp()
    once=events.tick(900)
    assert len([x for x in once if x['type']=='flag_winner'])==1
    assert not any(x['type']=='flag_winner' for x in events.tick(900))


def test_cooperative_raid_shared_boss_and_rewards_once(setup_game):
    e,clock=setup_game
    clock[0]=datetime(2026,11,20,9,2,tzinfo=ZoneInfo('America/New_York')).timestamp()
    events=Events(e)
    assert events.start_for_today(900)==['raid']
    events.join_raid(900,10)
    events.join_raid(900,20)
    before=events.status(900,'raid')
    assert len(before['members'])==2 and before['hp']>0
    # Force shared boss to expire from one round of contributions.
    with config.connect() as c:
        c.execute("UPDATE run_events SET hp=1 WHERE guild_id=900 AND kind='raid'")
    clock[0]+=3
    result=events.tick(900)
    assert any(x['type']=='defeated' for x in result)
    assert len([x for x in result if x['type']=='raid_reward'])>=1
    assert not any(x['type']=='raid_reward' for x in events.tick(900))
    with config.connect() as c:
        assert c.execute('SELECT SUM(rewarded) FROM run_raid_members WHERE guild_id=900').fetchone()[0]>=1


def test_potions_auto_consume_at_40_percent_max_two(setup_game):
    e,clock=setup_game
    with config.connect() as c:
        for _ in range(3):
            d.add_item(c,900,10,*d.roll_item(random.Random(19),'Potion','Common'))
        ids=[x['id'] for x in d.list_items(c,900,10)]
        c.executemany('UPDATE run_items SET equipped=1 WHERE id=?',[(ids[0],),(ids[1],)])
    bid=e.adventure(900,10)
    with config.connect() as c:
        c.execute('UPDATE run_battles SET hp_a=1,hp_b=9999,max_hp_b=9999,atk_b=1 WHERE id=?',(bid,))
    clock[0]+=3
    e.tick_battles()
    b=e.battle(bid)
    assert b['potions']==1 and b['hp_a']>1
    clock[0]+=3
    e.tick_battles() # monster does negligible damage
    with config.connect() as c:c.execute('UPDATE run_battles SET hp_a=1 WHERE id=?',(bid,))
    clock[0]+=3
    e.tick_battles()
    assert e.battle(bid)['potions']==2
    with config.connect() as c:
        assert len(d.list_items(c,900,10))==1
    clock[0]+=6
    with config.connect() as c:c.execute('UPDATE run_battles SET hp_a=1 WHERE id=?',(bid,))
    e.tick_battles()
    assert e.battle(bid)['potions']==2


def test_no_evasive_trading_during_pending_pvp(setup_game):
    e,clock=setup_game
    with config.connect() as c:
        item(c,10);item(c,20)
        iid=d.list_items(c,900,10)[0]['id']
    bid=e.challenge(900,10,20,919)
    with pytest.raises(GameError,match='active battle or invitation'):
        e.dismantle(900,10,iid)
    with pytest.raises(GameError,match='active battle or invitation'):
        e.offer_trade(900,10,20,iid)
    with pytest.raises(GameError,match='active battle or invitation'):
        e.equip(900,10,iid)
    assert e.respond_challenge(900,bid,20,False)=='declined'
    assert e.equip(900,10,iid).startswith('Equipped')


def test_no_double_flag_reward_after_bot_restart(setup_game):
    e,clock=setup_game
    ny=ZoneInfo('America/New_York')
    clock[0]=datetime(2026,11,18,12,0,tzinfo=ny).timestamp()
    first=Events(e)
    assert first.claim_flag(900,10).startswith('Flag claimed')
    clock[0]=datetime(2026,11,18,14,0,tzinfo=ny).timestamp()
    rewards=first.tick(900)
    assert sum(x['type']=='flag_winner' for x in rewards)==1
    # New engine/service after process restart; same DB.
    resumed=Events(Engine(random.Random(5),lambda:clock[0]))
    assert all(x['type']!='flag_winner' for x in resumed.tick(900))
