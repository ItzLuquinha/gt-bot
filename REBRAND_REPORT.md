# GT Bot rebrand and review

## Source inventory

The source archive was based on release 5.7.3. It contained 93 Python files, eight panel artwork files, RPG sprites, documentation, six SQLite files (one active database and five backups), and a Git repository. The new package preserves the bot modules and tests; source history, previous server data and obsolete release notes are not distributed. The original uploaded archive is unchanged.

## Branding and layout

- Display name: GT Bot. Internal identifiers, database filename, environment names, component custom IDs, asset filenames, logger names and diagnostics use the new namespace.
- Ticket, verification, honeypot, update publisher, announcement composer, welcome, Roblox tracker and RPG artwork use the supplied GT logo. White foreground is preserved on a transparent square for message thumbnails; a black-background 512px avatar is included.
- Components V2 uses a Section with a Thumbnail accessory; classic embeds use set_thumbnail. User-supplied announcement images and RPG content art are not replaced by the branding logo.
- Removed the previous fixed download destination and guild-specific update emoji IDs. An optional studio HTTPS download URL can be configured; no link is shown when unset.
- Manual verification now reads the configured Verified role. Ticket transcript viewer permissions require explicit setup rather than inherited guild-specific exceptions.
- A new studio configuration is required. Old databases, tokens, Git history and backups are not copied. The bot does not migrate an already-deployed instance's old component IDs or environment variable names.

## Verification

- All 93 original Python files compile successfully; one new layout regression test module was added.
- Deployment preflight: passed, including artwork, command wiring and retired-brand scan.
- Pytest: 328 passed, 7 skipped. All skips were related to the unavailable Discord library. The dependency could not be installed from the available package source in the testing environment.
- Real Discord login, application profile changes, actual panel rendering, permissions and voice playback were not tested. Follow the private-guild acceptance steps in README.md before production.
- The RPG remains paused; God's Eyes remains opt-in. No external deployment was performed.
