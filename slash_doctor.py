"""Read-only installed release diagnostics; never opens .env or player SQLite."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'slash_commands.py'
MAIN = ROOT / 'main.py'
EXPECTED = {'kick','ban','unban','mute','unmute','quarantine','unquarantine','purge',
            'lock','unlock','role','toggle-roles','embed'}


def check() -> bool:
    if not APP.exists() or not MAIN.exists():
        print('FAIL: slash_commands.py or main.py missing from the deployed project')
        return False
    text = APP.read_text(encoding='utf-8')
    main = MAIN.read_text(encoding='utf-8')
    actual = set(__import__('re').findall(r'@bot\.tree\.command\(name=[\'\"]([a-z-]+)', text))
    passed = True
    for title, result in (
        ('Slash role-override build 5.4.2', 'gt_bot-staff-slash-5.4.2-role-overrides' in text),
        ('Exactly 13 staff slash commands', actual == EXPECTED),
        ('God\'s Eyes has no slash route', "name='godseyes'" not in text and 'godseyes' not in actual),
        ('Guild-restricted registration', 'guild=guild' in text),
        ('Zero-permission default on all 13 commands', text.count('@app_commands.default_permissions()') == 13 and 'default_permissions(administrator=True)' not in text),
        ('Prefix commands still dispatched', 'bot.process_commands(message)' in main),
        ('Sync on setup_hook, not READY', 'async def setup_hook()' in main and 'await sync_guild(bot)' in main),
        ('Runtime staff policy check', 'can_invoke(interaction, action)' in text),
    ):
        print(f'{"PASS" if result else "FAIL"}: {title}')
        passed &= result
    print('Module location:', APP)
    print('Found slash routes:', ', '.join(sorted(actual)))
    if passed:
        print('NOTE: Allow staff roles per command under Discord Server Settings → Integrations → GT Bot → Commands. Run python slash_visibility_doctor.py to get the exact role-to-command mapping from SQLite.')
    return passed


if __name__ == '__main__':
    raise SystemExit(0 if check() else 1)
