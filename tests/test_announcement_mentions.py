"""Offline tests for real pingable mentions inside Discord announcement modals."""
from types import SimpleNamespace as NS
import pytest

from announcement_mentions import (
    prepare_announcement_mentions, check_role_ping_permissions,
    MAX_PINGED_USERS, MAX_PINGED_ROLES,
)
from announcement_content import AnnouncementInputError

UID = 123456789012345678
UID2 = 223456789012345678
RID = 323456789012345678
RID2 = 423456789012345678

class Role:
    def __init__(self, id, name, position, mentionable=True, default=False):
        self.id, self.name, self.position = id, name, position
        self.mentionable, self.default = mentionable, default
    def is_default(self): return self.default
    def __ge__(self, other): return self.position >= other.position


def make_guild(*, role_mentionable=True, actor_rank=50):
    actor=NS(id=UID, name='alex', display_name='Alex', global_name=None,
             top_role=Role(99, 'Supervisor', actor_rank),
             guild_permissions=NS(administrator=False))
    other=NS(id=UID2, name='bobby', display_name='Bobby', global_name='Bob')
    role=Role(RID, 'Active Members', 20, role_mentionable)
    higher_role=Role(RID2, 'Admin Staff', 80)
    bot=NS(id=999, top_role=Role(999, 'GT Bot', 90))
    guild=NS(members=[actor,other], roles=[role,higher_role],
             get_role=lambda id: {RID:role,RID2:higher_role}.get(id),
             owner_id=111, me=bot)
    def perms(member):return NS(mention_everyone=False)
    channel=NS(permissions_for=perms)
    return guild,actor,channel


def test_resolves_plain_user_and_quoted_role_and_raw_snowflakes():
    guild,_,_=make_guild()
    result=prepare_announcement_mentions(
        f'Hello @Bobby, team @"Active Members" and <@!{UID}>!', guild)
    assert f'<@{UID2}>' in result.body
    assert f'<@&{RID}>' in result.body
    assert f'<@{UID}>' in result.body
    assert result.user_ids == (UID, UID2)
    assert result.role_ids == (RID,)


def test_exact_user_mentions_notify_without_names_lookup():
    guild,_,_=make_guild()
    result=prepare_announcement_mentions(f'Hello <@{UID2}>', guild)
    assert result.user_ids == (UID2,)
    assert result.body == f'Hello <@{UID2}>'


def test_reserved_broadcasts_never_become_target_ids():
    guild,_,_=make_guild()
    result=prepare_announcement_mentions('@everyone @here attention', guild)
    assert result.user_ids == ()
    assert result.role_ids == ()
    assert result.body.startswith('@everyone @here')


def test_unknown_or_ambiguous_plain_mentions_are_not_silently_sent():
    guild,_,_=make_guild()
    with pytest.raises(AnnouncementInputError, match='Unknown'):
        prepare_announcement_mentions('@notThere', guild)
    guild.members.append(NS(id=555, name='bob', display_name='Bobby', global_name=None))
    with pytest.raises(AnnouncementInputError, match='Ambiguous'):
        prepare_announcement_mentions('@Bobby', guild)


def test_emails_are_not_interpreted_as_pings():
    guild,_,_=make_guild()
    result=prepare_announcement_mentions('Write to alex@example.com today', guild)
    assert result.body == 'Write to alex@example.com today'
    assert not result.user_ids


def test_role_mentions_are_rank_limited():
    guild,actor,channel=make_guild()
    ok=prepare_announcement_mentions(f'@"Active Members"',guild)
    check_role_ping_permissions(ok,guild,actor,channel)
    protected=prepare_announcement_mentions(f'<@&{RID2}>',guild)
    with pytest.raises(AnnouncementInputError,match='equal to or above'):
        check_role_ping_permissions(protected,guild,actor,channel)


def test_unmentionable_role_requires_both_author_and_bot_permissions():
    guild,actor,channel=make_guild(role_mentionable=False)
    result=prepare_announcement_mentions(f'<@&{RID}>',guild)
    with pytest.raises(AnnouncementInputError,match='not mentionable'):
        check_role_ping_permissions(result,guild,actor,channel)
    channel.permissions_for=lambda _:NS(mention_everyone=True)
    check_role_ping_permissions(result,guild,actor,channel)


def test_mention_count_limits():
    guild,_,_=make_guild()
    with pytest.raises(AnnouncementInputError, match='Too many'):
        prepare_announcement_mentions(' '.join(f'<@{100000000000000000 + i}>'
                                              for i in range(MAX_PINGED_USERS+1)),guild)
    with pytest.raises(AnnouncementInputError, match='Too many'):
        prepare_announcement_mentions(' '.join(f'<@&{300000000000000000 + i}>'
                                              for i in range(MAX_PINGED_ROLES+1)),guild)
