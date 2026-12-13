# Mambo
A discord bot for fun. Hachimi Mambo.

# Invite Mambo to your server
Invite [link](https://discord.com/oauth2/authorize?client_id=1462368773104210116&permissions=8&integration_type=0&scope=applications.commands+bot)

# Features
 - [ ] Find food for user
 - [x] Have a big clock ring every hour
 - [x] Slowly purge old messages that Discord's bulk delete rejects

## Big Clock command
Use slash command `/setbigclock` to configure hourly ring in your current voice channel.

- Usage: `/setbigclock enable:true` or `/setbigclock enable:false`
- Scope: server only (DM usage is rejected)
- Requirement: caller must be connected to a voice channel
- Behavior: stores guild-specific scheduler config in memory and the hourly scheduler uses this state

## Purge commands
Discord only supports bulk deleting messages up to 14 days old. The `purge`
commands delete messages one-by-one instead, spacing out requests to stay under
the per-channel rate limit. Both commands require the **Manage Messages**
permission and ask for confirmation before deleting anything.

- Delete a time range in the current channel:
  `/purge range start:2024-01-01T00:00:00 end:2024-02-01T00:00:00 delay:1`
  - `start`/`end` are ISO 8601. Naive timestamps are treated as UTC, and
    `end` is exclusive.
  - `delay` (seconds, default `1`) is the pause between each delete.
- Delete specific messages by link:
  `/purge links links:"https://discord.com/channels/<server>/<channel>/<message>"`
  - Multiple links can be separated by spaces or newlines.
  - Links must belong to the current server.

Deletion is permanent and cannot be undone. Progress is reported as the bot
works through the messages.

# Prerequisite & Limitations:
> [!IMPORTANT]
> Initial steps require to setup before getting started
> - Currently tested on `Linux`/`WSL` setup only. Welcome to contribute support for Windows/macOS
> - Ensure `Docker` is installed. Checkout [here](https://docs.docker.com/desktop/setup/install/windows-install/)
> - Install Python3, (Optional) install `venv` with pip for package management
> - Install Python packages running:
>   ```bash
>   pip install -r requirements.txt
>   ```
> - Install FFmpeg for audio input
>   ```bash
>   sudo apt install ffmpeg
>   ```

# Quick start
Launch the discord bot locally.
- Sign up **discord developer portal** [here](https://discord.com/developers/home)
- Create a new bot/app
- Invite to your server
    - Go to `Applications` > `Overview` > `OAuth2` > `OAuth2 URL Generator`
    - Tick `application.commands`, `bot`,
    - Copy the `Generated URL` paste it in your browser
- Generate your bot's `DISCORD_TOKEN`
    - Go to `Bot` > `Token`
    - Press `Reset Token` and save it to replace into the repo's `.env`

## Setup
Clone the repo
```bash
git clone https://github.com/sushii2001/mambo.git
```

Make a copy of `.env.example` to `.env`. Fill in the values accordingly.
```
DISCORD_TOKEN=PLACE_HOLDER  # Replace with generated token from discord developer portal
LOGGING_LEVEL=INFO
WEB_HOST=0.0.0.0
WEB_PORT=8080
```

## Building and Running locally
Run the following or check the avaliable commands in the `Makefile`.
```bash
make help
```

Building locally
```bash
make local
```

Docker build
```bash
make build
```

Docker clean up
```bash
make clean
```

Run tests
```bash
make test
```

## Build and test logic
- `make local` runs the app with module entrypoint (`python3 -m src`) to keep imports package-safe.
- Docker entrypoint follows the same module execution model (`python3 -m src`).
- `make test` runs the supported test suite under `tests/`.

## Testing notes
The current test suite includes coverage for:
- `/setbigclock` validation flow (DM rejection, voice-channel requirement)
- `/setbigclock` state updates for `enable=true` and `enable=false`
- scheduler task creation and restart behavior

# Contribution
Checkout the developer contribution guide in `CONTRIBUTE.md`