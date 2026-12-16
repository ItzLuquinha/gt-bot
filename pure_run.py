"""GT Bot / The Pure Run — Discord integration.

The existing moderation, logging, tickets, verification and honeypot handlers stay
in their original modules. This module owns only the optional RPG channel.
"""
from __future__ import annotations
import asyncio
from datetime import datetime,timezone
import json
import inspect
import logging
import os
from pathlib import Path

import discord

import config
import pure_run_data as data
from panel_recovery import classify_panel
import pure_run_ui
from pure_run_engine import Engine,GameError
from pure_run_events import Events
from pure_run_ui import (RunPanel,ClassView,InventoryView,ItemsView,ConfirmDismantle,
    ForgeView,UserPickerView,PvPInviteView,RaidView,FlagView,TradeItemView,TradeView,ephemeral as _ui_ephemeral,
    COLOR,DANGER)

LOG=logging.getLogger('gt_bot.run')
ASSETS=Path(__file__).resolve().parent/'assets'
BANNER=ASSETS/'gt_bot-game-banner-white.webp'
SPRITES=ASSETS/'run'


async def ephemeral(interaction, text=None, **kwargs):
    """Reply privately *in the channel*, never through Discord direct messages.

    Always pass an explicit content argument to the UI helper. This is compatible
    even with older deployments where its text parameter was mandatory; thus
    an out-of-sync UI module cannot break embed-only RPG menu actions.
    """
    return await _ui_ephemeral(interaction, text, **kwargs)


def asset_file(name,filename='run-art.png'):
    path=SPRITES/(str(name)+'.png')
    if not path.is_file():path=SPRITES/'sword.png'
    return discord.File(path,filename=filename)


def game_channel_id() -> int | None:
    configured=data.setting()
    val=configured['channel_id'] if configured else None
    if val:return int(val)
    # Optional hosting-only override (no interactive setup terminal needed).
    env=os.getenv('GT_BOT_GAME_CHANNEL_ID','').strip()
    return int(env) if env.isascii() and env.isdecimal() and int(env)>0 else None


def authorized(guild_id):
    st=config.get_settings()
    return bool(st and st.guild_id==guild_id)


def escape(s):return discord.utils.escape_mentions(str(s))


def header(title,desc='',red=False):
    e=discord.Embed(title=title,description=desc,color=DANGER if red else COLOR)
    e.set_footer(text='GT Bot • THE PURE RUN')
    return e


def progress(hp,maximum):
    part=round(12*max(0,min(1,hp/max(1,maximum))))
    return '▰'*part+'▱'*(12-part)


def combat_embed(b):
    e=header('THE PURE RUN / '+('PVP' if b['mode']=='pvp' else 'FLAG CONTEST' if b['mode']=='flag' else 'DUNGEON'),
             '',b['mode'] in ('pvp','flag'))
    adversary=f'<@{b["player_b"]}>' if b['player_b'] else b['enemy']
    e.add_field(name='Player',value=f'<@{b["player_a"]}>\n{progress(b["hp_a"],b["max_hp_a"])}\n{b["hp_a"]}/{b["max_hp_a"]} HP',inline=True)
    e.add_field(name='Opponent',value=f'{adversary}\n{progress(b["hp_b"],b["max_hp_b"])}\n{b["hp_b"]}/{b["max_hp_b"]} HP',inline=True)
    status='Finished' if b['state']=='done' else f'Action {b["turn"]+1} • 3s turns'
    e.add_field(name='Status',value=status,inline=False)
    if b.get('report'):
        e.description=b['report'][:3800]
    else:
        e.description='Automatic combat in progress. Alternating actions every 3 seconds.'
        if b.get('last'):
            e.description+='\n\n'+b['last'][:400]
        if b['mode'] in ('pvp','flag'):
            e.description+='\n\n**WARNING: LOSING DESTROYS ALL EQUIPPED AND CARRIED ITEMS.**'
    return e

