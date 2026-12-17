"""Minimal, durable SQLite storage for single-server GT Bot configuration.

No token or secrets are stored in SQLite. Each operation opens a short-lived
connection so changes made by setup.py become visible to running commands.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3


DEFAULT_DB = "data/gt_bot.sqlite3"
PERMISSIONS = ("kick", "ban", "mute", "embed", "quarantine", "purge", "lock", "role")
MODERATION_ACTIONS = ("kick", "ban", "mute", "unmute", "unban", "quarantine", "unquarantine", "auto_quarantine", "quarantine_expired", "quarantine_failed")
MAX_SQLITE_ID = 2**63 - 1


def database_path() -> Path:
    """Resolve relative DB settings against the project, never the current shell."""
    choice = Path(os.environ.get("GT_BOT_DATABASE_PATH") or DEFAULT_DB).expanduser()
    return (choice if choice.is_absolute() else Path(__file__).resolve().parent / choice).resolve()


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else database_path()
    if db_path is None:
        from state_safety import assert_existing_database
        assert_existing_database(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize(db_path: Path | str | None = None) -> None:
    if db_path is None:
        from state_safety import validated_backup
        validated_backup(database_path())  # snapshot before migrations
    with connect(db_path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS server_settings (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                guild_id INTEGER NOT NULL CHECK (guild_id > 0),
                log_channel_id INTEGER NOT NULL CHECK (log_channel_id > 0)
            );
            CREATE TABLE IF NOT EXISTS staff_roles (
                role_id INTEGER PRIMARY KEY CHECK (role_id > 0),
                can_kick INTEGER NOT NULL CHECK (can_kick IN (0, 1)),
                can_ban INTEGER NOT NULL CHECK (can_ban IN (0, 1)),
                can_mute INTEGER NOT NULL CHECK (can_mute IN (0, 1)),
                can_embed INTEGER NOT NULL DEFAULT 0 CHECK (can_embed IN (0, 1))
            );
            CREATE TABLE IF NOT EXISTS utility_command_roles (
                role_id INTEGER PRIMARY KEY CHECK (role_id > 0),
                can_roblox_status INTEGER NOT NULL DEFAULT 0 CHECK (can_roblox_status IN (0, 1)),
                can_manual_verify INTEGER NOT NULL DEFAULT 0 CHECK (can_manual_verify IN (0, 1)),
                can_blackticket INTEGER NOT NULL DEFAULT 0 CHECK (can_blackticket IN (0, 1))
            );
            CREATE TABLE IF NOT EXISTS moderation_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL CHECK (action IN ('kick','ban','mute','unmute','unban')),
                guild_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                duration_seconds INTEGER,
                created_at TEXT NOT NULL
            );
        """)
        utility_cols = {row["name"] for row in conn.execute("PRAGMA table_info(utility_command_roles)")}
        if "can_blackticket" not in utility_cols:
            conn.execute("ALTER TABLE utility_command_roles ADD COLUMN can_blackticket INTEGER NOT NULL DEFAULT 0 "
                         "CHECK (can_blackticket IN (0, 1))")
        conn.execute("""CREATE TABLE IF NOT EXISTS moderation_unmute_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            moderator_id INTEGER NOT NULL,
            target_id INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        # Upgrade pre-2.0 databases in-place; keep existing staff settings and history.
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(staff_roles)")}
        if "can_embed" not in cols:
            conn.execute("ALTER TABLE staff_roles ADD COLUMN can_embed INTEGER NOT NULL DEFAULT 0 "
                         "CHECK (can_embed IN (0, 1))")
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(staff_roles)")}
        if "can_quarantine" not in cols:
            conn.execute("ALTER TABLE staff_roles ADD COLUMN can_quarantine INTEGER NOT NULL DEFAULT 0 "
                         "CHECK (can_quarantine IN (0, 1))")
        for permission in ("purge", "lock", "role"):
            if f"can_{permission}" not in cols:
                conn.execute(f"ALTER TABLE staff_roles ADD COLUMN can_{permission} INTEGER NOT NULL DEFAULT 0 "
                             f"CHECK (can_{permission} IN (0, 1))")
        settings_cols = {row["name"] for row in conn.execute("PRAGMA table_info(server_settings)")}
        if "quarantine_role_id" not in settings_cols:
            conn.execute("ALTER TABLE server_settings ADD COLUMN quarantine_role_id INTEGER")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS quarantine_records (
                guild_id INTEGER NOT NULL,
                member_id INTEGER NOT NULL,
                actor_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                original_roles TEXT NOT NULL,
                original_joined_at TEXT,
                started_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                eligible INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, member_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS quarantine_overwrites (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('role', 'member')),
                target_id INTEGER NOT NULL,
                original_view INTEGER NOT NULL CHECK (original_view IN (-1, 0, 1)),
                PRIMARY KEY (guild_id, channel_id, kind, target_id)
            )
        """)
        history_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'moderation_history'"
        ).fetchone()["sql"]
        if "'quarantine'" not in history_sql:
            # SQLite cannot change an existing CHECK constraint with ALTER TABLE.
            # Run the rebuild in a single transaction to avoid losing old entries.
            conn.execute("ALTER TABLE moderation_history RENAME TO moderation_history_legacy")
            conn.execute("""
                CREATE TABLE moderation_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL CHECK (action IN ('kick','ban','mute','unmute','unban','quarantine','unquarantine','auto_quarantine','quarantine_expired','quarantine_failed')),
                    guild_id INTEGER NOT NULL,
                    moderator_id INTEGER NOT NULL,
                    target_id INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    duration_seconds INTEGER,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                INSERT INTO moderation_history
                (id, action, guild_id, moderator_id, target_id, reason, duration_seconds, created_at)
                SELECT id, action, guild_id, moderator_id, target_id, reason,
                       duration_seconds, created_at FROM moderation_history_legacy
            """)
            conn.execute("DROP TABLE moderation_history_legacy")
        # GT Bot 4.0: safe idempotent migrations, preserving 3.0 data.
        import v4_store
        v4_store.initialize(conn)
        # GT Bot 4.1: verification and honeypot settings, no changes to existing rows.
        import security_store
        security_store.initialize(conn)
        # GT Bot / The Pure Run: additive game tables; no moderation data changes.
        import pure_run_data
        pure_run_data.initialize(conn)
        # Additive, restart-safe God's Eyes tables; never resets existing data.
        import godseyes_store
        godseyes_store.initialize(conn)
        # Additive Roblox client update tracking; keeps baselines and pending
        # announcements across restarts without touching existing GT Bot state.
        import roblox_updates_store
        roblox_updates_store.initialize(conn)
        import studio_store
        studio_store.initialize(conn)
    if db_path is None:
        # A configured installation must never silently lose its saved path.
        with connect() as conn:
            configured = conn.execute('SELECT 1 FROM server_settings WHERE singleton=1').fetchone()
        if configured:
            from state_safety import mark_configured
            mark_configured(database_path())


