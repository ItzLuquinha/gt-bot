"""Real SQLite restart / corruption guard regression checks."""
from pathlib import Path
import sqlite3
import pytest
import config
import pure_run_data as d
from pure_run_engine import Engine
from state_safety import assert_existing_database, mark_configured, validated_backup


def test_missing_db_or_changed_path_refuses_silent_reset(tmp_path):
    path=tmp_path/'gt_bot.sqlite3'
    anchor=tmp_path/'anchor'
    path.write_bytes(b'test-storage')
    mark_configured(path,anchor)
    assert_existing_database(path,anchor)
    with pytest.raises(RuntimeError,match='location changed'):
        assert_existing_database(tmp_path/'different.sqlite3',anchor)
    path.unlink()
    with pytest.raises(RuntimeError,match='refuses to create a blank database'):
        assert_existing_database(path,anchor)


def test_online_backup_preserves_players_and_items(tmp_path):
    path=tmp_path/'saved.sqlite3'
    config.initialize(path)
    config.save_settings(900,901,path)
    with config.connect(path) as conn:
        conn.execute('INSERT INTO run_players(guild_id,user_id,class_name,created_at) VALUES (900,10,\'Warrior\',1)')
        d.add_item(conn,900,10,'Saved Sword','Weapon','Rare',3,7,2,'sword')
    before=path.read_bytes()
    backup=validated_backup(path,tmp_path/'backups')
    assert backup and backup.exists()
    with sqlite3.connect(backup) as conn:
        assert conn.execute('SELECT COUNT(*) FROM run_items').fetchone()[0]==1
        assert conn.execute('SELECT COUNT(*) FROM run_players').fetchone()[0]==1
    assert path.read_bytes()==before


def test_items_and_battles_survive_engine_restart(tmp_path,monkeypatch):
    db=tmp_path/'live.sqlite3'
    monkeypatch.setenv('GT_BOT_DATABASE_PATH',str(db))
    config.initialize()
    config.save_settings(900,901)
    ticks=[1_799_000_000.0]
    from random import Random
    e1=Engine(Random(1),lambda:ticks[0]);e1.create(900,10,'Warrior')
    with config.connect() as conn:
        d.add_item(conn,900,10,'Permanent Blade','Weapon','Epic',5,21,4,'sword')
        conn.execute('UPDATE run_players SET crystals=777 WHERE guild_id=900 AND user_id=10')
    bid=e1.adventure(900,10)
    # New engine instance simulates a process restart and loads the existing DB.
    e2=Engine(Random(1),lambda:ticks[0])
    assert e2.get_profile(900,10)['crystals']==777
    assert {it['name'] for it in e2.inventory(900,10)}=={'Permanent Blade'}
    assert e2.battle(bid)['state']=='running'
    ticks[0]+=3
    assert e2.tick_battles()[0]['turn']==1


def test_valid_configured_database_can_move_with_the_project(tmp_path):
    path=tmp_path/'moved'/'gt_bot.sqlite3'
    anchor=tmp_path/'moved'/'anchor'
    config.initialize(path)
    config.save_settings(900,901,path)
    with sqlite3.connect(path) as conn:
        conn.execute('INSERT INTO support_roles(role_id) VALUES(902)')
    anchor.parent.mkdir(parents=True,exist_ok=True)
    anchor.write_text(r'C:\old-host\GT Bot\data\gt_bot.sqlite3',encoding='utf-8')

    assert_existing_database(path,anchor)

    assert anchor.read_text(encoding='utf-8').strip()==str(path.resolve())
    assert config.get_settings(path).guild_id==900


def test_default_startup_backup_retention_is_three(tmp_path):
    from state_safety import MAX_BACKUPS

    db = tmp_path / 'retention.sqlite3'
    config.initialize(db)
    config.save_settings(900, 901, db)
    backup_dir = tmp_path / 'backups'
    backup_dir.mkdir()
    for index in range(5):
        (backup_dir / f'gt_bot-2020010{index}T000000000000Z.sqlite3').write_bytes(b'old')

    created = validated_backup(db, backup_dir)

    assert MAX_BACKUPS == 3
    assert created is not None and created.exists()
    assert len(list(backup_dir.glob('gt_bot-*.sqlite3'))) == 3
