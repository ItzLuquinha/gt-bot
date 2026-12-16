from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_free_hosting_dependencies_are_exactly_pinned():
    lines = [line.strip() for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    assert "discord.py[voice]==2.7.1" in lines
    assert "python-dotenv==1.2.4" in lines
    assert "Pillow==12.3.0" in lines
    assert "aiohttp==3.14.5" in lines
    assert "imageio-ffmpeg==0.8.1" in lines
    assert not any("imageio-ffmpeg>=" in line for line in lines)


def test_backup_retention_is_limited_for_small_host_disks():
    source = (ROOT / "state_safety.py").read_text(encoding="utf-8")
    assert "MAX_BACKUPS = 3" in source


def test_low_disk_startup_command_does_not_upgrade_or_cache_wheels():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    deploy = (ROOT / "GITHUB_DEPLOY.md").read_text(encoding="utf-8")
    assert "--no-cache-dir" in readme
    command = next(line for line in readme.splitlines() if "python3 -m pip install" in line)
    assert " -U " not in command
    assert "--no-cache-dir" in command
    assert "--no-cache-dir" in deploy


def test_hosting_doctor_reports_disk_and_cache_without_reading_secrets():
    source = (ROOT / "hosting_doctor.py").read_text(encoding="utf-8")
    assert "shutil.disk_usage" in source
    assert "pip" in source and "cache" in source
    assert "metadata.version" in source
    assert "DISCORD_TOKEN" not in source
    assert "load_dotenv" not in source
