"""GT Bot 4.1: private image-code verification and obvious honeypot channel.

The verifier uses ephemeral Discord interactions, a volatile 2-minute code, and
SQLite lockouts. The honeypot delegates punishment to the EXISTING quarantine
service to preserve its role snapshots, expiry and recovery rules.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import io
import logging
from pathlib import Path
import random

import discord
from PIL import Image, ImageDraw, ImageFont

import config
import studio_store
import verification_roles
import quarantine_store
from moderation import protected_staff
import security_store as store
from panel_recovery import classify_panel
from verification_core import ChallengeManager, CODE_TTL, MAX_ATTEMPTS
import v4_store

LOG = logging.getLogger('gt_bot.security')
BANNER = Path(__file__).resolve().parent / 'assets' / 'gt_bot-verify-banner-white.webp'
BANNER_NAME = 'gt_bot-verify-banner-white.webp'
HONEYPOT_BANNER = Path(__file__).resolve().parent / 'assets' / 'gt_bot-honeypot-banner-white.webp'
HONEYPOT_BANNER_NAME = 'gt_bot-honeypot-banner-white.webp'
GT_BOT_ACCENT = 0xFFFFFF
TRAP_WARNING = ('SECURITY TEST — DO NOT POST. Sending any message here triggers a 24-hour quarantine. '
                'This is an intentionally restricted security-test channel.')
ELEVATED_ROLE_PERMISSIONS = (
    'administrator', 'manage_guild', 'manage_roles', 'manage_channels',
    'ban_members', 'kick_members', 'moderate_members', 'manage_webhooks',
    'manage_messages', 'mention_everyone', 'manage_permissions',
)
RECONCILE_SECONDS = 150


def authorized(guild_id: int | None) -> bool:
    settings = config.get_settings()
    return bool(settings and settings.guild_id == guild_id)


def is_exempt(member) -> bool:
    """Honeypot only applies to ordinary human members, never staff or bots."""
    return bool(member.bot or member.id == member.guild.owner_id or
                member.guild_permissions.administrator or
                protected_staff(member, config.get_staff_roles()))


def human_code_image(code: str) -> io.BytesIO:
    """Create white verification artwork on a fully transparent canvas."""
    w, h = 560, 190
    img = Image.new('RGBA', (w, h), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    soft_white = (255, 255, 255, 220)
    draw.rounded_rectangle((8, 8, w-9, h-9), radius=14, outline=soft_white, width=2)
    draw.rectangle((24, 23, 28, 52), fill=white)
    try:
        title_font = ImageFont.load_default(size=21)
        code_font = ImageFont.load_default(size=56)
        note_font = ImageFont.load_default(size=17)
    except TypeError:  # older compatible Pillow releases
        title_font = code_font = note_font = ImageFont.load_default()
    draw.text((40, 24), 'GT Bot   /   VERIFY', font=title_font, fill=white)
    # Render characters separately with minor offsets, keeping all text readable.
    rng = random.SystemRandom()
    for index, char in enumerate(code):
        x = 55 + index * 76
        y = 69 + rng.randint(-4, 4)
        draw.text((x, y), char, font=code_font, fill=white, stroke_width=0)
        draw.line((x + 4, 135, x + 52, 135), fill=soft_white, width=1)
    draw.text((39, 158), 'Enter this code within 2 minutes. Five attempts maximum.',
              font=note_font, fill=soft_white)
    result = io.BytesIO()
    img.save(result, format='PNG', optimize=True)
    result.seek(0)
    return result


async def private(interaction, text: str) -> None:
    allowed = discord.AllowedMentions.none()
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=allowed)
    else:
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=allowed)


class CodeModal(discord.ui.Modal, title='GT Bot · Enter verification code'):
    answer = discord.ui.TextInput(label='6-character code', placeholder='Enter the code in the image',
                                  style=discord.TextStyle.short, min_length=6,
                                  max_length=6, required=True)

    def __init__(self, service, owner_id: int, nonce: str):
        super().__init__(timeout=CODE_TTL)
        self.service, self.owner_id, self.nonce = service, owner_id, nonce

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await private(interaction, '✕ This code belongs to another member.')
            return
        try:
            result = await self.service.submit(interaction, self.nonce, str(self.answer.value))
        except Exception:
            LOG.exception('Verification submission failed')
            result = '✕ Verification unavailable. Try again later.'
        await private(interaction, result)


class CodeEntry(discord.ui.View):
    def __init__(self, service, owner_id: int, nonce: str):
        super().__init__(timeout=CODE_TTL + 10)
        self.service, self.owner_id, self.nonce = service, owner_id, nonce

    @discord.ui.button(label='Enter Code', style=discord.ButtonStyle.primary, emoji='🔑')
    async def enter(self, interaction: discord.Interaction, button):
        if interaction.user.id != self.owner_id or not authorized(getattr(interaction, 'guild_id', None)):
            await private(interaction, '✕ This verification is not yours.')
            return
        active = self.service.challenges.pending.get((interaction.guild_id, interaction.user.id))
        if (not active or active.nonce != self.nonce or
                self.service.challenges.clock() >= active.expires_at):
            await private(interaction, '✕ Verification code expired. Click Verify again.')
            return
        await interaction.response.send_modal(CodeModal(self.service, self.owner_id, self.nonce))


class VerifyButton(discord.ui.Button):
    def __init__(self, service):
        super().__init__(label='Verify', style=discord.ButtonStyle.primary,
                         emoji='✅', custom_id='gt_bot:verify:open:v1')
        self.service = service

    async def callback(self, interaction: discord.Interaction):
        try:
            await self.service.start_challenge(interaction)
        except Exception:
            LOG.exception('Verification interaction failed')
            try:
                await private(interaction, '✕ Verification unavailable.')
            except discord.HTTPException:
                LOG.warning('Verification error response could not be sent')


class VerificationPanel(discord.ui.LayoutView):
    def __init__(self, service):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay('## Account Verification'),
                discord.ui.TextDisplay('Verify your account to receive access to the community.'),
                accessory=discord.ui.Thumbnail(f'attachment://{BANNER_NAME}', description='GT Bot logo')),
            discord.ui.Separator(visible=False),
            discord.ui.TextDisplay('-# GT Bot • Security system'),
            discord.ui.ActionRow(VerifyButton(service)),
            accent_colour=GT_BOT_ACCENT,
        ))



class HoneypotWarningPanel(discord.ui.LayoutView):
    """Noninteractive, explicitly labelled warning; logo beside warning heading."""
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay('## SECURITY TEST'),
                discord.ui.TextDisplay('**DO NOT SEND MESSAGES IN THIS CHANNEL.**'),
                accessory=discord.ui.Thumbnail(f'attachment://{HONEYPOT_BANNER_NAME}', description='GT Bot logo')),
            discord.ui.TextDisplay('Any message triggers a **24-hour quarantine**. This is a clearly marked security test, not a verification channel.'),
            discord.ui.Separator(visible=False),
            discord.ui.TextDisplay('-# GT Bot • Server security'),
            accent_colour=0xFFFFFF,
        ))

class SecurityService:
    def __init__(self, bot, quarantine, audit):
        self.bot, self.quarantine, self.audit = bot, quarantine, audit
        self.challenges = ChallengeManager()
        self.user_locks: dict[int, asyncio.Lock] = {}
        self.configuration_lock = asyncio.Lock()
        self.verify_panel_creation_attempted = False
        self.verify_stale_checked = set()
        self.verify_bound_message_id = None
        self.honeypot_warning_creation_attempted = False
        self.honeypot_warning_stale_checked = set()
        self.honeypot_locks: dict[int, asyncio.Lock] = {}
        self.task: asyncio.Task | None = None
        bot.add_view(VerificationPanel(self))

    def verify_role(self, guild):
        st = store.get_security()
        if not (authorized(guild.id) and st.verify_channel_id and st.verified_role_id):
            return None
        role = guild.get_role(st.verified_role_id)
        me = guild.me
        if (not role or not me or role.is_default() or role.managed or
                any(getattr(role.permissions, name, False) for name in ELEVATED_ROLE_PERMISSIONS) or
                not me.guild_permissions.manage_roles or role >= me.top_role):
            return None
        quarantine_id = config.get_settings().quarantine_role_id
        if role.id == quarantine_id:
            return None
        return role

    def eligible(self, guild, member, role) -> str | None:
        if not authorized(guild.id) or not role:
            return '✕ Verification is not configured.'
        if getattr(member, 'bot', False):
            return '✕ Bots cannot verify.'
        try:
            if verification_roles.complete(member,role):
                return '✓ Already verified.'
        except ValueError as exc:
            return str(exc)
        quarantine_id = config.get_settings().quarantine_role_id
        if (quarantine_store.get(guild.id, member.id) is not None or
                any(r.id == quarantine_id for r in member.roles)):
            return '✕ Verification is unavailable while quarantined.'
        return None

    async def start_challenge(self, interaction):
        guild = interaction.guild
        st = store.get_security()
        if (guild is None or not authorized(guild.id) or
                interaction.channel_id != st.verify_channel_id):
            await private(interaction, '✕ Verification panel is not active here.')
            return
        lock = self.user_locks.setdefault(interaction.user.id, asyncio.Lock())
        async with lock:
            role = self.verify_role(guild)
            # No trust in stale interaction membership if guild join/leave changed.
            try:
                member = await guild.fetch_member(interaction.user.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await private(interaction, '✕ Unable to verify membership.')
                return
            failure = self.eligible(guild, member, role)
            if failure:
                await private(interaction, failure)
                return
            remaining = self.challenges.remaining_lockout(guild.id, member.id)
            if remaining:
                await private(interaction, f'✕ Verification locked. Try again in {remaining // 60 + 1}m.')
                return
            _, challenge = self.challenges.issue(guild.id, member.id)
            if not challenge:
                await private(interaction, '✕ Verification temporarily locked.')
                return
            image = human_code_image(challenge.code)
            await interaction.response.send_message(
                'Enter the six characters shown in the image.',
                file=discord.File(image, filename='gt_bot-verification.png'),
                view=CodeEntry(self, member.id, challenge.nonce),
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def submit(self, interaction, nonce: str, answer: str) -> str:
        guild = interaction.guild
        if guild is None or not authorized(guild.id):
            return '✕ Verification unavailable.'
        lock = self.user_locks.setdefault(interaction.user.id, asyncio.Lock())
        async with lock:
            role = self.verify_role(guild)
            try:
                member = await guild.fetch_member(interaction.user.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return '✕ Unable to verify membership.'
            failure = self.eligible(guild, member, role)
            if failure:
                self.challenges.invalidate(guild.id, member.id)
                return failure
            status = self.challenges.validate(guild.id, member.id, nonce, answer)
            if status == 'missing' or status == 'expired':
                return '✕ Code expired or invalid. Click Verify again.'
            if status == 'wrong':
                active = self.challenges.pending.get((guild.id, member.id))
                left = MAX_ATTEMPTS - (active.attempts if active else MAX_ATTEMPTS)
                return f'✕ Incorrect code. {left} attempts left.'
            if status in {'locked', 'cooldown'}:
                return '✕ Too many attempts. Try again in 15 minutes.'
            try:
                await verification_roles.apply(member, role, 'GT Bot verification completed')
            except (discord.Forbidden, discord.HTTPException, ValueError):
                LOG.exception('Could not grant verified role to %s', member.id)
                return '✕ Could not assign Verified role. Contact staff.'
            # Treat successful Discord role assignment as the transaction commit.
            self.challenges.consume(guild.id, member.id, nonce)
        try:
            await self.log(guild, f'Verified member: <@{member.id}> | Role: {studio_store.role_text(guild,role.id)}')
        except Exception:
            LOG.exception('Verification succeeded but logging failed for %s', member.id)
        return '✓ Verified. Welcome!'

    async def log(self, guild, text: str) -> bool:
        try:
            settings = config.get_settings()
            if not settings or guild.id != settings.guild_id:
                return False
            channel = guild.get_channel(settings.log_channel_id)
            if channel is None:
                LOG.warning('Moderation log channel missing for security event: %s', text)
                return False
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            return True
        except Exception:
            LOG.exception('Could not post security event: %s', text)
            return False

    async def ensure_panel(self, guild) -> None:
        st = store.get_security()
        if not st.verify_channel_id and not st.verified_role_id:
            return
        role = self.verify_role(guild)
        channel = guild.get_channel(st.verify_channel_id) if st.verify_channel_id else None
        if not role or not isinstance(channel, discord.TextChannel):
            LOG.error('Verification configuration invalid: channel, role, or bot role hierarchy')
            return
        me = guild.me
        perms = channel.permissions_for(me)
        if not perms.send_messages or not perms.attach_files or not perms.view_channel:
            LOG.error('Verification panel channel %s needs Send Messages, Attach Files and View Channel',channel.id)
            return
        if not channel.permissions_for(guild.default_role).view_channel:
            LOG.warning('Unverified members may not see verification channel %s; check View Channel permission', channel.id)
        mid=st.verify_panel_message_id
        if mid:
            try:
                msg=await channel.fetch_message(mid)
            except discord.NotFound:
                LOG.warning('Saved verification panel %s missing; limited to one replacement per process.',mid)
            except (discord.Forbidden,discord.HTTPException):
                LOG.exception('Could not check verification panel %s; preserving without repost.',mid)
                return
            else:
                if msg.author.id != self.bot.user.id:
                    LOG.error('Saved verification panel %s is not authored by GT Bot; keeping it.',mid)
                    return
                state=classify_panel(msg,self.bot.user.id,{'gt_bot:verify:open:v1'},BANNER_NAME)
                if getattr(self,'verify_bound_message_id',None)!=msg.id:
                    self.bot.add_view(VerificationPanel(self),message_id=msg.id)
                    self.verify_bound_message_id=msg.id
                if state == 'stale' and mid not in self.verify_stale_checked:
                    self.verify_stale_checked.add(mid)
                    try:
                        await msg.edit(view=VerificationPanel(self),
                            attachments=[discord.File(BANNER, filename=BANNER_NAME)],
                            allowed_mentions=discord.AllowedMentions.none())
                        LOG.warning('Verification panel %s repaired IN PLACE.',mid)
                    except (discord.Forbidden,discord.HTTPException,ValueError,TypeError):
                        LOG.exception('Cannot repair verification panel %s; leaving it intact.',mid)
                else:
                    LOG.debug('Verification panel %s preserved (%s).',mid,state)
                return
        if self.verify_panel_creation_attempted:
            LOG.debug('Verification panel replacement suppressed; already attempted this process.')
            return
        if not BANNER.is_file():
            LOG.error('Missing verification banner: %s',BANNER)
            return
        self.verify_panel_creation_attempted=True
        try:
            msg=await channel.send(view=VerificationPanel(self),
                                   file=discord.File(BANNER,filename=BANNER_NAME),
                                   allowed_mentions=discord.AllowedMentions.none())
            store.set_panel_message(channel.id,msg.id)
            self.bot.add_view(VerificationPanel(self),message_id=msg.id)
            self.verify_bound_message_id=msg.id
            LOG.info('Verification panel created ONCE and buttons bound in %s, message %s',
                     channel.id,msg.id)
        except (discord.Forbidden,discord.HTTPException):
            LOG.exception('Cannot publish verification panel; automatic retries disabled.')

    def honeypot_channel(self, guild):
        st = store.get_security()
        settings = config.get_settings()
        if not settings or not authorized(guild.id) or not st.honeypot_channel_id:
            return None
        disallowed = {settings.log_channel_id, st.verify_channel_id}
        community = v4_store.get_community()
        disallowed.update((community.ticket_panel_channel_id, community.ticket_log_channel_id,
                           community.welcome_channel_id))
        disallowed.update(v4_store.list_lock_targets())
        if st.honeypot_channel_id in disallowed:
            LOG.error('Honeypot channel conflicts with verification, logs, welcome, tickets or lockdown')
            return None
        channel = guild.get_channel(st.honeypot_channel_id)
        if not isinstance(channel, discord.TextChannel):
            LOG.error('Configured honeypot channel not found: %s', st.honeypot_channel_id)
            return None
        quarantine_id = settings.quarantine_role_id
        role = guild.get_role(quarantine_id) if quarantine_id else None
        if not role or not guild.me or role >= guild.me.top_role or role.managed or role.is_default():
            LOG.error('Honeypot requires a valid manageable Quarantine role')
            return None
        return channel

    async def enforce_honeypot(self, guild) -> None:
        channel = self.honeypot_channel(guild)
        if channel is None:
            return
        bot_member = guild.me
        if (not channel.permissions_for(bot_member).manage_roles or
                not channel.permissions_for(bot_member).view_channel):
            LOG.error('Honeypot channel %s requires GT Bot Manage Roles and View Channel', channel.id)
            return
        quarantine_role = guild.get_role(config.get_settings().quarantine_role_id)
        async def update(target, view: bool, send: bool):
            old = channel.overwrites_for(target)
            history = view  # The visible warning must be readable by members.
            if (old.view_channel is view and old.send_messages is send and
                    getattr(old, 'read_message_history', None) is history):
                return
            overwrite = discord.PermissionOverwrite.from_pair(*old.pair())
            overwrite.view_channel = view
            overwrite.send_messages = send
            overwrite.read_message_history = history
            await channel.set_permissions(target, overwrite=overwrite,
                                          reason='GT Bot honeypot channel access')
        try:
            # The trap is openly advertised, and ordinary members may see/write.
            await update(guild.default_role, True, True)
            for role in guild.roles:
                if role.id in (guild.default_role.id, quarantine_role.id):
                    continue
                old = channel.overwrites_for(role)
                if (old.view_channel is False or old.send_messages is False or
                        getattr(old, 'read_message_history', None) is False):
                    await update(role, True, True)
            # Quarantined members must never be exposed by the @everyone allow.
            await update(quarantine_role, False, False)
            # Do not override deliberate member-specific moderation restrictions.
            if getattr(channel, 'topic', None) != TRAP_WARNING:
                await channel.edit(topic=TRAP_WARNING, reason='GT Bot obvious honeypot warning')
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception('Cannot maintain honeypot permissions in %s', channel.id)
            await self.log(guild, f'⚠ Honeypot permission enforcement failed in <#{channel.id}>.')
            return
        st = store.get_security()
        warning_id=st.honeypot_warning_message_id
        if warning_id:
            try:
                message=await channel.fetch_message(warning_id)
            except discord.NotFound:
                LOG.warning('Honeypot warning %s was deleted; at most one replacement this process.',warning_id)
            except (discord.Forbidden,discord.HTTPException):
                LOG.exception('Cannot check honeypot warning %s; retaining saved ID.',warning_id)
                return
            else:
                if message.author.id != self.bot.user.id:
                    LOG.error('Honeypot warning %s authored by someone else; preserving it.',warning_id)
                    return
                has_current_banner = any(getattr(att, 'filename', None) == HONEYPOT_BANNER_NAME
                                         for att in getattr(message, 'attachments', ()) or ())
                is_v2 = bool(getattr(getattr(message, 'flags', None), 'components_v2', False))
                if is_v2 and has_current_banner:
                    return
                # Repair older branding in place, replacing its image attachment.
                if warning_id not in self.honeypot_warning_stale_checked:
                    self.honeypot_warning_stale_checked.add(warning_id)
                    try:
                        await message.edit(view=HoneypotWarningPanel(),
                            attachments=[discord.File(HONEYPOT_BANNER, filename=HONEYPOT_BANNER_NAME)],
                            allowed_mentions=discord.AllowedMentions.none())
                        LOG.warning('Honeypot warning %s repaired in place.',warning_id)
                    except (discord.Forbidden,discord.HTTPException,ValueError,TypeError):
                        LOG.exception('Honeypot warning %s could not be repaired; preserving it.',warning_id)
                return
        if self.honeypot_warning_creation_attempted:
            LOG.debug('Honeypot warning recreation suppressed; already attempted this process.')
            return
        if not HONEYPOT_BANNER.is_file():
            LOG.error('Missing GT Bot honeypot banner: %s', HONEYPOT_BANNER)
            return
        self.honeypot_warning_creation_attempted=True
        try:
            warning = await channel.send(view=HoneypotWarningPanel(),
                                         file=discord.File(HONEYPOT_BANNER,filename=HONEYPOT_BANNER_NAME),
                                         allowed_mentions=discord.AllowedMentions.none())
            store.set_warning_message(channel.id, warning.id)
            if channel.permissions_for(bot_member).manage_messages:
                try:
                    await warning.pin(reason='GT Bot honeypot warning')
                except (discord.Forbidden, discord.HTTPException):
                    LOG.warning('Unable to pin honeypot warning in %s', channel.id)
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception('Cannot publish honeypot warning; automatic retries disabled.')

    async def on_message(self, message) -> None:
        guild = getattr(message, 'guild', None)
        if guild is None or not authorized(guild.id) or getattr(message.channel, 'id', None) != store.get_security().honeypot_channel_id:
            return
        if not isinstance(message.author, discord.Member) or is_exempt(message.author):
            return
        # A misconfigured/unreachable trap must not punish users.
        st = store.get_security()
        if (self.honeypot_channel(guild) is None or
                not st.honeypot_warning_message_id or
                getattr(message.channel, 'topic', None) != TRAP_WARNING):
            # Do not punish on a channel which has not yet displayed its warning.
            LOG.warning('Unarmed/misconfigured honeypot ignored message %s', message.id)
            return
        lock = self.honeypot_locks.setdefault(message.author.id, asyncio.Lock())
        async with lock:
            self.audit.suppress([message.id])
            removed = False
            try:
                await message.delete()
                removed = True
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                self.audit.unsuppress([message.id])
                LOG.warning('Cannot delete honeypot trigger message %s', message.id)
            try:
                member = await guild.fetch_member(message.author.id)
                if is_exempt(member):
                    return
                # Reuse every established quarantine invariant, snapshot and expiry.
                await self.quarantine.isolate(guild, member, actor_id=self.bot.user.id,
                                               reason='Honeypot channel interaction',
                                               automatic=True, announce=False)
            except Exception:
                LOG.exception('Honeypot quarantine failed for %s', message.author.id)
                await self.quarantine._notify(guild, 'URGENT: Honeypot quarantine failed',
                                               member_id=message.author.id,
                                               reason='Could not safely isolate member')
                return
            await self.quarantine._record(guild, 'auto_quarantine', self.bot.user.id,
                                           member.id, 'Honeypot channel interaction')
            await self.quarantine._notify(guild, 'Honeypot: 24h quarantine applied',
                                           actor_id=self.bot.user.id, member_id=member.id,
                                           reason='Honeypot channel message' + ('' if removed else ' | Message deletion failed'))
            try:
                await member.send('GT Bot\nYour server access has been temporarily restricted for 24 hours. '
                                  'Contact the moderation team if you believe this is a mistake.',
                                  allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                pass

    async def ready(self) -> None:
        settings = config.get_settings()
        guild = self.bot.get_guild(settings.guild_id) if settings else None
        if guild:
            async with self.configuration_lock:
                await self.ensure_panel(guild)
                await self.enforce_honeypot(guild)
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._periodic(), name='gt_bot-security-reconciler')

    async def _periodic(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                st = config.get_settings()
                guild = self.bot.get_guild(st.guild_id) if st else None
                if guild:
                    async with self.configuration_lock:
                        await self.ensure_panel(guild)
                        await self.enforce_honeypot(guild)
            except Exception:
                LOG.exception('Security periodic maintenance failed')
            await asyncio.sleep(RECONCILE_SECONDS)

    async def role_updated(self, *args):
        st = config.get_settings()
        guild = self.bot.get_guild(st.guild_id) if st else None
        if guild and store.get_security().honeypot_channel_id:
            async with self.configuration_lock:
                await self.enforce_honeypot(guild)

    async def channel_updated(self, before, after):
        if not authorized(getattr(getattr(after, 'guild', None), 'id', None)):
            return
        st = store.get_security()
        if after.id == st.honeypot_channel_id:
            # Avoid recursion from our own edits: only apply when needed.
            async with self.configuration_lock:
                await self.enforce_honeypot(after.guild)

    async def deleted(self, payload):
        st = store.get_security()
        if (not authorized(getattr(payload, 'guild_id', None)) or
                payload.message_id not in {st.verify_panel_message_id, st.honeypot_warning_message_id}):
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild:
            async with self.configuration_lock:
                if payload.message_id == st.verify_panel_message_id:
                    LOG.warning('Verification panel %s deleted; immediate auto-repost suppressed '
                                'to prevent deletion loops.',payload.message_id)
                else:
                    LOG.warning('Honeypot warning %s deleted; immediate repost suppressed.',payload.message_id)


def register_listeners(bot, quarantine, audit) -> SecurityService:
    service = SecurityService(bot, quarantine, audit)
    bot.add_listener(service.ready, 'on_ready')
    bot.add_listener(service.on_message, 'on_message')
    bot.add_listener(service.channel_updated, 'on_guild_channel_update')
    bot.add_listener(service.role_updated, 'on_guild_role_update')
    bot.add_listener(service.role_updated, 'on_guild_role_create')
    bot.add_listener(service.deleted, 'on_raw_message_delete')
    return service
