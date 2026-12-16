"""Read-only GT Bot staff authorization diagnostic for Bot-Hosting.net.

Run: python staff_permissions_check.py
Prints configured roles and grants, but never mutates the database or token.
"""
from pathlib import Path

import config


def main():
    path: Path = config.database_path()
    print(f"GT Bot config database: {path.resolve()}")
    if not path.is_file():
        print("MISSING DATABASE: upload the configured data/gt_bot.sqlite3 to the host.")
        return 1
    try:
        settings = config.get_settings()
        roles = config.get_staff_roles()
    except Exception as exc:
        print(f"Cannot read staff configuration: {type(exc).__name__}: {exc}")
        return 1
    if settings is None:
        print("MISSING SERVER SETUP: run setup.py locally and upload its database.")
        return 1
    print(f"Configured Discord server: {settings.guild_id}")
    if not roles:
        print("No configured staff roles. Only server administrators can use staff commands.")
        return 1
    for role_id, role in sorted(roles.items()):
        grants = ', '.join(action for action in config.PERMISSIONS if role.permits(action)) or 'none'
        print(f"Role {role_id}: {grants}")
    print("Staff roles grant GT Bot command access; Discord bot permissions and role hierarchy still apply.")
    print("When a member has multiple configured roles, the highest configured role's grants apply.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
