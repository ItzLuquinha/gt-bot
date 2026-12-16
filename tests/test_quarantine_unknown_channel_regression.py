"""Execute type-20 quarantine simulation in an isolated Python interpreter.

The offline harness intentionally mocks discord.py for this standalone check.
Keeping it in a subprocess prevents monkeypatching sys.modules in other tests.
"""
from pathlib import Path
import subprocess
import sys


def test_quarantine_unknown_type_20_and_recovery_paths():
    script = Path(__file__).with_name('offline_quarantine_unknown_channels.py')
    completed = subprocess.run([sys.executable, str(script)], capture_output=True,
                               text=True, timeout=25, check=False)
    assert completed.returncode == 0, completed.stdout + '\n' + completed.stderr
    assert completed.stdout.count('PASS ') == 7
