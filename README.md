# Meeting Bot Submission

Automated Selenium-based browser bot for joining Google Meet sessions (`meeting_bot.py`) with environment-backed configuration (`config/settings.py`).

## Project Structure

- `meeting_bot.py` — `MeetingBot` class for launching Edge/Chrome, signing in (optional), entering guest name, muting mic/camera, joining Google Meet, and tracking participants.
- `config/settings.py` — Shareable configuration defaults (`Config`, `BotConfig`). Automatically loads private values from `.env`.
- `.env.example` — Template for private environment variables (safe to commit).
- `.env` — Your local secrets (ignored by Git via `.gitignore`; do not commit).

## Prerequisites

- Python `>=3.14` (see `.python-version` and `pyproject.toml`)
- Microsoft Edge or Google Chrome installed
- [`uv`](https://docs.astral.sh/uv/) (recommended) or `pip`

## Setup

1. **Install dependencies**

   Using `uv`:
   ```powershell
   uv add selenium webdriver-manager python-dotenv
   ```

   *(Optional)* For Chrome bot-detection bypass:
   ```powershell
   uv add undetected-chromedriver
   ```

   *(Note: `python-dotenv` is optional — `config/settings.py` includes a built-in `.env` parser fallback if it is not installed.)*

2. **Create your `.env` file**

   Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```

   Fill in your private values in `.env`:
   ```env
   GROQ_API_KEY=your_groq_api_key_here

   # Optional Google account credentials (leave blank to join as a guest)
   GOOGLE_EMAIL=
   GOOGLE_PASSWORD=
   ```

3. **Optional settings**

   Defaults in `config/settings.py` can be overridden in `.env` or your shell environment if needed:
   - `BOT_NAME` (default: `Meeting Bot`) — display name when joining as a guest
   - `HEADLESS` (default: `false`) — set `true` to run without a visible browser window
   - `CHROME_PROFILE_DIR` (default: `.browser_profile`) — folder used to persist browser login sessions
   - `BROWSER` (default: `auto`) — `auto` (prefers Edge, then Chrome), `edge`, or `chrome`

## How to Run

### 1. Verify configuration & `.env` loading

```powershell
.venv\Scripts\python.exe -c "from config.settings import config; import meeting_bot; bot = meeting_bot.MeetingBot(); print('groq_key_loaded=', bool(bot.groq_api_key), 'bot_name=', config.bot.name)"
```

### 2. Join a Google Meet session

`meeting_bot.py` exposes the `MeetingBot` class (no CLI entrypoint is defined yet). After installing `selenium` and `webdriver-manager`, run it from Python:

```powershell
.venv\Scripts\python.exe -c "import time; from meeting_bot import MeetingBot; bot = MeetingBot(); bot.join('https://meet.google.com/xxx-yyyy-zzz'); input('Press Enter to leave...'); bot.leave()"
```

## Git Safety

- **Safe to push:** `meeting_bot.py`, `config/`, `.env.example`, `.gitignore`, `README.md`, `pyproject.toml`
- **Ignored / never push:** `.env` (API keys & credentials) and `.browser_profile/` (saved Google session cookies)
