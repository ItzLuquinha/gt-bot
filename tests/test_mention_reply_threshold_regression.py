from types import SimpleNamespace as S
from mention_ledger import explicit_mentions_from_message


def test_embedded_reply_target_not_counted_even_if_in_body():
    target = 123456789012345678
    message = S(content=f"Hello <@{target}>",
                mentions=[S(id=target)],
                reference=S(resolved=S(author=S(id=target))))
    assert explicit_mentions_from_message(message) == set()


def test_reply_other_explicit_mention_still_counts():
    target = 123456789012345678
    other = 234567890123456789
    message = S(content=f"Hello <@{target}> and <@{other}>",
                mentions=[S(id=target), S(id=other)],
                reference=S(resolved=S(author=S(id=target))))
    assert explicit_mentions_from_message(message) == {other}


def test_normal_message_still_counts_mentions():
    target = 123456789012345678
    msg = S(content=f"<@{target}>", mentions=[S(id=target)], reference=None)
    assert explicit_mentions_from_message(msg) == {target}
