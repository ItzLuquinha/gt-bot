"""GT Bot panel diagnostics. Read-only, never opens .env or mutates the DB."""
from __future__ import annotations
from pathlib import Path
import sqlite3
import config

ROOT=Path(__file__).resolve().parent
MARKERS={
    'main.py':'GT Bot clean release 5.7.3',
    'pure_run.py':'panel_creation_attempted',
    'security.py':'verify_panel_creation_attempted',
    'tickets.py':'panel_creation_attempted',
}

def run():
    ok=True
    print('GT Bot panel recovery doctor | expected 5.7.3')
    for filename,marker in MARKERS.items():
        path=ROOT/filename
        good=path.is_file() and marker in path.read_text(encoding='utf-8')
        print(f'{"PASS" if good else "FAIL"}: {filename} has loop protection')
        ok &= good
    db=config.database_path()
    print(f'SQLite path: {db}')
    if db.is_file():
        try:
            with sqlite3.connect(f'file:{db}?mode=ro',uri=True,timeout=3) as conn:
                for table,col in [('run_settings','panel_message_id'),
                                  ('security_settings','verify_panel_message_id'),
                                  ('security_settings','honeypot_warning_message_id'),
                                  ('community_settings','ticket_panel_message_id')]:
                    try:
                        row=conn.execute(f'SELECT {col} FROM {table} WHERE singleton=1').fetchone()
                        print(f'{table}.{col}: {row[0] if row else "not configured"}')
                    except sqlite3.Error:
                        print(f'{table}.{col}: unavailable (table/schema differs)')
        except sqlite3.Error as error:
            print(f'WARNING: Database could not be examined read-only: {type(error).__name__}')
    else:
        print('WARNING: No database found at configured path. Do not create or replace one to fix panels.')
    print('PASS: Panel-loop protection installed.' if ok else 'FAIL: Old or missing deployed panel files.')
    return int(not ok)

if __name__=='__main__':
    raise SystemExit(run())
