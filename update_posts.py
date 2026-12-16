"""GT Bot Components V2 release/update publisher (administrator-only)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import os
from urllib.parse import urlsplit
from pathlib import Path

import discord
from discord.ext import commands

import config

LOG = logging.getLogger("gt_bot.update_posts")
BRAND_ACCENT = 0xFFFFFF
BANNER_PATH = Path(__file__).resolve().parent / "assets" / "gt_bot-update-banner-white.webp"
BANNER_FILENAME = "gt_bot-update-banner-white.webp"
def download_url() -> str:
    value = os.getenv("GT_BOT_DOWNLOAD_URL", "").strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password and not any(c.isspace() or ord(c) < 32 for c in value) and len(value) <= 512:
            return value
    except ValueError:
        pass
    return ""
SECTION_EMOJI_FALLBACK_NAMES = {"Additions": "+", "Changes": "~", "Removals": "−"}


def _banner_file() -> discord.File:
    """Create a fresh upload handle for the GT Bot icon attachment."""
    if not BANNER_PATH.is_file():
        raise FileNotFoundError(f"GT Bot update banner is missing: {BANNER_PATH}")
    return discord.File(str(BANNER_PATH), filename=BANNER_FILENAME)


class UpdatePostError(Exception):
    pass


@dataclass
class UpdatePostDraft:
    owner_id: int
    guild_id: int
    channel_id: int | None = None
    title: str = ""
    additions: str = ""
    changes: str = ""
    removals: str = ""
    publishing: bool = False
    published: bool = False
    canceled: bool = False
    section_emoji_markup: dict[str, str] = field(default_factory=dict)


def _release_entries(value: str) -> str:
    """Preserve Discord Markdown exactly, including nested lists and fenced code blocks.

    Only normalize line endings/outer whitespace. Text Display uses Discord's
    normal Markdown renderer, so stripping list markers or escaping Markdown
    here would destroy the formatting authors entered. The message uses
    AllowedMentions.none() when previewed and published.
    """
    content = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        return "Nothing to report"
    return content


def _fallback_section_emoji(heading: str) -> str:
    return SECTION_EMOJI_FALLBACK_NAMES[heading]


async def _resolve_section_emojis(guild: discord.Guild) -> dict[str, str]:
    return dict(SECTION_EMOJI_FALLBACK_NAMES)


def update_container(draft: UpdatePostDraft) -> discord.ui.Container:
    """Build a spacious Components V2 release card with a right-side brand thumbnail."""
    published_at = int(datetime.now(timezone.utc).timestamp())
    title = discord.utils.escape_markdown(draft.title)

    # Put the brand thumbnail on the right of the title.
    children = [
        discord.ui.Section(
            discord.ui.TextDisplay(f"# {title}\n-# <t:{published_at}:R>"),
            accessory=discord.ui.Thumbnail(f"attachment://{BANNER_FILENAME}", description="GT Bot logo"),
        ),
        discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
    ]

    sections = (
        ("Additions", draft.additions),
        ("Changes", draft.changes),
        ("Removals", draft.removals),
    )
    visible_sections = [(heading, content) for heading, content in sections if content.strip()]
    for index, (heading, content) in enumerate(visible_sections):
        emoji_markup = draft.section_emoji_markup.get(heading) or _fallback_section_emoji(heading)
        children.append(discord.ui.TextDisplay(f"## {emoji_markup} {heading}"))
        children.append(discord.ui.TextDisplay(_release_entries(content)))
        # A single active section ends with one separator. Between two or more
        # active sections, only the middle boundaries are doubled; the final
        # section always ends with one separator.
        divider_count = 2 if index < len(visible_sections) - 1 else 1
        children.extend(
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large)
            for _ in range(divider_count)
        )

    if not visible_sections:
        children.append(discord.ui.TextDisplay("No release-note entries were added to this update."))
        children.append(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))

    # Use a native Discord Link button instead of Markdown link syntax.
    # The published Text Display footer was repeatedly escaped by Discord in
    # the live server ([https\://...]\(...\)). A Link button
    # carries the destination as the component's `url` field, so it remains
    # clickable without relying on Markdown parsing or TextDisplay sanitizers.
    url = download_url()
    if url:
        download_link = discord.ui.Button(
            label="Download",
            style=discord.ButtonStyle.link,
            url=url,
        )
        children.append(discord.ui.ActionRow(download_link))
    return discord.ui.Container(*children, accent_colour=BRAND_ACCENT)


def update_layout(draft: UpdatePostDraft) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(update_container(draft))
    return view


async def _respond_error(interaction: discord.Interaction, message: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    else:
        await interaction.response.send_message(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def _admin_member(guild: discord.Guild, user_id: int) -> discord.Member:
    settings = config.get_settings()
    if settings is None or guild.id != settings.guild_id:
        raise UpdatePostError("✕ This server is not configured for GT Bot.")
    try:
        member = await guild.fetch_member(user_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        raise UpdatePostError("✕ Could not verify your server permissions.") from None
    if member.id != guild.owner_id and not member.guild_permissions.administrator:
        raise UpdatePostError("✕ Only server administrators can publish updates.")
    return member


def _get_destination(guild: discord.Guild, actor: discord.Member, channel_id: int | None) -> discord.TextChannel:
    channel = guild.get_channel(channel_id) if channel_id else None
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
        raise UpdatePostError("✕ Select a valid text channel in this server.")
    if not channel.permissions_for(actor).view_channel:
        raise UpdatePostError("✕ You cannot view that channel.")
    bot_member = guild.me
    if bot_member is None:
        raise UpdatePostError("✕ GT Bot is unavailable in that server.")
    permissions = channel.permissions_for(bot_member)
    if not (permissions.view_channel and permissions.send_messages):
        raise UpdatePostError("✕ GT Bot needs View Channel and Send Messages in the destination.")
    return channel


class UpdatePostModal(discord.ui.Modal, title="GT Bot · New update"):
    title_input = discord.ui.TextInput(label="Update title", placeholder="2.4 · The Foundry Update", max_length=90)
    additions_input = discord.ui.TextInput(label="Additions", style=discord.TextStyle.paragraph,
        placeholder="Discord Markdown: - item\n  - nested item\n```py\ncode\n```", max_length=900, required=False)
    changes_input = discord.ui.TextInput(label="Changes", style=discord.TextStyle.paragraph,
        placeholder="Discord Markdown: - item\n  - nested item\n```py\ncode\n```", max_length=900, required=False)
    removals_input = discord.ui.TextInput(label="Removals", style=discord.TextStyle.paragraph,
        placeholder="Discord Markdown: - item\n  - nested item\n```py\ncode\n```", max_length=900, required=False)

    def __init__(self, draft: UpdatePostDraft):
        super().__init__(timeout=600)
        self.draft = draft
        self.title_input.default = draft.title or None
        self.additions_input.default = draft.additions or None
        self.changes_input.default = draft.changes or None
        self.removals_input.default = draft.removals or None

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            guild = interaction.guild
            if guild is None or guild.id != self.draft.guild_id:
                raise UpdatePostError("✕ This publisher belongs to another server.")
            await _admin_member(guild, interaction.user.id)
            _get_destination(guild, interaction.user, self.draft.channel_id)
            if self.draft.publishing or self.draft.published or self.draft.canceled:
                raise UpdatePostError("✕ This update draft is already closed.")
            title = " ".join(self.title_input.value.split()).strip()
            if not title:
                raise UpdatePostError("✕ An update title is required.")
            self.draft.title = title
            self.draft.additions = self.additions_input.value.strip()
            self.draft.changes = self.changes_input.value.strip()
            self.draft.removals = self.removals_input.value.strip()
            self.draft.section_emoji_markup = await _resolve_section_emojis(guild)
            await interaction.response.send_message(
                view=UpdatePreviewView(self.draft), file=_banner_file(), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except UpdatePostError as exc:
            await _respond_error(interaction, str(exc))
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Could not display update preview")
            await _respond_error(interaction, "✕ Could not display the update preview.")


class UpdatePreviewView(discord.ui.LayoutView):
    def __init__(self, draft: UpdatePostDraft):
        super().__init__(timeout=600)
        self.draft = draft
        self.add_item(discord.ui.TextDisplay("**Preview your update.** Publish it to the selected channel or cancel."))
        self.add_item(update_container(draft))
        row = discord.ui.ActionRow()
        edit = discord.ui.Button(label="Edit details", style=discord.ButtonStyle.secondary)
        publish = discord.ui.Button(label="Publish update", style=discord.ButtonStyle.success)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.danger)
        edit.callback = self.edit
        publish.callback = self.publish
        cancel.callback = self.cancel
        row.add_item(edit)
        row.add_item(publish)
        row.add_item(cancel)
        self.add_item(row)

    async def _check(self, interaction: discord.Interaction) -> tuple[discord.Member, discord.TextChannel]:
        draft = self.draft
        if interaction.user.id != draft.owner_id:
            raise UpdatePostError("✕ This update composer belongs to someone else.")
        if interaction.guild is None or interaction.guild.id != draft.guild_id:
            raise UpdatePostError("✕ Wrong server.")
        actor = await _admin_member(interaction.guild, interaction.user.id)
        channel = _get_destination(interaction.guild, actor, draft.channel_id)
        if draft.publishing or draft.published or draft.canceled:
            raise UpdatePostError("✕ This update draft is already closed.")
        return actor, channel

    async def edit(self, interaction: discord.Interaction) -> None:
        try:
            await self._check(interaction)
            await interaction.response.send_modal(UpdatePostModal(self.draft))
        except UpdatePostError as exc:
            await _respond_error(interaction, str(exc))

    async def cancel(self, interaction: discord.Interaction) -> None:
        try:
            await self._check(interaction)
            self.draft.canceled = True
            await _respond_error(interaction, "✓ Update draft canceled.")
        except UpdatePostError as exc:
            await _respond_error(interaction, str(exc))

    async def publish(self, interaction: discord.Interaction) -> None:
        try:
            _, channel = await self._check(interaction)
        except UpdatePostError as exc:
            await _respond_error(interaction, str(exc))
            return
        self.draft.publishing = True
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await channel.send(
                view=update_layout(self.draft), file=_banner_file(),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            self.draft.published = True
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Could not publish GT Bot update post")
            await _respond_error(interaction, "✕ Discord rejected the update post. Check channel permissions and try again.")
        else:
            await interaction.followup.send(f"✓ Update published in <#{channel.id}>.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
        finally:
            self.draft.publishing = False


class UpdateChannelSelect(discord.ui.ChannelSelect):
    def __init__(self):
        super().__init__(channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                         placeholder="Choose where to publish this update", min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        view: UpdateStartView = self.view
        try:
            await _admin_member(interaction.guild, interaction.user.id)
            channel = _get_destination(interaction.guild, interaction.user, int(self.values[0].id))
            view.draft.channel_id = channel.id
            await interaction.response.edit_message(
                content=f"**Destination selected:** <#{channel.id}>\nChoose **Fill update template** to continue.",
                view=view, allowed_mentions=discord.AllowedMentions.none(),
            )
        except UpdatePostError as exc:
            await _respond_error(interaction, str(exc))


class UpdateStartView(discord.ui.View):
    def __init__(self, draft: UpdatePostDraft):
        super().__init__(timeout=600)
        self.draft = draft
        self.add_item(UpdateChannelSelect())

    @discord.ui.button(label="Fill update template", style=discord.ButtonStyle.primary)
    async def fill(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            if interaction.user.id != self.draft.owner_id:
                raise UpdatePostError("✕ This update composer belongs to someone else.")
            await _admin_member(interaction.guild, interaction.user.id)
            if self.draft.channel_id is None:
                raise UpdatePostError("✕ Choose a destination channel first.")
            _get_destination(interaction.guild, interaction.user, self.draft.channel_id)
            await interaction.response.send_modal(UpdatePostModal(self.draft))
        except UpdatePostError as exc:
            await _respond_error(interaction, str(exc))


class UpdatePostService:
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def start(self, *, guild: discord.Guild | None, user: discord.abc.User,
                    send_prefix=None, interaction: discord.Interaction | None = None) -> None:
        try:
            if guild is None:
                raise UpdatePostError("✕ This command can only be used in the configured server.")
            await _admin_member(guild, user.id)
            draft = UpdatePostDraft(owner_id=user.id, guild_id=guild.id)
            view = UpdateStartView(draft)
            if interaction is not None:
                await interaction.response.send_message(
                    "## GT Bot Update Publisher\nChoose a channel, then fill in the release-notes template.\n"
                    "Release notes support Discord Markdown, including nested lists, code blocks, quotes and inline formatting.",
                    view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                await send_prefix.send(
                    "## GT Bot Update Publisher\nChoose a channel, then fill in the release-notes template.\n"
                    "Release notes support Discord Markdown, including nested lists, code blocks, quotes and inline formatting.",
                    view=view, allowed_mentions=discord.AllowedMentions.none(),
                )
        except UpdatePostError as exc:
            if interaction is not None:
                await _respond_error(interaction, str(exc))
            else:
                await send_prefix.send(str(exc), allowed_mentions=discord.AllowedMentions.none())


def register_commands(bot: commands.Bot) -> None:
    service = UpdatePostService(bot)
    settings = config.get_settings()
    guild_ref = discord.Object(id=settings.guild_id) if settings else None

    @bot.command(name="update", help="Open the administrator-only Components V2 update publisher.")
    @commands.guild_only()
    async def update_prefix(ctx: commands.Context, *, args: str = "") -> None:
        if args.strip():
            await ctx.send("✕ Use `!update` without arguments.", allowed_mentions=discord.AllowedMentions.none())
            return
        await service.start(guild=ctx.guild, user=ctx.author, send_prefix=ctx)

    if guild_ref is not None:
        @bot.tree.command(name="update", description="Create a formatted GT Bot release/update post.", guild=guild_ref)
        @discord.app_commands.guild_only()
        @discord.app_commands.default_permissions(administrator=True)
        async def update_slash(interaction: discord.Interaction) -> None:
            await service.start(guild=interaction.guild, user=interaction.user, interaction=interaction)
