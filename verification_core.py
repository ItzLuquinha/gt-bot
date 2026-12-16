"""Short-lived one-user image challenge state, with SQLite-backed lockouts.

An image code is NOT strong proof of human identity; this reduces casual automation.
No code or rendered image is saved to disk or SQLite.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import secrets
import time
from typing import Callable

import security_store

ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
CODE_LENGTH = 6
CODE_TTL = 120
MAX_ATTEMPTS = 5
LOCKOUT_SECONDS = 900


@dataclass
class Challenge:
    code: str
    nonce: str
    expires_at: float
    attempts: int = 0


class ChallengeManager:
    def __init__(self, monotonic: Callable[[], float] = time.monotonic,
                 utcnow: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.clock = monotonic
        self.utcnow = utcnow
        self.pending: dict[tuple[int, int], Challenge] = {}

    def remaining_lockout(self, guild_id: int, user_id: int) -> int:
        return security_store.cooldown_remaining(guild_id, user_id, now=self.utcnow())

    def issue(self, guild_id: int, user_id: int) -> tuple[str, Challenge | None]:
        if self.remaining_lockout(guild_id, user_id):
            return 'cooldown', None
        key = (guild_id, user_id)
        now = self.clock()
        active = self.pending.get(key)
        if active and now < active.expires_at:
            return 'existing', active
        # Expired challenge resets attempts but never bypasses a persisted lockout.
        self._trim(now)
        challenge = Challenge(''.join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH)),
                              secrets.token_urlsafe(16), now + CODE_TTL)
        self.pending[key] = challenge
        return 'new', challenge

    def _trim(self, now: float) -> None:
        if len(self.pending) > 1000:
            self.pending = {k: v for k, v in self.pending.items() if v.expires_at > now}

    def validate(self, guild_id: int, user_id: int, nonce: str, provided: str) -> str:
        if self.remaining_lockout(guild_id, user_id):
            return 'cooldown'
        key = guild_id, user_id
        c = self.pending.get(key)
        if not c or c.nonce != nonce:
            return 'missing'
        if self.clock() >= c.expires_at:
            self.pending.pop(key, None)
            return 'expired'
        answer = provided.strip().upper()
        if secrets.compare_digest(answer, c.code):
            return 'correct'
        c.attempts += 1
        if c.attempts >= MAX_ATTEMPTS:
            self.pending.pop(key, None)
            security_store.save_cooldown(guild_id, user_id,
                self.utcnow() + timedelta(seconds=LOCKOUT_SECONDS))
            return 'locked'
        return 'wrong'

    def consume(self, guild_id: int, user_id: int, nonce: str) -> None:
        c = self.pending.get((guild_id, user_id))
        if c and c.nonce == nonce:
            self.pending.pop((guild_id, user_id), None)

    def invalidate(self, guild_id: int, user_id: int) -> None:
        self.pending.pop((guild_id, user_id), None)
