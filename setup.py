"""External, interactive SQLite setup; no in-Discord configuration commands."""

from __future__ import annotations

from dotenv import load_dotenv

import config
import v4_store as community
import security_store
import roblox_updates_store


def ask_id(prompt: str, default: int | None = None) -> int:
    while True:
        suffix = f" [{default}]" if default is not None else ""
        entry = input(f"{prompt}{suffix}: ").strip()
        if not entry and default is not None:
            return default
        if entry.isascii() and entry.isdecimal() and 0 < int(entry) <= config.MAX_SQLITE_ID:
            return int(entry)
        print("Please enter a positive Discord ID (Developer Mode → Copy ID).")


def ask_yes_no(question: str, default: bool = False) -> bool:
    answer = "Y/n" if default else "y/N"
    while True:
        entry = input(f"{question} [{answer}]: ").strip().lower()
        if not entry:
            return default
        if entry in {"y", "yes"}:
            return True
        if entry in {"n", "no"}:
            return False
        print("Enter y or n.")


def configure_roles() -> None:
    while True:
        roles = config.get_staff_roles()
        print("\nConfigured staff roles:")
        if not roles:
            print("  (none — administrators still have access)")
        for role in roles.values():
            flags = ", ".join(p for p in config.PERMISSIONS if role.permits(p)) or "none"
            print(f"  {role.role_id}: {flags}")
        print("\n[a] Add/update role   [d] Delete role   [q] Finish")
        selection = input("> ").strip().lower()
        if selection == "q":
            return
        if selection == "a":
            role_id = ask_id("Role ID")
            existing = roles.get(role_id)
            role = config.StaffRole(
                role_id=role_id,
                can_kick=ask_yes_no("Allow !kick?", existing.can_kick if existing else False),
                can_ban=ask_yes_no("Allow !ban?", existing.can_ban if existing else False),
                can_mute=ask_yes_no("Allow !mute?", existing.can_mute if existing else False),
                can_embed=ask_yes_no("Allow !embed?", existing.can_embed if existing else False),
                can_quarantine=ask_yes_no("Allow !quarantine / !unquarantine?", existing.can_quarantine if existing else False),
                can_purge=ask_yes_no("Allow !purge?", existing.can_purge if existing else False),
                can_lock=ask_yes_no("Allow !lock / !unlock?", existing.can_lock if existing else False),
                can_role=ask_yes_no("Allow !role?", existing.can_role if existing else False),
            )
            config.save_staff_role(role)
            print("Saved. Highest configured staff role determines bot command access. "
                  "GT Bot needs the actual Discord permissions and proper role hierarchy.")
        elif selection == "d":
            role_id = ask_id("Role ID to delete")
            config.delete_staff_role(role_id)
            print("Deleted if present.")
        else:
            print("Unknown option.")


def configure_utility_command_roles() -> None:
    """Configure utility access separately from moderation staff permissions."""
    while True:
        roles = config.get_utility_command_roles()
        print("\nGT Bot · Utility command role access")
        if not roles:
            print("  (no delegated roles — server administrators and owner still have access)")
        for role in roles.values():
            flags = []
            if role.can_roblox_status:
                flags.append("Roblox status")
            if role.can_manual_verify:
                flags.append("manual verification")
            if role.can_blackticket:
                flags.append("ticket blacklist")
            print(f"  {role.role_id}: {', '.join(flags) or 'no utility permissions'}")
        print("[a] Add/update role   [d] Delete role   [q] Finish")
        print("These utility permissions are separate from moderation permissions.")
        selection = input("> ").strip().lower()
        if selection == "q":
            return
        if selection == "a":
            role_id = ask_id("Role ID")
            existing = roles.get(role_id)
            role = config.UtilityCommandRole(
                role_id=role_id,
                can_roblox_status=ask_yes_no(
                    "Allow /robloxstatus and !robloxstatus?",
                    existing.can_roblox_status if existing else False,
                ),
                can_manual_verify=ask_yes_no(
                    "Allow /verify and !verify (manual member verification)?",
                    existing.can_manual_verify if existing else False,
                ),
                can_blackticket=ask_yes_no(
                    "Allow /blackticket, !blackticket, /unblackticket and !unblackticket?",
                    existing.can_blackticket if existing else False,
                ),
            )
            config.save_utility_command_role(role)
            print("✓ Utility role permissions saved.")
        elif selection == "d":
            config.delete_utility_command_role(ask_id("Role ID to delete"))
            print("Deleted if present.")
        else:
            print("Unknown option.")


