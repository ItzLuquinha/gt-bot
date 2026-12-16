"""The Pure Run — additive SQLite persistence and atomic inventory/economy operations.

Designed for the same single-guild SQLite database as the existing moderation bot.
All mutable RPG state is kept here; the Discord layer only renders interactions.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import secrets
import sqlite3
import time
from typing import Any

import config

NY = ZoneInfo('America/New_York')
UTC = timezone.utc
CLASSES = ('Warrior','Rogue','Mage')
RARITIES = ('Common','Rare','Epic','Legendary')
CATEGORIES = ('Weapon','Armor','Accessory','Potion')
CRYSTALS = {'Common':2,'Rare':10,'Epic':40,'Legendary':160}
FORGE_COSTS = (20,100,400,1600)
FORGE_LEVELS = (1,8,15,25)
FORGE_PROBABILITIES = (
    (100,0,0,0), (70,30,0,0), (30,60,10,0), (20,55,23,2),
)
DROP_PROBABILITIES = (75,20,4.5,0.5)
MAX_INVENTORY = 30
MAX_OVERFLOW = 5

# Item catalogs are intentionally bounded and deterministic by name/rarity;
# each physical item still gets a small randomized attribute roll at creation.
CATALOG = {
 'Weapon': [('Worn Sword',12,0,0,'sword'),('Raider Axe',15,0,0,'axe'),
            ('Ashwood Staff',14,0,0,'staff'),('Hunter Bow',13,0,0,'bow')],
 'Armor': [('Iron Cuirass',0,0,7,'armor_1'),('Sentinel Plate',0,8,9,'armor_2'),
           ('Shadow Guard',0,0,8,'armor_3'),('Crowned Mail',0,10,8,'armor_4')],
 'Accessory': [('Sapphire Ring',0,3,2,'ring'),('Silver Pendant',3,2,1,'amulet'),
              ('Swift Feather',0,4,0,'feather'),('Ancient Crown',8,0,3,'crown')],
 'Potion': [('Minor Health Potion',25,0,0,'potion_red'),('Health Potion',45,0,0,'potion_blue'),
            ('Greater Health Potion',70,0,0,'potion_purple'),('Restoration Flask',90,0,0,'potion_white')],
}
MOBS = [
 ('Skeleton',77,15,3,'skeleton'),('Zombie',95,13,2,'zombie'),
 ('Dire Wolf',75,19,3,'wolf'),('Goblin',72,19,3,'goblin'),
 ('Cave Slime',92,14,1,'slime'),('Night Bat',69,19,2,'bat'),
 ('Cultist',83,18,4,'cultist'),('Bandit',76,19,4,'bandit'),
 ('Tunnel Spider',79,18,3,'spider'),('Stone Golem',118,14,8,'golem'),
 ('Wraith',72,22,4,'wraith'),('Ice Elemental',100,19,5,'ice_elemental'),
 ('Rotting Ghoul',84,18,4,'zombie'),('Skeleton Archer',75,20,3,'skeleton')
]
# Passive traits distinguish normal enemies without extra active attacks.
MOB_TRAITS = {
    'Skeleton': ('Bone Plating', 0, 0, 2),
    'Zombie': ('Unyielding Flesh', 14, 0, 0),
    'Dire Wolf': ('Feral Instinct', 0, 3, 0),
    'Goblin': ('Quick Strikes', -4, 3, 0),
    'Cave Slime': ('Gelatinous Shell', 5, 0, 2),
    'Night Bat': ('Night Hunter', -7, 4, 0),
    'Cultist': ('Dark Resolve', 0, 2, 1),
    'Bandit': ('Dirty Fighting', 0, 3, 1),
    'Tunnel Spider': ('Chitin Plate', 0, 1, 2),
    'Stone Golem': ('Heavy Stone', 10, -2, 4),
    'Wraith': ('Ethereal Form', -7, 3, 1),
    'Ice Elemental': ('Frozen Armor', 0, 1, 3),
    'Rotting Ghoul': ('Plague Endurance', 11, 1, 0),
    'Skeleton Archer': ('Ranged Precision', -6, 5, 0),
}
MINIBOSS_MOVES = {
    'Horned Tyrant': ('Horn Charge', 1.65, False),
    'Plague Brute': ('Rotten Slam', 1.52, False),
    'Black Sentinel': ('Fallen Execution', 1.45, False),
    'Veiled Harbinger': ('Void Lance', 1.48, True),
    'Stone Drake': ('Granite Breath', 1.58, False),
}

MINIBOSSES = [
 ('Horned Tyrant',148,23,6,'minotaur'),('Plague Brute',160,22,6,'ogre'),
 ('Black Sentinel',151,24,8,'dark_knight'),('Veiled Harbinger',133,26,6,'shadow_mage'),
 ('Stone Drake',163,24,8,'stone_dragon'),
]
BASE = {'Warrior': (115,21,8),'Rogue': (108,25,5),'Mage': (106,24,4)}
GROWTH = {'Warrior': (5.5,2.2,0.85),'Rogue': (5.4,2.3,0.6),'Mage': (4.8,2.2,0.55)}


def now_ts() -> float: return time.time()
def today(ts:float|None=None) -> str:
    return datetime.fromtimestamp(now_ts() if ts is None else ts, NY).date().isoformat()

def period_for_raid(ts:float|None=None):
    d = datetime.fromtimestamp(now_ts() if ts is None else ts, NY)
    start=d.replace(hour=9,minute=0,second=0,microsecond=0)
    end=d.replace(hour=12,minute=0,second=0,microsecond=0)
    return d.weekday()==4 and start <= d < end, start, end

def period_for_flag(ts:float|None=None):
    d = datetime.fromtimestamp(now_ts() if ts is None else ts, NY)
    start=d.replace(hour=12,minute=0,second=0,microsecond=0)
    end=d.replace(hour=14,minute=0,second=0,microsecond=0)
    return start <= d < end, start, end

def initialize(conn:sqlite3.Connection) -> None:
    conn.executescript('''
      CREATE TABLE IF NOT EXISTS run_settings (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        channel_id INTEGER, panel_message_id INTEGER
      );
      INSERT OR IGNORE INTO run_settings(singleton) VALUES(1);
      CREATE TABLE IF NOT EXISTS run_players (
        guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        class_name TEXT NOT NULL CHECK(class_name IN ('Warrior','Rogue','Mage')),
        level INTEGER NOT NULL DEFAULT 1, xp INTEGER NOT NULL DEFAULT 0,
        crystals INTEGER NOT NULL DEFAULT 0 CHECK(crystals>=0),
        created_at REAL NOT NULL, PRIMARY KEY(guild_id,user_id)
      );
      CREATE TABLE IF NOT EXISTS run_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL, name TEXT NOT NULL,
        category TEXT NOT NULL, rarity TEXT NOT NULL,
        hp INTEGER NOT NULL DEFAULT 0, atk INTEGER NOT NULL DEFAULT 0,
        def INTEGER NOT NULL DEFAULT 0, sprite TEXT NOT NULL,
        location TEXT NOT NULL CHECK(location IN ('bag','overflow')),
        equipped INTEGER NOT NULL DEFAULT 0 CHECK(equipped IN (0,1)),
        created_at REAL NOT NULL
      );
      CREATE INDEX IF NOT EXISTS run_items_owners ON run_items(guild_id,owner_id,location);
      CREATE TABLE IF NOT EXISTS run_counters (
        guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, day TEXT NOT NULL,
        adventures INTEGER NOT NULL DEFAULT 0, pvp INTEGER NOT NULL DEFAULT 0,
        flag_battles INTEGER NOT NULL DEFAULT 0, flag_claimed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(guild_id,user_id,day)
      );
      CREATE TABLE IF NOT EXISTS run_pvp_history (
        guild_id INTEGER NOT NULL, player_low INTEGER NOT NULL, player_high INTEGER NOT NULL,
        last_at REAL NOT NULL, PRIMARY KEY(guild_id,player_low,player_high)
      );
      CREATE TABLE IF NOT EXISTS run_battles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL, mode TEXT NOT NULL,
        player_a INTEGER NOT NULL, player_b INTEGER,
        enemy TEXT, enemy_sprite TEXT,
        hp_a INTEGER NOT NULL, hp_b INTEGER NOT NULL,
        max_hp_a INTEGER NOT NULL, max_hp_b INTEGER NOT NULL,
        atk_a INTEGER NOT NULL, atk_b INTEGER NOT NULL,
        def_a INTEGER NOT NULL, def_b INTEGER NOT NULL,
        turn INTEGER NOT NULL DEFAULT 0, potions INTEGER NOT NULL DEFAULT 0,
        next_tick REAL NOT NULL, started_at REAL NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('invite','running','done','declined')),
        winner INTEGER, report TEXT NOT NULL DEFAULT '',
        message_id INTEGER, channel_id INTEGER, extra TEXT NOT NULL DEFAULT '{}'
      );
      CREATE INDEX IF NOT EXISTS run_battles_active ON run_battles(guild_id,state,next_tick);
      CREATE TABLE IF NOT EXISTS run_events (
        guild_id INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('raid','flag')),
        date_key TEXT NOT NULL, state TEXT NOT NULL,
        begins_at REAL NOT NULL, ends_at REAL NOT NULL,
        hp INTEGER NOT NULL DEFAULT 0, max_hp INTEGER NOT NULL DEFAULT 0,
        holder_id INTEGER, winner_id INTEGER,
        last_tick REAL NOT NULL DEFAULT 0,
        rewards_sent INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(guild_id,kind,date_key)
      );
      CREATE TABLE IF NOT EXISTS run_raid_members (
        guild_id INTEGER NOT NULL,date_key TEXT NOT NULL,user_id INTEGER NOT NULL,
        hp INTEGER NOT NULL, damage INTEGER NOT NULL DEFAULT 0,
        alive INTEGER NOT NULL DEFAULT 1, rewarded INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(guild_id,date_key,user_id)
      );
      CREATE TABLE IF NOT EXISTS run_flag_queue (
        guild_id INTEGER NOT NULL,date_key TEXT NOT NULL,user_id INTEGER NOT NULL,
        queued_at REAL NOT NULL,
        PRIMARY KEY(guild_id,date_key,user_id)
      );
      CREATE TABLE IF NOT EXISTS run_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT,guild_id INTEGER NOT NULL,
        proposer INTEGER NOT NULL, partner INTEGER NOT NULL,
        offered_item INTEGER NOT NULL, requested_item INTEGER,
        accepted_proposer INTEGER NOT NULL DEFAULT 0,accepted_partner INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL CHECK(state IN ('pending','completed','canceled')),
        expires_at REAL NOT NULL, created_at REAL NOT NULL
      );
    ''')


def setting(db_path=None):
    with config.connect(db_path) as c:
        return c.execute('SELECT * FROM run_settings WHERE singleton=1').fetchone()

def save_channel(channel_id:int|None, db_path=None):
    if channel_id is not None and not 0<channel_id<2**63:
        raise ValueError('Invalid channel ID')
    with config.connect(db_path) as c:
        c.execute('UPDATE run_settings SET channel_id=?,panel_message_id=NULL WHERE singleton=1',(channel_id,))

def save_panel(channel:int,message:int,db_path=None):
    with config.connect(db_path) as c:
        c.execute('UPDATE run_settings SET panel_message_id=? WHERE singleton=1 AND channel_id=?',(message,channel))

def player(c, guild:int,user:int):
    return c.execute('SELECT * FROM run_players WHERE guild_id=? AND user_id=?',(guild,user)).fetchone()

def ensure_counter(c,guild:int,user:int,day:str):
    c.execute('INSERT OR IGNORE INTO run_counters(guild_id,user_id,day) VALUES(?,?,?)',(guild,user,day))
    return c.execute('SELECT * FROM run_counters WHERE guild_id=? AND user_id=? AND day=?',(guild,user,day)).fetchone()

def list_items(c,guild:int,user:int,location:str|None=None):
    if location:
        return c.execute('SELECT * FROM run_items WHERE guild_id=? AND owner_id=? AND location=? ORDER BY equipped DESC,id',(guild,user,location)).fetchall()
    return c.execute('SELECT * FROM run_items WHERE guild_id=? AND owner_id=? ORDER BY equipped DESC,id',(guild,user)).fetchall()

def add_item(c,guild,user,name,category,rarity,hp,atk,defense,sprite, ts=None) -> str:
    """Create physical item or convert excess into currency atomically.

    Returns 'bag', 'overflow', or 'crystals'. PvP and adventure use this same path.
    """
    count=c.execute("SELECT COUNT(*) FROM run_items WHERE guild_id=? AND owner_id=? AND location='bag'",(guild,user)).fetchone()[0]
    overflow=c.execute("SELECT COUNT(*) FROM run_items WHERE guild_id=? AND owner_id=? AND location='overflow'",(guild,user)).fetchone()[0]
    location='bag' if count<MAX_INVENTORY else ('overflow' if overflow<MAX_OVERFLOW else None)
    if location is None:
        c.execute('UPDATE run_players SET crystals=crystals+? WHERE guild_id=? AND user_id=?',
                  (CRYSTALS[rarity],guild,user))
        return 'crystals'
    c.execute('''INSERT INTO run_items
        (guild_id,owner_id,name,category,rarity,hp,atk,def,sprite,location,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
        (guild,user,name,category,rarity,hp,atk,defense,sprite,location,now_ts() if ts is None else ts))
    return location

def equipment_stats(c,guild,user,level=None):
    p=player(c,guild,user)
    if p is None: raise ValueError('Create a character first.')
    if level is None: level=p['level']
    cl=p['class_name'];base=BASE[cl];grow=GROWTH[cl]
    hp=int(base[0]+(level-1)*grow[0]);atk=int(base[1]+(level-1)*grow[1]);defense=int(base[2]+(level-1)*grow[2])
    for item in c.execute('SELECT hp,atk,def FROM run_items WHERE guild_id=? AND owner_id=? AND equipped=1 AND category!=\'Potion\'',(guild,user)):
        hp+=item['hp'];atk+=item['atk'];defense+=item['def']
    return hp,atk,defense

def xp_needed(level:int)->int: return 75+int(level*level*6)

def gain_xp(c,guild,user,amount:int)->int:
    if amount<=0: return 0
    p=player(c,guild,user)
    if not p: return 0
    level=p['level']; xp=p['xp']+amount;old=level
    while level<100 and xp>=xp_needed(level):
        xp-=xp_needed(level);level+=1
    c.execute('UPDATE run_players SET level=?,xp=? WHERE guild_id=? AND user_id=?',(level,xp,guild,user))
    return level-old

def rarity_roll(rng, weights) -> str:
    return rng.choices(RARITIES,weights=weights,k=1)[0]

def roll_item(rng, category:str,rarity:str):
    item=rng.choice(CATALOG[category]);name,hp,atk,defense,sprite=item
    factor={'Common':1,'Rare':1.55,'Epic':2.35,'Legendary':3.7}[rarity]
    vary=lambda x: int(round(x*factor*rng.uniform(.85,1.15))) if x else 0
    return (name,category,rarity,vary(hp),vary(atk),vary(defense),sprite)

def take_all_items(c,guild,user):
    items=list_items(c,guild,user)
    c.execute('DELETE FROM run_items WHERE guild_id=? AND owner_id=?',(guild,user))
    return items

def distribute_pvp_loot(c,guild,loser,winner,rng) -> dict:
    """Permanent total forfeiture, 30-50% random transfer, remainder destroyed.

    SQLite connection must be in a write transaction; crystals never move.
    """
    items=take_all_items(c,guild,loser)
    if not items: return {'lost':0,'transferred':0,'converted':0,'percent':0}
    percent=rng.randint(30,50)
    amount=max(1,round(len(items)*percent/100))
    rng.shuffle(items)
    converted=0
    for x in items[:amount]:
        loc=add_item(c,guild,winner,x['name'],x['category'],x['rarity'],x['hp'],x['atk'],x['def'],x['sprite'])
        converted+=(loc=='crystals')
    return {'lost':len(items),'transferred':amount-converted,'converted':converted,'percent':percent}


def assert_positive_id(value:int):
    if not isinstance(value,int) or value<=0 or value >=2**63:
        raise ValueError('Invalid Discord ID')
