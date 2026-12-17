from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_update_publisher_is_registered_and_admin_only():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '@bot.command(name="update"' in source
    assert "Only server administrators can publish updates." in source
    assert '@discord.app_commands.default_permissions(administrator=True)' in source
    assert '@bot.tree.command(name="update"' in source
    assert "register_update_post_commands(bot)" in main


def test_update_template_uses_title_only_version_and_relative_timestamp():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    assert "discord.ui.LayoutView" in source
    assert "discord.ui.Container" in source
    assert 'title_input = discord.ui.TextInput(label="Update title"' in source
    assert "version_input" not in source
    assert "draft.version" not in source
    assert "Version and title are required" not in source
    assert 'f"# {title}\\n-# <t:{published_at}:R>"' in source
    assert "<t:{published_at}:R>" in source
    for token in ("✦", "✨", "⚙️", "🗑️"):
        assert token not in source
    assert "Preserve Discord Markdown exactly" in source
    assert "AllowedMentions.none()" in source
    assert "nested lists, code blocks" in source


def test_update_markdown_parser_preserves_nested_lists_and_code_blocks():
    pytest.importorskip("discord")
    import update_posts

    raw = (
        "- fixed a big annoying bug\n"
        "  - it was super annoying\n"
        "- squashed a worse bug\n"
        "```py\nprint('hi')\n```"
    )
    rendered = update_posts._release_entries(raw)
    assert rendered == raw
    assert "  - it was super annoying" in rendered
    assert "```py\nprint('hi')\n```" in rendered
    assert update_posts._release_entries("@everyone") == "@everyone"


def test_update_template_uses_right_thumbnail():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    body = source[source.index("def update_container"):source.index("def update_layout")]
    assert "discord.ui.Section(" in body
    assert "accessory=discord.ui.Thumbnail(" in body
    assert "discord.ui.MediaGallery(" not in body


def test_update_template_uses_dynamic_middle_dividers_and_single_trailing_divider():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    body = source[source.index("def update_container"):source.index("def update_layout")]
    pre_sections = body.split("sections =", 1)[0]
    assert pre_sections.count("discord.ui.Separator(") == 1  # title separator
    assert 'visible_sections = [(heading, content) for heading, content in sections if content.strip()]' in body
    assert "divider_count = 2 if index < len(visible_sections) - 1 else 1" in body
    assert '("Additions", draft.additions)' in body
    assert '("Changes", draft.changes)' in body
    assert '("Removals", draft.removals)' in body
    assert 'for _ in range(divider_count)' in body
    assert "We're purely better." not in source
    assert 'discord.ui.TextDisplay(f"## {emoji_markup} {heading}")' in source
    assert "discord.SeparatorSpacing.large" in source


def test_update_template_uses_portable_section_markers():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    assert 'SECTION_EMOJI_FALLBACK_NAMES' in source
    assert 'SECTION_EMOJI_IDS' not in source


def test_update_preview_and_published_post_attach_gt_bot_icon():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    icon = ROOT / "assets" / "gt_bot-update-banner-white.webp"
    assert icon.is_file()
    assert 'BANNER_FILENAME = "gt_bot-update-banner-white.webp"' in source
    assert 'attachment://{BANNER_FILENAME}' in source
    assert "discord.ui.Section" in source
    assert "discord.ui.Thumbnail" in source
    assert source.count("file=_banner_file()") == 2


def test_update_publisher_rechecks_admin_on_interactions():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    assert "await _admin_member(guild, interaction.user.id)" in source
    assert "Only server administrators can publish updates." in source
    assert "allowed_mentions=discord.AllowedMentions.none()" in source


def test_update_publisher_uses_monochrome_brand_accent():
    source = (ROOT / "update_posts.py").read_text(encoding="utf-8")
    assert "BRAND_ACCENT = 0xFFFFFF" in source
    assert "if content.strip()]" in source



def test_update_publisher_uses_optional_native_link(monkeypatch):
    pytest.importorskip("discord")
    import update_posts
    draft = update_posts.UpdatePostDraft(owner_id=1, guild_id=2, title="Test update")
    monkeypatch.delenv("GT_BOT_DOWNLOAD_URL", raising=False)
    assert update_posts.download_url() == ""
    assert not any(isinstance(x, update_posts.discord.ui.ActionRow) for x in update_posts.update_container(draft).children)
    monkeypatch.setenv("GT_BOT_DOWNLOAD_URL", "https://example.com/download")
    button = update_posts.update_container(draft).children[-1].children[0]
    assert button.url == "https://example.com/download"
    monkeypatch.setenv("GT_BOT_DOWNLOAD_URL", "http://example.com")
    assert update_posts.download_url() == ""


def test_release_metadata_bumped_for_update_and_ticket_blacklist():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    preflight = (ROOT / "preflight.py").read_text(encoding="utf-8")
    tracker = (ROOT / "roblox_updates.py").read_text(encoding="utf-8")
    assert "release 5.8.0" in main
    assert 'RELEASE_BUILD = "5.8.0"' in preflight
    assert "Update-Tracker/5.8.0" in tracker
    tickets = (ROOT / "tickets.py").read_text(encoding="utf-8")
    assert "name='blackticket'" in tickets
    assert "name='unblackticket'" in tickets
    assert "store.is_ticket_blacklisted" in tickets
