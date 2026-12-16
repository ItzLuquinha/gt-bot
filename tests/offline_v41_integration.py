"""Offline GT Bot 4.1 Discord interaction harness.

Run: python tests/offline_v41_integration.py
Simulates guild REST and button events; does not claim live Discord validation.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import types

# Reuse GT Bot 4.0 test fake Discord runtime without running its test suite.
import offline_v4_integration as v4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

discord = v4.discord
discord.Member = v4.baseline.MemberBase
discord.TextStyle.short = 2

import config
import quarantine_store
import security_store as store
from security import SecurityService, TRAP_WARNING


class FakeResponse:
    def __init__(self):
        self.sent = []
        self.modal = None
        self.done = False
    def is_done(self): return self.done
    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.sent.append((content, kwargs))
    async def send_modal(self, modal):
        self.done = True
        self.modal = modal


class FakeInteraction:
    def __init__(self, guild, member, channel_id):
        self.guild, self.user, self.channel_id = guild, member, channel_id
        self.guild_id = guild.id
        self.response = FakeResponse()
        self.followup = types.SimpleNamespace(send=self.followup_send)
        self.followups = []
    async def followup_send(self, content, **kw):
        self.followups.append((content, kw))


class FakeAudit:
    def __init__(self): self.suppressed = []; self.unsuppressed = []
    def suppress(self, ids):self.suppressed.extend(ids)
    def unsuppress(self, ids):self.unsuppressed.extend(ids)


class FakeQuarantine:
    def __init__(self):self.applied=[];self.notifications=[];self.records=[];self.fail=False
    async def isolate(self, guild, member, **kwargs):
        self.applied.append((member.id,kwargs))
        if self.fail:raise RuntimeError('simulated quarantine failure')
        return True
    async def _record(self,*args):self.records.append(args);return True
    async def _notify(self,*args,**kwargs):self.notifications.append((args,kwargs));return True


class FakeMessage:
    def __init__(self, guild, channel, author, id=707):
        self.guild, self.channel, self.author, self.id = guild,channel,author,id
        self.deleted=False
    async def delete(self):self.deleted=True


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ['GT_BOT_DATABASE_PATH'] = str(Path(tmp)/'guild.sqlite3')
        config.initialize()
        config.save_settings(100,302)
        config.save_quarantine_role(205)
        guild=v4.TestGuild()
        quarantine_role=v4.baseline.FakeRole(205,10)
        guild.roles.append(quarantine_role)
        guild.me.guild_permissions.manage_roles=True
        verifier=v4.baseline.FakeMember(guild,111,[guild.basic_role])
        verifier.bot=False
        async def add_roles(role,**kwargs):
            if role not in verifier.roles:verifier.roles.append(role)
        verifier.add_roles=add_roles
        guild.members[111]=verifier
        bot=v4.TestBot(guild)
        quarantine=FakeQuarantine()
        audit=FakeAudit()
        service=SecurityService(bot,quarantine,audit)
        store.save_security(verify_channel_id=301,verified_role_id=204,honeypot_channel_id=303)

        # Verification panel is posted once and is stable on re-check.
        await service.ensure_panel(guild)
        assert store.get_security().verify_panel_message_id
        posted=len(guild.get_channel(301).sent)
        await service.ensure_panel(guild)
        assert len(guild.get_channel(301).sent)==posted
        print('PASS persistent verification panel')

        # Private ephemeral image challenge; no code appears in text.
        interaction=FakeInteraction(guild,verifier,301)
        await service.start_challenge(interaction)
        assert interaction.response.sent
        text,kwargs=interaction.response.sent[0]
        assert kwargs['ephemeral'] is True
        assert kwargs['file'].source.getvalue().startswith(b'\x89PNG\r\n\x1a\n')
        challenge=service.challenges.pending[(guild.id,verifier.id)]
        assert challenge.code not in text
        await service.start_challenge(FakeInteraction(guild,verifier,301))
        assert service.challenges.pending[(guild.id,verifier.id)].nonce==challenge.nonce
        if challenge.code != 'AAAAAA':
            wrong_result = await service.submit(FakeInteraction(guild,verifier,301),challenge.nonce,'AAAAAA')
            assert wrong_result.startswith('✕')
        assert await service.submit(FakeInteraction(guild,verifier,301),challenge.nonce,challenge.code)=='✓ Verified. Welcome!'
        assert guild.new_role in verifier.roles
        assert any('Verified member' in (body or '') for body,_ in guild.get_channel(302).sent)
        assert await service.submit(FakeInteraction(guild,verifier,301),challenge.nonce,challenge.code)=='✓ Already verified.'
        print('PASS private image verification, role assignment and success log')

        # Persistent 15-minute cooldown, even if memory state is cleared.
        verifier.roles.remove(guild.new_role)
        service.challenges.invalidate(guild.id,verifier.id)
        _,c=service.challenges.issue(guild.id,verifier.id)
        wrong='XXXXXX' if c.code!='XXXXXX' else 'YYYYYY'
        for _ in range(4):
            assert service.challenges.validate(guild.id,verifier.id,c.nonce,wrong)=='wrong'
        assert service.challenges.validate(guild.id,verifier.id,c.nonce,wrong)=='locked'
        assert store.cooldown_remaining(guild.id,verifier.id)>0
        assert service.challenges.issue(guild.id,verifier.id)[0]=='cooldown'
        print('PASS cooldown after 5 invalid attempts and restart-safe SQLite lockout')

        # Honeypot permissions: normal members can see/send; quarantine cannot.
        channel=guild.get_channel(303)
        async def edit(*,topic,reason):channel.topic=topic
        channel.edit=edit
        original_send=channel.send
        async def send(content=None,**kwargs):
            msg=await original_send(content,**kwargs)
            async def pin(**kwargs):pass
            msg.pin=pin
            return msg
        channel.send=send
        await service.enforce_honeypot(guild)
        assert channel.overwrites_for(guild.default_role).view_channel is True
        assert channel.overwrites_for(guild.default_role).send_messages is True
        assert channel.overwrites_for(quarantine_role).view_channel is False
        assert channel.overwrites_for(quarantine_role).send_messages is False
        assert channel.topic==TRAP_WARNING
        count=len(channel.sent)
        await service.enforce_honeypot(guild)
        assert len(channel.sent)==count
        print('PASS persistent honeypot warning and automatic channel permission enforcement')

        # Trigger deletes message, quarantines without public answer, DMs privately.
        msg=FakeMessage(guild,channel,verifier)
        await service.on_message(msg)
        assert msg.deleted
        assert quarantine.applied and quarantine.applied[-1][0] == verifier.id
        assert quarantine.applied[-1][1]['announce'] is False
        assert quarantine.records and quarantine.notifications
        assert verifier.sent and 'honeypot' not in verifier.sent[-1].lower()
        assert msg.id in audit.suppressed
        assert all('Quarantined <@' not in (body or '') for body,_ in channel.sent)
        print('PASS silent honeypot quarantine, private DM and audit notification')

        # Exempt administrators/configured staff are never quarantined.
        config.save_staff_role(config.StaffRole(200,True,True,False))
        staff=v4.baseline.FakeMember(guild,222,[guild.staff_role])
        guild.members[222]=staff
        previous=len(quarantine.applied)
        staff_message=FakeMessage(guild,channel,staff,708)
        await service.on_message(staff_message)
        assert not staff_message.deleted and len(quarantine.applied)==previous
        print('PASS configured staff exemption')

        # Failed quarantine must alert staff; never report successful punishment.
        quarantine.fail=True
        failed=FakeMessage(guild,channel,verifier,709)
        count=len(quarantine.records)
        await service.on_message(failed)
        assert failed.deleted and len(quarantine.records)==count
        assert any('URGENT' in a[0][1] for a in quarantine.notifications)
        print('PASS failed quarantine alerts staff without false success')


if __name__=='__main__':
    asyncio.run(main())