def ask_optional_id(prompt: str, default: int | None) -> int | None:
    while True:
        entry=input(f"{prompt} [{default or 'disabled'}] (Enter=keep, -=disable): ").strip()
        if not entry:
            return default
        if entry == '-':
            return None
        if entry.isascii() and entry.isdecimal() and 0 < int(entry) <= config.MAX_SQLITE_ID:
            return int(entry)
        print('Provide a Discord ID, Enter to keep, or - to disable.')


def configure_community() -> None:
    old=community.get_community()
    print('\nGT Bot · Welcome and ticket configuration')
    welcome=ask_optional_id('Welcome channel ID', old.welcome_channel_id)
    panel=ask_optional_id('Ticket panel channel ID',old.ticket_panel_channel_id)
    category=ask_optional_id('Ticket category ID',old.ticket_category_id)
    logs=ask_optional_id('PRIVATE ticket transcript channel ID',old.ticket_log_channel_id)
    if (welcome,panel,category,logs) != (old.welcome_channel_id,old.ticket_panel_channel_id,
                                            old.ticket_category_id,old.ticket_log_channel_id):
        community.save_community(welcome_channel_id=welcome, ticket_panel_channel_id=panel,
             ticket_category_id=category,ticket_log_channel_id=logs)
        print('Community channel IDs saved; panel will post automatically on startup.')
    print('\nConfigured lockdown channel IDs:',community.list_lock_targets())
    while True:
        selection=input('[a] Add lock channel  [d] Delete lock channel  [q] Done: ').strip().lower()
        if selection=='q': break
        if selection=='a':
            community.add_lock_target(ask_id('Channel ID'))
        elif selection=='d':
            try:
                community.remove_lock_target(ask_id('Channel ID'))
            except ValueError as exc:
                print(exc)
        else: print('Unknown option.')
    print('\nConfigured ticket support role IDs:', sorted(community.support_role_ids()))
    while True:
        selection=input('[a] Add support role  [d] Delete support role  [q] Done: ').strip().lower()
        if selection=='q': break
        if selection=='a':
            community.add_support_role(ask_id('Support role ID'))
        elif selection=='d':
            community.remove_support_role(ask_id('Support role ID'))
        else: print('Unknown option.')
    print('\nAdditional PRIVATE transcript-viewer role IDs:',
          sorted(community.ticket_log_viewer_role_ids()))
    print('These roles can read ticket transcripts ONLY; they do NOT gain ticket support access.')
    print('Only approve trusted staff roles. Do NOT approve a general member/verified role.')
    while True:
        selection=input('[a] Approve viewer role  [d] Remove viewer role  [q] Done: ').strip().lower()
        if selection=='q': break
        if selection=='a':
            role_id=ask_id('Trusted transcript viewer role ID')
            try:
                community.add_ticket_log_viewer_role(role_id)
                print('Approved for transcript privacy validation (Discord permissions unchanged).')
            except ValueError as exc:
                print(exc)
        elif selection=='d':
            community.remove_ticket_log_viewer_role(ask_id('Transcript viewer role ID'))
        else: print('Unknown option.')
    print('Ensure transcript channel is PRIVATE, and bot has Manage Channels, Manage Roles,')
    print('Manage Messages, Read Message History, and Attach Files as needed.')



