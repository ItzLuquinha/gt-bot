from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_setup_exposes_blackticket_role_permission():
    source = (ROOT / "setup.py").read_text(encoding="utf-8")
    assert "role.can_blackticket" in source
    assert "Allow /blackticket, !blackticket, /unblackticket and !unblackticket?" in source
    assert "ticket blacklist" in source


def test_ticket_open_path_checks_the_persistent_blacklist():
    source = (ROOT / "tickets.py").read_text(encoding="utf-8")
    assert source.count("store.is_ticket_blacklisted(guild.id, member.id)") >= 2
    assert "member_has_utility_permission(guild, fresh_actor, 'blackticket')" in source
    assert "blacklist_ticket_user(" in source
    assert "unblacklist_ticket_user(" in source
