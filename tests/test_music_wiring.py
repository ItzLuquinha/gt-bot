from pathlib import Path
import ast

ROOT = Path(__file__).resolve().parents[1]


def test_music_module_is_registered_and_rpg_stays_paused():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "from music import register_commands as register_music_commands" in main
    assert "register_music_commands(bot)" in main
    assert "The Pure Run RPG is paused" in main
    assert "register_rpg_listeners(bot)" not in main


def test_music_commands_exist_in_both_interfaces_and_are_not_admin_gated():
    source = (ROOT / "music.py").read_text(encoding="utf-8")
    for name in ("play", "skip", "pause", "resume", "queue", "nowplaying", "stop", "leave"):
        assert f'name="{name}"' in source or f'"{name}":' in source
    assert '@self.bot.command(name="play"' in source
    assert 'self.bot.tree.command(name="play"' in source
    assert "default_permissions" not in source
    assert "same voice channel" in source.lower()
    assert "guild.id != settings.guild_id" in source


def test_music_only_accepts_supported_audio_and_confirms_upload_rights():
    source = (ROOT / "music.py").read_text(encoding="utf-8")
    assert "SUPPORTED_EXTENSIONS" in source
    assert "MAX_UPLOAD_BYTES = 25 * 1024 * 1024" in source
    assert "MAX_TEMP_UPLOAD_BYTES = 100 * 1024 * 1024" in source
    assert "confirmed_rights" in source
    assert "confirm_rights" in source
    assert 'MUSIC_ROOT / "library"' in source
    assert "https://" not in source


def test_voice_dependencies_and_ffmpeg_are_packaged():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "discord.py[voice]==2.7.1" in requirements
    assert "imageio-ffmpeg==0.8.1" in requirements
    assert (ROOT / "music" / "library" / ".gitkeep").is_file()


def test_music_module_parses():
    ast.parse((ROOT / "music.py").read_text(encoding="utf-8"))
