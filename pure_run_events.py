"""The Pure Run scheduled events (America/New_York DST aware).

Raid and flag event state persists in SQLite. Offline periods are reconciled at
startup: event deadlines are honored rather than prolonged by bot restarts.
"""
from __future__ import annotations
import json
import random

import config
import pure_run_data as d
from pure_run_engine import Engine, GameError

class Events:
    def __init__(self,engine:Engine):
        self.engine=engine

    def _event(self,c,g,kind,key):
        return c.execute('SELECT * FROM run_events WHERE guild_id=? AND kind=? AND date_key=?',
                         (g,kind,key)).fetchone()

    def start_for_today(self,g,ts=None):
        ts=self.engine.clock() if ts is None else ts;started=[]
        for kind,predicate in [('raid',d.period_for_raid),('flag',d.period_for_flag)]:
            live,start,end=predicate(ts)
            if not live:continue
            key=start.date().isoformat()
            with self.engine._open() as c:
                if not self._event(c,g,kind,key):
                    c.execute('''INSERT INTO run_events(guild_id,kind,date_key,state,begins_at,ends_at,
                       hp,max_hp,last_tick) VALUES(?,?,?,?,?,?,?,?,?)''',
                       (g,kind,key,'active',start.timestamp(),end.timestamp(),
                        380 if kind=='raid' else 0,380 if kind=='raid' else 0,ts))
                    started.append(kind)
        return started

    def status(self,g,kind,ts=None):
        ts=self.engine.clock() if ts is None else ts
        live,start,end=(d.period_for_raid if kind=='raid' else d.period_for_flag)(ts)
        key=start.date().isoformat()
        with config.connect() as c:
            e=self._event(c,g,kind,key)
            if not e:
                e=c.execute('SELECT * FROM run_events WHERE guild_id=? AND kind=? ORDER BY date_key DESC LIMIT 1',
                            (g,kind)).fetchone()
            if not e:return {'active':False,'message':'Not scheduled right now.'}
            result=dict(e)
            result['active']=bool(live and result['state']=='active')
            result['members']=[]
            if kind=='raid':
                result['members']=[dict(x) for x in c.execute('SELECT * FROM run_raid_members WHERE guild_id=? AND date_key=? ORDER BY damage DESC',
                                                            (g,result['date_key']))]
            return result

    def join_raid(self,g,u):
        ts=self.engine.clock();live,start,end=d.period_for_raid(ts)
        if not live:raise GameError('Raid opens Fridays, 9 AM–12 PM New York time.')
        self.start_for_today(g,ts);key=start.date().isoformat()
        with self.engine._open() as c:
            e=self._event(c,g,'raid',key)
            if not e or e['state']!='active':raise GameError('Weekly raid already finished.')
            self.engine._player(c,g,u)
            prev=c.execute('SELECT * FROM run_raid_members WHERE guild_id=? AND date_key=? AND user_id=?',
                           (g,key,u)).fetchone()
            if prev:
                if not prev['alive']:raise GameError('You were eliminated from this weekly raid.')
                return 'Already participating.'
            if self.engine._active(c,g,u):raise GameError('Finish your current battle first.')
            hp,_,_=d.equipment_stats(c,g,u)
            c.execute('INSERT INTO run_raid_members(guild_id,date_key,user_id,hp) VALUES(?,?,?,?)',
                      (g,key,u,hp))
            people=c.execute('SELECT user_id FROM run_raid_members WHERE guild_id=? AND date_key=?',(g,key)).fetchall()
            avg=c.execute('''SELECT AVG(level) FROM run_players WHERE guild_id=? AND user_id IN
               (SELECT user_id FROM run_raid_members WHERE guild_id=? AND date_key=?)''',(g,g,key)).fetchone()[0] or 1
            new_max=int((380+240*len(people))*(1+max(0,avg-1)*.06))
            # Preserve remaining HP fraction when participation scales upward.
            new_hp=max(1,round(e['hp']/max(1,e['max_hp'])*new_max))
            c.execute('UPDATE run_events SET hp=?,max_hp=? WHERE guild_id=? AND kind=\'raid\' AND date_key=?',
                      (new_hp,new_max,g,key))
        return 'Joined the cooperative raid.'

    def claim_flag(self,g,u):
        ts=self.engine.clock();live,start,end=d.period_for_flag(ts)
        if not live:raise GameError('Flag event runs daily, 12 PM–2 PM New York time.')
        self.start_for_today(g,ts)
        key=start.date().isoformat()
        with self.engine._open() as c:
            self.engine._player(c,g,u)
            self.engine._assert_mutable(c,g,u)
            e=self._event(c,g,'flag',key)
            if not e or e['state']!='active':raise GameError('Flag event is over.')
            if e['holder_id']:raise GameError('Flag is already held. Use Attack Flag.')
            counter=d.ensure_counter(c,g,u,key)
            if counter['flag_claimed'] or counter['flag_battles']:raise GameError('Daily flag attempt already used.')
            c.execute('UPDATE run_counters SET flag_claimed=1 WHERE guild_id=? AND user_id=? AND day=?',(g,u,key))
            c.execute('UPDATE run_events SET holder_id=? WHERE guild_id=? AND kind=\'flag\' AND date_key=?',
                      (u,g,key))
        return 'Flag claimed. Defend it until 2 PM New York time.'

    def attack_flag(self,g,u,channel_id=None):
        ts=self.engine.clock();live,start,end=d.period_for_flag(ts)
        if not live:raise GameError('Flag event runs 12 PM–2 PM New York time.')
        key=start.date().isoformat();self.start_for_today(g,ts)
        with self.engine._open() as c:
            self.engine._player(c,g,u)
            e=self._event(c,g,'flag',key)
            if not e or e['state']!='active' or not e['holder_id']:raise GameError('No flag holder yet.')
            owner=e['holder_id']
            if owner==u:raise GameError('You already hold the flag.')
            holder=self.engine._player(c,g,owner)
            challenger=d.ensure_counter(c,g,u,key)
            defensive=d.ensure_counter(c,g,owner,key)
            if challenger['flag_battles'] or challenger['flag_claimed']:
                raise GameError('One flag attempt per day.')
            if defensive['flag_battles']:
                raise GameError('The current holder has finished their one flag battle today.')
            self.engine._assert_mutable(c,g,u)
            if self.engine._active(c,g,u):raise GameError('Finish your current battle first.')
            active=c.execute("SELECT id FROM run_battles WHERE guild_id=? AND mode='flag' AND state='running'",(g,)).fetchone()
            if active:
                c.execute('INSERT OR IGNORE INTO run_flag_queue VALUES(?,?,?,?)',(g,key,u,ts))
                return {'queued':True}
            if self.engine._active(c,g,owner):raise GameError('Flag holder is currently busy.')
            return self._start_flag_battle(c,g,key,u,owner,ts,channel_id)

    def _start_flag_battle(self,c,g,key,challenger,owner,ts,channel_id):
        a=d.equipment_stats(c,g,challenger);b=d.equipment_stats(c,g,owner)
        pa=self.engine._player(c,g,challenger);pb=self.engine._player(c,g,owner)
        for uid in (challenger,owner):
            d.ensure_counter(c,g,uid,key)
            c.execute('UPDATE run_counters SET flag_battles=flag_battles+1 WHERE guild_id=? AND user_id=? AND day=?',
                      (g,uid,key))
        new=c.execute('''INSERT INTO run_battles
            (guild_id,mode,player_a,player_b,hp_a,hp_b,max_hp_a,max_hp_b,atk_a,atk_b,def_a,def_b,
             next_tick,started_at,state,channel_id,extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (g,'flag',challenger,owner,a[0],b[0],a[0],b[0],a[1],b[1],a[2],b[2],ts+3,ts,'running',channel_id,
             json.dumps({'class_a':pa['class_name'],'class_b':pb['class_name'],'date_key':key})))
        return {'queued':False,'battle_id':new.lastrowid}

    def tick(self,g):
        """Update raid ticks, resolve deadlines and settle rewards exactly once."""
        ts=self.engine.clock();started=self.start_for_today(g,ts)
        updates=[{'type':'started','kind':k} for k in started]
        with self.engine._open() as c:
            rows=c.execute("SELECT * FROM run_events WHERE guild_id=? AND state='active'",(g,)).fetchall()
            for e in rows:
                kind=e['kind'];key=e['date_key']
                if kind=='raid':
                    if ts>=e['ends_at']:
                        c.execute("UPDATE run_events SET state='expired' WHERE guild_id=? AND kind=? AND date_key=?",(g,kind,key))
                        updates.append({'type':'expired','kind':'raid','date_key':key})
                        continue
                    # Process only elapsed 3-second actions; bound catchup to avoid huge stalls.
                    steps=min(120,int(max(0,ts-e['last_tick'])//3))
                    if not steps:continue
                    members=c.execute('SELECT * FROM run_raid_members WHERE guild_id=? AND date_key=? AND alive=1',(g,key)).fetchall()
                    if not members:
                        c.execute('UPDATE run_events SET last_tick=? WHERE guild_id=? AND kind=\'raid\' AND date_key=?',(ts,g,key))
                        continue
                    boss_hp=e['hp'];loop=0
                    for _ in range(steps):
                        live=c.execute('SELECT * FROM run_raid_members WHERE guild_id=? AND date_key=? AND alive=1',(g,key)).fetchall()
                        if not live or boss_hp<=0:break
                        for member in live:
                            _,atk,_=d.equipment_stats(c,g,member['user_id'])
                            hit=max(1,int(atk*self.engine.rng.uniform(.7,1.1)))
                            boss_hp=max(0,boss_hp-hit)
                            c.execute('UPDATE run_raid_members SET damage=damage+? WHERE guild_id=? AND date_key=? AND user_id=?',(hit,g,key,member['user_id']))
                            if boss_hp<=0:break
                        loop+=1
                        if boss_hp<=0:break
                        victim=self.engine.rng.choice(live)
                        hp,atk,defense=d.equipment_stats(c,g,victim['user_id'])
                        dmg=max(2,int((17+(hp//100))*(1+self.engine.rng.uniform(-.12,.12))-defense*.4))
                        special=(loop%6==0)
                        if special:dmg=int(dmg*1.5)
                        remaining=max(0,victim['hp']-dmg)
                        c.execute('UPDATE run_raid_members SET hp=?,alive=? WHERE guild_id=? AND date_key=? AND user_id=?',
                                  (remaining,int(remaining>0),g,key,victim['user_id']))
                    if boss_hp<=0:
                        c.execute("UPDATE run_events SET hp=0,state='defeated',last_tick=? WHERE guild_id=? AND kind='raid' AND date_key=?",(ts,g,key))
                        updates.append({'type':'defeated','kind':'raid','date_key':key})
                        self._raid_rewards(c,g,key,updates)
                    else:
                        c.execute("UPDATE run_events SET hp=?,last_tick=? WHERE guild_id=? AND kind='raid' AND date_key=?",(boss_hp,e['last_tick']+loop*3 if loop else ts,g,key))
                else:
                    if ts>=e['ends_at']:
                        # Finish any existing in-progress defense after the deadline.
                        pending=c.execute("SELECT 1 FROM run_battles WHERE guild_id=? AND mode='flag' AND state='running' AND json_extract(extra,'$.date_key')=?",(g,key)).fetchone()
                        if pending:continue
                        c.execute("UPDATE run_events SET state='finished',winner_id=holder_id WHERE guild_id=? AND kind='flag' AND date_key=?",(g,key))
                        holder=e['holder_id']
                        if holder:
                            # Exact one-time reward, item rarity distribution chosen by user.
                            rarity=d.rarity_roll(self.engine.rng,(0,60,35,5))
                            item=d.roll_item(self.engine.rng,self.engine.rng.choice(('Weapon','Armor','Accessory')),rarity)
                            loc=d.add_item(c,g,holder,*item)
                            updates.append({'type':'flag_winner','user':holder,'rarity':rarity,'item':item[0],
                                            'location':loc,'kind':'flag','date_key':key})
                        else:updates.append({'type':'expired','kind':'flag','date_key':key})
                        c.execute("UPDATE run_events SET rewards_sent=1 WHERE guild_id=? AND kind='flag' AND date_key=?",(g,key))
            # Flag queue: start only when current holder is still eligible to fight.
            active_fight=c.execute("SELECT 1 FROM run_battles WHERE guild_id=? AND mode='flag' AND state='running'",(g,)).fetchone()
            if not active_fight:
                live,start,end=d.period_for_flag(ts)
                if live:
                    key=start.date().isoformat();e=self._event(c,g,'flag',key)
                    if e and e['state']=='active' and e['holder_id']:
                        holder=e['holder_id']; counter=d.ensure_counter(c,g,holder,key)
                        if counter['flag_battles']:
                            c.execute('DELETE FROM run_flag_queue WHERE guild_id=? AND date_key=?',(g,key))
                        else:
                            queued=c.execute('SELECT user_id FROM run_flag_queue WHERE guild_id=? AND date_key=? ORDER BY queued_at LIMIT 1',(g,key)).fetchone()
                            if queued:
                                user=queued['user_id']
                                c.execute('DELETE FROM run_flag_queue WHERE guild_id=? AND date_key=? AND user_id=?',(g,key,user))
                                counter=d.ensure_counter(c,g,user,key)
                                if user!=holder and not counter['flag_battles'] and not counter['flag_claimed']:
                                    if not self.engine._active(c,g,user) and not self.engine._active(c,g,holder):
                                        fight=self._start_flag_battle(c,g,key,user,holder,ts,None)
                                        updates.append({'type':'flag_fight',**fight})
        return updates

    def _raid_rewards(self,c,g,key,updates):
        e=self._event(c,g,'raid',key)
        if e['rewards_sent']:return
        players=c.execute('SELECT * FROM run_raid_members WHERE guild_id=? AND date_key=? AND damage>0 ORDER BY damage DESC',(g,key)).fetchall()
        if players:
            top=max(1,max(p['damage'] for p in players))
            for part in players:
                u=part['user_id'];ratio=part['damage']/top
                xp=round(120+350*ratio); crystals=round(12+35*ratio)
                d.gain_xp(c,g,u,xp)
                c.execute('UPDATE run_players SET crystals=crystals+? WHERE guild_id=? AND user_id=?',(crystals,g,u))
                loot=None
                if ratio>=.15 and self.engine.rng.random()<(.15+.45*ratio):
                    rarity=d.rarity_roll(self.engine.rng,(0,65,30,5))
                    it=d.roll_item(self.engine.rng,self.engine.rng.choice(('Weapon','Armor','Accessory')),rarity)
                    d.add_item(c,g,u,*it);loot=it[0]
                c.execute('UPDATE run_raid_members SET rewarded=1 WHERE guild_id=? AND date_key=? AND user_id=?',(g,key,u))
                updates.append({'type':'raid_reward','user':u,'xp':xp,'crystals':crystals,'loot':loot,'kind':'raid'})
        c.execute("UPDATE run_events SET rewards_sent=1 WHERE guild_id=? AND kind='raid' AND date_key=?",(g,key))
