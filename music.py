"""GT Bot Music: same-voice-channel playback from an approved local library or confirmed uploads.

Music sources are intentionally limited to administrator-curated files in music/library
and audio files uploaded directly to Discord by a requester who confirms they have the
necessary rights to share and play them. No arbitrary URL scraping or third-party ripping.
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import importlib.util
import logging
from pathlib import Path
import shutil
import uuid

import discord
from discord import app_commands
from discord.ext import commands

LOG = logging.getLogger("gt_bot.music")
MUSIC_ROOT = Path(__file__).resolve().parent / "music"
LIBRARY_DIR = MUSIC_ROOT / "library"
UPLOAD_DIR = MUSIC_ROOT / "uploads"
SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac"}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_TEMP_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_QUEUE_SIZE = 50
IDLE_DISCONNECT_SECONDS = 180
ALONE_DISCONNECT_SECONDS = 20
VOLUME_FILTER = "-vn -af volume=0.45"


class MusicError(Exception):
    """Expected music-command failure suitable for showing to a member."""


@dataclass
class MusicTrack:
    path: Path
    title: str
    requester_id: int
    requester_name: str
    temporary: bool = False

    def cleanup(self) -> None:
        if self.temporary:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                LOG.warning("Could not remove temporary music upload %s", self.path, exc_info=True)


@dataclass
class GuildPlayer:
    guild_id: int
    voice: discord.VoiceClient
    text_channel: object
    queue: deque[MusicTrack] = field(default_factory=deque)
    current: MusicTrack | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    idle_task: asyncio.Task | None = None
    alone_task: asyncio.Task | None = None
    closing: bool = False


# Pure helpers are kept separate so the library matching rules can be tested offline.
def is_supported_audio(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_EXTENSIONS


def format_queue(current: MusicTrack | None, queued: list[MusicTrack], limit: int = 10) -> str:
    lines: list[str] = []
    if current is not None:
        lines.append(f"Now playing: **{discord.utils.escape_markdown(current.title)}**")
    if queued:
        lines.append("**Up next**")
        for index, track in enumerate(queued[:limit], start=1):
            lines.append(f"{index}. {discord.utils.escape_markdown(track.title)}")
        if len(queued) > limit:
            lines.append(f"And {len(queued) - limit} more track(s).")
    if not lines:
        return "The queue is empty."
    return "\n".join(lines)


class MusicService:
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self.upload_lock = asyncio.Lock()
        LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        # Temporary member uploads must not accumulate across bot restarts.
        for stale_upload in UPLOAD_DIR.iterdir():
            if stale_upload.is_file() and stale_upload.suffix.lower() in SUPPORTED_EXTENSIONS:
                try:
                    stale_upload.unlink(missing_ok=True)
                except OSError:
                    LOG.warning("Could not clear stale music upload %s", stale_upload, exc_info=True)
        try:
            import imageio_ffmpeg
            self.ffmpeg_executable = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            self.ffmpeg_executable = shutil.which("ffmpeg")

    def runtime_status(self) -> tuple[bool, str]:
        missing = []
        if importlib.util.find_spec("nacl") is None:
            missing.append("PyNaCl")
        if importlib.util.find_spec("davey") is None:
            missing.append("davey")
        if not self.ffmpeg_executable:
            missing.append("FFmpeg")
        if missing:
            return False, "Missing voice runtime: " + ", ".join(missing) + ". Reinstall requirements.txt and restart GT Bot."
        return True, "Voice runtime ready"

    def _library_files(self) -> list[Path]:
        return sorted(
            (path for path in LIBRARY_DIR.iterdir()
             if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS),
            key=lambda path: path.name.casefold(),
        )

    def library_listing(self) -> str:
        tracks = self._library_files()
        if not tracks:
            return (
                "The approved music library is empty. An administrator can add licensed or "
                "public-domain audio files to `music/library`, then members can request them by name."
            )
        shown = [f"{index}. {discord.utils.escape_markdown(path.stem)}" for index, path in enumerate(tracks[:25], 1)]
        if len(tracks) > 25:
            shown.append(f"And {len(tracks) - 25} more track(s).")
        return "**Available tracks**\n" + "\n".join(shown)

    def resolve_library_track(self, query: str, requester: discord.Member) -> MusicTrack:
        normalized = " ".join(query.strip().casefold().split())
        if not normalized:
            raise MusicError("Enter a track name, or use `/play` without a name to browse the approved library.")
        files = self._library_files()
        exact = [p for p in files if p.stem.casefold() == normalized or p.name.casefold() == normalized]
        matches = exact or [p for p in files if normalized in p.stem.casefold()]
        if not matches:
            raise MusicError("I couldn't find that track in the approved library. Use `/play` to see available tracks.")
        if len(matches) > 1:
            options = ", ".join(f"`{p.stem}`" for p in matches[:8])
            raise MusicError(f"That name matches multiple tracks. Be more specific: {options}")
        path = matches[0].resolve()
        if path.parent != LIBRARY_DIR.resolve():
            raise MusicError("That library path is not permitted.")
        return MusicTrack(path, path.stem, requester.id, requester.display_name)

    async def attachment_track(self, attachment: discord.Attachment, requester: discord.Member,
                               confirmed_rights: bool) -> MusicTrack:
        if not confirmed_rights:
            raise MusicError(
                "Before using an upload, confirm that you own it or have permission to share and play it. "
                "For `/play`, set `confirm_rights` to true; for `!play`, include `--confirm-rights`."
            )
        if not is_supported_audio(attachment.filename):
            raise MusicError("Unsupported audio file. Use MP3, WAV, OGG, OPUS, FLAC, M4A or AAC.")
        if attachment.size > MAX_UPLOAD_BYTES:
            raise MusicError("Audio uploads are limited to 25 MB.")
        try:
            data = await attachment.read()
        except (discord.HTTPException, OSError):
            raise MusicError("I couldn't download that attachment from Discord.") from None
        if not data or len(data) > MAX_UPLOAD_BYTES:
            raise MusicError("The uploaded audio is empty or exceeds the 25 MB limit.")
        path = UPLOAD_DIR / f"{uuid.uuid4().hex}{Path(attachment.filename).suffix.lower()}"
        try:
            async with self.upload_lock:
                used_bytes = sum(p.stat().st_size for p in UPLOAD_DIR.iterdir() if p.is_file())
                if used_bytes + len(data) > MAX_TEMP_UPLOAD_BYTES:
                    raise MusicError("The temporary music upload storage is full. Try again after queued uploads finish.")
                await asyncio.to_thread(path.write_bytes, data)
        except OSError:
            raise MusicError("I couldn't save that audio upload on the bot host.") from None
        title = Path(attachment.filename).stem[:100]
        return MusicTrack(path, title, requester.id, requester.display_name, temporary=True)

    @staticmethod
    def _member_voice_channel(member: discord.Member) -> discord.VoiceChannel:
        state = member.voice
        channel = state.channel if state else None
        if not isinstance(channel, discord.VoiceChannel):
            raise MusicError("Join a regular voice channel first. GT Bot will join you.")
        return channel

    async def _get_or_join_player(self, guild: discord.Guild, member: discord.Member,
                                  text_channel) -> GuildPlayer:
        ready, status = self.runtime_status()
        if not ready:
            raise MusicError(status)
        voice_channel = self._member_voice_channel(member)
        bot_member = guild.me
        if bot_member is None:
            raise MusicError("I couldn't verify my permissions in this server.")
        permissions = voice_channel.permissions_for(bot_member)
        if not (permissions.connect and permissions.speak):
            raise MusicError("GT Bot needs Connect and Speak permissions in your voice channel.")

        voice = guild.voice_client
        if voice is not None and voice.is_connected():
            if voice.channel.id != voice_channel.id:
                raise MusicError("GT Bot is already playing in another voice channel.")
        else:
            if voice is not None:
                try:
                    await voice.disconnect(force=True)
                except (discord.HTTPException, discord.ClientException):
                    LOG.debug("Could not clear stale voice client", exc_info=True)
            try:
                voice = await voice_channel.connect(timeout=20, reconnect=True, self_deaf=True)
            except (discord.Forbidden, discord.HTTPException, asyncio.TimeoutError, discord.ClientException, RuntimeError, OSError):
                LOG.exception("GT Bot could not join voice channel %s", voice_channel.id)
                raise MusicError("I couldn't join that voice channel. Check Connect and Speak permissions.") from None

        player = self.players.get(guild.id)
        if player is None or player.closing:
            player = GuildPlayer(guild.id, voice, text_channel)
            self.players[guild.id] = player
        else:
            player.voice = voice
            player.text_channel = text_channel
        if player.idle_task and not player.idle_task.done():
            player.idle_task.cancel()
            player.idle_task = None
        if player.alone_task and not player.alone_task.done():
            player.alone_task.cancel()
            player.alone_task = None
        return player

    async def _control_player(self, guild: discord.Guild, member: discord.Member) -> GuildPlayer:
        player = self.players.get(guild.id)
        voice = guild.voice_client
        if player is None or voice is None or not voice.is_connected():
            raise MusicError("GT Bot isn't connected to voice right now. Use `/play` to start music.")
        channel = self._member_voice_channel(member)
        if voice.channel.id != channel.id:
            raise MusicError("You must be in the same voice channel as GT Bot to control its music.")
        return player

    async def queue_track(self, guild: discord.Guild, member: discord.Member, text_channel,
                          track: MusicTrack) -> str:
        try:
            player = await self._get_or_join_player(guild, member, text_channel)
            async with player.lock:
                if len(player.queue) >= MAX_QUEUE_SIZE:
                    raise MusicError(f"The queue is full (maximum {MAX_QUEUE_SIZE} upcoming tracks).")
                player.queue.append(track)
                position = len(player.queue) + (1 if player.current else 0) + 1
                should_start = player.current is None and not player.voice.is_playing() and not player.voice.is_paused()
            if should_start:
                await self._start_next(player)
            return f"Queued **{discord.utils.escape_markdown(track.title)}** at position {position}."
        except Exception:
            track.cleanup()
            raise

    async def _start_next(self, player: GuildPlayer) -> None:
        track_to_announce: MusicTrack | None = None
        while True:
            async with player.lock:
                if player.closing or player.current is not None:
                    return
                if not player.voice.is_connected():
                    return
                if not player.queue:
                    self._schedule_idle_disconnect(player)
                    return
                track = player.queue.popleft()
                player.current = track
                try:
                    source = discord.FFmpegOpusAudio(
                        str(track.path), executable=self.ffmpeg_executable,
                        before_options="-nostdin", options=VOLUME_FILTER,
                    )
                    loop = asyncio.get_running_loop()
                    def after(error: Exception | None) -> None:
                        loop.call_soon_threadsafe(lambda: asyncio.create_task(self._on_track_end(player, track, error)))
                    player.voice.play(source, after=after)
                    track_to_announce = track
                    break
                except Exception:
                    LOG.exception("Could not start track %s", track.title)
                    player.current = None
                    track.cleanup()
            try:
                await player.text_channel.send(
                    f"Couldn't play that audio file: **{discord.utils.escape_markdown(track.title)}**. Skipping it.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.HTTPException, AttributeError):
                pass
        if track_to_announce is not None:
            try:
                await player.text_channel.send(
                    f"Now playing: **{discord.utils.escape_markdown(track_to_announce.title)}** · "
                    f"requested by <@{track_to_announce.requester_id}>",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.HTTPException, AttributeError):
                LOG.debug("Could not announce current track", exc_info=True)

    async def _on_track_end(self, player: GuildPlayer, track: MusicTrack, error: Exception | None) -> None:
        async with player.lock:
            if player.current is track:
                player.current = None
            track.cleanup()
            closing = player.closing
        if error:
            LOG.warning("Music playback ended with an audio error: %s", error)
            try:
                await player.text_channel.send(
                    "A track couldn't be played and was skipped. GT Bot will continue with the queue.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.HTTPException, AttributeError):
                pass
        if not closing:
            await self._start_next(player)

    def _schedule_idle_disconnect(self, player: GuildPlayer) -> None:
        if player.idle_task and not player.idle_task.done():
            return
        async def disconnect_when_idle() -> None:
            try:
                await asyncio.sleep(IDLE_DISCONNECT_SECONDS)
                async with player.lock:
                    if player.closing or player.current is not None or player.queue:
                        return
                    player.closing = True
                    voice = player.voice
                if voice.is_connected():
                    await voice.disconnect(force=True)
                self.players.pop(player.guild_id, None)
                LOG.info("Disconnected from voice after %s seconds without queued music", IDLE_DISCONNECT_SECONDS)
            except asyncio.CancelledError:
                raise
            except (discord.HTTPException, discord.ClientException):
                LOG.exception("Idle voice disconnect failed")
        player.idle_task = asyncio.create_task(disconnect_when_idle())

    async def enqueue_request(self, guild: discord.Guild, member: discord.Member, text_channel,
                              query: str | None, attachment: discord.Attachment | None,
                              confirmed_rights: bool) -> str:
        if attachment is not None and query and query.strip():
            raise MusicError("Choose a library track or attach an audio file, not both.")
        if attachment is not None:
            track = await self.attachment_track(attachment, member, confirmed_rights)
        else:
            track = self.resolve_library_track(query or "", member)
        return await self.queue_track(guild, member, text_channel, track)

    async def skip(self, guild: discord.Guild, member: discord.Member) -> str:
        player = await self._control_player(guild, member)
        if player.current is None or not player.voice.is_playing() and not player.voice.is_paused():
            raise MusicError("There isn't a track to skip.")
        player.voice.stop()
        return "Skipped the current track."

    async def pause(self, guild: discord.Guild, member: discord.Member) -> str:
        player = await self._control_player(guild, member)
        if not player.voice.is_playing():
            raise MusicError("Music isn't currently playing.")
        player.voice.pause()
        return "Playback paused."

    async def resume(self, guild: discord.Guild, member: discord.Member) -> str:
        player = await self._control_player(guild, member)
        if not player.voice.is_paused():
            raise MusicError("Playback isn't paused.")
        player.voice.resume()
        return "Playback resumed."

    async def get_queue(self, guild: discord.Guild, member: discord.Member) -> str:
        player = await self._control_player(guild, member)
        async with player.lock:
            current = player.current
            queued = list(player.queue)
        return format_queue(current, queued)

    async def now_playing(self, guild: discord.Guild, member: discord.Member) -> str:
        player = await self._control_player(guild, member)
        current = player.current
        if current is None:
            raise MusicError("Nothing is playing right now.")
        return f"Now playing: **{discord.utils.escape_markdown(current.title)}** · requested by <@{current.requester_id}>"

    async def stop(self, guild: discord.Guild, member: discord.Member) -> str:
        player = await self._control_player(guild, member)
        async with player.lock:
            queued = list(player.queue)
            player.queue.clear()
            for track in queued:
                track.cleanup()
            has_current = player.current is not None
        if has_current:
            player.voice.stop()
        else:
            self._schedule_idle_disconnect(player)
        return "Playback stopped and the queue cleared."

    async def leave(self, guild: discord.Guild, member: discord.Member) -> str:
        player = await self._control_player(guild, member)
        await self._disconnect_player(player)
        return "GT Bot left the voice channel."

    async def _disconnect_player(self, player: GuildPlayer) -> None:
        async with player.lock:
            player.closing = True
            if player.idle_task and not player.idle_task.done():
                player.idle_task.cancel()
            if player.alone_task and not player.alone_task.done():
                player.alone_task.cancel()
            queued = list(player.queue)
            player.queue.clear()
            for track in queued:
                track.cleanup()
            if player.current is not None:
                player.voice.stop()
            voice = player.voice
        try:
            if voice.is_connected():
                await voice.disconnect(force=True)
        except (discord.HTTPException, discord.ClientException):
            LOG.exception("Could not disconnect music voice client")
        self.players.pop(player.guild_id, None)

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState) -> None:
        if member.guild is None:
            return
        player = self.players.get(member.guild.id)
        if player is None:
            return
        if self.bot.user and member.id == self.bot.user.id:
            if after.channel is None:
                async with player.lock:
                    player.closing = True
                    for track in player.queue:
                        track.cleanup()
                    player.queue.clear()
                    if player.current:
                        try:
                            player.voice.stop()
                        except Exception:
                            LOG.debug("Could not stop audio after external voice disconnect", exc_info=True)
                        player.current.cleanup()
                        player.current = None
                self.players.pop(member.guild.id, None)
            return
        voice_channel = player.voice.channel if player.voice else None
        if voice_channel is None or before.channel is None or before.channel.id != voice_channel.id:
            return
        humans = [m for m in voice_channel.members if not m.bot]
        if humans:
            if player.alone_task and not player.alone_task.done():
                player.alone_task.cancel()
                player.alone_task = None
            return
        if player.alone_task and not player.alone_task.done():
            return
        async def disconnect_when_empty() -> None:
            try:
                await asyncio.sleep(ALONE_DISCONNECT_SECONDS)
                if player.voice.channel and not any(not m.bot for m in player.voice.channel.members):
                    await self._disconnect_player(player)
                    LOG.info("Disconnected from voice because the channel became empty")
            except asyncio.CancelledError:
                raise
        player.alone_task = asyncio.create_task(disconnect_when_empty())

    async def _send_result(self, target, message: str, *, ephemeral: bool = False) -> None:
        if isinstance(target, discord.Interaction):
            if target.response.is_done():
                await target.followup.send(message, ephemeral=ephemeral,
                    allowed_mentions=discord.AllowedMentions.none())
            else:
                await target.response.send_message(message, ephemeral=ephemeral,
                    allowed_mentions=discord.AllowedMentions.none())
        else:
            await target.send(message, allowed_mentions=discord.AllowedMentions.none())

    async def _run_action(self, target, action: str, *, query: str | None = None,
                          attachment: discord.Attachment | None = None, confirmed_rights: bool = False) -> None:
        guild = target.guild
        member = target.user if isinstance(target, discord.Interaction) else target.author
        channel = target.channel
        if guild is None or not isinstance(member, discord.Member):
            await self._send_result(target, "Music commands can only be used in a server.", ephemeral=True)
            return
        try:
            import config
            settings = config.get_settings()
            if settings is None or guild.id != settings.guild_id:
                raise MusicError("GT Bot Music is only enabled in the configured GT Bot server.")
            if action == "play":
                if attachment is None and ((query or "").strip().casefold() in {"list", "--list"} or not (query or "").strip()):
                    result = self.library_listing()
                else:
                    result = await self.enqueue_request(guild, member, channel, query, attachment, confirmed_rights)
            elif action == "skip":
                result = await self.skip(guild, member)
            elif action == "pause":
                result = await self.pause(guild, member)
            elif action == "resume":
                result = await self.resume(guild, member)
            elif action == "queue":
                result = await self.get_queue(guild, member)
            elif action == "nowplaying":
                result = await self.now_playing(guild, member)
            elif action == "stop":
                result = await self.stop(guild, member)
            elif action == "leave":
                result = await self.leave(guild, member)
            else:
                raise MusicError("Unknown music command.")
            await self._send_result(target, result)
        except MusicError as exc:
            await self._send_result(target, str(exc), ephemeral=isinstance(target, discord.Interaction))
        except (discord.Forbidden, discord.HTTPException):
            LOG.exception("Music command %s failed", action)
            await self._send_result(target, "GT Bot couldn't complete that music command. Check voice and channel permissions.",
                                    ephemeral=isinstance(target, discord.Interaction))

    async def _prefix_play(self, ctx: commands.Context, *, request: str = "") -> None:
        attachment = ctx.message.attachments[0] if ctx.message.attachments else None
        query = request.strip()
        confirmed = False
        if attachment is not None:
            if query.startswith("--confirm-rights"):
                confirmed = True
                query = query[len("--confirm-rights"):].strip()
            if not confirmed:
                await self._send_result(ctx, "Confirm that you have rights to share and play this upload by using `!play --confirm-rights` with the audio attached.")
                return
        await self._run_action(ctx, "play", query=query or None, attachment=attachment, confirmed_rights=confirmed)

    def register(self) -> None:
        ready, status = self.runtime_status()
        if ready:
            LOG.info("GT Bot Music registered; voice runtime ready; approved library: %s", LIBRARY_DIR)
        else:
            LOG.warning("GT Bot Music registered but voice playback is unavailable: %s", status)
        self.bot.add_listener(self.on_voice_state_update, "on_voice_state_update")

        @self.bot.command(name="play", help="Play a track from GT Bot's approved music library or a rights-confirmed audio upload.")
        @commands.guild_only()
        async def play_prefix(ctx: commands.Context, *, request: str = "") -> None:
            await self._prefix_play(ctx, request=request)

        prefix_actions = {
            "skip": "skip", "pause": "pause", "resume": "resume",
            "queue": "queue", "nowplaying": "nowplaying", "stop": "stop", "leave": "leave",
        }
        for command_name, action in prefix_actions.items():
            def make_prefix_handler(action_name: str):
                async def callback(ctx: commands.Context):
                    await self._run_action(ctx, action_name)
                callback.__name__ = f"{action_name}_prefix"
                return callback
            callback = make_prefix_handler(action)
            self.bot.command(name=command_name, help=f"GT Bot Music: {action}.")(commands.guild_only()(callback))

        settings_guild_id = None
        try:
            import config
            settings = config.get_settings()
            settings_guild_id = settings.guild_id if settings else None
        except Exception:
            LOG.exception("Could not read GT Bot settings while registering music commands")
        if settings_guild_id is None:
            LOG.warning("GT Bot Music slash commands were not registered because setup.py has not configured a guild.")
            return
        guild_ref = discord.Object(id=settings_guild_id)

        @self.bot.tree.command(name="play", description="Play an approved library track or a rights-confirmed audio upload.", guild=guild_ref)
        @app_commands.guild_only()
        @app_commands.describe(track="Track name in the approved music library", audio="Optional audio upload (25 MB max)",
                               confirm_rights="Confirm that you own or are licensed to share and play this upload")
        async def play_slash(interaction: discord.Interaction, track: str | None = None,
                             audio: discord.Attachment | None = None, confirm_rights: bool = False) -> None:
            await interaction.response.defer(thinking=True)
            await self._run_action(interaction, "play", query=track, attachment=audio, confirmed_rights=confirm_rights)

        @play_slash.autocomplete("track")
        async def play_autocomplete(interaction: discord.Interaction, current: str):
            options = self._library_files()
            current_folded = current.casefold().strip()
            matches = [p for p in options if not current_folded or current_folded in p.stem.casefold()]
            return [app_commands.Choice(name=p.stem[:100], value=p.stem[:100]) for p in matches[:25]]

        slash_actions = {
            "skip": ("Skip the currently playing track.", "skip"),
            "pause": ("Pause music playback.", "pause"),
            "resume": ("Resume music playback.", "resume"),
            "queue": ("Show the current music queue.", "queue"),
            "nowplaying": ("Show the currently playing track.", "nowplaying"),
            "stop": ("Stop playback and clear the queue.", "stop"),
            "leave": ("Disconnect GT Bot from voice.", "leave"),
        }
        for command_name, (description, action) in slash_actions.items():
            def make_slash_handler(action_name: str):
                async def slash_callback(interaction: discord.Interaction):
                    await interaction.response.defer(thinking=True)
                    await self._run_action(interaction, action_name)
                slash_callback.__name__ = f"{action_name}_slash"
                return slash_callback
            slash_callback = make_slash_handler(action)
            self.bot.tree.command(name=command_name, description=description, guild=guild_ref)(
                app_commands.guild_only()(slash_callback)
            )


def register_commands(bot: commands.Bot) -> MusicService:
    service = MusicService(bot)
    service.register()
    return service
