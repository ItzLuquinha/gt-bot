from types import SimpleNamespace

from slash_visibility import commands_for_permissions


def test_saved_gt_bot_permission_maps_to_expected_slash_commands():
    role = SimpleNamespace(
        can_kick=True, can_ban=True, can_mute=True, can_quarantine=True,
        can_purge=True, can_lock=True, can_role=True, can_embed=True,
    )
    assert set(commands_for_permissions(role)) == {
        "kick", "ban", "unban", "mute", "unmute", "quarantine",
        "unquarantine", "purge", "lock", "unlock", "role",
        "toggle-roles", "embed",
    }


def test_permission_aliases_are_mapped_to_the_same_staff_capability():
    role = SimpleNamespace(
        can_kick=False, can_ban=False, can_mute=True, can_quarantine=True,
        can_purge=False, can_lock=False, can_role=False, can_embed=False,
    )
    assert set(commands_for_permissions(role)) == {
        "mute", "unmute", "quarantine", "unquarantine"
    }


def test_roles_without_enabled_permissions_get_no_slash_commands():
    role = SimpleNamespace(
        can_kick=False, can_ban=False, can_mute=False, can_quarantine=False,
        can_purge=False, can_lock=False, can_role=False, can_embed=False,
    )
    assert commands_for_permissions(role) == ()