@dataclass(frozen=True)
class ServerSettings:
    guild_id: int
    log_channel_id: int
    quarantine_role_id: int | None = None


@dataclass(frozen=True)
class StaffRole:
    role_id: int
    can_kick: bool
    can_ban: bool
    can_mute: bool
    can_embed: bool = False
    can_quarantine: bool = False
    can_purge: bool = False
    can_lock: bool = False
    can_role: bool = False

    def permits(self, action: str) -> bool:
        if action == "unban":
            action = "ban"
        if action == "unmute":
            action = "mute"
        if action == "unquarantine":
            action = "quarantine"
        if action not in PERMISSIONS:
            return False
        return bool(getattr(self, f"can_{action}"))


@dataclass(frozen=True)
class UtilityCommandRole:
    role_id: int
    can_roblox_status: bool = False
    can_manual_verify: bool = False
    can_blackticket: bool = False

    def permits(self, action: str) -> bool:
        if action not in {"roblox_status", "manual_verify", "blackticket"}:
            return False
        return bool(getattr(self, f"can_{action}"))


def get_settings(db_path: Path | str | None = None) -> ServerSettings | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT guild_id, log_channel_id, quarantine_role_id FROM server_settings WHERE singleton = 1"
        ).fetchone()
    return ServerSettings(int(row["guild_id"]), int(row["log_channel_id"]),
                          int(row["quarantine_role_id"]) if row["quarantine_role_id"] else None) if row else None


def save_settings(guild_id: int, log_channel_id: int, db_path: Path | str | None = None) -> None:
    if not (0 < guild_id <= MAX_SQLITE_ID and 0 < log_channel_id <= MAX_SQLITE_ID):
        raise ValueError("Server ID and log channel ID must be valid Discord IDs.")
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO server_settings(singleton, guild_id, log_channel_id) VALUES(1, ?, ?) "
            "ON CONFLICT(singleton) DO UPDATE SET guild_id=excluded.guild_id, "
            "log_channel_id=excluded.log_channel_id",
            (guild_id, log_channel_id),
        )
    if db_path is None:
        from state_safety import mark_configured
        mark_configured(database_path())


def get_staff_roles(db_path: Path | str | None = None) -> dict[int, StaffRole]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT role_id, can_kick, can_ban, can_mute, can_embed, can_quarantine, can_purge, can_lock, can_role FROM staff_roles"
        ).fetchall()
    return {
        int(r["role_id"]): StaffRole(
            role_id=int(r["role_id"]),
            can_kick=bool(r["can_kick"]),
            can_ban=bool(r["can_ban"]),
            can_mute=bool(r["can_mute"]),
            can_embed=bool(r["can_embed"]),
            can_quarantine=bool(r["can_quarantine"]),
            can_purge=bool(r["can_purge"]),
            can_lock=bool(r["can_lock"]),
            can_role=bool(r["can_role"]),
        )
        for r in rows
    }


