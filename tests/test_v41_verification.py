"""Pure verification and SQLite migration tests, no Discord dependency."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
import security_store as store
from verification_core import ChallengeManager


@pytest.fixture
def database(tmp_path, monkeypatch):
    p = tmp_path / 'gt_bot.sqlite3'
    monkeypatch.setenv('GT_BOT_DATABASE_PATH', str(p))
    config.initialize()
    config.save_settings(100, 200)
    return p


def test_security_config_preserves_old_tables(database):
    config.save_quarantine_role(301)
    config.save_staff_role(config.StaffRole(401, True, True, False))
    store.save_security(verify_channel_id=501, verified_role_id=502, honeypot_channel_id=503)
    first = store.get_security()
    assert first.verify_channel_id == 501
    assert first.verified_role_id == 502
    assert first.honeypot_channel_id == 503
    store.set_panel_message(501, 600)
    store.set_warning_message(503, 700)
    config.initialize()  # re-migrate existing data
    assert store.get_security().verify_panel_message_id == 600
    assert store.get_security().honeypot_warning_message_id == 700
    assert config.get_settings().quarantine_role_id == 301
    assert config.get_staff_roles()[401].can_ban is True
    store.save_security(verify_channel_id=501, verified_role_id=504, honeypot_channel_id=503)
    assert store.get_security().verify_panel_message_id == 600  # reuse same panel
    store.save_security(verify_channel_id=505, verified_role_id=504, honeypot_channel_id=503)
    assert store.get_security().verify_panel_message_id is None


def test_invalid_security_ids(database):
    with pytest.raises(ValueError):
        store.save_security(verify_channel_id=12, verified_role_id=13, honeypot_channel_id=12)
    with pytest.raises(ValueError):
        store.save_security(verify_channel_id=-1, verified_role_id=13, honeypot_channel_id=14)


def test_codes_and_attempt_limit_persist(database):
    when = datetime(2026, 11, 17, tzinfo=timezone.utc)
    clocks = [100.0]
    dates = [when]
    mgr = ChallengeManager(monotonic=lambda: clocks[0], utcnow=lambda: dates[0])
    state, c = mgr.issue(100, 77)
    assert state == 'new'
    assert len(c.code) == 6
    assert mgr.issue(100, 77)[0] == 'existing'
    assert mgr.issue(100, 77)[1].nonce == c.nonce
    for _ in range(4):
        assert mgr.validate(100, 77, c.nonce, 'ZZZZZZ') == 'wrong'
    assert mgr.validate(100, 77, c.nonce, 'ZZZZZZ') == 'locked'
    assert mgr.issue(100, 77)[0] == 'cooldown'
    assert ChallengeManager(monotonic=lambda: clocks[0], utcnow=lambda: dates[0]).remaining_lockout(100,77) == 900
    dates[0] += timedelta(minutes=15, seconds=1)
    clocks[0] += 901
    state, fresh = mgr.issue(100,77)
    assert state == 'new'
    assert mgr.validate(100,77,c.nonce,c.code) == 'missing'
    assert mgr.validate(100,77,fresh.nonce,fresh.code) == 'correct'
    mgr.consume(100,77,fresh.nonce)
    assert mgr.validate(100,77,fresh.nonce,fresh.code) == 'missing'


def test_expiration(database):
    mgr_time = [5.0]
    mgr = ChallengeManager(monotonic=lambda: mgr_time[0])
    _, challenge = mgr.issue(100,20)
    mgr_time[0] += 121
    assert mgr.validate(100,20,challenge.nonce,challenge.code) == 'expired'


def test_cooldown_is_per_member_and_server(database):
    now = datetime.now(timezone.utc)
    store.save_cooldown(100,22,now+timedelta(minutes=15))
    assert store.cooldown_remaining(100,22) > 0
    assert store.cooldown_remaining(100,23) == 0
    assert store.cooldown_remaining(200,22) == 0


def test_captcha_is_png():
    from PIL import Image
    from verification_core import CODE_LENGTH
    pytest.importorskip("discord")
    from security import human_code_image
    value = human_code_image('A1B2C3')
    img = Image.open(value)
    assert img.format == 'PNG'
    assert img.width >= 500
    rgba = img.convert('RGBA')
    assert rgba.getchannel('A').getextrema()[0] == 0
    assert all(channel.getextrema() == (255, 255) for channel in rgba.split()[:3])
    assert CODE_LENGTH == 6
