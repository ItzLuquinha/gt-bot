"""GT Bot God's Eyes: opt-in, local-only live slur moderation.

Gemini is invoked ONLY for fixed synthetic admin test cases. It never receives
Discord member messages, attachments, usernames, IDs, or staff log evidence.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands

import config
from godseyes_core import Detection, normalize, detect, synthetic_suite
from godseyes_store import Store
from godseyes_ocr import extract_text as _tesseract_ocr, available as ocr_available
from security_store import get_security

LOG = logging.getLogger('gt_bot.godseyes')
GODSEYES_VERSION = '1.0.0'
ACCENT = 0xFFFFFF
WARNING = 0xDA7070
MAX_IMAGE_BYTES = 4_000_000
MAX_IMAGES_PER_MESSAGE = 3
MAX_EVIDENCE = 1500
GEMINI_DEFAULT = 'gemini-2.5-flash-lite'
# Explicit allowlist: never fetch arbitrary user-controlled URLs from the host.
TRUSTED_IMAGE_HOSTS = frozenset({
    'cdn.discordapp.com', 'media.discordapp.net',
    'images-ext-1.discordapp.net', 'images-ext-2.discordapp.net',
})


def image_url_ok(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == 'https' and parts.hostname in TRUSTED_IMAGE_HOSTS and not parts.username
    except (ValueError, TypeError):
        return False


def can_log_privately(guild, channel) -> bool:
    if channel is None or getattr(getattr(channel, 'guild', None), 'id',None) != guild.id:
        return False
    if not hasattr(channel, 'permissions_for'):
        return False
    # By default @everyone must be unable to view the channel. If a server's
    # other broad roles can view it, admins must fix that configuration too.
    everyone = channel.permissions_for(guild.default_role)
    me = getattr(guild, 'me', None)
    if me is None or everyone.view_channel:
        return False
    staff_ids=set(config.get_staff_roles())
    for role in getattr(guild,'roles',()):
        if role.id==guild.default_role.id or role.id in staff_ids:
            continue
        p=getattr(role,'permissions',None)
        if p and (p.administrator or p.manage_messages or p.moderate_members or p.manage_guild):
            continue
        if channel.permissions_for(role).view_channel:
            return False
    mine = channel.permissions_for(me)
    return mine.view_channel and mine.send_messages and mine.embed_links


def notice_embed(title: str, description: str, *, danger=False):
    return discord.Embed(title=title, description=description,
                         color=WARNING if danger else ACCENT,
                         timestamp=discord.utils.utcnow())


def clean_evidence(text: str) -> str:
    # Discord display escaping, not normalization; staff must see the source.
    return discord.utils.escape_mentions(text[:MAX_EVIDENCE]).replace('`','\u02cb') or '(empty)'


def check_synthetic_only(prompt: str) -> bool:
    # Defense in depth: remote requests must always use our built-in constant.
    # No caller supplies free-form user text to Gemini.
    return prompt == _synthetic_prompt()


def _synthetic_prompt() -> str:
    examples = synthetic_suite()
    return ('This is a fixed, SYNTHETIC unit-test fixture; it contains NO real Discord '
            'user data. For each example classify as TARGETED_ABUSE, REVIEW, or SAFE. '
            'Only severe identity slurs count. Return 6 short labels in order, nothing else.\n'
            + '\n'.join(f'{i}. {sample}' for i, (_,sample) in enumerate(examples,1)))


async def gemini_synthetic_test() -> str:
    key = os.environ.get('GEMINI_API_KEY','').strip()
    if not key:
        return 'Gemini skipped: set GEMINI_API_KEY to enable synthetic-only testing.'
    model = os.environ.get('GEMINI_MODEL', GEMINI_DEFAULT).strip()
    if not model or not all(c.isalnum() or c in '-_.' for c in model) or len(model)>80:
        return 'Gemini skipped: invalid GEMINI_MODEL.'
    prompt = _synthetic_prompt()
    assert check_synthetic_only(prompt)
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
    payload = {'contents':[{'parts':[{'text':prompt}]}],
               'generationConfig': {'temperature':0,'maxOutputTokens':150}}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
            async with session.post(url, json=payload, headers={'x-goog-api-key':key}) as res:
                if res.status != 200:
                    return f'Gemini synthetic test unavailable (HTTP {res.status}); live moderation stays local.'
                data=await res.json()
        response = (data.get('candidates') or [{}])[0].get('content',{}).get('parts',[])
        output=' '.join(str(p.get('text','')) for p in response if isinstance(p,dict))[:350]
        return 'Gemini synthetic test output: '+discord.utils.escape_mentions(output or '(empty)')
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        LOG.warning('Gemini synthetic-only API check failed: %s',type(exc).__name__)
        return 'Gemini synthetic test temporarily unavailable; local moderation remains active.'




class GodsEyes:
    def __init__(self, bot, audit=None):
        self.bot=bot
        self.audit=audit
        self.store=Store()
        self.worker: asyncio.Task | None=None
        self.message_locks=[asyncio.Lock() for _ in range(128)]
        self.ocr_slots=asyncio.Semaphore(2)
        self._ocr_warned=False

    def authorized(self, guild) -> bool:
        setup=config.get_settings()
        return bool(guild is not None and setup and guild.id == setup.guild_id)

    async def admin(self,ctx) -> bool:
        if not self.authorized(ctx.guild) or not isinstance(ctx.author,discord.Member) or not ctx.author.guild_permissions.administrator:
            await ctx.send('✕ God\'s Eyes is restricted to server administrators.',
                           allowed_mentions=discord.AllowedMentions.none())
            return False
        return True

    async def staff_channel(self,guild,channel_id):
        channel=guild.get_channel(channel_id) if channel_id else None
        if channel is None and channel_id:
            try:
                channel=await self.bot.fetch_channel(channel_id)
            except (discord.HTTPException, discord.Forbidden,discord.NotFound):
                return None
        return channel if can_log_privately(guild,channel) else None

    async def ready(self):
        if self.worker is None or self.worker.done():
            self.worker=asyncio.create_task(self._review_worker(),name='gt_bot_godseyes_review')
        settings=config.get_settings()
        if settings:
            state=self.store.settings(settings.guild_id)
            LOG.info("GT Bot God's Eyes build %s loaded from %s; enabled=%s channels=%d OCR=%s Gemini=synthetic-only",
                     GODSEYES_VERSION,Path(__file__).resolve(),state.enabled,len(state.channels),
                     'available' if ocr_available() else 'unavailable')

    async def _review_worker(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await self._delete_expired_logs()
                self.store.purge()
                for row in self.store.due(limit=20):
                    await self._post_review(row)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception('God\'s Eyes review worker failed')
            await asyncio.sleep(10)

    async def _delete_expired_logs(self):
        # Retain Discord staff evidence for no longer than seven days wherever
        # permissions and Discord message availability allow deletion.
        for row in self.store.expired_logs(limit=50):
            guild=self.bot.get_guild(row['guild_id'])
            if guild is None:continue
            channel=guild.get_channel(row['staff_channel_id'])
            if channel is None:continue
            try:
                staff_msg=await channel.fetch_message(row['staff_message_id'])
                await staff_msg.delete()
            except discord.NotFound:
                pass
            except (discord.Forbidden,discord.HTTPException):
                LOG.warning("Cannot delete 7-day-old God's Eyes staff log GE-%s; "
                            'check Read Message History and message permissions',row['id'])

    def _allowed_message(self,msg) -> bool:
        guild=getattr(msg,'guild',None)
        if not self.authorized(guild) or getattr(msg.author,'bot',False) or getattr(msg,'webhook_id',None):
            return False
        current=self.store.settings(guild.id)
        return bool(current.enabled and msg.channel.id in current.channels and
                    msg.channel.id != get_security().honeypot_channel_id and
                    (not isinstance(msg.author,discord.Member) or
                     not msg.author.guild_permissions.administrator))

    async def _download_image(self,url: str) -> bytes:
        if not image_url_ok(url):
            return b''
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
                async with session.get(url,allow_redirects=False) as res:
                    if res.status!=200 or not res.headers.get('content-type','').startswith('image/'):
                        return b''
                    return await res.content.read(MAX_IMAGE_BYTES+1)
        except (aiohttp.ClientError,asyncio.TimeoutError):
            return b''

    async def _image_text(self,msg):
        if not ocr_available():
            if not self._ocr_warned:
                LOG.warning('God\'s Eyes OCR unavailable on this host: no Tesseract binary. Text scanning continues.')
                self._ocr_warned=True
            return ''
        extracted=[]
        images=0
        for attachment in getattr(msg,'attachments',()):
            if images>=MAX_IMAGES_PER_MESSAGE:break
            filename=str(getattr(attachment,'filename','')).lower()
            valid_image=filename.endswith(('.png','.jpg','.jpeg','.webp')) or (
                getattr(attachment,'content_type','') in ('image/png','image/jpeg','image/webp'))
            if not valid_image or attachment.size>MAX_IMAGE_BYTES:
                continue
            images+=1
            try:
                raw=await attachment.read(use_cached=True)
            except (discord.HTTPException,discord.Forbidden,discord.NotFound):
                continue
            if len(raw)<=MAX_IMAGE_BYTES:
                async with self.ocr_slots:
                    extracted.append(await asyncio.to_thread(_tesseract_ocr,raw))
        url_candidates=[]
        for embed in getattr(msg,'embeds',()):
            for part in (getattr(embed,'image',None),getattr(embed,'thumbnail',None)):
                link=str(getattr(part,'proxy_url','') or '')
                if link: url_candidates.append(link)
        for sticker in getattr(msg,'stickers',()):
            link=str(getattr(sticker,'url','') or '')
            if link:url_candidates.append(link)
        for url in url_candidates:
            if images>=MAX_IMAGES_PER_MESSAGE: break
            if not image_url_ok(url):continue
            images+=1
            data=await self._download_image(url)
            if len(data)<=MAX_IMAGE_BYTES and data:
                async with self.ocr_slots:
                    extracted.append(await asyncio.to_thread(_tesseract_ocr,data))
        return '\n'.join(t for t in extracted if t).strip()

    async def on_message(self,message):
        await self.inspect(message)

    async def raw_edit(self,payload):
        gid=getattr(payload,'guild_id',None)
        if gid is None or not self.authorized(self.bot.get_guild(gid)):
            return
        state=self.store.settings(gid)
        if not state.enabled or payload.channel_id not in state.channels:
            return
        # Discord sends embed-only raw edits, too; skip those if no relevant content.
        changed=getattr(payload,'data',{})
        if not any(field in changed for field in ('content','attachments','embeds')):
            return
        guild=self.bot.get_guild(gid)
        channel=guild.get_channel_or_thread(payload.channel_id)
        if not channel:return
        try:
            message=await channel.fetch_message(payload.message_id)
        except (discord.NotFound,discord.Forbidden,discord.HTTPException):
            return
        await self.inspect(message)

    async def raw_delete(self,payload):
        gid=getattr(payload,'guild_id',None)
        if gid is None:return
        existing=self.store.case_for_message(gid,payload.message_id)
        if existing and existing['state']=='queued':
            self.store.set_latest(gid,payload.message_id,'[Message deleted before review]')

    async def inspect(self,msg):
        if not self._allowed_message(msg):return
        lock=self.message_locks[msg.id % len(self.message_locks)]
        async with lock:
            await self._inspect_locked(msg)

    async def _inspect_locked(self,msg):
        state=self.store.settings(msg.guild.id)
        approved=self.store.approved(msg.guild.id)
        text=str(getattr(msg,'content','') or '')
        result=detect(text,approved_variants=approved)
        source='message'
        # OCR may take seconds; never block any other Discord bot callbacks.
        image_text=await self._image_text(msg)
        if image_text:
            img_result=detect(image_text,approved_variants=approved)
            if (img_result.disposition=='enforce' or
                    (img_result.disposition=='review' and result.disposition=='safe')):
                result=img_result
                source='image OCR'
        evidence=text[:950]+(('\n[OCR EXTRACT]\n'+image_text[:450]) if image_text else '')
        previous=self.store.case_for_message(msg.guild.id,msg.id)
        if result.disposition=='safe':
            if previous and previous['state']=='queued':
                self.store.set_latest(msg.guild.id,msg.id,evidence,due_reset=True)
            return
        if result.disposition=='review':
            self.store.record_case(msg.guild.id,msg.id,msg.channel.id,msg.author.id,
                                   evidence,result.reason,result.masked,result.confidence,source)
            return
        if previous and previous['state']=='confirmed':return
        await self._enforce(msg,result,source,evidence)

    async def _enforce(self,msg,result: Detection,source:str,evidence:str):
        state=self.store.settings(msg.guild.id)
        old=self.store.case_for_message(msg.guild.id,msg.id)
        channel=await self.staff_channel(msg.guild,state.review_channel_id)
        if channel is None:
            LOG.error('God\'s Eyes cannot enforce: staff logs missing or channel not private')
            return
        bot_member=getattr(msg.guild,'me',None)
        if bot_member is None or not msg.channel.permissions_for(bot_member).manage_messages:
            LOG.error('God\'s Eyes cannot delete message in %s: Manage Messages missing',msg.channel.id)
            return
        if self.audit is not None:
            self.audit.suppress([msg.id])  # avoid a second long-lived deletion audit
        try:
            await msg.delete()
        except (discord.Forbidden,discord.HTTPException,discord.NotFound):
            if self.audit is not None:
                self.audit.unsuppress([msg.id])
            LOG.exception('God\'s Eyes could not remove violating message %s',msg.id)
            return
        level=self.store.next_violation(msg.guild.id,msg.author.id)
        action={1:'warning',2:'timeout 30m',3:'timeout 24h'}.get(level,'staff review for ban')
        if level in (2,3):
            try:
                await msg.author.timeout(timedelta(minutes=30) if level==2 else timedelta(hours=24),
                                         reason='GT Bot God\'s Eyes: repeated targeted identity-based slur')
            except (discord.Forbidden,discord.HTTPException,AttributeError):
                action+=' (FAILED — staff must apply manually)'
                LOG.warning('Could not apply God\'s Eyes timeout to %s',msg.author.id)
        self.store.violation(msg.guild.id,msg.author.id,action)
        case_id=self.store.record_case(msg.guild.id,msg.id,msg.channel.id,msg.author.id,
                                       evidence,result.reason,result.masked,result.confidence,
                                       source,state='confirmed')
        embed=notice_embed('GOD\'S EYES  /  VIOLATION',
              f'Action: **{action}**\nUser: `{msg.author.id}`\nChannel: <#{msg.channel.id}>\n'
              f'Rule: {result.reason}\nSource: {source}\nMatch: `{result.masked}`\n'
              f'Confidence: **{result.confidence}** (rule confidence, not AI probability)\n'
              f'Message ID: `{msg.id}`\nCase: `GE-{case_id}`',danger=True)
        embed.add_field(name='Evidence (staff only)',value=clean_evidence(evidence)[:1000],inline=False)
        try:
            sent=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
            self.store.note_log(case_id,channel.id,sent.id)
            await self._retire_old_log(msg.guild,old)
        except (discord.Forbidden,discord.HTTPException):
            LOG.exception('God\'s Eyes staff violation log failed')
        try:
            await msg.channel.send(embed=notice_embed('GT Bot  /  CONTENT REMOVED',
                    f'A message from <@{msg.author.id}> was removed for targeted identity-based abuse. '
                    f'Enforcement: **{action}**.',danger=True),
                    allowed_mentions=discord.AllowedMentions.none(),delete_after=60)
        except (discord.Forbidden,discord.HTTPException):
            pass

    async def _retire_old_log(self,guild,old):
        if not old or not old['staff_message_id']:
            return
        channel=guild.get_channel(old['staff_channel_id'])
        if channel is None:return
        try:
            prior=await channel.fetch_message(old['staff_message_id'])
            await prior.delete()
        except discord.NotFound:
            return
        except (discord.Forbidden,discord.HTTPException):
            LOG.warning('Could not replace older staff evidence for case GE-%s',old['id'])

    async def _post_review(self,row):
        guild=self.bot.get_guild(row['guild_id'])
        if not guild or not self.authorized(guild):return
        settings=self.store.settings(guild.id)
        channel=await self.staff_channel(guild,settings.review_channel_id)
        if channel is None:
            LOG.warning('God\'s Eyes review case GE-%s cannot be delivered: private logs missing',row['id'])
            return
        # Rescan locally, but never retroactively auto-punish an uncertain case.
        result=detect(row['latest'] or '',approved_variants=self.store.approved(guild.id))
        embed=notice_embed('GOD\'S EYES  /  REVIEW REQUIRED',
                           f'Case: **GE-{row["id"]}**\nUser ID: `{row["author_id"]}`\n'
                           f'Channel: <#{row["channel_id"]}>\n'
                           f'Message ID: `{row["message_id"]}`\n'
                           f'Reason: {row["reason"]}\nRule confidence: **{row["confidence"]}**\n'
                           f'Local recheck: **{result.disposition}**\n'
                           'No automatic punishment. Staff must review and use Discord moderation tools.')
        embed.add_field(name='Original evidence',value=clean_evidence(row['original'] or '')[:1000],inline=False)
        if row['latest'] != row['original']:
            embed.add_field(name='Latest / edited evidence',value=clean_evidence(row['latest'] or '')[:1000],inline=False)
        try:
            sent=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
            self.store.note_log(row['id'],channel.id,sent.id)
            self.store.mark(row['id'],'review')
            if row['staff_message_id'] and row['staff_message_id']!=sent.id:
                await self._retire_old_log(guild,row)
        except (discord.Forbidden,discord.HTTPException):
            LOG.exception('God\'s Eyes review case GE-%s could not be posted',row['id'])

    async def command_status(self,ctx):
        st=self.store.settings(ctx.guild.id)
        ocr='available' if ocr_available() else 'unavailable (text scanning still works)'
        channels=' '.join(f'<#{i}>' for i in sorted(st.channels)) or 'None'
        await ctx.send(embed=notice_embed('GT Bot / GOD\'S EYES',
             f'**Monitoring:** {"enabled" if st.enabled else "disabled"}\n'
             f'**Channels:** {channels}\n**Private staff logs:** '
             f'{f"<#{st.review_channel_id}>" if st.review_channel_id else "Not configured"}\n'
             f'**Image OCR:** {ocr}\n**Live detector:** local English-only rules\n'
             f'**Gemini:** manual synthetic tests only; real content never sent to Gemini.\n'
             f'**Escalation:** warn → 30m timeout → 24h timeout → staff ban review.\n'
             f'**Evidence retention:** 7 days.'),
             allowed_mentions=discord.AllowedMentions.none())


def register_listeners(bot, audit=None):
    service=GodsEyes(bot, audit)
    bot.add_listener(service.ready,'on_ready')
    bot.add_listener(service.on_message,'on_message')
    bot.add_listener(service.raw_edit,'on_raw_message_edit')
    bot.add_listener(service.raw_delete,'on_raw_message_delete')

    @bot.group(name="god'seyes",invoke_without_command=True)
    async def godseyes(ctx):
        if not await service.admin(ctx):return
        await service.command_status(ctx)

    @godseyes.command(name='status')
    async def status(ctx):
        if await service.admin(ctx): await service.command_status(ctx)

    @godseyes.command(name='enable')
    async def enable(ctx):
        if not await service.admin(ctx):return
        settings=service.store.settings(ctx.guild.id)
        if not settings.channels:
            return await ctx.send('✕ Add a monitored channel first: `!god\'seyes channel add #channel`.')
        if not settings.review_channel_id or not await service.staff_channel(ctx.guild,settings.review_channel_id):
            return await ctx.send('✕ Set a private staff log channel first: `!god\'seyes logs #private-log`. '
                                  'The @everyone role must not be able to view it.')
        bot_member=ctx.guild.me
        inaccessible=[cid for cid in settings.channels if not (ctx.guild.get_channel_or_thread(cid) and bot_member and
                ctx.guild.get_channel_or_thread(cid).permissions_for(bot_member).manage_messages)]
        if inaccessible:
            return await ctx.send('✕ GT Bot requires Manage Messages in every monitored channel. '
                                  'Unavailable channel IDs: '+', '.join(map(str,inaccessible)))
        service.store.enabled(ctx.guild.id,True)
        note=('Image OCR unavailable; text and edits remain monitored.' if not ocr_available() else
              'Image OCR available (Tesseract).')
        await ctx.send('✓ God\'s Eyes enabled. '+note)

    @godseyes.command(name='disable')
    async def disable(ctx):
        if await service.admin(ctx):
            service.store.enabled(ctx.guild.id,False)
            await ctx.send('✓ God\'s Eyes monitoring disabled. Pending staff reviews are retained.')

    @godseyes.command(name='logs')
    async def logs(ctx,channel:discord.TextChannel):
        if not await service.admin(ctx):return
        if not can_log_privately(ctx.guild,channel):
            return await ctx.send('✕ Staff logs must be in this server, hidden from @everyone, '
                                  'and allow GT Bot to view/send embeds.')
        service.store.review_channel(ctx.guild.id,channel.id)
        await ctx.send(f'✓ God\'s Eyes private staff logs set to <#{channel.id}>.',
                       allowed_mentions=discord.AllowedMentions.none())

    @godseyes.group(name='channel',invoke_without_command=True)
    async def channel(ctx):
        if not await service.admin(ctx):return
        await service.command_status(ctx)

    @channel.command(name='add')
    async def channel_add(ctx,where:discord.TextChannel):
        if not await service.admin(ctx):return
        service.store.channel(ctx.guild.id,where.id,True)
        await ctx.send(f'✓ Monitoring configured for <#{where.id}>.',allowed_mentions=discord.AllowedMentions.none())

    @channel.command(name='remove')
    async def channel_remove(ctx,where:discord.TextChannel):
        if not await service.admin(ctx):return
        service.store.channel(ctx.guild.id,where.id,False)
        await ctx.send(f'✓ Monitoring removed from <#{where.id}>.',allowed_mentions=discord.AllowedMentions.none())

    @channel.command(name='list')
    async def channel_list(ctx):
        if await service.admin(ctx):await service.command_status(ctx)

    @godseyes.command(name='clearstrike')
    async def clearstrike(ctx,member:discord.Member):
        if not await service.admin(ctx):return
        count=service.store.clearstrikes(ctx.guild.id,member.id)
        await ctx.send(f'✓ Cleared {count} active God\'s Eyes strike(s) for user ID `{member.id}`. '
                       'Reverse Discord timeouts manually.',allowed_mentions=discord.AllowedMentions.none())

    @godseyes.group(name='rule',invoke_without_command=True)
    async def rule(ctx):
        if await service.admin(ctx):
            await ctx.send('Usage: `!god\'seyes rule approve <disguised-term>` — '
                           'only after moderators have manually reviewed the pattern.')

    @rule.command(name='approve')
    async def rule_approve(ctx,*,variant:str):
        if not await service.admin(ctx):return
        if len(variant)>50 or '\n' in variant:
            return await ctx.send('✕ Rule must be a single short term.')
        candidate=normalize(variant).strip()
        finding=detect('you are a '+variant)
        if finding.disposition!='review' or not candidate or candidate in ('nigger','faggot'):
            return await ctx.send('✕ Only locally detected, non-exact bypass variants can be approved. '
                                  'Use review-only cases as evidence.')
        service.store.approve(ctx.guild.id,candidate,ctx.author.id)
        await ctx.send(f'✓ Administrator-approved bypass rule stored ({len(candidate)} normalized characters). '
                       'Only explicitly targeted abuse qualifies for automatic removal.')

    @godseyes.command(name='test')
    async def test(ctx):
        if not await service.admin(ctx):return
        cases=synthetic_suite()
        hits=[(title,detect(sample).disposition) for title,sample in cases]
        await ctx.send(embed=notice_embed('GOD\'S EYES / SYNTHETIC TEST',
                 '\n'.join(f'{title}: **{verdict}**' for title,verdict in hits)+
                 '\n\nGemini receives only fixed synthetic examples, never real member content.'),
                 allowed_mentions=discord.AllowedMentions.none())
        outcome=await gemini_synthetic_test()
        await ctx.send(outcome[:1800],allowed_mentions=discord.AllowedMentions.none())

    return service
