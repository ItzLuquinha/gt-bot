# Deploy GT Bot

This package is a fresh studio setup, not an in-place migration. See `README.md` for Discord application creation and configuration.

1. Extract the ZIP into a new folder. Create your own GitHub repository and push the contents, not the ZIP. The included `.gitignore` excludes secrets, databases and runtime music. Do not commit a token.
2. Configure the host to use Python 3.12 and `main.py`. Set `DISCORD_TOKEN` as a private environment variable. Set `GT_BOT_DATABASE_PATH` only if the host uses a custom persistent location. Docker requires a persistent `/data` volume.
3. Install pinned packages: `python3 -m pip install --disable-pip-version-check --no-cache-dir --prefix .local -r requirements.txt` (or `python -m pip install -r requirements.txt` locally).
4. Run `python setup.py` in the same project/environment. Use your GT Studios server IDs. Run `python preflight.py` and `python main.py`.
5. Grant staff slash visibility in Discord Integrations, check role hierarchy and channel permissions, and test in a private guild. Run `python slash_visibility_doctor.py` if commands are hidden. Run `python panel_doctor.py` for persistent ticket or verification issues.
6. After setup, keep the same database across restarts. Back it up outside the host. Never overwrite it with a blank file. On future deploys pull the new commit, preserve the database and environment, and restart.

The application name and avatar must be set in the Developer Portal. The code changes the server nickname when it can. The optional Download button is controlled by `GT_BOT_DOWNLOAD_URL`; leave empty to omit it. The RPG remains paused and God's Eyes remains disabled until explicitly enabled.
