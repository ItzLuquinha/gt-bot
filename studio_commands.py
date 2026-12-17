"""Guild-scoped reminders, entry roles and coin flips."""
from datetime import datetime, timezone
import asyncio
import logging
import secrets
import json
import discord
from discord.ext import commands, tasks
import config
import studio_store as store

LOG=logging.getLogger('gt_bot.studio')

def authorized(guild):
    st=config.get_settings()
    return bool(st and guild and guild.id==st.guild_id)

def can_schedule(member,channel):
    return bool(authorized(member.guild) and channel.permissions_for(member).send_messages and (member.guild_permissions.administrator or member.guild_permissions.manage_messages))

class ReminderModal(discord.ui.Modal, title='GT Bot · Schedule reminder'):
    when=discord.ui.TextInput(label='First delivery (YYYY-MM-DD HH:MM UTC)',max_length=16,placeholder='2026-12-25 15:00')
    message=discord.ui.TextInput(label='Reminder message',style=discord.TextStyle.paragraph,max_length=1700)
    async def on_submit(self,i):
        v=self.panel
        if not v.allowed(i): return await i.response.send_message('Not your reminder or permissions changed.',ephemeral=True)
        try:
            first=datetime.strptime(self.when.value,'%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
            if first<=datetime.now(timezone.utc): raise ValueError('Choose a future UTC date and time.')
            mode=v.mode if v.loop else 'once'
            if mode=='days' and not v.days: raise ValueError('Select weekdays.')
            if mode=='days' and first.weekday() not in v.days: raise ValueError('The first delivery must be on a selected weekday.')
            if v.ping and v.ping_id:
                target=i.guild.get_member(v.ping_id)
                if not target or target.bot or not i.channel.permissions_for(target).view_channel: raise ValueError('Choose a human member who can view this channel.')
            with config.connect() as c:
                if c.execute('SELECT count(*) FROM reminders WHERE guild_id=? AND owner_id=? AND active=1',(i.guild_id,i.user.id)).fetchone()[0]>=50: raise ValueError('Maximum 50 active reminders per owner.')
                rid=c.execute('INSERT INTO reminders(guild_id,channel_id,owner_id,ping_id,message,next_at,repeat_mode,weekdays) VALUES(?,?,?,?,?,?,?,?)',(i.guild_id,i.channel_id,i.user.id,(v.ping_id or i.user.id) if v.ping else None,self.message.value,int(first.timestamp()),mode,json.dumps(sorted(v.days)))).lastrowid
        except ValueError as e: return await i.response.send_message(str(e),ephemeral=True)
        v.stop()
        await i.response.send_message(f'Reminder #{rid} saved • {store.stamp(first)} • {mode}',ephemeral=True)

class ReminderPanel(discord.ui.View):
    def __init__(self,owner,guild,channel):
        super().__init__(timeout=600); self.owner=owner; self.guild=guild; self.channel=channel; self.mode='once'; self.loop=False; self.ping=False; self.ping_id=None; self.days=set()
    def allowed(self,i): return i.user.id==self.owner and i.guild_id==self.guild and i.channel_id==self.channel and can_schedule(i.user,i.channel)
    async def interaction_check(self,i):
        if self.allowed(i): return True
        await i.response.send_message('This panel is private to its creator.',ephemeral=True); return False
    def summary(self):
        return f'**Schedule a reminder**\nChannel: <#{self.channel}>\nFrequency: {self.mode} • Loop: {self.loop} • Ping user: {self.ping}\nWeekdays: {", ".join(["Mon Tue Wed Thu Fri Sat Sun".split()[d] for d in sorted(self.days)]) or "Any"}\nAll times are UTC. Select options, then enter the date and message.'
    async def refresh(self,i): await i.response.edit_message(content=self.summary(),view=self,allowed_mentions=discord.AllowedMentions.none())
    @discord.ui.select(placeholder='Frequency',options=[discord.SelectOption(label=x,value=y) for x,y in [('One time','once'),('Hourly','hourly'),('Daily','daily'),('Weekly','weekly'),('Selected weekdays','days')]],row=0)
    async def frequency(self,i,select):
        self.mode=select.values[0]; self.loop=self.mode!='once'; await self.refresh(i)
    @discord.ui.select(placeholder='Choose weekdays (for selected weekdays)',min_values=0,max_values=7,options=[discord.SelectOption(label=x,value=str(n)) for n,x in enumerate(['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'])],row=1)
    async def weekdays(self,i,select): self.days={int(x) for x in select.values}; await self.refresh(i)
    @discord.ui.select(cls=discord.ui.UserSelect,placeholder='Optional ping recipient (default: you)',min_values=0,max_values=1,row=2)
    async def recipient(self,i,select): self.ping_id=select.values[0].id if select.values else None; await self.refresh(i)
    @discord.ui.button(label='Toggle ping',row=3)
    async def ping_toggle(self,i,button): self.ping=not self.ping; await self.refresh(i)
    @discord.ui.button(label='Toggle loop',row=3)
    async def loop_toggle(self,i,button):
        self.loop=not self.loop
        if self.loop and self.mode=='once': self.mode='daily'
        await self.refresh(i)
    @discord.ui.button(label='Set date & message',style=discord.ButtonStyle.success,row=3)
    async def create(self,i,button):
        modal=ReminderModal(); modal.panel=self; await i.response.send_modal(modal)
    @discord.ui.button(label='My reminders',row=4)
    async def listing(self,i,button):
        with config.connect() as c: rows=c.execute('SELECT id,next_at,repeat_mode FROM reminders WHERE guild_id=? AND owner_id=? AND active=1 ORDER BY next_at LIMIT 50',(i.guild_id,i.user.id)).fetchall()
        await i.response.send_message(('\n'.join(f'#{r[0]} • <t:{r[1]}:f> • {r[2]}' for r in rows) or 'No active reminders.')[:1900],ephemeral=True)
    @discord.ui.button(label='Cancel reminder',row=4)
    async def cancel_saved(self,i,button):
        class Cancel(discord.ui.Modal,title='Cancel reminder'):
            rid=discord.ui.TextInput(label='Reminder ID',max_length=18)
            async def on_submit(inner,j):
                if not self.allowed(j): return await j.response.send_message('Not authorized.',ephemeral=True)
                if not inner.rid.value.isdecimal(): return await j.response.send_message('Enter a numeric ID.',ephemeral=True)
                with config.connect() as c: count=c.execute('UPDATE reminders SET active=0 WHERE id=? AND guild_id=? AND owner_id=? AND active=1',(int(inner.rid.value),j.guild_id,j.user.id)).rowcount
                await j.response.send_message('Canceled.' if count else 'Reminder not found.',ephemeral=True)
        await i.response.send_modal(Cancel())

async def entry_role(member):
    if member.bot or not authorized(member.guild): return
    role_id=store.settings()['entry_role_id']; role=member.guild.get_role(role_id) if role_id else None; me=member.guild.me
    st=config.get_settings()
    if not role or not me or role.id==st.quarantine_role_id or role.is_default() or role.managed or role>=me.top_role or not me.guild_permissions.manage_roles: return
    from security import ELEVATED_ROLE_PERMISSIONS
    if any(getattr(role.permissions,p,False) for p in ELEVATED_ROLE_PERMISSIONS): return
    import quarantine_store
    if quarantine_store.get(member.guild.id,member.id): return
    try: await member.add_roles(role,reason='GT Bot entry role')
    except (discord.Forbidden,discord.HTTPException): LOG.exception('Entry role assignment failed for %s',member.id)


def register_commands(bot):
    bot.add_listener(entry_role,'on_member_join')
    @tasks.loop(seconds=15)
    async def delivery():
        now=int(datetime.now(timezone.utc).timestamp())
        with config.connect() as c: rows=c.execute('SELECT * FROM reminders WHERE active=1 AND next_at<=? ORDER BY next_at LIMIT 50',(now,)).fetchall()
        for row in rows:
            guild=bot.get_guild(row['guild_id']); channel=guild.get_channel(row['channel_id']) if authorized(guild) else None
            try:
                if channel is None: raise ValueError('Channel unavailable')
                actor=await guild.fetch_member(row['owner_id'])
                if not can_schedule(actor,channel): raise ValueError('Creator no longer authorized')
                ping=guild.get_member(row['ping_id']) if row['ping_id'] else None
                if ping and not channel.permissions_for(ping).view_channel: ping=None
                text=(f'<@{ping.id}> ' if ping else '')+row['message']
                with config.connect() as c:
                    if not c.execute('SELECT 1 FROM reminders WHERE id=? AND active=1 AND next_at=?',(row['id'],row['next_at'])).fetchone(): continue
                await channel.send(text,allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[ping] if ping else False,replied_user=False))
            except (discord.HTTPException,ValueError):
                LOG.warning('Reminder %s delivery failed',row['id'])
                with config.connect() as c: c.execute('UPDATE reminders SET failures=failures+1,active=CASE WHEN failures>=4 THEN 0 ELSE active END WHERE id=?',(row['id'],))
                continue
            nxt=store.next_occurrence(row['next_at'],row['repeat_mode'],json.loads(row['weekdays']),now)
            with config.connect() as c: c.execute('UPDATE reminders SET next_at=?,active=CASE WHEN ? IS NULL THEN 0 ELSE active END,failures=0 WHERE id=?',(nxt or row['next_at'],nxt,row['id']))
    @delivery.before_loop
    async def ready(): await bot.wait_until_ready()
    async def start():
        if not delivery.is_running(): delivery.start()
    bot.add_listener(start,'on_ready')
    @bot.command(name='reminder')
    @commands.guild_only()
    async def reminder(ctx):
        if not can_schedule(ctx.author,ctx.channel): return await ctx.send('Insufficient permissions.')
        try: await ctx.message.delete()
        except discord.HTTPException: pass
        # A prefix message cannot be ephemeral. DM is avoided because channel select context matters; use a private slash panel instead.
        await ctx.send('Use the button to open your private reminder panel.',view=ReminderLaunch(ctx.author.id,ctx.guild.id,ctx.channel.id),delete_after=60)
    @bot.command(name='coinflip',aliases=['flipcoin','flip-a-coin'])
    @commands.guild_only()
    async def coin(ctx):
        if authorized(ctx.guild): await ctx.send(secrets.choice(('Heads','Tails')))
    st=config.get_settings()
    if st:
        guild=discord.Object(id=st.guild_id)
        @bot.tree.command(name='logexception',description='Exclude or restore a member in message activity logs',guild=guild)
        @discord.app_commands.default_permissions(administrator=True)
        async def log_exception(i:discord.Interaction,member:discord.Member,exclude:bool=True):
            if not authorized(i.guild) or not i.user.guild_permissions.administrator: return await i.response.send_message('Administrator only.',ephemeral=True)
            with config.connect() as c:
                if exclude: c.execute('INSERT OR IGNORE INTO log_exceptions(guild_id,user_id) VALUES(?,?)',(i.guild_id,member.id))
                else: c.execute('DELETE FROM log_exceptions WHERE guild_id=? AND user_id=?',(i.guild_id,member.id))
            await i.response.send_message(f'Message activity logging {"disabled" if exclude else "restored"} for {member.display_name}. Security and moderation records are retained.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        @bot.tree.command(name='reminder',description='Create or manage scheduled reminders',guild=guild)
        async def reminder_slash(i:discord.Interaction):
            if not can_schedule(i.user,i.channel): return await i.response.send_message('Insufficient permissions.',ephemeral=True)
            v=ReminderPanel(i.user.id,i.guild_id,i.channel_id); await i.response.send_message(v.summary(),view=v,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        @bot.tree.command(name='flipcoin',description='Flip a coin',guild=guild)
        async def flip_alias(i:discord.Interaction):
            if authorized(i.guild): await i.response.send_message(secrets.choice(('Heads','Tails')))
        @bot.tree.command(name='coinflip',description='Flip a coin',guild=guild)
        async def coin_slash(i:discord.Interaction):
            if authorized(i.guild): await i.response.send_message(secrets.choice(('Heads','Tails')))

class ReminderLaunch(discord.ui.View):
    def __init__(self,owner,guild,channel): super().__init__(timeout=60); self.owner=owner; self.guild=guild; self.channel=channel
    @discord.ui.button(label='Open reminder panel')
    async def launch(self,i,button):
        if i.user.id!=self.owner or not can_schedule(i.user,i.channel): return await i.response.send_message('Not authorized.',ephemeral=True)
        v=ReminderPanel(self.owner,self.guild,self.channel); await i.response.send_message(v.summary(),view=v,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        try: await i.message.delete()
        except discord.HTTPException: pass
