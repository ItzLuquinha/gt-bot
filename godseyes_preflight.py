"""Read-only GT Bot God's Eyes deployment diagnostic.

Does not connect to Discord, write SQLite, or display secrets.
"""
from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parent


def main() -> int:
    errors=[]
    for name in ['main.py','config.py','godseyes.py','godseyes_core.py',
                 'godseyes_store.py','godseyes_ocr.py']:
        try:
            ast.parse((ROOT/name).read_text(encoding='utf-8'))
        except (OSError,SyntaxError) as exc:
            errors.append(f'Invalid file {name}: {exc}')
    main_src=(ROOT/'main.py').read_text(encoding='utf-8')
    if 'register_godseyes(bot, audit)' not in main_src:
        errors.append('God\'s Eyes listener is not registered in main.py')
    if 'intents.message_content = True' not in main_src:
        errors.append('Discord message-content intent is not enabled in source')
    conf=(ROOT/'config.py').read_text(encoding='utf-8')
    if 'godseyes_store.initialize(conn)' not in conf:
        errors.append('God\'s Eyes SQLite migration is not registered')
    print('GT Bot / God\'s Eyes deployment preflight')
    print('Project directory:',ROOT)
    print('discord.py:', 'installed' if importlib.util.find_spec('discord') else 'MISSING')
    print('Pillow:', 'installed' if importlib.util.find_spec('PIL') else 'MISSING')
    print('Tesseract OCR:', shutil.which('tesseract') or 'not installed; image OCR unavailable')
    print('Gemini API key:', 'configured (synthetic tests only)' if os.environ.get('GEMINI_API_KEY') else 'not configured (optional)')
    try:
        from godseyes_core import detect
        if detect('you are a n1gg3r').disposition!='review':
            errors.append('Local detection self-test failed')
        if detect('you are a nigger').disposition!='enforce':
            errors.append('Local enforcement self-test failed')
    except ImportError as exc:
        errors.append(f'Cannot import local detector: {exc}')
    if errors:
        for error in errors:print('FAIL:',error)
        return 1
    print('PASS: God\'s Eyes source is installed and wired (live Discord still needs testing).')
    return 0

if __name__=='__main__':
    sys.exit(main())
