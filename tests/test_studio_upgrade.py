from datetime import datetime,timezone
from pathlib import Path
import sqlite3
import pytest
import config
import studio_store as s
import v4_store as tickets


def test_old_database_upgrade_and_two_active_panels(tmp_path):
    p=tmp_path/'existing.sqlite3'
    config.initialize(p)
    config.save_settings(10,20,p)
    config.save_staff_role(config.StaffRole(30,True,False,True),p)
    a=tickets.open_ticket(10,50,'Public request',p)
    tickets.mark_ticket_open(a,70,p)
    with config.connect(p) as c:
        c.execute('DROP INDEX tickets_one_active_per_panel')
        c.execute('ALTER TABLE tickets DROP COLUMN panel_kind')
        c.execute("CREATE UNIQUE INDEX tickets_one_active_per_user ON tickets(guild_id,owner_id) WHERE state IN ('creating','open','closing')")
    config.initialize(p)
    assert config.get_settings(p).guild_id==10
    assert config.get_staff_roles(p)[30].can_mute
    assert tickets.get_ticket(70,p)['panel_kind']=='public'
    b=tickets.open_ticket(10,50,'Staff request',p,panel_kind='staff')
    tickets.mark_ticket_open(b,71,p)
    with pytest.raises(sqlite3.IntegrityError): tickets.open_ticket(10,50,'Second staff request',p,panel_kind='staff')
    config.initialize(p)  # restart with both active tickets
    assert {r['panel_kind'] for r in tickets.active_tickets(p)}=={'public','staff'}


def test_activity_exceptions_persist_and_are_guild_specific(tmp_path):
    p=tmp_path/'existing.sqlite3';config.initialize(p)
    with config.connect(p) as c:c.execute('INSERT INTO log_exceptions VALUES(10,20)')
    config.initialize(p)
    assert s.excluded(10,20,p)
    assert not s.excluded(11,20,p)
    assert not s.excluded(10,21,p)


def ts(text):return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp())

@pytest.mark.parametrize('mode,days,expected', [('once',[],None),('hourly',[], '2026-12-18T17:00'),('daily',[],'2026-12-19T15:00'),('weekly',[],'2026-12-24T15:00'),('days',[0,2],'2026-12-21T15:00')])
def test_next_occurrence_skips_missed_repetitions(mode,days,expected):
    assert s.next_occurrence(ts('2026-12-17T15:00'),mode,days,ts('2026-12-18T16:30'))==(None if expected is None else ts(expected))


def test_discord_native_timestamp():
    dt=datetime(2026,12,17,20,17,tzinfo=timezone.utc)
    assert s.stamp(dt)==f'<t:{int(dt.timestamp())}:D> • <t:{int(dt.timestamp())}:t>'


def test_desktop_input_validation():
    from setup_panel import ids,role_rows,number
    assert ids('12, 13 12')==[12,13]
    assert role_rows('50: mute, embed',('mute','ban','embed'))=={50:[1,0,1]}
    with pytest.raises(ValueError): role_rows('50: admin',('mute','ban'))
    with pytest.raises(ValueError): number('invalid',True)


def test_registration_and_components_with_real_discord(tmp_path,monkeypatch):
    discord=pytest.importorskip('discord')
    monkeypatch.setenv('GT_BOT_DATABASE_PATH',str(tmp_path/'gt_bot.sqlite3'))
    config.initialize();config.save_settings(10,20)
    import main
    from announcement_dropdown import parse_options, PersistentMenu
    import asyncio
    async def run():
        bot=main.create_bot(); guild=discord.Object(id=10)
        for name in ('reminder','coinflip','embed','logexception','flipcoin'):
            assert bot.tree.get_command(name,guild=guild) is not None
        for name in ('reminder','coinflip','embed'):
            assert bot.get_command(name) is not None
        for name in ('play','pause','skip','queue','nowplaying','stop','resume','leave'):
            assert bot.get_command(name) is None and bot.tree.get_command(name,guild=guild) is None
        assert PersistentMenu(parse_options('Rules | Read the rules'),1).is_persistent()
        from studio_commands import ReminderPanel
        assert ReminderPanel(1,10,20).children
        await bot.close()
    asyncio.run(run())


def test_staff_ticket_activity_not_forwarded_to_generic_logs(tmp_path):
    p=tmp_path/'existing.sqlite3';config.initialize(p)
    with config.connect(p) as c:c.execute('UPDATE studio_settings SET staff_panel_channel_id=70,staff_log_channel_id=71')
    a=tickets.open_ticket(10,50,'Staff issue',p,panel_kind='staff');tickets.mark_ticket_open(a,72,p)
    b=tickets.open_ticket(10,50,'Public issue',p);tickets.mark_ticket_open(b,73,p)
    assert all(s.private_staff_channel(10,x,p) for x in (70,71,72))
    assert not s.private_staff_channel(10,73,p)
