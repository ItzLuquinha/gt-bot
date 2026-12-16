"""Conservative, unit-testable mention resolution for GT Bot announcement modals.

Discord's modal inputs do not offer normal @mention autocomplete. Resolve a unique
@username / @role name to a real snowflake at composition time and whitelist
exact user/role IDs when publishing the Components V2 message. No mass pings.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from announcement_content import AnnouncementInputError

RAW_MENTION = re.compile(r"<@(?P<kind>[!&]?)(?P<id>\d{17,20})>")
PLAIN_MENTION = re.compile(r'(?<![\w<>])@(?:"(?P<quoted>[^"\n]{1,100})"|(?P<simple>[\w.\-]{1,64}))')
MAX_PINGED_USERS = 10
MAX_PINGED_ROLES = 3
RESERVED_NAMES = frozenset({"everyone", "here"})


@dataclass(frozen=True)
class AnnouncementMentions:
    body: str
    user_ids: tuple[int, ...]
    role_ids: tuple[int, ...]


def _match_members(guild, term: str) -> set[int]:
    needle = term.casefold()
    found = set()
    for member in getattr(guild, 'members', ()):
        if any(str(value).casefold() == needle for value in (
                getattr(member, 'name', None),
                getattr(member, 'display_name', None),
                getattr(member, 'global_name', None)) if value):
            found.add(int(member.id))
    return found


def _match_roles(guild, term: str) -> set[int]:
    needle = term.casefold()
    return {int(role.id) for role in getattr(guild, 'roles', ())
            if getattr(role, 'name', '').casefold() == needle and not role.is_default()}


def prepare_announcement_mentions(body: str, guild) -> AnnouncementMentions:
    """Convert unique natural @names; accept raw Discord mentions as authored.

    Ambiguous or unknown plain mentions fail rather than silently publish an
    announcement that appears to ping someone but actually does not.
    """
    # Don't rewrite the interiors of valid <@id>/<@&id> components.
    raw_spans = [(m.start(), m.end()) for m in RAW_MENTION.finditer(body)]

    def replace(match: re.Match) -> str:
        if any(start <= match.start() < end for start, end in raw_spans):
            return match.group(0)
        name = match.group('quoted') or match.group('simple')
        if name.casefold() in RESERVED_NAMES:
            # @everyone/@here are never allowed for announcement notifications.
            return match.group(0)
        users = _match_members(guild, name)
        roles = _match_roles(guild, name)
        if len(users) + len(roles) != 1:
            issue = 'Ambiguous' if users or roles else 'Unknown'
            raise AnnouncementInputError(
                f'✕ {issue} mention `@{name}`. Use a unique username/role name or '
                'the full Discord mention `<@userID>` / `<@&roleID>`.')
        if users:
            return f'<@{next(iter(users))}>'
        return f'<@&{next(iter(roles))}>'

    converted = PLAIN_MENTION.sub(replace, body)
    # Legacy Discord mentions <@!id> should produce the canonical <@id> markup.
    converted = re.sub(r'<@!(\d{17,20})>', r'<@\1>', converted)
    users, roles = set(), set()
    for match in RAW_MENTION.finditer(converted):
        recipient = int(match.group('id'))
        if match.group('kind') == '&':
            roles.add(recipient)
        else:
            users.add(recipient)
    if len(users) > MAX_PINGED_USERS or len(roles) > MAX_PINGED_ROLES:
        raise AnnouncementInputError(
            f'✕ Too many mentions. Maximum: {MAX_PINGED_USERS} users and '
            f'{MAX_PINGED_ROLES} roles per announcement.')
    return AnnouncementMentions(converted, tuple(sorted(users)), tuple(sorted(roles)))


def check_role_ping_permissions(mention_data: AnnouncementMentions, guild, actor, channel):
    """Permit only authorized role mentions, never higher-rank role ping escalation.

    The bot also needs native Mention Everyone to ping an unmentionable role;
    ordinary mentionable roles do not need this permission.
    """
    actor_permissions = channel.permissions_for(actor)
    bot_member = guild.me
    bot_permissions = channel.permissions_for(bot_member)
    for role_id in mention_data.role_ids:
        role = guild.get_role(role_id)
        if role is None or role.is_default():
            raise AnnouncementInputError('✕ Mentioned role is not on this server.')
        if (actor.id != guild.owner_id and not actor.guild_permissions.administrator
                and role >= actor.top_role):
            raise AnnouncementInputError('✕ You cannot ping a role equal to or above your rank.')
        if not role.mentionable and not (actor_permissions.mention_everyone
                                          and bot_permissions.mention_everyone):
            raise AnnouncementInputError(
                '✕ That role is not mentionable. A server administrator can make it '
                'mentionable or grant the necessary mention permission.')
    return mention_data