def save_staff_role(role: StaffRole, db_path: Path | str | None = None) -> None:
    if not 0 < role.role_id <= MAX_SQLITE_ID:
        raise ValueError("Role ID must be a valid Discord ID.")
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO staff_roles(role_id, can_kick, can_ban, can_mute, can_embed, can_quarantine, can_purge, can_lock, can_role) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(role_id) DO UPDATE SET "
            "can_kick=excluded.can_kick, can_ban=excluded.can_ban, "
            "can_mute=excluded.can_mute, can_embed=excluded.can_embed, "
            "can_quarantine=excluded.can_quarantine, can_purge=excluded.can_purge, "
            "can_lock=excluded.can_lock, can_role=excluded.can_role",
            (role.role_id, int(role.can_kick), int(role.can_ban), int(role.can_mute),
             int(role.can_embed), int(role.can_quarantine), int(role.can_purge),
             int(role.can_lock), int(role.can_role)),
        )


def delete_staff_role(role_id: int, db_path: Path | str | None = None) -> None:
    with connect(db_path) as conn:
        conn.execute("DELETE FROM staff_roles WHERE role_id = ?", (role_id,))


def get_utility_command_roles(db_path: Path | str | None = None) -> dict[int, UtilityCommandRole]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT role_id, can_roblox_status, can_manual_verify, can_blackticket FROM utility_command_roles"
        ).fetchall()
    return {
        int(row["role_id"]): UtilityCommandRole(
            role_id=int(row["role_id"]),
            can_roblox_status=bool(row["can_roblox_status"]),
            can_manual_verify=bool(row["can_manual_verify"]),
            can_blackticket=bool(row["can_blackticket"]),
        )
        for row in rows
    }


def save_utility_command_role(role: UtilityCommandRole,
                              db_path: Path | str | None = None) -> None:
    if type(role.role_id) is not int or not 0 < role.role_id <= MAX_SQLITE_ID:
        raise ValueError("Role ID must be a valid Discord ID.")
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO utility_command_roles(role_id,can_roblox_status,can_manual_verify,can_blackticket)
               VALUES(?,?,?,?) ON CONFLICT(role_id) DO UPDATE SET
                 can_roblox_status=excluded.can_roblox_status,
                 can_manual_verify=excluded.can_manual_verify,
                 can_blackticket=excluded.can_blackticket""",
            (role.role_id, int(role.can_roblox_status), int(role.can_manual_verify),
             int(role.can_blackticket)),
        )


def delete_utility_command_role(role_id: int, db_path: Path | str | None = None) -> None:
    with connect(db_path) as conn:
        conn.execute("DELETE FROM utility_command_roles WHERE role_id=?", (role_id,))


def ready(db_path: Path | str | None = None) -> bool:
    """Only a server+log channel configuration is mandatory: admins can bypass staff roles."""
    return get_settings(db_path) is not None


def record_action(
    action: str,
    guild_id: int,
    moderator_id: int,
    target_id: int,
    reason: str,
    duration_seconds: int | None = None,
    db_path: Path | str | None = None,
) -> None:
    if action not in MODERATION_ACTIONS:
        raise ValueError("Invalid action")
    with connect(db_path) as conn:
        if action == "unmute":
            # Legacy moderation_history CHECK constraints exclude unmute.
            # This dedicated additive table preserves older databases unchanged.
            conn.execute(
                "INSERT INTO moderation_unmute_history "
                "(guild_id, moderator_id, target_id, reason, created_at) VALUES(?, ?, ?, ?, ?)",
                (guild_id, moderator_id, target_id, reason, datetime.now(timezone.utc).isoformat()),
            )
        else:
            conn.execute(
                "INSERT INTO moderation_history "
                "(action, guild_id, moderator_id, target_id, reason, duration_seconds, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (action, guild_id, moderator_id, target_id, reason, duration_seconds,
                 datetime.now(timezone.utc).isoformat()),
            )


def save_quarantine_role(role_id: int | None, db_path: Path | str | None = None) -> None:
    """Configure the manually created Discord quarantine role; does not change server ID."""
    if role_id is not None and not (0 < role_id <= MAX_SQLITE_ID):
        raise ValueError("Invalid quarantine role ID")
    with connect(db_path) as conn:
        if conn.execute("SELECT 1 FROM server_settings WHERE singleton=1").fetchone() is None:
            raise ValueError("Set server ID before quarantine role")
        conn.execute("UPDATE server_settings SET quarantine_role_id=? WHERE singleton=1", (role_id,))
