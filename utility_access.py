"""Shared, dependency-light authorization for GT Bot utility commands."""
from __future__ import annotations

import config

def manual_verified_role_id() -> int | None:
    from security_store import get_security
    return get_security().verified_role_id


def member_has_utility_permission(guild, member, permission: str) -> bool:
    """Admins/owner bypass; only separately configured setup.py roles get access."""
    settings = config.get_settings()
    member_guild = getattr(member, "guild", None)
    if (settings is None or guild is None or member_guild is None or
            guild.id != settings.guild_id or member_guild.id != guild.id or
            bool(getattr(member, "bot", False))):
        return False
    if member.id == guild.owner_id or bool(getattr(member.guild_permissions, "administrator", False)):
        return True
    configured = config.get_utility_command_roles()
    return any(
        role.id != guild.id and role.id in configured and configured[role.id].permits(permission)
        for role in getattr(member, "roles", ())
    )
