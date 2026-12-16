"""The Pure Run gameplay engine — no Discord dependency, persistent and testable.

All balance numbers are data/config constants. Each write is serialized using SQLite
BEGIN IMMEDIATE to stop double clicks, duplicate rewards and conflicting battles.
"""
from __future__ import annotations
from datetime import datetime
from zoneinfo import ZoneInfo
import json
from contextlib import contextmanager
import math
import random
import secrets
import sqlite3
import time

import config
import pure_run_data as d

class GameError(ValueError): pass

class Engine:
    def __init__(self,rng=None,clock=None):
        self.rng=rng or random.SystemRandom()
        self.clock=clock or time.time

    @contextmanager
    def _open(self):
        conn=config.connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _player(self,c,g,u):
        p=d.player(c,g,u)
        if not p: raise GameError('Create a character first.')
        return p

    def create(self,g:int,u:int,cl:str):
        if cl not in d.CLASSES: raise GameError('Invalid class.')
        with self._open() as c:
            if d.player(c,g,u): raise GameError('Character already exists.')
            c.execute('INSERT INTO run_players(guild_id,user_id,class_name,created_at) VALUES(?,?,?,?)',
                      (g,u,cl,self.clock()))
        return cl

    def get_profile(self,g,u):
        with config.connect() as c:
            p=d.player(c,g,u)
            if not p: return None
            hp,atk,defense=d.equipment_stats(c,g,u)
            count=d.ensure_counter(c,g,u,d.today(self.clock()))
            eq=[dict(x) for x in d.list_items(c,g,u) if x['equipped']]
            return {'guild':g,'user':u,'class':p['class_name'],'level':p['level'],'xp':p['xp'],
                    'next_xp':d.xp_needed(p['level']),'crystals':p['crystals'],
                    'hp':hp,'atk':atk,'def':defense,
                    'adventures':count['adventures'],'pvp':count['pvp'],'flag_battles':count['flag_battles'],
                    'equipped':eq}

    def inventory(self,g,u):
        with config.connect() as c:
            self._player(c,g,u)
            return [dict(x) for x in d.list_items(c,g,u)]

    def equip(self,g,u,item_id:int):
        with self._open() as c:
            self._player(c,g,u)
            self._assert_mutable(c,g,u)
            it=c.execute('SELECT * FROM run_items WHERE guild_id=? AND owner_id=? AND id=?',(g,u,item_id)).fetchone()
            if not it:raise GameError('Item not found.')
            if it['location']=='overflow':raise GameError('Claim overflow items before equipping.')
            if it['equipped']:
                c.execute('UPDATE run_items SET equipped=0 WHERE id=?',(item_id,))
                return 'Unequipped '+it['name']+'.'
            if it['category']=='Potion':
                active=c.execute('SELECT COUNT(*) FROM run_items WHERE guild_id=? AND owner_id=? AND category=\'Potion\' AND equipped=1',(g,u)).fetchone()[0]
                if active>=2:raise GameError('Only two potions can be prepared at once.')
            else:
                c.execute('UPDATE run_items SET equipped=0 WHERE guild_id=? AND owner_id=? AND category=?',
                          (g,u,it['category']))
            c.execute('UPDATE run_items SET equipped=1 WHERE id=?',(item_id,))
        return 'Equipped '+it['name']+'.'

    def dismantle(self,g,u,item_id:int):
        with self._open() as c:
            self._player(c,g,u)
            self._assert_mutable(c,g,u)
            row=c.execute('SELECT * FROM run_items WHERE id=? AND guild_id=? AND owner_id=?',(item_id,g,u)).fetchone()
            if not row:raise GameError('Item not found.')
            yield_cr=d.CRYSTALS[row['rarity']]
            c.execute('DELETE FROM run_items WHERE id=?',(item_id,))
            c.execute('UPDATE run_players SET crystals=crystals+? WHERE guild_id=? AND user_id=?',(yield_cr,g,u))
        return row['name'],yield_cr

    def forge(self,g,u,category:str,tier:int):
        if category not in d.CATEGORIES or tier not in range(1,5):raise GameError('Invalid forging choice.')
        with self._open() as c:
            p=self._player(c,g,u)
            self._assert_mutable(c,g,u)
            if p['level']<d.FORGE_LEVELS[tier-1]:raise GameError(f'Tier {tier} unlocks at level {d.FORGE_LEVELS[tier-1]}.')
            cost=d.FORGE_COSTS[tier-1]
            if p['crystals']<cost:raise GameError(f'Need {cost} crystals.')
            rarity=d.rarity_roll(self.rng,d.FORGE_PROBABILITIES[tier-1])
            item=d.roll_item(self.rng,category,rarity)
            c.execute('UPDATE run_players SET crystals=crystals-? WHERE guild_id=? AND user_id=?',(cost,g,u))
            location=d.add_item(c,g,u,*item)
        return {'item':item,'rarity':rarity,'cost':cost,'location':location}

    def claim_overflow(self,g,u,item_id):
        with self._open() as c:
            self._player(c,g,u)
            self._assert_mutable(c,g,u)
            count=c.execute("SELECT COUNT(*) FROM run_items WHERE guild_id=? AND owner_id=? AND location='bag'",(g,u)).fetchone()[0]
            if count>=d.MAX_INVENTORY:raise GameError('Inventory full (30/30).')
            changed=c.execute("UPDATE run_items SET location='bag' WHERE id=? AND guild_id=? AND owner_id=? AND location='overflow'",(item_id,g,u))
            if changed.rowcount!=1:raise GameError('Overflow item not found.')
        return 'Item claimed.'

    def _assert_mutable(self,c,g,u):
        if self._active(c,g,u):
            raise GameError('You cannot change equipment or trade during an active battle or invitation.')
        active_trade=c.execute("SELECT 1 FROM run_trades WHERE guild_id=? AND state='pending' AND expires_at>? AND (proposer=? OR partner=?)",
                               (g,self.clock(),u,u)).fetchone()
        if active_trade:
            raise GameError('Finish or cancel your pending trade first.')
        held=c.execute("SELECT 1 FROM run_events WHERE guild_id=? AND kind='flag' AND state='active' AND holder_id=? AND ends_at>?",
                       (g,u,self.clock())).fetchone()
        if held:raise GameError('The flag holder cannot move or dismantle items during the event.')

    def _active(self,c,g,u):
        return c.execute('''SELECT * FROM run_battles WHERE guild_id=? AND state IN ('running','invite')
          AND (player_a=? OR player_b=?) ORDER BY id DESC LIMIT 1''',(g,u,u)).fetchone()

    def adventure(self,g,u,channel_id=None):
        ts=self.clock();day=d.today(ts)
        with self._open() as c:
            p=self._player(c,g,u)
            if self._active(c,g,u):raise GameError('Finish your current battle or invitation first.')
            counter=d.ensure_counter(c,g,u,day)
            if counter['adventures']>=5:raise GameError('Daily limit reached (5/5).')
            boss=self.rng.random()<.10
            name,bhp,batk,bdef,sprite=self.rng.choice(d.MINIBOSSES if boss else d.MOBS)
            lvl=max(1,p['level']);hp,atk,defense=d.equipment_stats(c,g,u)
            # Equipment contributes most power, while adversaries scale to progression.
            trait=None
            if not boss:
                trait,bonus_hp,bonus_atk,bonus_def=d.MOB_TRAITS[name]
                bhp+=bonus_hp;batk+=bonus_atk;bdef+=bonus_def
            bhp=int(bhp+8+(lvl-1)*10.0)
            batk=int(batk+(17 if boss else 14)+(lvl-1)*1.9)
            bdef=int(bdef+(lvl-1)*.55)
            if lvl<=3 and not boss:
                # A fresh, unarmed character can rebuild through adventures.
                batk=max(2,batk-6)
                bhp=max(20,bhp-7)
            c.execute('UPDATE run_counters SET adventures=adventures+1 WHERE guild_id=? AND user_id=? AND day=?',
                      (g,u,day))
            meta=json.dumps({'boss':boss,'level':lvl,'enemy':name,'trait':trait,'class_a':p['class_name']})
            row=c.execute('''INSERT INTO run_battles(guild_id,mode,player_a,enemy,enemy_sprite,
               hp_a,hp_b,max_hp_a,max_hp_b,atk_a,atk_b,def_a,def_b,next_tick,started_at,state,channel_id,extra)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
               (g,'adventure',u,name,sprite,hp,bhp,hp,bhp,atk,batk,defense,bdef,ts+3,ts,'running',channel_id,meta))
            battle_id=row.lastrowid
        return battle_id

    def challenge(self,g,challenger,opponent,channel_id):
        if challenger==opponent:raise GameError('You cannot challenge yourself.')
        ts=self.clock();day=d.today(ts);low,high=sorted((challenger,opponent))
        with self._open() as c:
            pa=self._player(c,g,challenger);pb=self._player(c,g,opponent)
            if self._active(c,g,challenger) or self._active(c,g,opponent):
                raise GameError('One player is already in a battle or invitation.')
            ca=d.ensure_counter(c,g,challenger,day);cb=d.ensure_counter(c,g,opponent,day)
            if ca['pvp']>=2 or cb['pvp']>=2:raise GameError('Daily PvP limit reached (2).')
            hist=c.execute('SELECT last_at FROM run_pvp_history WHERE guild_id=? AND player_low=? AND player_high=?',
                           (g,low,high)).fetchone()
            if hist and ts-hist['last_at']<86400:raise GameError('You can only battle this opponent once every 24 hours.')
            a=d.equipment_stats(c,g,challenger);b=d.equipment_stats(c,g,opponent)
            meta=json.dumps({'level_a':pa['level'],'level_b':pb['level'],
                             'class_a':pa['class_name'],'class_b':pb['class_name']})
            new=c.execute('''INSERT INTO run_battles
              (guild_id,mode,player_a,player_b,hp_a,hp_b,max_hp_a,max_hp_b,
               atk_a,atk_b,def_a,def_b,next_tick,started_at,state,channel_id,extra)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
               (g,'pvp',challenger,opponent,a[0],b[0],a[0],b[0],a[1],b[1],a[2],b[2],ts+300,ts,'invite',channel_id,meta))
        return new.lastrowid

    def respond_challenge(self,g,battle_id,respondent,accept:bool):
        ts=self.clock()
        with self._open() as c:
            b=c.execute('SELECT * FROM run_battles WHERE guild_id=? AND id=?',(g,battle_id)).fetchone()
            if not b or b['state']!='invite':raise GameError('Invitation no longer available.')
            if respondent!=b['player_b']:raise GameError('Only the challenged player can respond.')
            if ts>b['next_tick']:
                c.execute("UPDATE run_battles SET state='declined',report='Invitation expired.' WHERE id=?",(battle_id,))
                raise GameError('Invitation expired.')
            if not accept:
                c.execute("UPDATE run_battles SET state='declined',report='Challenge declined.' WHERE id=?",(battle_id,))
                return 'declined'
            day=d.today(ts)
            for uid in (b['player_a'],b['player_b']):
                counter=d.ensure_counter(c,g,uid,day)
                if counter['pvp']>=2:raise GameError('Daily PvP limit reached.')
                if c.execute("SELECT 1 FROM run_battles WHERE guild_id=? AND state='running' AND (player_a=? OR player_b=?)",(g,uid,uid)).fetchone():
                    raise GameError('One participant is already fighting.')
            low,high=sorted((b['player_a'],b['player_b']))
            last=c.execute('SELECT last_at FROM run_pvp_history WHERE guild_id=? AND player_low=? AND player_high=?',(g,low,high)).fetchone()
            if last and ts-last['last_at']<86400:raise GameError('Repeat opponent cooldown active.')
            for uid in (b['player_a'],b['player_b']):
                c.execute('UPDATE run_counters SET pvp=pvp+1 WHERE guild_id=? AND user_id=? AND day=?',(g,uid,day))
            c.execute('INSERT INTO run_pvp_history VALUES(?,?,?,?) ON CONFLICT(guild_id,player_low,player_high) DO UPDATE SET last_at=excluded.last_at',
                      (g,low,high,ts))
            c.execute("UPDATE run_battles SET state='running',next_tick=? WHERE id=?",(ts+3,battle_id))
        return 'accepted'

    def battle(self,battle_id):
        with config.connect() as c:
            b=c.execute('SELECT * FROM run_battles WHERE id=?',(battle_id,)).fetchone()
            return dict(b) if b else None

    def attach_battle_message(self,battle_id,channel_id,message_id):
        with config.connect() as c:
            c.execute('UPDATE run_battles SET channel_id=?,message_id=? WHERE id=?',(channel_id,message_id,battle_id))

    def _damage(self,attack,defense,magic=False,special=False):
        # Flat defense coefficient avoids zero damage at later levels.
        blocked=defense*(.38 if magic else .68)
        base=max(3,attack-blocked)
        return max(1,int(round(base*self.rng.uniform(.85,1.15)*(1.48 if special else 1))))

    def _potion(self,c,b,side='a'):
        """Use a prepared potion below 40%, max 2 per combatant."""
        if side=='b' and b['mode']=='adventure':return 0,None
        hp_key='hp_'+side;max_key='max_hp_'+side
        owner=b['player_a'] if side=='a' else b['player_b']
        if not owner or b[hp_key]>=b[max_key]*.4:return 0,None
        extra=json.loads(b['extra'] or '{}')
        taken=b['potions'] if side=='a' else int(extra.get('potions_b',0))
        if taken>=2:return 0,None
        it=c.execute("SELECT * FROM run_items WHERE guild_id=? AND owner_id=? AND category='Potion' AND equipped=1 ORDER BY id LIMIT 1",
                     (b['guild_id'],owner)).fetchone()
        if it is None:return 0,None
        healed=min(it['hp'],b[max_key]-b[hp_key])
        c.execute('DELETE FROM run_items WHERE id=?',(it['id'],))
        if side=='a':b['potions']+=1
        else:
            extra['potions_b']=taken+1
            b['extra']=json.dumps(extra)
        return healed,it['name']

    def _finish(self,c,b,winner_id):
        """Called inside an open write transaction. One-way state transition."""
        if b['state']!='running':return ''
        mode=b['mode'];g=b['guild_id'];a=b['player_a'];opponent=b['player_b']
        extra=json.loads(b['extra'] or '{}')
        lines=[]
        if mode=='adventure':
            if winner_id==a:
                level=int(extra.get('level',1));xp=160+25*level+(150 if extra.get('boss') else 0)
                ups=d.gain_xp(c,g,a,xp)
                lines.append(f'VICTORY — +{xp} XP'+(f' • +{ups} level(s)' if ups else ''))
                if extra.get('boss') or self.rng.random()<.6:
                    rarity=d.rarity_roll(self.rng,(0,70,24,6) if extra.get('boss') else d.DROP_PROBABILITIES)
                    item=d.roll_item(self.rng,self.rng.choice(('Weapon','Armor','Accessory','Potion')),rarity)
                    loc=d.add_item(c,g,a,*item)
                    lines.append(f'Loot: {rarity} {item[0]} → {loc}')
                else: lines.append('No equipment dropped.')
            else:lines.append('DEFEAT — adventure attempt spent; no items lost.')
        elif mode=='pvp':
            loser=opponent if winner_id==a else a
            loot=d.distribute_pvp_loot(c,g,loser,winner_id,self.rng)
            lines.append(f'**DEFEAT — <@{loser}> lost every carried and equipped item.**')
            lines.append(f'Winner <@{winner_id}> received {loot["transferred"]} item(s) '
                         f'({loot["percent"]}% roll); {loot["converted"]} overflow items converted to crystals.')
            lines.append(f'Items permanently forfeited: {loot["lost"]}.')
        elif mode=='flag':
            loser=opponent if winner_id==a else a
            lost=d.take_all_items(c,g,loser)
            lines.append(f'**FLAG DEFEAT — <@{loser}> lost all {len(lost)} items.**')
            lines.append(f'New flag holder: <@{winner_id}>. All lost items destroyed.')
            key=extra['date_key']
            c.execute('UPDATE run_events SET holder_id=? WHERE guild_id=? AND kind=\'flag\' AND date_key=?',
                      (winner_id,g,key))
        report='\n'.join(lines)
        c.execute("UPDATE run_battles SET state='done',winner=?,report=? WHERE id=? AND state='running'",
                  (winner_id,report,b['id']))
        return report

    def tick_battles(self,max_per_battle=90):
        """Advance actions at strict 3-second virtual intervals; safe across restarts."""
        ts=self.clock();updates=[]
        with self._open() as c:
            c.execute("UPDATE run_battles SET state='declined',report='Invitation expired.' WHERE state='invite' AND next_tick<?",(ts,))
            battles=c.execute('SELECT * FROM run_battles WHERE state=\'running\' AND next_tick<=? ORDER BY id',(ts,)).fetchall()
            for start in battles:
                b=dict(start);last=''
                for _ in range(max_per_battle):
                    if b['next_tick']>ts or b['state']!='running':break
                    a_turn=b['turn']%2==0
                    if a_turn:
                        healed,potion=self._potion(c,b,'a')
                        if healed:
                            b['hp_a']=min(b['max_hp_a'],b['hp_a']+healed)
                        extra=json.loads(b['extra'] or '{}')
                        dmg=self._damage(b['atk_a'],b['def_b'],magic=(extra.get('class_a')=='Mage'))
                        b['hp_b']=max(0,b['hp_b']-dmg)
                        last=f'Player hit for {dmg}.'+(f' Used {potion} (+{healed} HP).' if potion else '')
                        winner=b['player_a'] if b['hp_b']<=0 else None
                    else:
                        extra=json.loads(b['extra'] or '{}')
                        healed,potion=self._potion(c,b,'b')
                        if healed:b['hp_b']=min(b['max_hp_b'],b['hp_b']+healed)
                        special=b['mode']=='adventure' and extra.get('boss') and b['turn']%8==7
                        ability=d.MINIBOSS_MOVES.get(b['enemy']) if special else None
                        dmg=self._damage(b['atk_b'],b['def_a'],
                                         magic=(extra.get('class_b')=='Mage' or bool(ability and ability[2])),
                                         special=False)
                        if ability:dmg=max(1,round(dmg*ability[1]))
                        b['hp_a']=max(0,b['hp_a']-dmg)
                        last=f'Enemy struck for {dmg}.'+(f' {ability[0]}!' if ability else '')
                        if potion:last+=f' Used {potion} (+{healed} HP).'
                        winner=(b['player_b'] if b['mode']!='adventure' else -1) if b['hp_a']<=0 else None
                    b['turn']+=1;b['next_tick']+=3
                    if winner is not None:
                        # Persist last turn before finish and read updated row.
                        c.execute('''UPDATE run_battles SET hp_a=?,hp_b=?,potions=?,turn=?,next_tick=?,extra=? WHERE id=?''',
                                  (b['hp_a'],b['hp_b'],b['potions'],b['turn'],b['next_tick'],b['extra'],b['id']))
                        updated=c.execute('SELECT * FROM run_battles WHERE id=?',(b['id'],)).fetchone()
                        report=self._finish(c,updated,winner)
                        b['state']='done';b['report']=report;b['winner']=winner
                        last+=' '+report
                        break
                c.execute('''UPDATE run_battles SET hp_a=?,hp_b=?,potions=?,turn=?,next_tick=?,extra=? WHERE id=?''',
                          (b['hp_a'],b['hp_b'],b['potions'],b['turn'],b['next_tick'],b['extra'],b['id']))
                updates.append({'id':b['id'],'mode':b['mode'],'guild_id':b['guild_id'],
                                'channel_id':b['channel_id'],'message_id':b['message_id'],
                                'hp_a':b['hp_a'],'hp_b':b['hp_b'],'max_hp_a':b['max_hp_a'],
                                'max_hp_b':b['max_hp_b'],'turn':b['turn'],'state':b['state'],
                                'report':b['report'],'last':last,'winner':b['winner'],
                                'player_a':b['player_a'],'player_b':b['player_b'],'enemy':b['enemy']})
        return updates

    def prune(self,keep_days:int=30):
        """Bound historical RPG tables on small free-host disks; never purge items or players."""
        ts=self.clock()
        with self._open() as c:
            c.execute("DELETE FROM run_battles WHERE state IN ('done','declined') AND started_at<?",(ts-keep_days*86400,))
            c.execute("DELETE FROM run_trades WHERE (state!='pending' OR expires_at<?) AND created_at<?",
                      (ts,ts-keep_days*86400))
            c.execute('DELETE FROM run_pvp_history WHERE last_at<?',(ts-86400*3,))
            # Keep current daily counters, including the previous day for DST edges.
            old_day=d.today(ts-45*86400)
            c.execute('DELETE FROM run_counters WHERE day<?',(old_day,))
            old_key=d.today(ts-60*86400)
            c.execute('DELETE FROM run_raid_members WHERE date_key<?',(old_key,))
            c.execute('DELETE FROM run_flag_queue WHERE date_key<?',(d.today(ts-2*86400),))
            c.execute("DELETE FROM run_events WHERE date_key<? AND state!='active'",(old_key,))

    # ---- Voluntary, mutually confirmed one-for-one trades ----
    def offer_trade(self,g,proposer,partner,offered_item):
        if proposer==partner:raise GameError('Cannot trade with yourself.')
        with self._open() as c:
            self._player(c,g,proposer);self._player(c,g,partner)
            self._assert_mutable(c,g,proposer)
            self._assert_mutable(c,g,partner)
            it=c.execute("SELECT id FROM run_items WHERE id=? AND guild_id=? AND owner_id=? AND location='bag'",(offered_item,g,proposer)).fetchone()
            if not it:raise GameError('You do not own that item.')
            active=c.execute("SELECT id FROM run_trades WHERE guild_id=? AND state='pending' AND (proposer IN (?,?) OR partner IN (?,?)) AND expires_at>?",
                             (g,proposer,partner,proposer,partner,self.clock())).fetchone()
            if active:raise GameError('Finish the existing trade first.')
            row=c.execute('''INSERT INTO run_trades(guild_id,proposer,partner,offered_item,state,expires_at,created_at)
                VALUES(?,?,?,?,?,?,?)''',(g,proposer,partner,offered_item,'pending',self.clock()+300,self.clock()))
        return row.lastrowid

    def trade(self,g,trade_id):
        with config.connect() as c:
            row=c.execute('SELECT * FROM run_trades WHERE guild_id=? AND id=?',(g,trade_id)).fetchone()
            return dict(row) if row else None

    def respond_trade(self,g,trade_id,user,action:str,item_id=None):
        with self._open() as c:
            r=c.execute('SELECT * FROM run_trades WHERE guild_id=? AND id=?',(g,trade_id)).fetchone()
            if not r or r['state']!='pending' or r['expires_at']<self.clock():
                raise GameError('Trade expired or unavailable.')
            if user not in (r['proposer'],r['partner']):raise GameError('Not your trade.')
            if action=='cancel':
                c.execute("UPDATE run_trades SET state='canceled' WHERE id=?",(trade_id,))
                return 'canceled'
            for participant in (r['proposer'],r['partner']):
                if self._active(c,g,participant):
                    raise GameError('Trading is disabled while either member is in a battle.')
                holding=c.execute("SELECT 1 FROM run_events WHERE guild_id=? AND kind='flag' AND state='active' AND holder_id=? AND ends_at>?",
                                  (g,participant,self.clock())).fetchone()
                if holding:
                    raise GameError('The flag holder cannot trade items until the event ends.')
            if action=='choose':
                if user!=r['partner']:raise GameError('Only the invited member selects an exchange item.')
                owns=c.execute("SELECT 1 FROM run_items WHERE id=? AND guild_id=? AND owner_id=? AND location='bag'",(item_id,g,user)).fetchone()
                if not owns:raise GameError('Item not owned.')
                c.execute('UPDATE run_trades SET requested_item=?,accepted_proposer=0,accepted_partner=0 WHERE id=?',(item_id,trade_id))
                return 'selected'
            if action!='confirm':raise GameError('Invalid trade action.')
            if r['requested_item'] is None:raise GameError('The other member must choose an item first.')
            field='accepted_proposer' if user==r['proposer'] else 'accepted_partner'
            c.execute(f'UPDATE run_trades SET {field}=1 WHERE id=?',(trade_id,))
            row=c.execute('SELECT * FROM run_trades WHERE id=?',(trade_id,)).fetchone()
            if not row['accepted_proposer'] or not row['accepted_partner']:return 'waiting'
            a=c.execute("SELECT * FROM run_items WHERE id=? AND guild_id=? AND owner_id=? AND location='bag'",
                        (row['offered_item'],g,row['proposer'])).fetchone()
            b=c.execute("SELECT * FROM run_items WHERE id=? AND guild_id=? AND owner_id=? AND location='bag'",
                        (row['requested_item'],g,row['partner'])).fetchone()
            if not a or not b:
                c.execute("UPDATE run_trades SET state='canceled' WHERE id=?",(trade_id,))
                return 'canceled'
            c.execute('UPDATE run_items SET owner_id=?,equipped=0 WHERE id=?',(row['partner'],a['id']))
            c.execute('UPDATE run_items SET owner_id=?,equipped=0 WHERE id=?',(row['proposer'],b['id']))
            # Trade only if both can physically hold the swapped items; always one-for-one.
            c.execute("UPDATE run_trades SET state='completed' WHERE id=?",(trade_id,))
        return 'completed'
