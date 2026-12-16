from pathlib import Path

from cleanup_legacy_artifacts import cleanup_legacy_artifacts


def test_cleanup_removes_only_known_old_markers_and_banner_files(tmp_path: Path):
    old_anchor = tmp_path / ".obsolete-db-anchor"
    old_anchor.write_text("old local path", encoding="utf-8")

    assets = tmp_path / "assets"
    assets.mkdir()
    old_banner = assets / "gt_bot-verify-banner.webp"
    old_banner.write_bytes(b"obsolete")
    current_banner = assets / "gt_bot-verify-banner-white.webp"
    current_banner.write_bytes(b"current")
    database = tmp_path / "data" / "gt_bot.sqlite3"
    database.parent.mkdir()
    database.write_bytes(b"user database")

    removed = cleanup_legacy_artifacts(tmp_path)

    assert old_anchor.relative_to(tmp_path) in removed
    assert old_banner.relative_to(tmp_path) in removed
    assert not old_anchor.exists()
    assert not old_banner.exists()
    assert current_banner.read_bytes() == b"current"
    assert database.read_bytes() == b"user database"


def test_cleanup_is_idempotent(tmp_path: Path):
    assert cleanup_legacy_artifacts(tmp_path) == []
    assert cleanup_legacy_artifacts(tmp_path) == []


def test_github_workflow_cleans_legacy_artifacts_before_pytest():
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    cleanup = workflow.index("run: python cleanup_legacy_artifacts.py")
    pytest = workflow.index("run: python -m pytest -q")
    assert cleanup < pytest
