"""GT Bot Components V2 announcement wizard, private preview, and guarded publishing.

Only !embed is a public command; composing uses buttons, a channel selector,
and a modal. Each announcement message is a Discord Components V2 container,
with the *uploaded original* GT Bot banner beside the title.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import logging

import discord
from discord.ext import commands

import config
import announcement_dropdown as dropdown
from announcement_content import (
    AnnouncementInputError,
    BANNER_FILENAME,
    BANNER_PATH,
    GT_BOT_ACCENT,
    clean_body,
    clean_image_url,
    clean_title,
    validate_attachment,
)
from moderation import Cooldowns, top_configured_role
from announcement_mentions import (prepare_announcement_mentions, check_role_ping_permissions)

LOG = logging.getLogger("gt_bot.announcements")


class AnnouncementError(Exception):
    pass


@dataclass
class Draft:
    owner_id: int
    guild_id: int
    image_bytes: bytes | None = None
    image_extension: str | None = None
    channel_id: int | None = None
    title: str = ""
    body: str = ""
    image_url: str | None = None
    revision: int = 0
    publishing: bool = False
    published: bool = False
    canceled: bool = False
    menu_options: list | None = None
    menu_id: int | None = None

    @property
    def image_filename(self) -> str | None:
        return f"gt_bot-extra.{self.image_extension}" if self.image_bytes and self.image_extension else None


def can_compose(member: discord.Member, roles: dict[int, config.StaffRole]) -> bool:
    """Administrator or highest configured staff role with Embed enabled."""
    if member.guild_permissions.administrator:
        return True
    policy = top_configured_role(member, roles)
    return policy is not None and policy.can_embed


async def current_author(interaction: discord.Interaction, draft: Draft) -> discord.Member:
    if interaction.user.id != draft.owner_id:
        raise AnnouncementError("✕ This composer belongs to someone else.")
    if draft.canceled or draft.published:
        raise AnnouncementError("✕ This draft is closed.")
    guild = interaction.guild
    settings = config.get_settings()
    if not settings:
        raise AnnouncementError("✕ Server not configured.")
    if guild is None or guild.id != draft.guild_id or guild.id != settings.guild_id:
        raise AnnouncementError("✕ Unauthorized server.")
    try:
        member = await guild.fetch_member(draft.owner_id)
    except discord.NotFound:
        raise AnnouncementError("✕ Member not found.") from None
    if not can_compose(member, config.get_staff_roles()):
        raise AnnouncementError("✕ Insufficient permissions.")
    return member


def destination(guild: discord.Guild, actor: discord.Member, channel_id: int | None) -> discord.TextChannel:
    """Fail closed on guild mismatch, unavailable channel or missing permissions."""
    channel = guild.get_channel(channel_id) if channel_id else None
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
        raise AnnouncementError("✕ Choose a valid text channel.")
    permissions = channel.permissions_for(actor)
    if not permissions.view_channel or not permissions.send_messages:
        raise AnnouncementError("✕ You cannot post in that channel.")
    bot_member = guild.me
    if bot_member is None:
        raise AnnouncementError("✕ GT Bot is unavailable in that channel.")
    bot_permissions = channel.permissions_for(bot_member)
    if not (bot_permissions.view_channel and bot_permissions.send_messages and bot_permissions.attach_files):
        raise AnnouncementError("✕ GT Bot lacks channel permissions.")
    return channel


def upload_files(draft: Draft) -> list[discord.File]:
    """Create a fresh file instance for every preview/send, never reuse a consumed one."""
    result = [discord.File(BANNER_PATH, filename=BANNER_FILENAME)]
    if draft.image_filename and draft.image_url is None:
        result.append(discord.File(io.BytesIO(draft.image_bytes), filename=draft.image_filename))
    return result


def announcement_container(draft: Draft) -> discord.ui.Container:
    # Brand thumbnail stays beside the heading; optional content images remain full-width.
    heading = discord.ui.Section(
        discord.ui.TextDisplay(f"## {discord.utils.escape_markdown(draft.title)}"),
        accessory=discord.ui.Thumbnail(f"attachment://{BANNER_FILENAME}", description="GT Bot logo"),
    )
    content = discord.ui.TextDisplay(draft.body)
    pieces: list[discord.ui.Item] = [heading, content]
    extra_url = draft.image_url or (f"attachment://{draft.image_filename}" if draft.image_filename else None)
    if extra_url:
        pieces.append(discord.ui.MediaGallery(discord.MediaGalleryItem(extra_url, description="Announcement image")))
    pieces.extend([
        discord.ui.Separator(visible=False),
        discord.ui.TextDisplay("-# GT Bot • Official announcement"),
    ])
    return discord.ui.Container(*pieces, accent_colour=GT_BOT_ACCENT)


class AnnouncementLayout(discord.ui.LayoutView):
    """Non-interactive final message. No pending buttons or external resources."""

    def __init__(self, draft: Draft) -> None:
        super().__init__(timeout=None)
        self.add_item(announcement_container(draft))
        if draft.menu_options:
            self.add_item(discord.ui.ActionRow(dropdown.Menu(draft.menu_options,draft.menu_id)))


async def ephemeral_error(interaction: discord.Interaction, message: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())
    else:
        await interaction.response.send_message(message, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())


class ComposeModal(discord.ui.Modal, title="GT Bot · Create announcement"):
    announcement_title = discord.ui.TextInput(label="Title", placeholder="Server update", max_length=100)
    message = discord.ui.TextInput(label="Message", style=discord.TextStyle.paragraph,
                                   placeholder="Mention @username, @\"Role Name\", or <@ID>...", max_length=3000)
    image_link = discord.ui.TextInput(label="Optional image URL (HTTPS)", required=False,
                                      placeholder="https://example.com/image.png", max_length=2000)

    menu = discord.ui.TextInput(label="Dropdown options (optional)",style=discord.TextStyle.paragraph,required=False,placeholder="Rules | Read the rules here",max_length=4000)

    def __init__(self, draft: Draft) -> None:
        super().__init__(timeout=600)
        self.draft = draft
        self.menu.default = "\n".join(f"{a} | {b}" for a,b in (draft.menu_options or [])) or None
        self.announcement_title.default = draft.title or None
        self.message.default = draft.body or None
        self.image_link.default = draft.image_url or None

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            actor = await current_author(interaction, self.draft)
            destination(interaction.guild, actor, self.draft.channel_id)
            if self.draft.publishing:
                raise AnnouncementError("✕ Announcement is being published.")
            title = clean_title(self.announcement_title.value)
            title = prepare_announcement_mentions(title, interaction.guild).body
            body = clean_body(self.message.value)
            body = prepare_announcement_mentions(body, interaction.guild).body
            image_url = clean_image_url(self.image_link.value)
            self.draft.menu_options = dropdown.parse_options(self.menu.value)
            self.draft.title = title
            self.draft.body = body
            self.draft.image_url = image_url
            self.draft.revision += 1
            view = PreviewView(self.draft)
            await interaction.response.send_message(
                view=view, files=upload_files(self.draft), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (AnnouncementError, AnnouncementInputError, ValueError) as exc:
            await ephemeral_error(interaction, str(exc))
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Could not send announcement preview")
            await ephemeral_error(interaction, "✕ Could not display preview.")
        except Exception:
            LOG.exception("Unexpected announcement composition failure")
            await ephemeral_error(interaction, "✕ Composer failed.")


class PreviewView(discord.ui.LayoutView):
    def __init__(self, draft: Draft) -> None:
        super().__init__(timeout=600)
        self.draft = draft
        self.revision = draft.revision
        self.add_item(announcement_container(draft))
        if draft.menu_options:
            self.add_item(discord.ui.ActionRow(dropdown.Menu(draft.menu_options)))
        edit = discord.ui.Button(label="Edit", style=discord.ButtonStyle.secondary)
        publish = discord.ui.Button(label="Publish", style=discord.ButtonStyle.success)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.danger)
        edit.callback = self.edit
        publish.callback = self.publish
        cancel.callback = self.cancel
        self.add_item(discord.ui.ActionRow(edit, publish, cancel))

    async def check(self, interaction: discord.Interaction) -> discord.Member:
        actor = await current_author(interaction, self.draft)
        if self.revision != self.draft.revision:
            raise AnnouncementError("✕ Preview outdated. Use the latest preview.")
        if self.draft.publishing:
            raise AnnouncementError("✕ Announcement is being published.")
        return actor

    async def edit(self, interaction: discord.Interaction) -> None:
        try:
            await self.check(interaction)
            await interaction.response.send_modal(ComposeModal(self.draft))
        except AnnouncementError as exc:
            await ephemeral_error(interaction, str(exc))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            await ephemeral_error(interaction, "✕ Unable to edit draft.")

    async def cancel(self, interaction: discord.Interaction) -> None:
        try:
            await self.check(interaction)
            self.draft.canceled = True
            await ephemeral_error(interaction, "✓ Draft canceled.")
        except AnnouncementError as exc:
            await ephemeral_error(interaction, str(exc))

    async def publish(self, interaction: discord.Interaction) -> None:
        try:
            actor = await self.check(interaction)
            channel = destination(interaction.guild, actor, self.draft.channel_id)
        except AnnouncementError as exc:
            await ephemeral_error(interaction, str(exc))
            return
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            await ephemeral_error(interaction, "✕ Cannot verify channel permissions.")
            return
        except Exception:
            LOG.exception("Cannot validate announcement publication")
            await ephemeral_error(interaction, "✕ Could not publish announcement.")
            return

        # Set before the first await so two simultaneous presses cannot both send.
        self.draft.publishing = True
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            parsed_mentions = prepare_announcement_mentions(
                f"{self.draft.title}\n{self.draft.body}", interaction.guild)
            check_role_ping_permissions(parsed_mentions, interaction.guild, actor, channel)
            # An explicit allowlist lets intended Components V2 TextDisplay
            # mentions notify recipients, without allowing arbitrary mass pings.
            mentions = discord.AllowedMentions(
                everyone=False,
                users=[discord.Object(id=user_id) for user_id in parsed_mentions.user_ids],
                roles=[discord.Object(id=role_id) for role_id in parsed_mentions.role_ids],
                replied_user=False,
            )
            if self.draft.menu_options:
                self.draft.menu_id = dropdown.save(self.draft.guild_id,self.draft.menu_options)
            await channel.send(
                view=AnnouncementLayout(self.draft),
                files=upload_files(self.draft),
                allowed_mentions=mentions,
            )
            self.draft.published = True
        except AnnouncementInputError as exc:
            await ephemeral_error(interaction, str(exc))
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Discord rejected announcement publication")
            await ephemeral_error(interaction, "✕ Could not publish announcement.")
        except Exception:
            LOG.exception("Unexpected announcement publication failure")
            await ephemeral_error(interaction, "✕ Could not publish announcement.")
        else:
            # A failed confirmation must not make an already-posted message seem unsent.
            try:
                await interaction.followup.send(f"✓ Published in <#{channel.id}>.", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                LOG.warning("Announcement published, but confirmation could not be sent")
        finally:
            self.draft.publishing = False


class ChannelPicker(discord.ui.ChannelSelect):
    def __init__(self) -> None:
        super().__init__(channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                         placeholder="Select announcement channel", min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        wizard: WizardView = self.view
        try:
            actor = await current_author(interaction, wizard.draft)
            if wizard.draft.publishing:
                raise AnnouncementError("✕ Announcement is being published.")
            channel_id = int(self.values[0].id)
            channel = destination(interaction.guild, actor, channel_id)
            wizard.draft.channel_id = channel.id
            wizard.draft.revision += 1  # Invalidates old previews after switching channel.
            await interaction.response.edit_message(
                content=f"GT Bot · Channel: <#{channel.id}>\nSelect **Write announcement** to continue.",
                view=wizard,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except AnnouncementError as exc:
            await ephemeral_error(interaction, str(exc))
        except (discord.Forbidden, discord.HTTPException):
            await ephemeral_error(interaction, "✕ Cannot access channel.")


class WizardView(discord.ui.View):
    def __init__(self, draft: Draft) -> None:
        super().__init__(timeout=600)
        self.draft = draft
        self.add_item(ChannelPicker())

    @discord.ui.button(label="Write announcement", style=discord.ButtonStyle.primary)
    async def write(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            actor = await current_author(interaction, self.draft)
            destination(interaction.guild, actor, self.draft.channel_id)
            if self.draft.publishing:
                raise AnnouncementError("✕ Announcement is being published.")
            await interaction.response.send_modal(ComposeModal(self.draft))
        except AnnouncementError as exc:
            await ephemeral_error(interaction, str(exc))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            await ephemeral_error(interaction, "✕ Cannot open composer.")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await current_author(interaction, self.draft)
            self.draft.canceled = True
            await ephemeral_error(interaction, "✓ Draft canceled.")
        except AnnouncementError as exc:
            await ephemeral_error(interaction, str(exc))


class StartView(discord.ui.View):
    def __init__(self, draft: Draft) -> None:
        super().__init__(timeout=300)
        self.draft = draft

    @discord.ui.button(label="Create announcement", style=discord.ButtonStyle.primary)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await current_author(interaction, self.draft)
            if self.draft.publishing:
                raise AnnouncementError("✕ Announcement is being published.")
            await interaction.response.send_message(
                "GT Bot · Select a channel, then write your announcement.",
                view=WizardView(self.draft), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            try: await interaction.message.delete()
            except (discord.Forbidden,discord.HTTPException): pass
        except AnnouncementError as exc:
            await ephemeral_error(interaction, str(exc))
        except (discord.Forbidden, discord.HTTPException):
            await ephemeral_error(interaction, "✕ Could not open composer.")


class AnnouncementService:
    def __init__(self) -> None:
        self.cooldowns = Cooldowns()

    async def execute(self, ctx: commands.Context, arguments: str = "") -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("✕ Server-only command.", allowed_mentions=discord.AllowedMentions.none())
            return
        if not self.cooldowns.take(ctx.guild.id, ctx.author.id, "embed"):
            await ctx.send("✕ Command cooldown: 3s.", allowed_mentions=discord.AllowedMentions.none())
            return
        try:
            if arguments.strip():
                raise AnnouncementError("✕ Use !embed without arguments.")
            settings = config.get_settings()
            if not settings:
                raise AnnouncementError("✕ Server not configured.")
            if settings.guild_id != ctx.guild.id:
                raise AnnouncementError("✕ Unauthorized server.")
            if not can_compose(ctx.author, config.get_staff_roles()):
                raise AnnouncementError("✕ Insufficient permissions.")
            if len(ctx.message.attachments) > 1:
                raise AnnouncementError("✕ Attach only one optional image.")
            draft = Draft(owner_id=ctx.author.id, guild_id=ctx.guild.id)
            if ctx.message.attachments:
                attachment = ctx.message.attachments[0]
                draft.image_extension = validate_attachment(
                    attachment.filename, attachment.content_type, attachment.size,
                )
                draft.image_bytes = await attachment.read()
                if len(draft.image_bytes) > 7 * 1024 * 1024:
                    raise AnnouncementError("✕ Image must be under 7 MB.")
            if getattr(ctx, 'interaction', None):
                await ctx.send("GT Bot · Select a channel, then write your announcement.", view=WizardView(draft),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            else:
                try: await ctx.message.delete()
                except (discord.Forbidden,discord.HTTPException): pass
                await ctx.send(f"<@{ctx.author.id}> · Open your private composer.", view=StartView(draft),delete_after=60,allowed_mentions=discord.AllowedMentions.none())
        except (AnnouncementError, AnnouncementInputError, ValueError) as exc:
            await ctx.send(str(exc), allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Cannot open announcement composer")
        except Exception:
            LOG.exception("Unexpected announcement command failure")
            await ctx.send("✕ Composer failed.", allowed_mentions=discord.AllowedMentions.none())


def register_commands(bot: commands.Bot) -> None:
    service = AnnouncementService()
    dropdown.restore(bot)

    @bot.command(name="embed")
    async def embed(ctx: commands.Context, *, args: str = "") -> None:
        await service.execute(ctx, args)

    return service
