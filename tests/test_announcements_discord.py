"""Integration-style tests; import the real library when installed, mock Discord I/O."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest

discord = pytest.importorskip("discord")
pytest.importorskip("pytest_asyncio")

import announcements
import config
import update_posts


def test_components_v2_right_thumbnail_and_footer_last():
    draft = announcements.Draft(123, 456, channel_id=789, title="Important",
                                body="**Markdown** works")
    layout = announcements.AnnouncementLayout(draft)
    assert isinstance(layout.children[0], discord.ui.Container)
    container = layout.children[0]
    assert isinstance(container.children[0], discord.ui.Section)
    assert "attachment://gt_bot-announcement-banner-white.webp" in str(container.children[0].to_component_dict())
    assert "Important" in container.children[0].children[0].content
    assert container.children[-1].content.endswith("GT Bot • Official announcement")
    assert len(announcements.upload_files(draft)) == 1


def test_extra_image_is_below_text_and_files_separate():
    draft = announcements.Draft(123, 456, image_bytes=b"fake", image_extension="png",
                                title="Headline", body="Text")
    container = announcements.announcement_container(draft)
    assert isinstance(container.children[2], discord.ui.MediaGallery)
    assert "gt_bot-extra.png" in str(container.children[2].to_component_dict())
    assert len(announcements.upload_files(draft)) == 2


def test_configured_staff_requires_embed_privilege_even_with_ban():
    role = NS(id=10, position=3)
    member = NS(roles=[role], guild_permissions=NS(administrator=False))
    assert not announcements.can_compose(member, {10: config.StaffRole(10, True, True, True)})
    assert announcements.can_compose(member, {10: config.StaffRole(10, False, False, False, True)})
    member.guild_permissions.administrator = True
    assert announcements.can_compose(member, {})


@pytest.mark.asyncio
async def test_permission_rechecked_after_wizard_created(monkeypatch, tmp_path):
    db = tmp_path / "gt_bot.sqlite3"
    monkeypatch.setenv("GT_BOT_DATABASE_PATH", str(db))
    config.initialize()
    config.save_settings(456, 789)
    role = NS(id=10, position=3)
    member = NS(id=123, roles=[role], guild_permissions=NS(administrator=False))
    guild = NS(id=456, fetch_member=AsyncMock(return_value=member))
    interaction = NS(user=NS(id=123), guild=guild)
    draft = announcements.Draft(owner_id=123, guild_id=456)
    config.save_staff_role(config.StaffRole(10, False, False, False, True))
    assert await announcements.current_author(interaction, draft) == member
    config.save_staff_role(config.StaffRole(10, False, False, False, False))
    with pytest.raises(announcements.AnnouncementError, match="Insufficient permissions"):
        await announcements.current_author(interaction, draft)


@pytest.mark.asyncio
async def test_preview_state_guards_duplicate_publish(monkeypatch, tmp_path):
    db = tmp_path / "gt_bot.sqlite3"
    monkeypatch.setenv("GT_BOT_DATABASE_PATH", str(db))
    config.initialize()
    config.save_settings(456, 789)
    member = NS(id=123, roles=[], guild_permissions=NS(administrator=True))
    guild = NS(id=456, fetch_member=AsyncMock(return_value=member))
    interaction = NS(user=NS(id=123), guild=guild)
    draft = announcements.Draft(owner_id=123, guild_id=456, title="Hi", body="Hello", revision=1)
    preview = announcements.PreviewView(draft)
    assert await preview.check(interaction) is member
    draft.publishing = True
    with pytest.raises(announcements.AnnouncementError, match="being published"):
        await preview.check(interaction)
    draft.publishing = False
    draft.published = True
    with pytest.raises(announcements.AnnouncementError, match="closed"):
        await preview.check(interaction)


def test_update_publisher_right_thumbnail_beside_title():
    draft = update_posts.UpdatePostDraft(owner_id=123, guild_id=456, title="2.5 · New Update",
                                         additions="One addition")
    container = update_posts.update_container(draft)
    assert isinstance(container.children[0], discord.ui.Section)
    assert isinstance(container.children[0].accessory, discord.ui.Thumbnail)
    assert "2.5" in container.children[0].children[0].content
    assert isinstance(container.children[1], discord.ui.Separator)
