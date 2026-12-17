# GT Bot 5.8.0 — Studio update

## Upgrade your existing deployment safely

1. Stop the hosted bot and download its current `data/gt_bot.sqlite3`. Keep a separate backup. Do not use an outdated PC copy: the host may have newer tickets, settings, and logs. If sidecar WAL files exist, take a consistent SQLite backup first.
2. Copy the updated files into your existing local Git checkout (do not overwrite `.env` or `data`). Remove the tracked obsolete `music.py`, `music/` and `tests/test_music_wiring.py` from the checkout. Review `git status`. Commit and push only code, never SQLite or tokens.
3. Build the Windows setup program or run `python setup_panel.py`. Open the downloaded database, configure new options, then save. Export a consistent database snapshot if needed.
4. Pull the new GitHub code onto Bot-Hosting.net. With the bot stopped, upload the configured database to `/home/container/data/gt_bot.sqlite3` if you edited it offline. Do not replace live data with a stale copy. Leave startup as `main.py`. Start the bot. Guild slash commands sync on startup, removing the old guild music commands.
5. Test public tickets, private staff tickets, CAPTCHA/manual verification, announcements, reminders, and role changes on a private server. A database migration is performed automatically at startup, with an existing SQLite backup retained.

## Windows desktop setup

The desktop GUI uses the same SQLite data as the bot. It is offline and never requires your Discord token. Enable Discord Developer Mode to copy IDs. Run `python setup_panel.py` (Python 3.12 including Tk), or double-click `Build-Setup-EXE.bat` on Windows with Python 3.12 installed. It produces `dist/GT-Bot-Setup.exe`. Alternatively push the project and run **Actions > Build Windows setup EXE > Run workflow**, then download the artifact when the job succeeds. No Windows executable is prebuilt in this archive. The Linux host continues running `main.py`, not the desktop program. `python setup.py --cli` retains the old emergency setup interface for legacy configuration only.

Tabs: Server (guild, moderation log, quarantine, welcome, entry role, lockdown channels), Verification, Public tickets, Staff tickets, Permissions, Logs, Roblox. Role permission entries use `ROLE_ID: kick, mute, embed`; use the permission names displayed in the tab. Blank optional IDs disable features. Role and user IDs can be pasted as comma- or space-separated lists. Save validates the settings and snapshots the existing database. Open a database explicitly if the default path is not detected. Export backup writes a consistent separate SQLite file. The UI does not validate actual Discord access; check role hierarchy and channel permissions on Discord.

## Reminders

`/reminder` is private; `!reminder` opens a short-lived, owner-only launch button followed by a private panel. Administrators and members with Manage Messages may schedule in channels they can post to. Select the frequency (once, hourly, daily, weekly or custom weekdays), toggle loop and ping, select a user if needed, then enter the first UTC date/time and message. Without a recipient, ping defaults to the creator. The message allows only the selected user ping; role/everyone pings are blocked. The panel lists and cancels your reminders. Schedule data survives restarts. Overdue repeats are delivered once and advance to the next future interval rather than flooding. A send failure is retried up to five times; failed reminders then become inactive. A process crash between delivery and database update can cause a duplicate; no exactly-once guarantee. Dates are entered in UTC, and Discord displays native timestamps in each viewer's local zone.

## Tickets

Existing public configuration and open tickets are retained. Staff tickets have their own channel, category, senior-only transcript channel, requester roles and senior support roles. Do not reuse the public panel/transcript channels. Lower staff may open staff tickets, but only the opener and senior support roles can view the created channel; Discord administrators always bypass channel restrictions. Keep senior-only logs restricted in Discord. One open ticket per user per panel is allowed. If a staff transcript fails, the ticket remains open instead of falling back to a public log. Ordinary message edit/delete audit content from staff ticket, panel and transcript channels is not copied into the generic moderation log. Keep any separately configured security review channels senior-only. Do not change ticket roles/categories while existing tickets are active without reviewing their Discord channel overwrites.

## Announcements

`/embed` is entirely ephemeral; `!embed` deletes the command where permissions allow, posts a short-lived owner-only launch button, then opens an ephemeral builder. Discord cannot send an ephemeral response directly to a prefix message. Published announcements are public. The optional dropdown field uses one `Label | Response` pair per line. Up to 25 unique labels; total input 4000 characters, individual responses 1500. Selecting a published option sends a private informational response; it does not assign roles or execute arbitrary actions. Menu data persists in SQLite.

## Roles and logs

Configure the entry role in Server. It is applied to new human members; bots and active quarantines are excluded. Verify grant and remove roles are independent; both manual and CAPTCHA verification use the role exchange. Both must be below GT Bot. Privileged grant roles and quarantine roles are rejected. Existing members are not bulk-edited by the entry-role setting.

Use the Logs tab or `/logexception member exclude:true` (administrator only) to suppress individual message edit/delete and grouped message-spam activity logs for selected users; `exclude:false` restores logging. Moderation actions, quarantine, security records and ticket transcripts remain auditable. Dates use Discord native date and time tokens. Role change messages display literal `@Role name` and `ID` in code formatting; they do not ping the role. `/coinflip`, `/flipcoin`, `!coinflip` and `!flipcoin` immediately return Heads or Tails with equal probability.

## Validation boundaries

Run `python -m pytest -q` and `python preflight.py`. Real Discord interaction, Windows executable building, and the visual reference are not validated by Linux offline tests. No credentials or live database are included.
