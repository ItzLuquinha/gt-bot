"""Roblox client update monitor for Windows, macOS, Android, and iOS."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import logging

import aiohttp
import discord

import config
import roblox_updates_store as store
from roblox_update_sources import parse_android_build_record

LOG = logging.getLogger("gt_bot.roblox_updates")
ROBLOX_BANNER = Path(__file__).resolve().parent / "assets" / "gt_bot-roblox-banner-white.webp"
ROBLOX_BANNER_NAME = "gt_bot-roblox-banner-white.webp"
POLL_SECONDS = 90
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=20, connect=8)
USER_AGENT = "GT Bot-Roblox-Update-Tracker/5.8.0 (+Discord bot)"

PLATFORM_INFO = {
    "windows": {
        "label": "Windows",
        "emoji": "🪟",
        "url": "https://www.roblox.com/download",
    },
    "macos": {
        "label": "macOS",
        "emoji": "🍎",
        "url": "https://www.roblox.com/download",
    },
    "android": {
        "label": "Android",
        "emoji": "🤖",
        "url": "https://play.google.com/store/apps/details?id=com.roblox.client",
    },
    "ios": {
        "label": "iOS",
        "emoji": "📱",
        "url": "https://apps.apple.com/us/app/roblox/id431946152",
    },
}



async def _get_json(session: aiohttp.ClientSession, url: str, *, params=None) -> dict:
    async with session.get(url, params=params) as response:
        response.raise_for_status()
        payload = await response.json(content_type=None)
    if not isinstance(payload, dict):
        raise ValueError("Roblox/store endpoint returned a non-object response")
    return payload


async def fetch_platform_version(session: aiohttp.ClientSession, platform: str) -> dict:
    """Return a normalized version record using public version sources."""
    if platform in {"windows", "macos"}:
        binary_type = "WindowsPlayer" if platform == "windows" else "MacPlayer"
        url = f"https://clientsettings.roblox.com/v2/client-version/{binary_type}"
        payload = await _get_json(session, url)
        build = str(payload.get("clientVersionUpload") or "").strip()
        version = str(payload.get("version") or build).strip()
        key = build or version
        if not key or not version:
            raise ValueError(f"Roblox returned no usable {binary_type} version fields")
        details = f"Build: {build}" if build else ""
        return {"platform": platform, "version_key": key, "version_label": version,
                "details": details, "source_url": url}

    if platform == "ios":
        url = "https://itunes.apple.com/lookup"
        payload = await _get_json(session, url, params={"id": "431946152", "country": "us"})
        results = payload.get("results")
        if not isinstance(results, list) or not results or not isinstance(results[0], dict):
            raise ValueError("Apple App Store did not return the Roblox app listing")
        item = results[0]
        version = str(item.get("version") or "").strip()
        if not version:
            raise ValueError("Apple App Store response did not include the app version")
        release_date = str(item.get("currentVersionReleaseDate") or "").strip()
        details = f"Store release: {release_date}" if release_date else ""
        return {"platform": platform, "version_key": version, "version_label": version,
                "details": details, "source_url": str(item.get("trackViewUrl") or PLATFORM_INFO[platform]["url"])}

    if platform == "android":
        # Google Play no longer consistently exposes a usable version value
        # in its listing HTML. Use the public, versioned JSON API instead.
        # maintained by rbxoffsets.com, which tracks Roblox's Android builds.
        # Keep its opaque version identity separate from the display version.
        url = "https://www.rbxoffsets.com/api/v1/android/version"
        payload = await _get_json(session, url)
        record = parse_android_build_record(payload)
        return {"platform": platform, **record, "source_url": url}

    raise ValueError(f"Unsupported Roblox platform: {platform}")


class RobloxUpdateMonitor:
    def __init__(self, bot: discord.Client):
        self.bot = bot
        self._task: asyncio.Task | None = None
        self._poll_lock = asyncio.Lock()

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="gt_bot-roblox-update-monitor")
            LOG.info("Roblox update monitor started (poll interval: %ss).", POLL_SECONDS)

    async def _run(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("Roblox update polling cycle failed")
            try:
                await asyncio.sleep(POLL_SECONDS)
            except asyncio.CancelledError:
                raise

    async def poll_once(self) -> None:
        if self._poll_lock.locked():
            return
        async with self._poll_lock:
            settings = store.get_settings()
            if settings.channel_id is None or not settings.enabled_platforms:
                return
            headers = {"User-Agent": USER_AGENT, "Accept": "application/json,text/html;q=0.9,*/*;q=0.8"}
            async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT, headers=headers) as session:
                requests = {
                    platform: fetch_platform_version(session, platform)
                    for platform in sorted(settings.enabled_platforms)
                }
                results = await asyncio.gather(*requests.values(), return_exceptions=True)

            for platform, result in zip(requests, results):
                if isinstance(result, Exception):
                    try:
                        store.record_check(platform, success=False, error=str(result))
                    except Exception:
                        LOG.exception("Could not save Roblox %s check health", platform)
                    LOG.warning("Could not check Roblox %s version: %s", platform, result)
                    continue
                try:
                    event_id = store.observe_version(
                        platform, result["version_key"], result["version_label"], result.get("details", "")
                    )
                    store.record_check(platform, success=True, source_url=result.get("source_url", ""))
                    if event_id is None:
                        LOG.info("Roblox %s check successful; current version: %s",
                                 platform, result["version_label"])
                    else:
                        LOG.info("Roblox %s update detected: %s (event %s)",
                                 platform, result["version_label"], event_id)
                except Exception:
                    LOG.exception("Could not save Roblox %s version state", platform)

            await self._deliver_pending(settings.channel_id)

    async def _resolve_channel(self, channel_id: int):
        server = config.get_settings()
        if server is None:
            LOG.warning("Roblox update delivery is disabled until setup.py has a server configuration.")
            return None
        guild = self.bot.get_guild(server.guild_id)
        if guild is None:
            LOG.warning("Roblox update announcement guild %s is not cached yet.", server.guild_id)
            return None
        channel = guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                LOG.error("Cannot resolve Roblox update channel %s: %s", channel_id, exc)
                return None
        if getattr(getattr(channel, "guild", None), "id", None) != server.guild_id:
            LOG.error("Roblox update channel %s is not in the configured GT Bot server.", channel_id)
            return None
        if not callable(getattr(channel, "send", None)):
            LOG.error("Configured Roblox update channel %s cannot receive messages.", channel_id)
            return None
        return channel

    async def _deliver_pending(self, channel_id: int) -> None:
        events = store.pending_events()
        if not events:
            return
        channel = await self._resolve_channel(channel_id)
        if channel is None:
            return
        guild = getattr(channel, "guild", None)
        me = getattr(guild, "me", None) if guild else None
        permissions = channel.permissions_for(me) if me and callable(getattr(channel, "permissions_for", None)) else None
        can_send = permissions is None or getattr(permissions, "send_messages", False) or \
            getattr(permissions, "send_messages_in_threads", False)
        if not can_send:
            LOG.error("Bot lacks Send Messages permission in Roblox update channel %s.", channel_id)
            return

        for event in events:
            info = PLATFORM_INFO[event["platform"]]
            embed = discord.Embed(
                title="Roblox Update Detected",
                description=f"{info['emoji']} **Roblox for {info['label']}** has been updated.",
                colour=discord.Colour(0xFFFFFF),
                timestamp=datetime.now(timezone.utc),
                url=info["url"],
            )
            embed.add_field(name="New version", value=f"`{event['new_version']}`", inline=True)
            embed.add_field(name="Previous version", value=f"`{event['old_version']}`", inline=True)
            if event.get("details"):
                embed.add_field(name="Build information", value=str(event["details"])[:1024], inline=False)
            embed.set_footer(text="GT Bot • Roblox Update Tracker")
            can_attach = permissions is None or getattr(permissions, "attach_files", False)
            attach_banner = ROBLOX_BANNER.is_file() and can_attach
            if attach_banner:
                embed.set_thumbnail(url=f"attachment://{ROBLOX_BANNER_NAME}")
            try:
                if permissions is not None and not getattr(permissions, "embed_links", False):
                    message = (
                        f"{info['emoji']} **Roblox for {info['label']} has been updated!**\n"
                        f"New version: `{event['new_version']}` (previous: `{event['old_version']}`)\n"
                        f"{info['url']}"
                    )
                    await channel.send(message, allowed_mentions=discord.AllowedMentions.none())
                else:
                    send_options = {"embed": embed,
                                    "allowed_mentions": discord.AllowedMentions.none()}
                    if attach_banner:
                        send_options["file"] = discord.File(ROBLOX_BANNER, filename=ROBLOX_BANNER_NAME)
                    await channel.send(**send_options)
            except (discord.Forbidden, discord.HTTPException):
                LOG.exception("Could not publish Roblox %s update event %s", event["platform"], event["id"])
                break  # Keep this and later events pending; retry next polling cycle.
            else:
                store.mark_event_sent(event["id"])
                LOG.info("Published Roblox %s update announcement (event %s).", event["platform"], event["id"])


def register_listeners(bot: discord.Client) -> RobloxUpdateMonitor:
    monitor = RobloxUpdateMonitor(bot)

    async def on_ready() -> None:
        await monitor.start()

    bot.add_listener(on_ready, "on_ready")
    return monitor
