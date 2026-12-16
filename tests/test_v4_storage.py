"""GT Bot 4.0 migrations, ACL backup, ticket concurrency and welcome persistence."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

import config
import v4_store as store


def new_db(tmp_path):
    p=tmp_path/'gt_bot.sqlite3'
    config.initialize(p)
    return p


def test_migration_idempotent_preserves_v3_history(tmp_path):
    p=new_db(tmp_path)
    config.save_settings(111,222,p)
    config.save_staff_role(config.StaffRole(333,True,False,True,True,True),p)
    config.record_action('quarantine',111,444,555,'excessive mentions',86400,p)
    config.initialize(p)
    config.initialize(p)
    role=config.get_staff_roles(p)[333]
    assert role.can_quarantine and role.can_embed and not role.can_purge
    with config.connect(p) as conn:
        row=conn.execute('SELECT action,reason FROM moderation_history').fetchone()
        assert (row['action'],row['reason'])==('quarantine','excessive mentions')
        assert conn.execute('SELECT COUNT(*) FROM community_settings').fetchone()[0]==1


def test_v4_permissions_default_deny(tmp_path):
    p=new_db(tmp_path)
    role=config.StaffRole(123,False,False,False)
    config.save_staff_role(role,p)
    loaded=config.get_staff_roles(p)[123]
    assert not loaded.permits('purge')
    assert not loaded.permits('lock')
    assert not loaded.permits('role')
    assert loaded.can_purge is False and loaded.can_role is False


def test_v4_permissions_roundtrip(tmp_path):
    p=new_db(tmp_path)
    role=config.StaffRole(123,False,False,False,False,False,True,True,True)
    config.save_staff_role(role,p)
    loaded=config.get_staff_roles(p)[123]
    assert loaded==role
    assert all(loaded.permits(a) for a in ('purge','lock','role'))
    config.save_staff_role(config.StaffRole(123,True,True,True),p)
    assert all(not config.get_staff_roles(p)[123].permits(a) for a in ('purge','lock','role'))


def test_community_roundtrip(tmp_path):
    p=new_db(tmp_path)
    assert store.get_community(p)==store.CommunitySettings()
    store.save_community(welcome_channel_id=1,ticket_panel_channel_id=2,
                         ticket_category_id=3,ticket_log_channel_id=4,db_path=p)
    c=store.get_community(p)
    assert (c.welcome_channel_id,c.ticket_panel_channel_id,c.ticket_category_id,c.ticket_log_channel_id)==(1,2,3,4)
    store.set_panel_message(2,999,p)
    assert store.get_community(p).ticket_panel_message_id==999
    store.save_community(welcome_channel_id=1,ticket_panel_channel_id=2,
                         ticket_category_id=3,ticket_log_channel_id=4,db_path=p)
    assert store.get_community(p).ticket_panel_message_id is None


def test_invalid_community_ids(tmp_path):
    p=new_db(tmp_path)
    with pytest.raises(ValueError):
        store.save_community(ticket_log_channel_id=-4,db_path=p)


def test_lock_targets_and_cannot_remove_active(tmp_path):
    p=new_db(tmp_path)
    store.add_lock_target(111,p)
    store.add_lock_target(111,p)
    store.add_lock_target(222,p)
    assert store.list_lock_targets(p)==[111,222]
    with pytest.raises(ValueError):
        store.add_lock_target(0,p)
    store.prepare_lock(111,[(31,'role',True,64,0)],p)
    with pytest.raises(ValueError):
        store.remove_lock_target(111,p)
    store.finish_unlock(111,p)
    store.remove_lock_target(111,p)
    assert store.list_lock_targets(p)==[222]


def test_lock_permission_snapshot_exactness(tmp_path):
    p=new_db(tmp_path)
    rows=[(222,'role',False,0,0),(333,'member',True,131072,1024)]
    store.prepare_lock(111,rows,p)
    assert store.lock_state(111,p)=='locking'
    assert store.saved_overwrites(111,p)==[
        {'channel_id':111,'target_id':222,'target_kind':'role','existed':0,'original_allow':0,'original_deny':0},
        {'channel_id':111,'target_id':333,'target_kind':'member','existed':1,'original_allow':131072,'original_deny':1024}]
    with pytest.raises(ValueError):
        store.prepare_lock(111,rows,p)
    store.mark_lock(111,'locked',p)
    assert store.all_lock_states(p)=={111:'locked'}
    config.initialize(p)
    assert store.lock_state(111,p)=='locked'
    store.finish_unlock(111,p)
    assert store.lock_state(111,p) is None and not store.saved_overwrites(111,p)


def test_support_roles(tmp_path):
    p=new_db(tmp_path)
    store.add_support_role(222,p)
    store.add_support_role(222,p)
    store.add_support_role(333,p)
    assert store.support_role_ids(p)=={222,333}
    store.remove_support_role(222,p)
    assert store.support_role_ids(p)=={333}


def test_first_welcome_exactly_once(tmp_path):
    p=new_db(tmp_path)
    assert store.first_welcome(11,22,p)
    assert not store.first_welcome(11,22,p)
    assert store.first_welcome(11,23,p)
    store.undo_welcome(11,22,p)
    assert store.first_welcome(11,22,p)
    config.initialize(p)
    assert not store.first_welcome(11,22,p)


def test_first_welcome_race(tmp_path):
    p=new_db(tmp_path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        done=list(pool.map(lambda _:store.first_welcome(11,22,p),range(16)))
    assert sum(done)==1


def test_only_one_open_ticket_per_member(tmp_path):
    p=new_db(tmp_path)
    first=store.open_ticket(10,20,'First issue',p)
    with pytest.raises(sqlite3.IntegrityError):
        store.open_ticket(10,20,'Second issue',p)
    other=store.open_ticket(10,21,'Other member',p)
    assert other > first
    store.mark_ticket_open(first,777,p)
    assert store.get_ticket(777,p)['state']=='open'
    assert not store.ticket_state(first,'closing','closed',p)
    assert store.ticket_state(first,'open','closing',p)
    assert store.ticket_state(first,'closing','closed',p)
    assert store.open_ticket(10,20,'New issue',p) > other


def test_ticket_create_race(tmp_path):
    p=new_db(tmp_path)
    def attempt(_):
        try:
            return store.open_ticket(10,20,'Hi there',p)
        except sqlite3.IntegrityError:
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(attempt,range(20)))
    assert len([x for x in results if x is not None])==1


def test_reconcile_inflight_and_lost_channel(tmp_path):
    p=new_db(tmp_path)
    first=store.open_ticket(10,20,'Issue',p)
    second=store.open_ticket(10,21,'Other',p)
    store.mark_ticket_open(second,888,p)
    class FakeGuild:
        text_channels=[type('FakeChannel',(),{'id':777,'topic':f'gt_bot-ticket:{first}:owner:20'})()]
        def get_channel(self,cid):
            return next((x for x in self.text_channels if x.id==cid),None)
    # Explicit path must be carried by every DB call.
    store.reconcile_tickets(FakeGuild(),p)
    assert store.get_ticket(777,p)['state']=='open'
    with config.connect(p) as conn:
        state=conn.execute('SELECT state FROM tickets WHERE id=?',(second,)).fetchone()['state']
    assert state=='closed'


def test_creating_ticket_without_channel_cleaned_on_restart(tmp_path):
    p=new_db(tmp_path)
    t=store.open_ticket(1,2,'Problem',p)
    class FakeGuild:
        text_channels=[]
        def get_channel(self,cid): return None
    store.reconcile_tickets(FakeGuild(),p)
    with config.connect(p) as conn:
        assert conn.execute('SELECT 1 FROM tickets WHERE id=?',(t,)).fetchone() is None


def test_explicit_private_transcript_viewer_roles_are_independent(tmp_path):
    p=new_db(tmp_path)
    config.save_settings(100, 222, p)
    assert store.ticket_log_viewer_role_ids(p) == set()
    with pytest.raises(ValueError, match='@everyone'):
        store.add_ticket_log_viewer_role(100, p)
    store.add_ticket_log_viewer_role(401, p)
    store.add_ticket_log_viewer_role(401, p)
    assert store.ticket_log_viewer_role_ids(p) == {401}
    assert store.support_role_ids(p) == set()  # viewer != ticket staff
    config.initialize(p)
    assert store.ticket_log_viewer_role_ids(p) == {401}
    store.remove_ticket_log_viewer_role(401, p)
    assert store.ticket_log_viewer_role_ids(p) == set()


def test_ticket_blacklist_persists_across_initialization_and_is_guild_scoped(tmp_path):
    p = new_db(tmp_path)
    assert not store.is_ticket_blacklisted(10, 20, p)
    assert store.blacklist_ticket_user(10, 20, 30, p) is True
    assert store.blacklist_ticket_user(10, 20, 31, p) is False
    assert store.is_ticket_blacklisted(10, 20, p)
    assert not store.is_ticket_blacklisted(11, 20, p)
    entry = store.ticket_blacklist_entry(10, 20, p)
    assert entry["moderator_id"] == 30
    config.initialize(p)
    assert store.is_ticket_blacklisted(10, 20, p)
    assert store.unblacklist_ticket_user(10, 20, p) is True
    assert store.unblacklist_ticket_user(10, 20, p) is False
    assert not store.is_ticket_blacklisted(10, 20, p)


def test_ticket_blacklist_rejects_invalid_ids(tmp_path):
    p = new_db(tmp_path)
    with pytest.raises(ValueError):
        store.blacklist_ticket_user(10, 0, 30, p)


def test_blackticket_prefix_and_slash_commands_are_registered(tmp_path, monkeypatch):
    discord = pytest.importorskip("discord")
    from discord.ext import commands
    from tickets import register_listeners

    path = tmp_path / "gt_bot.sqlite3"
    monkeypatch.setenv("GT_BOT_DATABASE_PATH", str(path))
    config.initialize()
    config.save_settings(100, 200)
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    register_listeners(bot)
    assert bot.get_command("blackticket") is not None
    assert bot.get_command("unblackticket") is not None
    guild = discord.Object(id=100)
    assert bot.tree.get_command("blackticket", guild=guild) is not None
    assert bot.tree.get_command("unblackticket", guild=guild) is not None
