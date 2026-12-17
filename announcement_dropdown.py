"""Persistent read-only announcement dropdowns with private option responses."""
import json
import discord
import config


def parse_options(text):
    options=[]
    for line in text.splitlines():
        if not line.strip(): continue
        label,sep,response=line.partition('|')
        label=label.strip(); response=response.strip()
        if not sep or not 1<=len(label)<=100 or not 1<=len(response)<=1500:
            raise ValueError('Each line must be Label | Response (label 1–100, response 1–1500 characters).')
        options.append((label,response))
    if len(options)>25 or len({x[0].casefold() for x in options})!=len(options): raise ValueError('Use up to 25 unique labels.')
    return options

class Menu(discord.ui.Select):
    def __init__(self, options, menu_id=None):
        self.menu_id=menu_id; self.responses=options
        super().__init__(placeholder='Choose an option',custom_id=f'gt_bot:announcement:menu:{menu_id}' if menu_id else 'gt_bot:announcement:preview',options=[discord.SelectOption(label=x[0],value=str(i)) for i,x in enumerate(options)])
    async def callback(self,i):
        st=config.get_settings()
        if not st or i.guild_id!=st.guild_id: return await i.response.send_message('Menu unavailable.',ephemeral=True)
        try: response=self.responses[int(self.values[0])][1]
        except (ValueError,IndexError): return await i.response.send_message('Invalid selection.',ephemeral=True)
        await i.response.send_message(response,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

class PersistentMenu(discord.ui.LayoutView):
    def __init__(self,options,mid):
        super().__init__(timeout=None); self.add_item(discord.ui.ActionRow(Menu(options,mid)))


def restore(bot):
    st=config.get_settings()
    if not st: return
    with config.connect() as c: rows=c.execute('SELECT id,options FROM announcement_menus WHERE guild_id=?',(st.guild_id,)).fetchall()
    for row in rows: bot.add_view(PersistentMenu(json.loads(row['options']),row['id']))


def save(guild_id,options):
    with config.connect() as c: return c.execute('INSERT INTO announcement_menus(guild_id,options) VALUES(?,?)',(guild_id,json.dumps(options))).lastrowid
