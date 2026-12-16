"""Pure unit tests for exact 3.0 five-minute mention accounting."""
from mention_ledger import MentionLedger, mentions_from_raw


def test_same_person_once_per_message_repeat_across_messages():
    ledger = MentionLedger(clock=lambda: 100)
    ledger.put(1, 10, 101, {20})  # duplicate mention tokens normalized to a set
    assert ledger.put(1, 10, 102, {20}) == 2
    assert ledger.put(1, 11, 103, {20, 21, 22}) == 5
    assert ledger.total(1) == 5


def test_edit_replaces_entire_contribution_and_time():
    ledger = MentionLedger(clock=lambda: 0)
    ledger.put(1, 2, 10, {3, 4}, now=100)
    assert ledger.put(1, 2, 10, {5}, now=300) == 1
    assert ledger.total(1, now=400) == 1
    assert ledger.total(1, now=601) == 0


def test_deleted_messages_reduce_count_even_if_auto_deleted():
    ledger = MentionLedger(clock=lambda: 100)
    for i in range(11):
        assert ledger.put(1, 2, 100+i, {10}) == i+1
    ledger.quarantined.add(1)
    assert ledger.total(1) == 11
    ledger.remove(109)
    assert ledger.total(1) == 10
    assert 1 in ledger.quarantined  # other messages remain
    for i in range(11):
        ledger.remove(100+i)
    assert ledger.total(1) == 0


def test_rolling_window_exact_boundary_and_author_isolation():
    ledger = MentionLedger(clock=lambda: 0)
    ledger.put(1, 3, 30, {10, 11}, now=100)
    ledger.put(2, 3, 31, {10}, now=399)
    assert ledger.total(1, now=399) == 2
    assert ledger.total(1, now=400) == 0
    assert ledger.total(2, now=400) == 1


def test_no_mentions_clears_old_edited_contribution():
    ledger = MentionLedger(clock=lambda: 0)
    ledger.put(1, 2, 3, {4}, now=1)
    assert ledger.put(1, 2, 3, set(), now=2) == 0
    assert ledger.contributing(1, now=2) == []


def test_raw_mentions_exclude_roles_everyone_and_here():
    assert mentions_from_raw({'content': '<@123456789012345678> <@!234567890123456789> '
                                        '<@&345678901234567890> @everyone @here'}) == {
                                            123456789012345678, 234567890123456789}
    assert mentions_from_raw({'mentions': [{'id': '5'}, {'id': '5'}, {'id': '6'}],
                              'mention_roles':['50'], 'mention_everyone':True}) == {5, 6}


def test_warning_once_per_nonempty_incident_until_all_messages_expire():
    ledger = MentionLedger(clock=lambda: 100)
    ledger.put(1, 2, 3, {4}, now=100)
    ledger.warned.add(1)
    ledger.put(1, 2, 4, {5}, now=110)
    ledger.remove(3)
    assert 1 in ledger.warned
    ledger.prune(now=411)
    assert 1 not in ledger.warned
