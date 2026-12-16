# GT Bot | GT Studios

A private, single-server Discord bot based on release 5.7.3. Python 3.12; Discord Components V2. The eight branded cards use the supplied white GT logo as a compact right-side thumbnail. The original black-background mark is provided at `assets/gt_bot-avatar.png` for your Discord application profile.

## First setup (new studio)

1. Create a Discord application in the Developer Portal, name it **GT Bot**, create its bot user, and upload `assets/gt_bot-avatar.png` as its avatar. The code sets the server nickname where permitted; the global application name and avatar are controlled in the portal.
2. Enable **Server Members Intent** and **Message Content Intent** in the portal. Invite the bot with the `bot` and `applications.commands` scopes. Grant only the permissions needed for enabled features. Move its role above roles it must manage. Keep a private moderation log and private ticket transcript channel.
3. Install Python 3.12 and dependencies: `python -m pip install -r requirements.txt`. Copy `.env.example` to `.env` and set `DISCORD_TOKEN` privately. Default SQLite path: `data/gt_bot.sqlite3`.
4. Run `python setup.py`. Enter your own guild, log channel and role IDs, then configure the desired features. IDs can be copied with Discord Developer Mode. All optional features you do not need can be left unset. Manual verification uses the Verified role from this setup. Transcript viewers must be explicitly approved.
5. Run `python preflight.py` and then `python main.py`. For non-admin staff slash command visibility, configure per-command role overrides under Server Settings > Integrations > GT Bot. Run `python slash_visibility_doctor.py` to see the needed overrides. The bot separately enforces its own configured permissions.
6. Test in a private server first: open and close a ticket, verify a test member, preview and publish an announcement/update, check welcome messages, and test authorized moderation. Test the honeypot only in a private test channel; it automatically quarantines users for 24 hours.

## Command inventory

| Feature | Prefix commands | Slash commands |
|---|---|---|
| Moderation | !kick, !ban, !unban, !mute, !unmute | /kick, /ban, /unban, /mute, /unmute |
| Isolation | !quarantine, !unquarantine | /quarantine, /unquarantine |
| Community | !purge, !lock, !unlock, !role, !toggle roles | /purge, /lock, /unlock, /role, /toggle-roles |
| Publishing | !embed, !update | /embed, /update |
| Utilities | !verify, !robloxstatus | /verify, /robloxstatus |
| Tickets | !blackticket, !unblackticket | /blackticket, /unblackticket |
| Music | !play, !skip, !pause, !resume, !queue, !nowplaying, !stop, !leave | /play, /skip, /pause, /resume, /queue, /nowplaying, /stop, /leave |
| God's Eyes (admin only, opt-in) | !god'seyes status, enable, disable, logs, channel add/remove/list, clearstrike, rule approve, test | None |

`!mute @member 10s reason` supports Discord timeouts from 1 second to 28 days. Quarantine lasts 24 hours and maintains role/channel isolation. Staff role delegation does not bypass Discord's role hierarchy. `!update` and `/update` are administrator-only. Use `!embed` or `/embed` for an announcement composer with a private preview and guarded mentions. Set optional `GT_BOT_DOWNLOAD_URL` to an HTTPS studio URL to show a Download button; it is omitted by default. Update headings use portable markers instead of another guild's custom emojis. Music is limited to approved local tracks and rights-confirmed uploads (see `music/README.md`).

## Features without commands

- Verification: persistent button, local CAPTCHA, configured role, cooldowns.
- Tickets: persistent panel, private rooms, close control, transcripts, blacklists.
- Welcome: first-join notification; moderation audit and mention guard.
- Honeypot: clearly labelled warning and automatic quarantine; optional, must be configured.
- Roblox tracker: Windows, macOS, Android, iOS; 90-second checks and silent first baseline. Use setup to configure its channel and platform selections.
- God's Eyes: optional local severe-slur moderation, optional OCR; disabled by default. External Gemini calls are limited to synthetic tests, not live messages.
- The Pure Run RPG remains paused, including its scheduler and interactions. Code and gameplay assets remain present for future work.

## Storage and security

This is a fresh studio distribution: no prior guild configuration, member records, SQLite databases, backups, Git history or token are included. Setup creates a database. Once configured, preserve the active `data/gt_bot.sqlite3` and the deployment anchor. Backups rotate to three recent snapshots. Keep an independent offline backup. Do not reuse the previous studio's configuration or credentials. Do not publish `.env`, SQLite files or private music uploads. If switching an existing deployment instead of starting fresh, back up the original and plan a separate data migration; the old component IDs and environment names are not retained.

## Hosting

Use Python 3.12, `main.py` as the startup file, and the pinned dependencies. Low-disk hosting startup example:

```sh
cd /home/container && if [ -f requirements.txt ]; then python3 -m pip install --disable-pip-version-check --no-cache-dir --prefix .local -r requirements.txt; fi && exec python3 -u ${STARTUP_FILE}
```

Docker uses `/data/gt_bot.sqlite3`; mount a persistent volume. See `GITHUB_DEPLOY.md` for the new-studio deployment steps. Diagnostics: `preflight.py`, `hosting_doctor.py`, `panel_doctor.py`, `slash_doctor.py`, `slash_visibility_doctor.py`, `staff_permissions_check.py`, `honeypot_doctor.py`, `mute_doctor.py`, `godseyes_preflight.py`.

## Local tests

Install `requirements-dev.txt`, then run `python -m pytest -q` and `python preflight.py`. A successful offline test does not replace a private Discord guild test with the actual bot token, permissions and installed dependencies.
