# GT Bot Music

GT Bot Music accepts audio from two controlled sources:

1. **Approved library** — administrators add licensed, public-domain, or otherwise authorized audio files to `music/library/`. Members request tracks by their filename (without the extension) using `/play` or `!play`.
2. **Member upload** — a member can attach an audio file to `!play --confirm-rights` or use the `/play` attachment option with `confirm_rights: true`. This is an explicit confirmation that the member owns the recording or is permitted to share and play it.

Supported formats: MP3, WAV, OGG, OGA, OPUS, FLAC, M4A, and AAC. Direct file uploads are limited to 25 MB. GT Bot does not scrape streaming sites, download music from video pages, or accept arbitrary URLs.

## Commands

- `/play` and `!play` — browse the approved library, request a library track, or play a rights-confirmed audio attachment.
- `/skip` and `!skip` — skip the current track.
- `/pause` and `!pause` — pause playback.
- `/resume` and `!resume` — resume playback.
- `/queue` and `!queue` — show the current track and upcoming queue.
- `/nowplaying` and `!nowplaying` — show the current track.
- `/stop` and `!stop` — stop playback and clear queued tracks.
- `/leave` and `!leave` — disconnect GT Bot from voice.

Any member can use the commands, but playback controls only work while the member is in the same voice channel as GT Bot. The first `/play` request makes GT Bot join the requester's voice channel. GT Bot disconnects after three minutes with an empty queue, or after the voice channel stays empty for 20 seconds.

## Hosting

`requirements.txt` installs pinned `discord.py[voice]` (PyNaCl and DAVE support) and `imageio-ffmpeg==0.8.1` (a packaged FFmpeg executable). The FFmpeg package is intentionally pinned because its Linux wheel is large; do not add `-U` to the host startup install command. The bot role needs **Connect** and **Speak** in the target voice channel. Enable `Message Content Intent` in the Discord Developer Portal for prefix commands.

Only place audio in this library when GT Bot's server owner has permission to distribute and play it. The bot does not ship with music files.