class Service:
    def __init__(self,bot):
        self.bot=bot
        helper_parameter=inspect.signature(ephemeral).parameters.get('text')
        if helper_parameter is None or helper_parameter.default is inspect.Parameter.empty:
            LOG.warning('RPG UI helper is outdated: %s. Compatibility wrapper is active, but deploy 5.0.3 UI.',
                      pure_run_ui.__file__)
        LOG.info('GT Bot RPG server build 5.0.3 • private channel views (no RPG DMs)')
        LOG.info('GT Bot RPG UI build %s loaded from %s',
                 getattr(pure_run_ui,'UI_BUILD','outdated'),pure_run_ui.__file__)
        self.engine=Engine()
        self.events=Events(self.engine)
        self.worker:asyncio.Task|None=None
        self.panel_lock=asyncio.Lock()
        # Circuit breaker: never publish a second replacement in this process.
        # A deleted panel can otherwise cause recursive on_raw_message_delete loops.
        self.panel_creation_attempted=False
        self.panel_stale_checked=set()
        self.panel_bound_message_id=None
        self.watched:dict[int,discord.Interaction]={}
        self.last_event_message:dict[tuple[str,str],int]={}
        self.last_cleanup_day:str|None=None
        bot.add_view(RunPanel(self))
        # Persisting the old button IDs ensures invitations continue across restarts.
        with config.connect() as conn:
            for b in conn.execute("SELECT id,message_id FROM run_battles WHERE mode='pvp' AND state='invite' AND message_id IS NOT NULL"):
                bot.add_view(PvPInviteView(self,b['id']),message_id=b['message_id'])
            for row in conn.execute("SELECT id FROM run_trades WHERE state='pending' AND expires_at>?",(self.engine.clock(),)):
                bot.add_view(TradeView(self,row['id']))

    def channel(self,guild):
        cid=game_channel_id()
        if not cid or not authorized(getattr(guild,'id',None)):return None
        ch=guild.get_channel(cid)
        return ch if isinstance(ch,discord.TextChannel) else None

    def check(self,interaction):
        if (not interaction.guild or not authorized(interaction.guild.id)
                or not self.channel(interaction.guild)):
            raise GameError('The Pure Run is not configured for this server.')
        if interaction.user.bot:raise GameError('Bots cannot join the RPG.')

    def require_character(self,interaction):
        p=self.engine.get_profile(interaction.guild.id,interaction.user.id)
        if not p:raise GameError('Create a character first using Character.')
        return p

    async def send_error(self,interaction,exc):
        try:await ephemeral(interaction,'✕ '+str(exc).removeprefix('✕ ').strip())
        except (discord.HTTPException,discord.Forbidden):
            LOG.exception('Could not respond with RPG error')

    async def ready(self):
        st=config.get_settings()
        guild=self.bot.get_guild(st.guild_id) if st else None
        if guild:
            async with self.panel_lock:
                await self.ensure_panel(guild)
        if self.worker is None or self.worker.done():
            self.worker=asyncio.create_task(self.loop(),name='gt_bot-game-scheduler')

    async def ensure_panel(self,guild):
        ch=self.channel(guild)
        if ch is None:return
        if not BANNER.is_file():
            LOG.error('GT Bot banner is missing: %s',BANNER)
            return
        me=guild.me
        if not me:return
        perms=ch.permissions_for(me)
        if not (perms.send_messages and perms.view_channel and perms.attach_files
                and perms.read_message_history):
            LOG.error('RPG channel %s requires send/view/attach/read-history permissions',ch.id)
            return
        st=data.setting()
        # Persist the host environment override so we maintain one panel instead
        # of re-posting another copy at every maintenance interval.
        if st and not st['channel_id'] and game_channel_id()==ch.id:
            data.save_channel(ch.id)
            st=data.setting()
        mid=st['panel_message_id'] if st else None
        if mid:
            try:
                message=await ch.fetch_message(mid)
            except discord.NotFound:
                LOG.warning('RPG panel %s is missing; at most one replacement will be attempted this process.',mid)
            except (discord.Forbidden, discord.HTTPException):
                LOG.exception('Could not check saved RPG panel %s; preserving the ID and not posting.',mid)
                return
            else:
                if message.author.id != self.bot.user.id:
                    LOG.error('Saved RPG panel %s belongs to another author; refusing to modify or repost.',mid)
                    return
                required={f'gt_bot:run:{action}:v1' for action in
                          ('adventure','inventory','forge','pvp','character','raid','flag','trade')}
                panel_state=classify_panel(message,self.bot.user.id,required,'gt_bot-game-banner-white.webp')
                # Always preserve an existing bot-authored panel. The previous
                # delete-and-replace path could repeatedly delete newly posted
                # panels and trigger recursive deletion notifications.
                if getattr(self,'panel_bound_message_id',None)!=message.id:
                    self.bot.add_view(RunPanel(self),message_id=message.id)
                    self.panel_bound_message_id=message.id
                if panel_state == 'stale' and mid not in self.panel_stale_checked:
                    self.panel_stale_checked.add(mid)
                    try:
                        await message.edit(view=RunPanel(self),
                            allowed_mentions=discord.AllowedMentions.none())
                        LOG.warning('RPG panel %s repaired IN PLACE (no deletion).',mid)
                    except (discord.Forbidden,discord.HTTPException,ValueError,TypeError):
                        LOG.exception('Could not repair RPG panel %s in place; keeping it to prevent spam.',mid)
                else:
                    LOG.debug('RPG panel %s preserved (%s).',mid,panel_state)
                return
        if self.panel_creation_attempted:
            LOG.debug('RPG panel replacement suppressed: already attempted this process.')
            return
        if not st or st['channel_id']!=ch.id:
            # An environment-only channel must be persisted before publishing.
            # Otherwise every restart/missing check can post another untracked panel.
            LOG.error('RPG channel has no matching stored configuration; refusing untracked panel.')
            return
        self.panel_creation_attempted=True  # Set BEFORE awaiting Discord.
        try:
            msg=await ch.send(view=RunPanel(self),
                              file=discord.File(BANNER,filename='gt_bot-game-banner-white.webp'),
                              allowed_mentions=discord.AllowedMentions.none())
            data.save_panel(ch.id,msg.id)
            self.bot.add_view(RunPanel(self),message_id=msg.id)
            self.panel_bound_message_id=msg.id
            LOG.info('RPG panel created ONCE with persistent bindings in channel %s, message %s',
                     ch.id,msg.id)
        except (discord.HTTPException,discord.Forbidden):
            LOG.exception('Cannot publish RPG panel; automatic retries are disabled to prevent a post loop.')

    async def panel_action(self,interaction,action):
        try:
            self.check(interaction)
            g,u=interaction.guild.id,interaction.user.id
            if action=='character':
                profile=self.engine.get_profile(g,u)
                if profile is None:
                    return await ephemeral(interaction,'Choose your class. This choice is permanent.',view=ClassView(self))
                e=header(f'{profile["class"]} • Level {profile["level"]}',
                         f'XP: {profile["xp"]}/{profile["next_xp"]}\nCrystals: {profile["crystals"]}\n'
                         f'HP {profile["hp"]}  •  Attack {profile["atk"]}  •  Defense {profile["def"]}\n'
                         f'Adventures today: {profile["adventures"]}/5 • PvP: {profile["pvp"]}/2')
                eq=profile['equipped']
                e.add_field(name='Equipment',value='\n'.join(
                    f'{x["category"]}: {x["rarity"]} {x["name"]}' for x in eq) or 'None',inline=False)
                # Ephemeral views expire on restart; completed results remain in
                # SQLite and can be checked privately via Character in-channel.
                with config.connect() as conn:
                    recent=conn.execute('''SELECT report FROM run_battles
                        WHERE guild_id=? AND player_a=? AND mode='adventure'
                          AND state='done' ORDER BY id DESC LIMIT 1''',(g,u)).fetchone()
                if recent and recent['report']:
                    e.add_field(name='Last adventure',value=recent['report'][:1000],inline=False)
                e.set_thumbnail(url='attachment://class.png')
                return await ephemeral(interaction,embed=e,
                                       file=asset_file(profile['class'].lower(),'class.png'))
            if action=='adventure':
                self.require_character(interaction)
                battle_id=self.engine.adventure(g,u,self.channel(interaction.guild).id)
                b=self.engine.battle(battle_id)
                e=combat_embed(b);e.set_thumbnail(url='attachment://monster.png')
                await ephemeral(interaction,embed=e,file=asset_file(b['enemy_sprite'],'monster.png'))
                self.watched[battle_id]=interaction
                return
            if action=='inventory':
                self.require_character(interaction)
                rows=self.engine.inventory(g,u)
                bag=[r for r in rows if r['location']=='bag'];over=[r for r in rows if r['location']=='overflow']
                e=header('Inventory',f'**{len(bag)}/30 stored** • **{len(over)}/5 overflow**')
                if rows:
                    e.description+='\n'+('\n'.join(
                        f'`#{it["id"]}` {it["rarity"]} {it["name"]}'
                        + (' [EQUIPPED]' if it['equipped'] else ' [OVERFLOW]' if it['location']=='overflow' else '')
                        for it in rows[:28]))
                    if len(rows)>28:e.description+='\n…'
                else:e.description+='\nNo items found.'
                return await ephemeral(interaction,embed=e,view=InventoryView(self))
            if action=='forge':
                p=self.require_character(interaction)
                desc=(f'Crystals: **{p["crystals"]}**\n'
                      'Tier 1: 20  •  Tier 2: 100 (Lv8)\n'
                      'Tier 3: 400 (Lv15) • Tier 4: 1,600 (Lv25)\n'
                      'Choose a category and forging tier. Results are randomized.')
                return await ephemeral(interaction,embed=header('Forge',desc),view=ForgeView(self,u))
            if action=='pvp':
                self.require_character(interaction)
                return await ephemeral(interaction,'Choose the member to challenge. **Defeat destroys every item.**',
                                       view=UserPickerView(self,'pvp'))
            if action=='trade':
                self.require_character(interaction)
                return await ephemeral(interaction,'Select a member for a mutually confirmed item-for-item trade.',
                                       view=UserPickerView(self,'trade'))
            if action in ('raid','flag'):
                self.require_character(interaction)
                e_info=self.events.status(g,action)
                e=header('Friday Raid' if action=='raid' else 'Raise the Flag',
                         'Every Friday • 9 AM–12 PM New York\nOne cooperative boss per week.' if action=='raid'
                         else 'Daily • 12 PM–2 PM New York\nOne flag battle per player per day. '
                              '**DEFEAT DESTROYS ALL ITEMS.**',red=action=='flag')
                if e_info.get('date_key'):
                    e.add_field(name='Status',value=e_info['state'],inline=True)
                    if action=='raid':
                        e.add_field(name='Boss HP',value=f'{e_info["hp"]}/{e_info["max_hp"]}',inline=True)
                        e.add_field(name='Participants',value=str(len(e_info['members'])),inline=True)
                    else:
                        e.add_field(name='Holder',value=f'<@{e_info["holder_id"]}>' if e_info['holder_id'] else 'Unclaimed',inline=True)
                if action=='raid':
                    # Individual raid rewards cannot be pushed as an ephemeral
                    # message without a fresh interaction. Show the player's
                    # latest recorded contribution here instead of sending a DM.
                    with config.connect() as conn:
                        part=conn.execute('''SELECT date_key,damage,rewarded,alive
                            FROM run_raid_members WHERE guild_id=? AND user_id=?
                            ORDER BY date_key DESC LIMIT 1''',(g,u)).fetchone()
                    if part:
                        note=(f'{part["damage"]} damage • '
                              +('Reward granted' if part['rewarded'] else 'Reward not yet granted'))
                        e.add_field(name=f'Your latest raid ({part["date_key"]})',
                                    value=note,inline=False)
                file=asset_file(action,'event.png')
                e.set_image(url='attachment://event.png')
                return await ephemeral(interaction,embed=e,file=file,
                                       view=RaidView(self) if action=='raid' else FlagView(self))
            await self.send_error(interaction,'Action unavailable.')
        except GameError as exc:await self.send_error(interaction,exc)
        except Exception:
            LOG.exception('Game menu action %s failed',action)
            await self.send_error(interaction,'The Pure Run is temporarily unavailable.')

    async def choose_class(self,interaction,cl):
        try:
            self.check(interaction)
            self.engine.create(interaction.guild.id,interaction.user.id,cl)
            e=header(f'Welcome, {cl}',f'Your character is ready. Start with Adventure (5 daily).')
            e.set_thumbnail(url='attachment://class.png')
            await ephemeral(interaction,embed=e,file=asset_file(cl.lower(),'class.png'))
        except GameError as exc:await self.send_error(interaction,exc)

    async def inventory_action(self,interaction,action):
        try:
            self.check(interaction)
            rows=self.engine.inventory(interaction.guild.id,interaction.user.id)
            if action=='overflow':rows=[x for x in rows if x['location']=='overflow']
            if not rows:return await ephemeral(interaction,'No eligible items.')
            return await ephemeral(interaction,f'Select item to {action}.',view=ItemsView(self,rows,action))
        except GameError as exc:await self.send_error(interaction,exc)

    async def item_action(self,interaction,action,item_id):
        try:
            self.check(interaction)
            g,u=interaction.guild.id,interaction.user.id
            row=next((x for x in self.engine.inventory(g,u) if x['id']==item_id),None)
            if not row:raise GameError('Item no longer available.')
            if action=='inspect':
                e=header(f'{row["rarity"]} • {row["name"]}',
                          f'{row["category"]}\nHP +{row["hp"]}  |  Attack +{row["atk"]}  |  Defense +{row["def"]}\n'
                          f'{"Equipped" if row["equipped"] else row["location"]}')
                e.set_thumbnail(url='attachment://item.png')
                return await ephemeral(interaction,embed=e,file=asset_file(row['sprite'],'item.png'))
            if action=='equip':
                text=self.engine.equip(g,u,item_id)
                return await ephemeral(interaction,'✓ '+text)
            if action=='overflow':
                text=self.engine.claim_overflow(g,u,item_id)
                return await ephemeral(interaction,'✓ '+text)
            if action=='dismantle':
                return await ephemeral(interaction,
                    f'**PERMANENT ACTION:** Dismantle {row["rarity"]} {row["name"]} for '
                    f'{data.CRYSTALS[row["rarity"]]} crystals?',
                    view=ConfirmDismantle(self,u,item_id))
        except GameError as exc:await self.send_error(interaction,exc)

    async def dismantle(self,interaction,item_id):
        try:
            self.check(interaction)
            name,cr=self.engine.dismantle(interaction.guild.id,interaction.user.id,item_id)
            await ephemeral(interaction,f'✓ Dismantled {name} • +{cr} crystals.')
        except GameError as exc:await self.send_error(interaction,exc)

    async def forge(self,interaction,category,tier):
        try:
            self.check(interaction)
            result=self.engine.forge(interaction.guild.id,interaction.user.id,category,tier)
            item=result['item']
            e=header(f'{item[2]} • {item[0]}',
                     f'Forge cost: {result["cost"]} crystals\n'
                     f'HP +{item[3]} | Attack +{item[4]} | Defense +{item[5]}\n'
                     f'Storage: {result["location"]}')
            e.set_thumbnail(url='attachment://item.png')
            await ephemeral(interaction,embed=e,file=asset_file(item[6],'item.png'))
        except GameError as exc:await self.send_error(interaction,exc)

    async def select_user(self,interaction,action,target):
        try:
            self.check(interaction)
            uid=target.id
            if uid==interaction.user.id or getattr(target,'bot',False):raise GameError('Choose another human member.')
            if self.engine.get_profile(interaction.guild.id,uid) is None:
                raise GameError('This member has not created an RPG character.')
            if action=='pvp':
                bid=self.engine.challenge(interaction.guild.id,interaction.user.id,uid,
                                           self.channel(interaction.guild).id)
                a=self.engine.get_profile(interaction.guild.id,interaction.user.id)
                b=self.engine.get_profile(interaction.guild.id,uid)
                warn=header('PvP Challenge',
                    f'<@{interaction.user.id}> (Lv {a["level"]}) challenged <@{uid}> (Lv {b["level"]}).\n'
                    f'Level difference: {abs(a["level"]-b["level"])}.\n\n'
                    '**WARNING: LOSER LOSES 100% OF THEIR EQUIPMENT, POTIONS, AND BACKPACK ITEMS.**\n'
                    'Winner claims a random 30–50% of items, remainder destroyed. Crystals are safe.\n'
                    'Invitation expires in 5 minutes.',True)
                msg=await self.channel(interaction.guild).send(embed=warn,view=PvPInviteView(self,bid),
                    allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=uid)]))
                self.engine.attach_battle_message(bid,msg.channel.id,msg.id)
                return await ephemeral(interaction,f'✓ Challenge sent to <@{uid}>.')
            if action=='trade':
                rows=[x for x in self.engine.inventory(interaction.guild.id,interaction.user.id) if x['location']=='bag']
                if not rows:raise GameError('You need at least one bag item to trade.')
                return await ephemeral(interaction,'Choose an item you will offer. The other member chooses one in return.',
                                       view=TradeItemView(self,uid,rows))
        except GameError as exc:await self.send_error(interaction,exc)
        except (discord.Forbidden,discord.HTTPException):
            LOG.exception('Cannot send PvP challenge')
            await self.send_error(interaction,'Unable to publish challenge.')

    async def respond_pvp(self,interaction,bid,accept):
        try:
            self.check(interaction)
            status=self.engine.respond_challenge(interaction.guild.id,bid,interaction.user.id,accept)
            if status=='declined':
                await interaction.response.edit_message(embed=header('PvP declined','Challenge declined or canceled.'),view=None)
            else:
                b=self.engine.battle(bid)
                await interaction.response.edit_message(embed=combat_embed(b),view=None)
                # These public messages remain editable after bot restart.
                self.engine.attach_battle_message(bid,interaction.channel_id,interaction.message.id)
        except GameError as exc:await self.send_error(interaction,exc)
        except Exception:
            LOG.exception('PvP invitation response failed')
            await self.send_error(interaction,'Unable to process invitation.')

    async def join_raid(self,interaction):
        try:
            self.check(interaction)
            self.require_character(interaction)
            text=self.events.join_raid(interaction.guild.id,interaction.user.id)
            await ephemeral(interaction,'✓ '+text)
        except GameError as exc:await self.send_error(interaction,exc)

    async def flag_action(self,interaction,attack):
        try:
            self.check(interaction)
            self.require_character(interaction)
            g,u=interaction.guild.id,interaction.user.id
            if not attack:
                result=self.events.claim_flag(g,u)
                await ephemeral(interaction,'✓ '+result+'\n**WARNING: Losing a flag defense destroys all items.**')
                return
            result=self.events.attack_flag(g,u,self.channel(interaction.guild).id)
            if result.get('queued'):
                return await ephemeral(interaction,'✓ Added to flag challenge queue.')
            bid=result['battle_id'];b=self.engine.battle(bid)
            msg=await self.channel(interaction.guild).send(embed=combat_embed(b),
                allowed_mentions=discord.AllowedMentions.none())
            self.engine.attach_battle_message(bid,msg.channel.id,msg.id)
            await ephemeral(interaction,'Flag attack underway. **Defeat destroys all items.**')
        except GameError as exc:await self.send_error(interaction,exc)

    async def trade_item(self,interaction,partner,trade_id,item_id):
        try:
            self.check(interaction)
            g,u=interaction.guild.id,interaction.user.id
            if trade_id:
                state=self.engine.respond_trade(g,trade_id,u,'choose',item_id)
                return await ephemeral(interaction,'✓ Item selected. Both participants must confirm.')
            trade_id=self.engine.offer_trade(g,u,partner,item_id)
            msg=await self.channel(interaction.guild).send(
                f'<@{u}> offers a trade to <@{partner}>. Each player must select and confirm their item.',
                view=TradeView(self,trade_id),
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=partner)]))
            await ephemeral(interaction,'✓ Trade invitation published. Expires in five minutes.')
        except GameError as exc:await self.send_error(interaction,exc)

    async def trade_action(self,interaction,trade_id,action):
        try:
            self.check(interaction)
            g,u=interaction.guild.id,interaction.user.id
            trade=self.engine.trade(g,trade_id)
            if not trade or u not in (trade['proposer'],trade['partner']):raise GameError('Not your trade.')
            if action=='choose':
                if u!=trade['partner']:raise GameError('Only the invited member selects the requested item.')
                rows=[x for x in self.engine.inventory(g,u) if x['location']=='bag']
                if not rows:raise GameError('You have no bag items to exchange.')
                return await ephemeral(interaction,'Select the item you offer in exchange.',
                                       view=TradeItemView(self,None,rows,trade_id))
            result=self.engine.respond_trade(g,trade_id,u,action)
            if result in ('completed','canceled'):
                await interaction.response.edit_message(content='✓ Trade '+result+'.',view=None)
            else:await ephemeral(interaction,'✓ Confirmation saved. Awaiting the other member.')
        except GameError as exc:await self.send_error(interaction,exc)

    async def loop(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                settings=config.get_settings()
                guild=self.bot.get_guild(settings.guild_id) if settings else None
                if guild and self.channel(guild):
                    updates=self.engine.tick_battles()
                    for b in updates:await self.update_battle(guild,b)
                    events=self.events.tick(guild.id)
                    for ev in events:await self.publish_event(guild,ev)
                    local_day=data.today(self.engine.clock())
                    if self.last_cleanup_day!=local_day:
                        self.engine.prune()
                        self.last_cleanup_day=local_day
                    # Recheck if the configured game panel was deleted.
                    if int(self.engine.clock())%180<3:
                        async with self.panel_lock:await self.ensure_panel(guild)
            except asyncio.CancelledError:raise
            except Exception:LOG.exception('GT Bot game loop failed')
            await asyncio.sleep(3)

    async def update_battle(self,guild,b):
        e=combat_embed(b)
        watcher=self.watched.get(b['id'])
        if watcher:
            try:
                await watcher.edit_original_response(embed=e)
            except (discord.NotFound,discord.Forbidden,discord.HTTPException):
                self.watched.pop(b['id'],None)
        if b['message_id'] and b['channel_id']:
            channel=guild.get_channel(b['channel_id'])
            if channel:
                try:
                    msg=await channel.fetch_message(b['message_id'])
                    await msg.edit(embed=e,view=None,allowed_mentions=discord.AllowedMentions.none())
                except (discord.NotFound,discord.Forbidden,discord.HTTPException):
                    LOG.debug('Could not update RPG battle message %s',b['message_id'])
        if b['state']=='done':
            self.watched.pop(b['id'],None)
            if b['mode']=='adventure' and not watcher:
                # Private ephemeral interactions cannot be restored after a bot
                # restart. Do not fall back to unsolicited DMs; the saved result
                # remains available in Character -> Last adventure.
                LOG.debug('Adventure %s completed without active ephemeral view; result stored in SQLite', b['id'])

    async def publish_event(self,guild,ev):
        channel=self.channel(guild)
        if not channel:return
        ty=ev['type'];kind=ev.get('kind','raid')
        if ty=='started':
            title='FRIDAY RAID IS OPEN' if kind=='raid' else 'RAISE THE FLAG IS OPEN'
            desc=('Join the cooperative boss raid until noon New York time.' if kind=='raid'
                  else '**ONE FLAG BATTLE PER MEMBER. LOSING DESTROYS EVERY ITEM.**\n'
                       'Claim the flag before 2 PM New York time.')
            e=header(title,desc,red=kind=='flag');e.set_image(url='attachment://event.png')
            await channel.send(embed=e,file=asset_file(kind,'event.png'),
                               allowed_mentions=discord.AllowedMentions.none())
        elif ty=='defeated':
            await channel.send(embed=header('RAID BOSS DEFEATED','The server has completed this Friday’s raid!'),allowed_mentions=discord.AllowedMentions.none())
        elif ty=='raid_reward':
            # Never send RPG direct messages. The engine already credited XP,
            # crystals and loot transactionally. Players can review their
            # contribution using the Raid button and balances in Character.
            LOG.info('Raid reward saved for member %s (viewable in-game)',ev['user'])
        elif ty=='flag_winner':
            await channel.send(embed=header('FLAG EVENT WINNER',
                f'<@{ev["user"]}> holds the flag. Reward: **{ev["rarity"]} {ev["item"]}**.'),
                allowed_mentions=discord.AllowedMentions.none())
        elif ty=='expired':
            await channel.send(embed=header('EVENT CLOSED',f'The {kind} event has ended.'),
                               allowed_mentions=discord.AllowedMentions.none())
        elif ty=='flag_fight':
            b=self.engine.battle(ev['battle_id'])
            msg=await channel.send(embed=combat_embed(b),allowed_mentions=discord.AllowedMentions.none())
            self.engine.attach_battle_message(b['id'],channel.id,msg.id)

    async def raw_deleted(self,payload):
        if not authorized(getattr(payload,'guild_id',None)):return
        st=data.setting()
        if st and payload.message_id==st['panel_message_id']:
            # IMPORTANT: Never recreate panels within the deletion callback.
            # Deleting a stale panel can recursively cause unlimited new panels.
            LOG.warning('RPG panel %s was deleted. Automatic immediate repost is disabled; '
                        'restart once after investigating the deletion cause.',payload.message_id)


def register_listeners(bot):
    service=Service(bot)
    bot.add_listener(service.ready,'on_ready')
    bot.add_listener(service.raw_deleted,'on_raw_message_delete')
    return service
