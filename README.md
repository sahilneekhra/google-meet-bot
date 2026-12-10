# Google Meet Bot

End-to-end Google Meet bot (`meeting_bot.py`) with Windows WASAPI loopback audio recording (`audio_recorder.py`), Groq Whisper transcription & LLM summarization (`transcriber.py`), and a unified CLI (`main.py`).

## Project Structure

- `main.py` — CLI entrypoint (`setup-login`, `join`, `transcribe`).
- `meeting_bot.py` — `MeetingBot` Selenium automation for Edge/Chrome (login, lobby, waiting room, participant tracking).
- `audio_recorder.py` — Windows WASAPI loopback audio capture (`AudioRecorder`) and WAV chunking (`split_wav_if_needed`).
- `transcriber.py` — Groq Whisper transcription (`transcribe_audio`) and Markdown meeting summary (`summarize_transcript`).
- `config/settings.py` — Shareable defaults (`Config`, `BotConfig`, `GroqConfig`, `OutputConfig`); loads secrets from `.env`.
- `.env.example` — Template for private environment variables (safe to commit).
- `.env` — Your local secrets (ignored by Git via `.gitignore`; do not commit).

## Prerequisites 

- Windows 10/11 (WASAPI loopback audio capture) **or** Docker (Linux container with PulseAudio + Chrome + Xvfb)
- Python `>=3.14` (see `.python-version` and `pyproject.toml`)
- Microsoft Edge or Google Chrome installed (for local runs without Docker)
- [`uv`](https://docs.astral.sh/uv/) (recommended)

## Setup

1. **Sync dependencies**

   ```powershell
   uv sync
   ```

2. **Create your `.env` file**

   ```powershell
   Copy-Item .env.example .env
   ```

   Add your Groq API key in `.env`:
   ```env
   GROQ_API_KEY=your_groq_api_key_here

   # Optional Google account credentials (leave blank to use setup-login or guest mode)
   GOOGLE_EMAIL=
   GOOGLE_PASSWORD=
   ```

3. **Sign in to Google once (recommended)**

   To avoid Google Meet rejecting anonymous guest joins, sign in once inside the bot's persistent browser profile:
   ```powershell
   uv run main.py setup-login
   ```
   Sign in inside the opened browser window, then press `Enter` in the terminal.

4. **Optional environment overrides**

   - `BOT_NAME` (default: `Meeting Bot`) — display name if joining as a guest
   - `HEADLESS` (default: `false`) — `true` to hide the browser window
   - `BROWSER` (default: `auto`) — `auto` (prefers Edge, then Chrome), `edge`, or `chrome`
   - `ALONE_TIMEOUT_SECONDS` (default: `20.0`) — seconds to wait before leaving automatically once the bot is alone in the meeting (`0` disables auto-leave)
   - `GROQ_WHISPER_MODEL` (default: `whisper-large-v3-turbo`)
   - `GROQ_SUMMARY_MODEL` (default: `qwen/qwen3.8-27b`)
   - `GROQ_LANGUAGE` (default: empty = auto-detect)
   - `OUTPUT_DIR` (default: `output`)

## How to Run

### Join a Google Meet call, record, and generate transcript + summary

```powershell
uv run main.py join https://meet.google.com/kmo-ttwz-zab
```

Optional CLI flag to override the alone-in-meeting auto-leave timer per run:
```powershell
uv run main.py join https://meet.google.com/xxx-yyyy-zzz --alone-timeout 15
```

- Recording starts automatically once the bot is in the call.
- When the meeting ends, everyone else leaves for `ALONE_TIMEOUT_SECONDS`, or you press `Ctrl+C`, the bot leaves, stops recording, transcribes the audio with Groq Whisper, and generates a summary in `output/<timestamp>_<meeting-code>/`:
  - `audio.wav`
  - `transcript.txt`
  - `transcript.json`
  - `summary.md`

### Transcribe an existing WAV file

```powershell
uv run main.py transcribe path\to\audio.wav
```

## Running with Docker

Docker packages Python, `uv`, Google Chrome, PulseAudio (`meet_sink.monitor`), and `Xvfb` (virtual display with `HEADLESS=false` for better Google Meet compatibility) so it runs identically on any Linux server or Docker Desktop.

Two folders are mounted as volumes so your data persists outside the container:
- `./.browser_profile:/app/.browser_profile` — keeps your Google Chrome login session
- `./output:/app/output` — saves `audio.wav`, `transcript.txt`, `transcript.json`, and `summary.md`

### 1. Build the image

```powershell
docker compose build
```

### 2. Sign in to Google once (via VNC)

`setup-login` starts a VNC server on `localhost:5900` inside the container:
```powershell
docker compose run --rm --service-ports meet-bot setup-login
```
Connect with any VNC viewer to `localhost:5900`, sign into your Google account in Chrome, then press `Enter` in the terminal to save `.browser_profile/chrome_profile`.

### 3. Join a live Google Meet call in Docker

```powershell
docker compose run --rm meet-bot join https://meet.google.com/xxx-yyyy-zzz
```

### 4. Transcribe an existing WAV file in Docker

```powershell
docker compose run --rm meet-bot transcribe /app/output/audio.wav
```

## How to Test

### 1. Run automated unit tests

```powershell
uv run python -m unittest discover -s tests -v
```

### 2. Smoke test (imports, `.env`, and audio loopback device)

```powershell
uv run python -c "import meeting_bot, audio_recorder, transcriber; bot = meeting_bot.MeetingBot(); print('SELENIUM=', meeting_bot.SELENIUM_CORE_AVAILABLE, 'PYAUDIO=', audio_recorder.PYAUDIO_AVAILABLE, 'GROQ_SET=', bool(bot.groq_api_key))"
```

### 3. Browser launch test (no meeting needed)

```powershell
uv run python -c "from meeting_bot import MeetingBot; bot = MeetingBot(); bot._launch_browser(); print('browser=', bot._browser_used); bot.leave()"
```

### 4. Live end-to-end Google Meet test

1. Start an instant meeting at `https://meet.google.com/new` in your regular browser (and make sure audio/speech plays so WASAPI loopback captures non-silent audio).
2. Run:
   ```powershell
   uv run main.py join https://meet.google.com/xxx-yyyy-zzz
   ```
3. Admit the bot if prompted, speak in the call, then press `Ctrl+C` (or end the call) and check `output/` for `audio.wav`, `transcript.txt`, `transcript.json`, and `summary.md`.

### 5. Git safety check

```powershell
git status --ignored
```

Verify `.env`, `.browser_profile/`, and `output/` appear under `Ignored files`.
