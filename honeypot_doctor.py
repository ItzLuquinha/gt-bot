"""Read-only GT Bot quarantine deployment check. Does not read .env or database."""
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parent
QUARANTINE = BASE / 'quarantine.py'
CHANNELS = BASE / 'quarantine_channels.py'
FIX = 'type20-guarded-rest-2026-11-19-v1'

print('GT Bot honeypot/quarantine deployment check')
print('Python:', sys.version.split()[0])
print('Path:', BASE)
for path in (QUARANTINE, CHANNELS):
    print(('FOUND' if path.exists() else 'MISSING') + ': ' + str(path))
if not QUARANTINE.exists() or not CHANNELS.exists():
    sys.exit('FAIL: Deploy BOTH quarantine.py and quarantine_channels.py.')
content = QUARANTINE.read_text(encoding='utf-8')
assert (BASE/'quarantine_channels.py').read_text(encoding='utf-8').find('RawGuildChannel') != -1
if FIX not in content or 'enumerate_quarantine_channels' not in content:
    sys.exit('FAIL: Old quarantine.py is still deployed.')
print('PASS:', FIX)
print('INFO: No Discord channel API calls were made. Live test required.')
