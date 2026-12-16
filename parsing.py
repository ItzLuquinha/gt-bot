"""Strict, dependency-free parsing for GT Bot moderation commands."""

from __future__ import annotations

from dataclasses import dataclass
import re

DURATION_PARSER_BUILD = "2026-11-18-all-units-s-m-h-d-w-v3"
MAX_TIMEOUT_SECONDS = 28 * 24 * 60 * 60  # Discord's native timeout limit.
# Discord snowflakes are currently 17–20 decimal digits.
TARGET_RE = re.compile(r"^(?:<@!?(\d{17,20})>|(\d{17,20}))$")
# Seconds are intentionally supported, including 1s. A very short timeout may
# expire before the user notices it, but that is not a parsing error.
UNIT_ALIASES = {
    "s": (1, "s"), "sec": (1, "s"), "secs": (1, "s"),
    "second": (1, "s"), "seconds": (1, "s"),
    "m": (60, "m"), "min": (60, "m"), "mins": (60, "m"),
    "minute": (60, "m"), "minutes": (60, "m"),
    "h": (3600, "h"), "hr": (3600, "h"), "hrs": (3600, "h"),
    "hour": (3600, "h"), "hours": (3600, "h"),
    "d": (86400, "d"), "day": (86400, "d"), "days": (86400, "d"),
    "w": (604800, "w"), "wk": (604800, "w"), "wks": (604800, "w"),
    "week": (604800, "w"), "weeks": (604800, "w"),
}
# Longer aliases go first: "minutes" must not be parsed as "m" + stray text.
_UNIT_PATTERN = "|".join(sorted(UNIT_ALIASES, key=len, reverse=True))
DURATION_PART_RE = re.compile(rf"(?P<amount>[1-9][0-9]{{0,9}})[ \t]*(?P<unit>{_UNIT_PATTERN})(?![a-z])", re.IGNORECASE)
MAX_REASON_CHARS = 350
MAX_DISCORD_ID = 2**63 - 1


class InputError(ValueError):
    """A short, safe message intended to be shown to the moderator."""


@dataclass(frozen=True)
class ParsedAction:
    target_id: int
    reason: str
    duration_seconds: int | None
    duration_display: str | None


def extract_target(arguments: str) -> tuple[int | None, str]:
    """Remove one explicit mention/ID from the token stream, preserving reason order."""
    words = arguments.split()
    indices: list[int] = []
    ids: list[int] = []
    for index, token in enumerate(words):
        found = TARGET_RE.fullmatch(token)
        if found:
            indices.append(index)
            ids.append(int(found.group(1) or found.group(2)))
    if len(ids) > 1:
        raise InputError("✕ Multiple targets specified.")
    if not ids:
        return None, arguments.strip()
    words.pop(indices[0])
    return ids[0], " ".join(words).strip()


def _duration_prefix(raw: str) -> tuple[int, str, int]:
    """Read a duration at the start of a string, returning its consumed length.

    Supports 1s, 100000s, 10mins, 2 weeks, 1w2d3h4m5s, and 1h 30m.
    Only a *complete* duration may be followed by a space-delimited reason.
    """
    position = 0
    total = 0
    pieces: list[str] = []
    while True:
        match = DURATION_PART_RE.match(raw, position)
        if match is None:
            raise InputError("✕ Invalid duration. Use 1s, 10m, 2h, 7d, or 1w.")

        number = int(match.group("amount"))
        multiplier, short_unit = UNIT_ALIASES[match.group("unit").lower()]
        total += number * multiplier
        if total > MAX_TIMEOUT_SECONDS:
            raise InputError("✕ Duration must be between 1s and 28d (4w).")
        pieces.append(f"{number}{short_unit}")
        if len(pieces) > 32:
            raise InputError("✕ Too many duration components.")
        position = match.end()
        if position == len(raw):
            break

        if raw[position].isspace():
            after_spaces = position
            while after_spaces < len(raw) and raw[after_spaces].isspace():
                after_spaces += 1
            # Whitespace followed by a new duration component: combine it.
            if DURATION_PART_RE.match(raw, after_spaces):
                position = after_spaces
                continue
            # Otherwise the remainder is the optional reason, not the duration.
            break

        # Adjacent duration components are allowed, e.g. 1w2d or 1h30m.
        if raw[position].isdigit() and DURATION_PART_RE.match(raw, position):
            continue
        # Never silently accept a malformed suffix: 10ms is not 10m.
        raise InputError("✕ Invalid duration. Use 1s, 10m, 2h, 7d, or 1w.")

    return total, "".join(pieces), position


def parse_duration(raw: str) -> tuple[int, str]:
    """Parse a complete duration using short or long units (max 28 days)."""
    seconds, display, consumed = _duration_prefix(raw)
    if raw[consumed:].strip():
        raise InputError("✕ Invalid duration. Use 1s, 10m, 2h, 7d, or 1w.")
    return seconds, display


def parse_action(action: str, arguments: str, reply_target_id: int | None = None) -> ParsedAction:
    """Resolve explicit mention/ID or replied-to member; parse mute duration.

    Mute accepts one or more duration components at the start, followed by an
    optional reason. The target mention/ID can occur before or after duration.
    """
    if action not in {"kick", "ban", "mute", "unmute", "unban"}:
        raise ValueError("Unknown moderation action")
    explicit, rest = extract_target(arguments)
    target = explicit if explicit is not None else reply_target_id
    if target is None:
        raise InputError("✕ Member required.")
    if not isinstance(target, int) or not (0 < target <= MAX_DISCORD_ID):
        raise InputError("✕ Invalid member ID.")

    duration_seconds: int | None = None
    duration_display: str | None = None
    if action == "mute":
        if not rest:
            raise InputError("✕ Duration required.")
        duration_seconds, duration_display, consumed = _duration_prefix(rest)
        rest = rest[consumed:].strip()

    reason = rest.strip() or "No reason provided."
    if len(reason) > MAX_REASON_CHARS:
        raise InputError(f"✕ Reason too long (max {MAX_REASON_CHARS} characters).")
    return ParsedAction(target, reason, duration_seconds, duration_display)
