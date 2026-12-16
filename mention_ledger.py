"""Dependency-free, transient mention accounting for GT Bot anti-spam."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

WINDOW = 5 * 60
WARNING_THRESHOLD = 5
QUARANTINE_THRESHOLD = 11
MENTION_RE = re.compile(r'<@!?(\d{17,20})>')


def mentions_from_raw(data: dict) -> set[int]:
    """Extract user mentions from raw Discord payloads, excluding role mentions.

    Preserve the original metadata-only behavior for older event consumers.
    When message content is supplied, count only user IDs explicitly tagged
    in that content, so an implicit reply ping does not inflate the count.

    The live anti-mention listener fetches Message objects and uses
    ``explicit_mentions_from_message`` for final enforcement, rather than
    relying on incomplete raw edit payloads.
    """
    if 'content' in data:
        content = data['content']
        if not isinstance(content, str):
            return set()
        ids = {int(mid) for mid in MENTION_RE.findall(content)}
        if 'mentions' in data:
            actual = {int(m['id']) for m in (data['mentions'] or [])
                      if isinstance(m, dict) and m.get('id')}
            return ids & actual
        return ids

    # Metadata-only raw events have no content to distinguish explicit pings
    # from reply pings. Preserve the legacy parser contract for callers that
    # need user IDs, but never use this fallback for moderation decisions.
    if 'message_reference' in data or 'referenced_message' in data:
        return set()
    return {int(m['id']) for m in (data.get('mentions') or [])
            if isinstance(m, dict) and m.get('id')}


def explicit_mentions_from_message(message) -> set[int]:
    """Ignore the implicit ping attached to replies, including edited replies.

    Raw ``Message.content`` contains explicit ``<@id>`` tokens; the separate
    ``Message.mentions`` collection can also include the referenced author.
    Checking both ensures that code-like text alone is not counted as a ping.
    """
    content = getattr(message, 'content', None)
    if not isinstance(content, str):
        return set()
    ids = {int(mid) for mid in MENTION_RE.findall(content)}
    mentioned_users = getattr(message, 'mentions', None)
    if mentioned_users is not None:
        ids &= {int(user.id) for user in mentioned_users if getattr(user, 'id', None) is not None}

    # Discord's reply ping is not an intentional mention in the reply body.
    # Although it is normally absent from content, also explicitly subtract
    # the referenced author's ID when the referenced message is available.
    # Keep other manually typed user mentions countable.
    reference = getattr(message, 'reference', None)
    if reference is not None:
        reference_type = getattr(reference, 'type', None)
        if getattr(reference_type, 'name', None) != 'forward':
            referenced_message = (getattr(reference, 'resolved', None) or
                                  getattr(reference, 'cached_message', None))
            referenced_author = getattr(referenced_message, 'author', None)
            author_id = getattr(referenced_author, 'id', None)
            if author_id is not None:
                ids.discard(int(author_id))
    return ids


@dataclass(frozen=True)
class Contribution:
    author_id: int
    channel_id: int
    message_id: int
    mentioned: frozenset[int]
    at: float


class MentionLedger:
    """Pure in-memory model; edits replace, deletes subtract, expiry uses event time."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.messages: dict[int, Contribution] = {}
        self.warned: set[int] = set()
        self.quarantined: set[int] = set()

    def prune(self, now: float | None = None):
        now = self.clock() if now is None else now
        for mid, item in list(self.messages.items()):
            if now - item.at >= WINDOW:
                self.messages.pop(mid, None)
        active = {c.author_id for c in self.messages.values()}
        self.warned.intersection_update(active)
        self.quarantined.intersection_update(active)

    def put(self, author_id: int, channel_id: int, message_id: int,
            mentioned: set[int], now: float | None = None) -> int:
        now = self.clock() if now is None else now
        self.prune(now)
        # A revision with no actual pings contributes nothing.
        if mentioned:
            self.messages[message_id] = Contribution(
                author_id, channel_id, message_id, frozenset(mentioned), now)
        else:
            self.messages.pop(message_id, None)
        return self.total(author_id, now)

    def remove(self, message_id: int) -> int | None:
        item = self.messages.pop(message_id, None)
        if item is None:
            return None
        # Preserve the incident's one-warning guard until there are no messages.
        if not any(c.author_id == item.author_id for c in self.messages.values()):
            self.warned.discard(item.author_id)
            self.quarantined.discard(item.author_id)
        return item.author_id

    def total(self, author_id: int, now: float | None = None) -> int:
        now = self.clock() if now is None else now
        return sum(len(c.mentioned) for c in self.messages.values()
                   if c.author_id == author_id and now - c.at < WINDOW)

    def contributing(self, author_id: int, now: float | None = None) -> list[Contribution]:
        now = self.clock() if now is None else now
        return [c for c in self.messages.values()
                if c.author_id == author_id and now - c.at < WINDOW]

