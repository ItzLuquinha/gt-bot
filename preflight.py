"""Read-only deployment checks for GT Bot; safe for the hosting console.

Run `python preflight.py` inside /home/container after pulling GitHub changes.
This tool never reads or prints DISCORD_TOKEN and never modifies SQLite state.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
from urllib.parse import urlsplit

from PIL import Image

ROOT = Path(__file__).resolve().parent
RELEASE_BUILD = "5.7.3"


def main() -> int:
    issues: list[str] = []
    print(f"GT Bot deployment preflight — release {RELEASE_BUILD}; RPG: PAUSED")
    print(f"Project directory: {ROOT}")
    source = ROOT / 'pure_run_ui.py'
    try:
        tree = ast.parse(source.read_text(encoding='utf-8'))
        fn = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                  and node.name == 'ephemeral')
        signature_ok = False
        arguments = fn.args.posonlyargs + fn.args.args
        defaults = [None] * (len(arguments) - len(fn.args.defaults)) + fn.args.defaults
        for arg, default in zip(arguments, defaults):
            if arg.arg == 'text':
                signature_ok = isinstance(default, ast.Constant) and default.value is None
        if signature_ok:
            print('PASS: ephemeral(interaction, text=None, **kwargs)')
        else:
            issues.append('pure_run_ui.py is OLD: text is still required; deploy updated file.')
    except (OSError, SyntaxError, StopIteration) as exc:
        issues.append(f'Cannot inspect pure_run_ui.py: {exc}')

    main_source = ROOT / 'main.py'
    try:
        main_text = main_source.read_text(encoding='utf-8')
        if 'register_rpg_listeners(bot)' in main_text:
            issues.append('RPG is not paused: main.py still registers the game service.')
        elif 'The Pure Run RPG is paused' in main_text:
            print('PASS: RPG listeners and scheduler are disabled')
        else:
            issues.append('Cannot verify the RPG pause marker in main.py.')
        if 'register_roblox_update_listeners(bot)' in main_text:
            print('PASS: Roblox Update Tracker is registered')
        else:
            issues.append('Roblox Update Tracker is not registered in main.py.')
        if 'register_admin_utility_commands(bot)' in main_text:
            print('PASS: Roblox status and manual verification commands are registered')
        else:
            issues.append('Roblox status/manual verification commands are not registered in main.py.')
        tickets_source = ROOT / 'tickets.py'
        tickets_text = tickets_source.read_text(encoding='utf-8')
        if all(token in tickets_text for token in ("name='blackticket'", "name='unblackticket'", "store.is_ticket_blacklisted")):
            print('PASS: persistent ticket blacklist commands and open-ticket enforcement are registered')
        else:
            issues.append('Ticket blacklist commands or ticket-open enforcement are missing.')
        update_source = ROOT / 'update_posts.py'
        update_text = update_source.read_text(encoding='utf-8')
        if 'Preserve Discord Markdown exactly' in update_text and 'divider_count = 2 if index < len(visible_sections) - 1 else 1' in update_text:
            print('PASS: update publisher preserves Discord Markdown and dynamic section separators')
        else:
            issues.append('Update publisher Markdown parsing or dynamic separators are missing.')
    except OSError as exc:
        issues.append(f'Cannot inspect main.py: {exc}')

    pause_source = ROOT / 'rpg_pause.py'
    try:
        pause_tree = ast.parse(pause_source.read_text(encoding='utf-8'))
        if not any(isinstance(node, ast.ClassDef) and node.name == 'RPGPausedPanel'
                   for node in pause_tree.body):
            issues.append('rpg_pause.py does not contain the static paused panel view.')
        elif 'gt_bot-game-banner-white.webp' not in pause_source.read_text(encoding='utf-8'):
            issues.append('Paused RPG panel is missing its GT Bot banner.')
        else:
            print('PASS: saved RPG panel is replaced with a branded static pause notice')
    except (OSError, SyntaxError) as exc:
        issues.append(f'Cannot inspect rpg_pause.py: {exc}')

    game_source = ROOT / 'pure_run.py'
    try:
        tree = ast.parse(game_source.read_text(encoding='utf-8'))
        wrapper = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                       and node.name == 'ephemeral')
        params = wrapper.args.posonlyargs + wrapper.args.args
        defaults = [None] * (len(params) - len(wrapper.args.defaults)) + wrapper.args.defaults
        if not any(arg.arg == 'text' and isinstance(default, ast.Constant)
                   and default.value is None for arg, default in zip(params, defaults)):
            issues.append('pure_run.py is missing the compatibility reply helper (v5.0.3).')
        forbidden_calls = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'send' and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ('user','member')):
                forbidden_calls.append(node.lineno)
        if forbidden_calls:
            issues.append('RPG still sends unexpected DMs at lines: '+', '.join(map(str, forbidden_calls)))
        else:
            print('PASS: RPG private UI only; no unsolicited DMs')
    except (OSError, SyntaxError, StopIteration) as exc:
        issues.append(f'Cannot inspect RPG game logic: {exc}')

    required_modules = ['main.py', 'panel_recovery.py', 'state_safety.py', 'tickets.py', 'rpg_pause.py',
                        'pure_run.py', 'pure_run_engine.py', 'pure_run_events.py', 'pure_run_data.py', 'pure_run_ui.py',
                        'roblox_updates.py', 'roblox_updates_store.py', 'roblox_update_sources.py',
                        'admin_utility_commands.py', 'utility_access.py', 'setup.py', 'update_posts.py', 'music.py', 'hosting_doctor.py']
    for name in required_modules:
        p = ROOT / name
        try:
            ast.parse(p.read_text(encoding='utf-8'), filename=str(p))
        except (OSError, SyntaxError) as exc:
            issues.append(f'Missing/invalid {name}: {exc}')

    try:
        setup_tree = ast.parse((ROOT / 'setup.py').read_text(encoding='utf-8'))
        setup_text = ast.unparse(setup_tree)
        if 'configure_roblox_updates()' not in setup_text:
            issues.append('setup.py is missing Roblox Update Tracker configuration.')
        else:
            print('PASS: setup.py includes Roblox Update Tracker configuration')
        if ('Allow /robloxstatus and !robloxstatus?' not in setup_text or
                'Allow /verify and !verify' not in setup_text or
                'Allow /blackticket' not in setup_text or
                'configure_utility_command_roles()' not in setup_text):
            issues.append('setup.py is missing utility-command role permissions.')
        else:
            print('PASS: setup.py includes opt-in Roblox-status, manual-verify and ticket-blacklist role permissions')
    except (OSError, SyntaxError) as exc:
        issues.append(f'Cannot inspect setup.py Roblox tracker setup: {exc}')

    try:
        utility_text = (ROOT / 'admin_utility_commands.py').read_text(encoding='utf-8')
        access_text = (ROOT / 'utility_access.py').read_text(encoding='utf-8')
        for command in ('robloxstatus_prefix', 'verify_prefix', 'robloxstatus_slash', 'verify_slash'):
            if command not in utility_text:
                issues.append(f'Utility command missing: {command}')
        if 'get_security().verified_role_id' not in access_text or 'manual_verified_role_id()' not in utility_text:
            issues.append('Manual verification must read the configured Verified role.')
        if 'member_has_utility_permission' not in utility_text:
            issues.append('Utility command authorization checks are missing.')
        tickets_text = (ROOT / 'tickets.py').read_text(encoding='utf-8')
        if not all(token in tickets_text for token in (
            "name='blackticket'", "name='unblackticket'", 'member_has_utility_permission',
            'store.blacklist_ticket_user', 'store.unblacklist_ticket_user',
            'store.is_ticket_blacklisted',
        )):
            issues.append('Ticket blacklist commands, authorization, reversible action or ticket-open enforcement are missing.')
        if 'can_blackticket' not in (ROOT / 'config.py').read_text(encoding='utf-8'):
            issues.append('Ticket blacklist role permission is missing from the utility role database schema.')
        if 'api/v1/android/version' not in (ROOT / 'roblox_updates.py').read_text(encoding='utf-8'):
            issues.append('Android tracker is not using the replacement JSON version feed.')
        if 'fresh_target.top_role >= bot_member.top_role' in utility_text:
            issues.append('Manual verification still has an incorrect target-member vs bot hierarchy check.')
        if not issues:
            print('PASS: Roblox status and manual verify commands are registered with role checks')
    except OSError as exc:
        issues.append(f'Cannot inspect utility command implementation: {exc}')

    try:
        update_text = (ROOT / 'update_posts.py').read_text(encoding='utf-8')
        ast.parse(update_text)
        update_body = update_text.split('def update_container', 1)[1].split('def update_layout', 1)[0]
        if ('discord.ui.Section(' not in update_body or
                'accessory=discord.ui.Thumbnail(' not in update_body or
                'attachment://{BANNER_FILENAME}' not in update_body or
                update_text.count('file=_banner_file()') != 2):
            issues.append('Update publisher must use the right-side GT Bot thumbnail in both preview and publish.')
        elif any(token in update_text for token in ('✦', '✨', '⚙️', '🗑️')):
            issues.append('Update publisher still contains decorative emoji/sparkle markers.')
        elif ('version_input' in update_text or 'draft.version' in update_text or
              "We're purely better." in update_text or '<t:{published_at}:R>' not in update_text):
            issues.append('Update publisher still has a separate version/footer or is missing its relative timestamp.')
        elif ('## {emoji_markup} {heading}' not in update_text or 'SeparatorSpacing.large' not in update_text or
              'def _release_entries' not in update_text or 'AllowedMentions.none()' not in update_text or
              'Preserve Discord Markdown exactly' not in update_text or
              'divider_count = 2 if index < len(visible_sections) - 1 else 1' not in update_text):
            issues.append('Update publisher is missing Markdown preservation or dynamic release-section separators.')
        elif ('GT_BOT_DOWNLOAD_URL' not in update_text or 'if url:' not in update_body or
              'style=discord.ButtonStyle.link' not in update_body):
            issues.append('Update publisher must use an optional configured HTTPS link.')
        else:
            print('PASS: update publisher uses right thumbnail, Markdown and optional studio download link')
    except OSError as exc:
        issues.append(f'Cannot inspect update publisher: {exc}')

    assets = ROOT / 'assets'
    required_assets = [
        assets / 'gt_bot-verify-banner-white.webp',
        assets / 'gt_bot-honeypot-banner-white.webp',
        assets / 'gt_bot-ticket-banner-white.webp',
        assets / 'gt_bot-announcement-banner-white.webp',
        assets / 'gt_bot-update-banner-white.webp',
        assets / 'gt_bot-community-banner-white.webp',
        assets / 'gt_bot-roblox-banner-white.webp',
        assets / 'gt_bot-game-banner-white.webp',
    ]
    if not (ROOT / 'music' / 'library').is_dir():
        issues.append('Music library folder is missing.')
    elif (ROOT / 'music' / 'library' / '.gitkeep').exists():
        print('PASS: GT Bot Music library folder is present (no tracks are bundled)')
    music_source = (ROOT / 'music.py').read_text(encoding='utf-8')
    requirements_text = (ROOT / 'requirements.txt').read_text(encoding='utf-8')
    if 'discord.py[voice]' not in requirements_text or 'imageio-ffmpeg' not in requirements_text:
        issues.append('Music voice dependencies are missing from requirements.txt.')
    if 'imageio-ffmpeg==0.8.1' not in requirements_text:
        issues.append('Low-disk hosting pin is missing: imageio-ffmpeg must remain at 0.8.1 to avoid the 68 MB 0.8.2 wheel upgrade.')
    else:
        print('PASS: FFmpeg wheel pinned to installed 0.8.1; avoids large startup upgrade/download')
    try:
        state_safety_text = (ROOT / 'state_safety.py').read_text(encoding='utf-8')
        if 'MAX_BACKUPS = 3' not in state_safety_text:
            issues.append('Low-disk backup retention must be limited to three snapshots.')
        else:
            print('PASS: SQLite startup backup retention limited to three snapshots')
    except OSError as exc:
        issues.append(f'Cannot inspect backup retention policy: {exc}')
    if 'same voice channel' not in music_source.lower() or 'confirm_rights' not in music_source:
        issues.append('Music listener permissions or audio-upload rights confirmation is missing.')
    if 'register_music_commands(bot)' not in main_text:
        issues.append('GT Bot Music commands are not registered in main.py.')
    else:
        print('PASS: GT Bot Music command registration and voice dependencies are present')

    # RPG assets stay in the project so saved game data can be re-enabled later.
    # The paused runtime does not import or start the game service during preflight.
    run_assets = assets / 'run'
    if not run_assets.is_dir():
        issues.append('RPG asset folder missing; it is retained for future reactivation.')
    missing = [str(p.relative_to(ROOT)) for p in required_assets if not p.is_file()]
    if missing:
        issues.append('Missing images: ' + ', '.join(missing))
    else:
        print(f'PASS: {len(required_assets)} required UI/banner/icon images present')
        for asset in required_assets:
            try:
                with Image.open(asset) as opened:
                    rgba = opened.convert('RGBA')
                    if rgba.getchannel('A').getextrema()[0] != 0:
                        issues.append(f'{asset.name} does not have a fully transparent background.')
                        continue
                    visible = (pixel for pixel in rgba.get_flattened_data() if pixel[3] > 0)
                    if any(pixel[:3] != (255, 255, 255) for pixel in visible):
                        issues.append(f'{asset.name} contains non-white visible artwork.')
            except (OSError, ValueError) as exc:
                issues.append(f'Cannot validate panel artwork {asset.name}: {exc}')
        if not any('panel artwork' in issue or 'transparent background' in issue or 'visible artwork' in issue for issue in issues):
            print('PASS: all panel banners use pure-white artwork with transparent backgrounds')
    legacy_banners = [assets / f'gt_bot-{stem}-banner.webp' for stem in (
        'verify', 'honeypot', 'ticket', 'update', 'announcement', 'community', 'roblox', 'game')]
    legacy_banners = [path.name for path in legacy_banners if path.exists()]
    if legacy_banners:
        issues.append('Old black/mixed panel artwork is still bundled: ' + ', '.join(legacy_banners))
    else:
        print('PASS: no old black/mixed panel banner files remain')

    try:
        from parsing import parse_duration, DURATION_PARSER_BUILD
        for duration, expected in [('1s', 1), ('10mins', 600), ('100000s', 100000),
                                    ('1w', 604800), ('4w', 2419200)]:
            if parse_duration(duration)[0] != expected:
                issues.append(f'Mute duration parser failed to recognize {duration}.')
        print(f'PASS: !mute parser {DURATION_PARSER_BUILD} accepts seconds through weeks')
    except Exception as exc:
        issues.append(f'Mute duration parser broken: {exc}')

    try:
        import config
        from state_safety import assert_existing_database, anchor_for
        path = config.database_path()
        if not path.exists():
            # Release ZIPs intentionally exclude live user databases. The host's
            # persistent data/gt_bot.sqlite3 must be retained during deployment.
            print('SKIP: No SQLite database is bundled; run setup.py for a new studio.')
        else:
            assert_existing_database(path)
            print(f'PASS: configured SQLite file available at {path}')
            if not anchor_for(path).exists():
                print('NOTE: DB anchor is not yet registered; it is created on first configured startup.')
    except Exception as exc:
        issues.append(f'Database safety check: {exc}')

    # The clean package has no retired brand strings in its source or filenames.
    retired = (bytes.fromhex('6b79626572').decode(), bytes.fromhex('676f6c64').decode(),
               bytes.fromhex('707572616c6973').decode(), bytes.fromhex('70756c61726973').decode())
    hits = []
    for item in ROOT.rglob('*'):
        if not item.is_file() or any(part in {'.git', '__pycache__', '.pytest_cache', '.venv', 'venv', 'data'} for part in item.parts):
            continue
        if any(term in item.name.casefold() for term in retired):
            hits.append(str(item.relative_to(ROOT)))
        if item.suffix.lower() in {'.py', '.md', '.txt', '.toml', '.ini', '.cfg', '.yaml', '.yml', '.json'} or item.name in {'.gitignore', '.dockerignore', '.env.example', 'Dockerfile'}:
            if any(term in item.read_text(encoding='utf-8').casefold() for term in retired):
                hits.append(str(item.relative_to(ROOT)))
    if hits:
        issues.append('Retired brand references found: ' + ', '.join(hits[:20]))
    else:
        print('PASS: GT Bot branding scan is clean')

    if issues:
        print('\nFAILED:')
        for item in issues:
            print(' - ' + item)
        return 1
    print(f'\nPASS: GT Bot clean release {RELEASE_BUILD} deployment checks passed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
