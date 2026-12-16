"""Discord UI primitives for GT Bot — The Pure Run.

Private inventory, item, forge and character menus; a persistent branded game
panel. Callback handlers are provided by pure_run.GameService.
"""
from __future__ import annotations
import discord
import logging

LOG=logging.getLogger("gt_bot.run.ui")
UI_BUILD="5.0.3"

BASE='gt_bot:run'
COLOR=0xFFFFFF
DANGER=0xD94B4B

async def ephemeral(interaction,text=None,**kwargs):
    kwargs.setdefault('ephemeral',True)
    kwargs.setdefault('allowed_mentions',discord.AllowedMentions.none())
    if interaction.response.is_done():
        return await interaction.followup.send(text,**kwargs)
    return await interaction.response.send_message(text,**kwargs)


async def _report_view_error(interaction,error,item):
    """Log unexpected callback failures and acknowledge the user privately.

    Engine validation errors are handled by the service. This catches unexpected
    Discord/API/storage exceptions from *any* RPG button or select, so they do
    not disappear as silent "Interaction failed" events.
    """
    LOG.error('RPG UI callback %s failed',type(item).__name__,
              exc_info=(type(error),error,error.__traceback__))
    try:
        await ephemeral(interaction,'✕ The Pure Run could not complete that action. Please try again.')
    except Exception:
        LOG.exception('Unable to report the RPG callback error to Discord')


class RPGView(discord.ui.View):
    async def on_error(self,interaction,error,item):
        await _report_view_error(interaction,error,item)


class RPGLayoutView(discord.ui.LayoutView):
    async def on_error(self,interaction,error,item):
        await _report_view_error(interaction,error,item)


class PanelAction(discord.ui.Button):
    def __init__(self,service,action,label,emoji,row=None):
        super().__init__(label=label,emoji=emoji,style=discord.ButtonStyle.secondary,
                         custom_id=f'{BASE}:{action}:v1',row=row)
        self.service=service;self.action=action

    async def callback(self,interaction):
        await self.service.panel_action(interaction,self.action)

class RunPanel(RPGLayoutView):
    def __init__(self,service):
        super().__init__(timeout=None)
        actions=[
          PanelAction(service,'adventure','Adventure','⚔️'),
          PanelAction(service,'inventory','Inventory','🎒'),
          PanelAction(service,'forge','Forge','⚒️'),
          PanelAction(service,'pvp','PvP','🗡️'),
          PanelAction(service,'character','Character','👤'),
          PanelAction(service,'raid','Raid','🛡️'),
          PanelAction(service,'flag','Flag','🚩'),
          PanelAction(service,'trade','Trade','🔁'),
        ]
        self.add_item(discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay('## THE PURE RUN'),
                discord.ui.TextDisplay('An RPG of risk, survival and consequence. Create a character, explore dungeons, forge equipment and compete for control.'),
                accessory=discord.ui.Thumbnail('attachment://gt_bot-game-banner-white.webp', description='GT Bot logo')),
            discord.ui.Separator(visible=False),
            discord.ui.ActionRow(*actions[:4]),
            discord.ui.ActionRow(*actions[4:]),
            discord.ui.TextDisplay('-# GT Bot / THE PURE RUN • Actions and inventory are private'),
            accent_colour=COLOR,
        ))

class ClassButton(discord.ui.Button):
    def __init__(self,service,character_class):
        super().__init__(label=character_class,style=discord.ButtonStyle.secondary,
                         custom_id=None)
        self.service=service;self.character_class=character_class

    async def callback(self,interaction):
        await self.service.choose_class(interaction,self.character_class)

class ClassView(RPGView):
    def __init__(self,service):
        super().__init__(timeout=180)
        for cl in ('Warrior','Rogue','Mage'):self.add_item(ClassButton(service,cl))

class ItemSelect(discord.ui.Select):
    def __init__(self,service,items,action:str):
        self.service=service;self.action=action
        opts=[]
        for item in items[:25]:
            lab=(f'#{item["id"]} {item["rarity"]} {item["name"]}')[:100]
            desc=(f'{item["category"]} • {"Equipped" if item["equipped"] else item["location"]}')[:100]
            opts.append(discord.SelectOption(label=lab,description=desc,value=str(item['id'])))
        super().__init__(placeholder='Select an item',options=opts,min_values=1,max_values=1)

    async def callback(self,interaction):
        await self.service.item_action(interaction,self.action,int(self.values[0]))

