"""Shared role-to-command visibility manifest for GT Bot slash commands."""
from __future__ import annotations

# These map GT Bot setup.py permissions to Discord Integration command names.
# They are an operator checklist: Discord requires role overrides to be set
# through the official client or an OAuth2 applications.commands.permissions.update
# bearer token. A bot token cannot write those role-specific overwrites.
ROLE_COMMANDS: dict[str, tuple[str, ...]] = {
    "kick": ("kick",),
    "ban": ("ban", "unban"),
    "mute": ("mute", "unmute"),
    "quarantine": ("quarantine", "unquarantine"),
    "purge": ("purge",),
    "lock": ("lock", "unlock"),
    "role": ("role", "toggle-roles"),
    "embed": ("embed",),
}


def commands_for_permissions(permissions) -> tuple[str, ...]:
    result: list[str] = []
    for permission, commands in ROLE_COMMANDS.items():
        if bool(getattr(permissions, f"can_{permission}", False)):
            result.extend(commands)
    return tuple(result)
