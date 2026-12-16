import pytest

from parsing import InputError, parse_action, parse_duration


@pytest.mark.parametrize("value,seconds,display", [
    ("1m", 60, "1m"), ("30m", 1800, "30m"), ("2h", 7200, "2h"),
    ("7d", 604800, "7d"), ("28d", 2419200, "28d"),
    ("1H", 3600, "1h"), ("672h", 2419200, "672h"),
    ("1s", 1, "1s"), ("30s", 30, "30s"),
    ("1000s", 1000, "1000s"), ("100000s", 100000, "100000s"),
    ("1w", 604800, "1w"), ("4w", 2419200, "4w"),
    ("1sec", 1, "1s"), ("1000 second", 1000, "1000s"),
    ("100000 seconds", 100000, "100000s"),
    ("10mins", 600, "10m"), ("10 mins", 600, "10m"),
    ("2 hours", 7200, "2h"), ("3days", 259200, "3d"),
    ("2 weeks", 1209600, "2w"),
    ("1h30m", 5400, "1h30m"), ("2h 30m", 9000, "2h30m"),
    ("1w2d3h4m5s", 788645, "1w2d3h4m5s"),
    ("27d23h59m59s", 2419199, "27d23h59m59s"),
])
def test_simple_duration(value, seconds, display):
    assert parse_duration(value) == (seconds, display)


@pytest.mark.parametrize("invalid", [
    "", "0m", "0s", "-1m", "1.5h", "1ms", "1month", "1y",
    "29d", "673h", "5w", "4w1s", "99999d", "abc", "m1", " 1m",
    "1h30", "1hban", "9999999999999999999999999s", "3h25potatoes",
])
def test_duration_rejects_invalid(invalid):
    with pytest.raises(InputError):
        parse_duration(invalid)


def test_target_mention_with_reason():
    data = parse_action("ban", "<@123456789012345678> repeatedly spamming")
    assert (data.target_id, data.reason, data.duration_seconds) == (
        123456789012345678, "repeatedly spamming", None
    )


def test_kick_bang_mention():
    data = parse_action("kick", "<@!123456789012345678>")
    assert data.target_id == 123456789012345678
    assert data.reason == "No reason provided."


def test_reply_only():
    data = parse_action("ban", "spam in general", reply_target_id=111111111111111111)
    assert data.target_id == 111111111111111111
    assert data.reason == "spam in general"


def test_explicit_target_overrides_reply():
    data = parse_action("kick", "222222222222222222 misuse", reply_target_id=111111111111111111)
    assert data.target_id == 222222222222222222


def test_explicit_target_in_middle():
    data = parse_action("ban", "spam <@123456789012345678> in channels")
    assert data.reason == "spam in channels"


def test_mute_reply():
    data = parse_action("mute", "30m disruptive", reply_target_id=123456789012345678)
    assert data.duration_seconds == 1800
    assert data.duration_display == "30m"
    assert data.reason == "disruptive"


def test_mute_explicit():
    data = parse_action("mute", "<@123456789012345678> 2h rude")
    assert data.duration_seconds == 7200


def test_mute_id_after_duration():
    data = parse_action("mute", "2h <@123456789012345678> rude")
    assert data.duration_seconds == 7200


@pytest.mark.parametrize("action,args,error", [
    ("kick", "", "Member required"),
    ("mute", "30m", "Member required"),
    ("mute", "<@123456789012345678>", "Duration required"),
    ("mute", "<@123456789012345678> 31d", "Duration must"),
    ("mute", "<@123456789012345678> banana", "Invalid duration"),
    ("ban", "<@123456789012345678> <@222222222222222222>", "Multiple targets"),
    ("ban", "123456789012345678 222222222222222222", "Multiple targets"),
])
def test_invalid_commands(action, args, error):
    with pytest.raises(InputError, match=error):
        parse_action(action, args)


def test_long_reason_rejected():
    with pytest.raises(InputError, match="Reason too long"):
        parse_action("kick", "123456789012345678 " + "x" * 351)


def test_unknown_action_rejected():
    with pytest.raises(ValueError):
        parse_action("embed", "123456789012345678")


def test_out_of_range_target_rejected():
    with pytest.raises(InputError, match="Invalid member ID"):
        parse_action("ban", "99999999999999999999")


@pytest.mark.parametrize("input_text,seconds,display,reason", [
    ("1s noisy", 1, "1s", "noisy"),
    ("1000s violating rules", 1000, "1000s", "violating rules"),
    ("100000s rule violation", 100000, "100000s", "rule violation"),
    ("10 mins flooding the channel", 600, "10m", "flooding the channel"),
    ("1 week harassment", 604800, "1w", "harassment"),
    ("1h30m harassment", 5400, "1h30m", "harassment"),
    ("1w 2d 3h 4m 5s repeated spam", 788645, "1w2d3h4m5s", "repeated spam"),
    ("28d", 2419200, "28d", "No reason provided."),
    ("1s 123 messages", 1, "1s", "123 messages"),
])
def test_mute_seconds_weeks_and_duration_with_reason(input_text, seconds, display, reason):
    parsed = parse_action("mute", f"<@123456789012345678> {input_text}")
    assert parsed.duration_seconds == seconds
    assert parsed.duration_display == display
    assert parsed.reason == reason


def test_mute_reply_with_spaced_duration():
    parsed = parse_action("mute", "10 minutes rule violation", reply_target_id=123456789012345678)
    assert parsed.target_id == 123456789012345678
    assert (parsed.duration_seconds, parsed.reason) == (600, "rule violation")


def test_mute_target_mention_after_duration_and_multiple_words():
    parsed = parse_action("mute", "1w2d <@123456789012345678> targeted harassment")
    assert (parsed.duration_seconds, parsed.duration_display) == (777600, "1w2d")
    assert parsed.reason == "targeted harassment"


def test_invalid_mute_duration_above_four_weeks():
    with pytest.raises(InputError, match="28d"):
        parse_action("mute", "<@123456789012345678> 4w1s invalid")


@pytest.mark.parametrize("arguments,expected_seconds", [
    ("<@123456789012345678> 10s", 10),
    ("<@!123456789012345678> 10s", 10),
    ("123456789012345678 10s", 10),
    ("10s <@123456789012345678>", 10),
    ("<@123456789012345678> 1000s", 1000),
    ("<@123456789012345678> 100000s", 100000),
    ("<@123456789012345678> 10 mins", 600),
    ("<@123456789012345678> 1w", 604800),
])
def test_command_mute_direct_mention_and_seconds(arguments, expected_seconds):
    parsed = parse_action("mute", arguments)
    assert parsed.target_id == 123456789012345678
    assert parsed.duration_seconds == expected_seconds


def test_current_parser_does_not_have_old_error_message():
    from pathlib import Path
    import parsing
    assert "Invalid duration. Use 30m, 2h, or 7d." not in Path(parsing.__file__).read_text(encoding="utf-8")