class ItemsView(RPGView):
    def __init__(self,service,items,action:str,page:int=0):
        super().__init__(timeout=180)
        self.service,self.items,self.action,self.page=service,items,action,page
        self.pages=max(1,(len(items)+24)//25)
        if items:self.add_item(ItemSelect(service,items[page*25:page*25+25],action))
        if self.pages>1:
            self.add_item(PageButton(service,items,action,page-1,'Previous',page<=0))
            self.add_item(PageButton(service,items,action,page+1,'Next',page>=self.pages-1))

class PageButton(discord.ui.Button):
    def __init__(self,service,items,action,page,label,disabled):
        super().__init__(label=label,style=discord.ButtonStyle.secondary,disabled=disabled)
        self.service,self.items,self.action,self.page=service,items,action,page

    async def callback(self,interaction):
        await ephemeral(interaction,f'Select an item ({self.page+1}):',
                        view=ItemsView(self.service,self.items,self.action,self.page))

class InventoryAction(discord.ui.Button):
    def __init__(self,service,action,label):
        super().__init__(label=label,style=discord.ButtonStyle.secondary)
        self.service=service;self.action=action

    async def callback(self,interaction):
        await self.service.inventory_action(interaction,self.action)

class InventoryView(RPGView):
    def __init__(self,service):
        super().__init__(timeout=180)
        for action,label in [('inspect','Details'),('equip','Equip / Unequip'),
                             ('dismantle','Dismantle'),('overflow','Claim Overflow')]:
            self.add_item(InventoryAction(service,action,label))

class ConfirmDismantle(RPGView):
    def __init__(self,service,user_id,item_id):
        super().__init__(timeout=60)
        self.service,self.user_id,self.item_id=service,user_id,item_id
        self.used=False

    @discord.ui.button(label='Dismantle Item',style=discord.ButtonStyle.danger)
    async def yes(self,interaction,button):
        if interaction.user.id!=self.user_id or self.used:
            return await ephemeral(interaction,'✕ Not your confirmation or already used.')
        self.used=True
        await self.service.dismantle(interaction,self.item_id)

    @discord.ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
    async def no(self,interaction,button):
        await ephemeral(interaction,'Canceled.')
        self.stop()

class ForgeCategory(discord.ui.Select):
    def __init__(self,view):
        self.owner=view
        super().__init__(placeholder='Item category',min_values=1,max_values=1,
          options=[discord.SelectOption(label=k,value=k) for k in ('Weapon','Armor','Accessory','Potion')])
    async def callback(self,interaction):
        self.owner.category=self.values[0]
        await interaction.response.defer()

class ForgeTier(discord.ui.Select):
    def __init__(self,view):
        self.owner=view
        super().__init__(placeholder='Forge tier',min_values=1,max_values=1,
            options=[discord.SelectOption(label=f'Tier {i} — {c} crystals (Lv {level}+)',value=str(i))
                     for i,(c,level) in enumerate(zip((20,100,400,1600),(1,8,15,25)),1)])
    async def callback(self,interaction):
        self.owner.tier=int(self.values[0])
        await interaction.response.defer()

class ForgeView(RPGView):
    def __init__(self,service,user_id):
        super().__init__(timeout=180)
        self.service,self.user_id,self.category,self.tier=service,user_id,None,None
        self.add_item(ForgeCategory(self))
        self.add_item(ForgeTier(self))

    @discord.ui.button(label='Forge',style=discord.ButtonStyle.primary,emoji='⚒️')
    async def forge(self,interaction,button):
        if interaction.user.id!=self.user_id:
            return await ephemeral(interaction,'✕ Not your forge session.')
        if self.category is None or self.tier is None:
            return await ephemeral(interaction,'✕ Select category and tier first.')
        await self.service.forge(interaction,self.category,self.tier)

class UserPicker(discord.ui.UserSelect):
    def __init__(self,service,action):
        self.service,self.action=service,action
        super().__init__(placeholder='Choose another member',min_values=1,max_values=1)

    async def callback(self,interaction):
        await self.service.select_user(interaction,self.action,self.values[0])

class UserPickerView(RPGView):
    def __init__(self,service,action):
        super().__init__(timeout=180)
        self.add_item(UserPicker(service,action))

class InviteButton(discord.ui.Button):
    def __init__(self,service,battle_id,accept):
        super().__init__(label='Accept' if accept else 'Decline',
            custom_id=f'{BASE}:pvp:{battle_id}:{int(accept)}',
            style=discord.ButtonStyle.danger if accept else discord.ButtonStyle.secondary)
        self.service=service;self.battle_id=battle_id;self.accept=accept

    async def callback(self,interaction):
        await self.service.respond_pvp(interaction,self.battle_id,self.accept)

class PvPInviteView(RPGView):
    def __init__(self,service,battle_id):
        super().__init__(timeout=None)
        self.add_item(InviteButton(service,battle_id,True))
        self.add_item(InviteButton(service,battle_id,False))

class RaidButton(discord.ui.Button):
    def __init__(self,service):
        super().__init__(label='Join Raid',style=discord.ButtonStyle.primary)
        self.service=service
    async def callback(self,interaction):
        await self.service.join_raid(interaction)

class RaidView(RPGView):
    def __init__(self,service):
        super().__init__(timeout=180);self.add_item(RaidButton(service))

class FlagButton(discord.ui.Button):
    def __init__(self,service,attack:bool):
        super().__init__(label='Attack Flag' if attack else 'Claim Flag',
                         style=discord.ButtonStyle.danger if attack else discord.ButtonStyle.primary)
        self.service=service;self.attack=attack
    async def callback(self,interaction):
        await self.service.flag_action(interaction,self.attack)

class FlagView(RPGView):
    def __init__(self,service):
        super().__init__(timeout=180)
        for b in (False,True):self.add_item(FlagButton(service,b))

class TradeItemSelect(discord.ui.Select):
    def __init__(self,service,partner,items,trade_id=None):
        super().__init__(placeholder='Select the item you offer',min_values=1,max_values=1,
            options=[discord.SelectOption(label=f'{i["rarity"]} {i["name"]} (#{i["id"]})'[:100],value=str(i['id']))
                     for i in items[:25]])
        self.service,self.partner,self.trade_id=service,partner,trade_id
    async def callback(self,interaction):
        await self.service.trade_item(interaction,self.partner,self.trade_id,int(self.values[0]))

class TradeItemPageButton(discord.ui.Button):
    def __init__(self,service,partner,items,trade_id,page,label):
        super().__init__(label=label,style=discord.ButtonStyle.secondary,row=1)
        self.service,self.partner,self.items,self.trade_id,self.page=service,partner,items,trade_id,page
    async def callback(self,interaction):
        await ephemeral(interaction,f'Trade offer items (page {self.page+1}):',
                        view=TradeItemView(self.service,self.partner,self.items,self.trade_id,self.page))

class TradeItemView(RPGView):
    def __init__(self,service,partner,items,trade_id=None,page=0):
        super().__init__(timeout=180)
        page=max(0,min(page,max(0,(len(items)-1)//25)))
        part=items[page*25:page*25+25]
        if part:self.add_item(TradeItemSelect(service,partner,part,trade_id))
        if page>0:self.add_item(TradeItemPageButton(service,partner,items,trade_id,page-1,'Previous'))
        if (page+1)*25<len(items):
            self.add_item(TradeItemPageButton(service,partner,items,trade_id,page+1,'Next'))

class TradeChoice(discord.ui.Button):
    def __init__(self,service,trade_id,action):
        super().__init__(label={'choose':'Offer your item','confirm':'Confirm','cancel':'Cancel'}[action],
           style=discord.ButtonStyle.danger if action=='cancel' else discord.ButtonStyle.secondary,
           custom_id=f'{BASE}:trade:{trade_id}:{action}')
        self.service,self.trade_id,self.action=service,trade_id,action
    async def callback(self,interaction):
        await self.service.trade_action(interaction,self.trade_id,self.action)

class TradeView(RPGView):
    def __init__(self,service,trade_id):
        super().__init__(timeout=None)
        for action in ('choose','confirm','cancel'):self.add_item(TradeChoice(service,trade_id,action))