def configure_roblox_updates() -> None:
    old = roblox_updates_store.get_settings()
    print("\nGT Bot · Roblox Update Tracker")
    print("Choose the channel where detected Roblox client updates should be announced.")
    channel_id = ask_optional_id("Roblox update announcement channel ID", old.channel_id)
    enabled = set()
    platform_prompts = (
        ("windows", "Windows"),
        ("macos", "macOS"),
        ("android", "Android"),
        ("ios", "iOS"),
    )
    for platform, label in platform_prompts:
        default = platform in old.enabled_platforms
        if ask_yes_no(f"Announce {label} updates?", default):
            enabled.add(platform)
    try:
        roblox_updates_store.save_settings(channel_id, enabled)
    except ValueError as exc:
        print(f"✕ {exc}")
        return
    print("✓ Roblox update tracker settings saved.")
    if channel_id is None:
        print("The tracker is disabled until an announcement channel is configured.")
    elif not enabled:
        print("The channel is saved, but no platforms are enabled; no updates will be checked.")
    else:
        print("Enabled platforms:", ", ".join(label for key, label in platform_prompts if key in enabled))
        print("GT Bot checks every 90 seconds. First successful checks create a silent baseline;")
        print("only later version changes are announced. Changes are read live; no bot restart is needed.")
    print("Windows/macOS use Roblox client version metadata; iOS uses Apple App Store data.")
    print("Android uses the public rbxoffsets.com Roblox build feed because Google Play no longer exposes")
    print("the softwareVersion metadata this tracker previously expected.")


def configure_security() -> None:
    old = security_store.get_security()
    print('\nGT Bot · Verification and honeypot security')
    print('Create the verification and honeypot text channels and Verified role in Discord first.')
    verify = ask_optional_id('Verification panel channel ID', old.verify_channel_id)
    verified_role = ask_optional_id('Verified role ID', old.verified_role_id)
    honeypot = ask_optional_id('Honeypot channel ID', old.honeypot_channel_id)
    if bool(verify) != bool(verified_role):
        print('⚠ Verification requires BOTH a channel and a role; the panel stays disabled until both are set.')
    settings = config.get_settings()
    existing = community.get_community()
    protected = {settings.log_channel_id if settings else None, verify,
                 existing.ticket_log_channel_id, existing.ticket_panel_channel_id,
                 existing.welcome_channel_id}
    if honeypot and honeypot in protected:
        print('✕ Honeypot must not be a verification, log, ticket or welcome channel. No changes saved.')
        return
    if honeypot in set(community.list_lock_targets()):
        print('✕ Remove the honeypot from the lockdown list before enabling it. No changes saved.')
        return
    if settings and verified_role == settings.quarantine_role_id and verified_role is not None:
        print('✕ Verified and Quarantine roles must be different. No changes saved.')
        return
    try:
        security_store.save_security(verify_channel_id=verify,
                                     verified_role_id=verified_role,
                                     honeypot_channel_id=honeypot)
        print('✓ Security settings saved.')
    except ValueError as exc:
        print(f'✕ {exc}')
        return
    print('The verified role must be BELOW GT Bot and must not grant Administrator.')
    print('Manual /verify and !verify grant the Verified role configured above.')
    print('Configure delegated access in the separate Roblox status and manual verification access section.')
    print('GT Bot will maintain honeypot permissions and warn members in its topic/pinned message.')
    print('Requires Manage Roles, Manage Channels, Manage Messages and Attach Files as applicable.')


def main() -> None:
    load_dotenv()
    config.initialize()
    old = config.get_settings()
    print("\nGT Bot · server setup")
    print(f"SQLite: {config.database_path().resolve()}")
    print("Only ONE Discord server is supported.")
    guild_id = ask_id("Server (guild) ID", old.guild_id if old else None)
    log_channel_id = ask_id("Moderation log channel ID", old.log_channel_id if old else None)
    if old and guild_id != old.guild_id:
        if not ask_yes_no("This changes the authorized server. Continue?"):
            print("Canceled; settings unchanged.")
            return
    config.save_settings(guild_id, log_channel_id)
    print("Create a dedicated Quarantine role in Discord first. Move GT Bot above it.")
    if ask_yes_no("Configure or change the quarantine role?", old.quarantine_role_id is None if old else True):
        role_id = ask_id("Quarantine role ID", old.quarantine_role_id if old else None)
        config.save_quarantine_role(role_id)
        print("Role ID saved. Channel isolation will be enforced by GT Bot at runtime.")
    configure_roles()
    configure_utility_command_roles()
    configure_community()
    configure_security()
    configure_roblox_updates()
    print('\nThe Pure Run RPG is temporarily disabled. Existing RPG data is preserved.')
    print("\n✓ Configuration saved. GT Bot will read changes without a restart.")
    print("Never store your bot token here; provide DISCORD_TOKEN via environment variables.")


if __name__ == "__main__":
    import sys
    if "--cli" in sys.argv:
        main()
    else:
        from setup_panel import main as desktop_main
        desktop_main()
