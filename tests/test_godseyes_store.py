"""Database migrations and restart-safe moderation persistence."""
from __future__ import annotations

import time

import config
from godseyes_store import Store, EVIDENCE_TTL, REVIEW_DELAY


def make_store(tmp_path):
    path=tmp_path / 'gt_bot.sqlite3'
    config.initialize(path)
    config.initialize(path)  # idempotent, safe repeated deploys
    return Store(path)


def test_default_off_and_channel_management(tmp_path):
    store=make_store(tmp_path)
    assert not store.settings(10).enabled
    assert store.settings(10).channels==frozenset()
    store.channel(10,123,True)
    store.channel(10,456,True)
    store.channel(10,456,True)
    store.review_channel(10,987)
    store.enabled(10,True)
    assert store.settings(10).enabled
    assert store.settings(10).channels==frozenset({123,456})
    assert store.settings(10).review_channel_id==987
    store.channel(10,123,False)
    assert store.settings(10).channels==frozenset({456})
    assert Store(store.db_path).settings(10).enabled  # persisted across restarts


def test_queued_cases_after_60_seconds_and_after_restart(tmp_path):
    store=make_store(tmp_path)
    case=store.record_case(5,101,202,303,'original','reason','n****r','medium','message',now=1000)
    assert case>0
    assert len(store.due(now=1000+REVIEW_DELAY-1))==0
    assert len(Store(store.db_path).due(now=1000+REVIEW_DELAY))==1
    store.set_latest(5,101,'edited evidence')
    result=store.case_for_message(5,101)
    assert result['original']=='original'
    assert result['latest']=='edited evidence'
    store.mark(case,'review')
    assert not store.due(now=5000)


def test_confirmed_case_never_accidentally_downgrades_to_queue(tmp_path):
    store=make_store(tmp_path)
    case=store.record_case(5,101,202,303,'offense','reason','f****t','high','message',state='confirmed')
    store.record_case(5,101,202,303,'another edit','reason','f****t','medium','message',state='queued')
    assert store.case_for_message(5,101)['state']=='confirmed'
    assert store.case_for_message(5,101)['id']==case
    assert not store.due(now=time.time()+200)


def test_escalation_resets_after_seven_days_without_new_violation(tmp_path):
    store=make_store(tmp_path)
    now=1_000_000
    assert store.next_violation(5,101,now=now)==1
    store.violation(5,101,'warning',now=now)
    assert store.next_violation(5,101,now=now+100)==2
    store.violation(5,101,'timeout 30m',now=now+100)
    assert store.next_violation(5,101,now=now+500)==3
    store.violation(5,101,'timeout 24h',now=now+500)
    assert store.next_violation(5,101,now=now+800)==4
    assert store.next_violation(5,101,now=now+800+EVIDENCE_TTL+1)==1


def test_streak_continues_if_each_violation_within_seven_days(tmp_path):
    store=make_store(tmp_path)
    now=time.time()-EVIDENCE_TTL*2
    store.violation(5,101,'warning',now=now)
    store.violation(5,101,'timeout 30m',now=now+EVIDENCE_TTL-60)
    store.purge(now=now+EVIDENCE_TTL+120)
    # First violation evidence expired; ongoing streak still persists.
    assert store.next_violation(5,101,now=now+EVIDENCE_TTL+120)==3


def test_clearstrikes_does_not_clear_other_users(tmp_path):
    store=make_store(tmp_path)
    store.violation(5,101,'warning')
    store.violation(5,102,'warning')
    assert store.clearstrikes(5,101)==1
    assert store.next_violation(5,101)==1
    assert store.next_violation(5,102)==2


def test_staff_log_is_recorded_and_evidence_expires(tmp_path):
    store=make_store(tmp_path)
    created=time.time()-EVIDENCE_TTL-20
    case=store.record_case(5,101,202,303,'raw evidence','rule','n****r','medium','message',state='review',now=created)
    store.note_log(case,222,333)
    assert len(store.expired_logs())==1
    store.purge()
    assert store.case_for_message(5,101) is None
    with store.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM ge_cases').fetchone()[0]==0


def test_expires_old_user_identifiers_preserves_aggregate(tmp_path):
    store=make_store(tmp_path)
    store.violation(5,101,'warning',now=time.time()-EVIDENCE_TTL-20)
    store.purge()
    with store.connect() as c:
        assert c.execute('SELECT COUNT(*) FROM ge_violations').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM ge_streaks').fetchone()[0]==0
        assert c.execute('SELECT expired_violations FROM ge_totals WHERE guild_id=5').fetchone()[0]==1


def test_admin_approved_bypass_persists(tmp_path):
    store=make_store(tmp_path)
    store.approve(5,'n1gg3r',777)
    assert Store(store.db_path).approved(5)=={'n1gg3r'}
