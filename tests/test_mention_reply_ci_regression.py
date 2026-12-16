"""Compatibility with the existing GitHub CI tests and reply-ping safety."""
from types import SimpleNamespace
from mention_ledger import mentions_from_raw, explicit_mentions_from_message


def test_legacy_metadata_only_mentions_remain_compatible():
    payload = {'mentions': [{'id': '5'}, {'id': '5'}, {'id': '6'}],
               'mention_roles': ['50'], 'mention_everyone': True}
    assert mentions_from_raw(payload) == {5, 6}


def test_reply_without_manual_ping_does_not_count():
    reply_author = 123456789012345678
    msg = SimpleNamespace(content='Thanks!',
                          mentions=[SimpleNamespace(id=reply_author)],
                          reference=SimpleNamespace(message_id=333))
    assert explicit_mentions_from_message(msg) == set()


def test_reply_manual_ping_counts_only_tagged_users():
    reply_author = 123456789012345678
    manual = 234567890123456789
    msg = SimpleNamespace(content=f'Hi <@{manual}>!',
                          mentions=[SimpleNamespace(id=reply_author),
                                    SimpleNamespace(id=manual)],
                          reference=SimpleNamespace(message_id=333))
    assert explicit_mentions_from_message(msg) == {manual}


def test_raw_metadata_only_reply_never_promotes_implicit_ping():
    data = {'message_reference': {'message_id': '8'},
            'mentions': [{'id': '123456789012345678'}]}
    assert mentions_from_raw(data) == set()


def test_raw_reply_content_restricts_to_deliberate_tag():
    reply_author = 123456789012345678
    manual = 234567890123456789
    data = {'content': f'Hey <@{manual}>',
            'message_reference': {'message_id': '8'},
            'mentions': [{'id': str(reply_author)}, {'id': str(manual)}]}
    assert mentions_from_raw(data) == {manual}
