"""Print the exact Discord Integrations role overrides required by setup.py.

Read-only: does not mutate SQLite, Discord command permissions, or .env.
"""
from __future__ import annotations

import config
from slash_visibility import commands_for_permissions


def main() -> int:
    settings = config.get_settings()
    if settings is None:
        print("FAIL: GT Bot has no saved server setup. Run setup.py first.")
        return 1
    roles = config.get_staff_roles()
    print(f"GT Bot guild ID: {settings.guild_id}")
    print("Discord path: Server Settings -> Integrations -> GT Bot -> Commands")
    print("Default command access: admins only; @everyone denied unless explicitly enabled.")
    if not roles:
        print("No configured staff roles found in the live SQLite database.")
        return 1
    print("\nFor EACH role below, explicitly add an ALLOW override to the listed commands:")
    for role_id, role in sorted(roles.items()):
        commands = commands_for_permissions(role)
        print(f"\nRole ID {role_id}:")
        if commands:
            for command in commands:
                print(f"  ALLOW /{command}")
        else:
            print("  No slash commands (no enabled GT Bot staff permissions).")
    print("\nDo not enable @everyone. Keep 'Use Application Commands' allowed in staff channels.")
    print("GT Bot separately rechecks each saved permission and role hierarchy at execution time.")
    print("This report cannot inspect or change Discord Integrations overrides.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
