"""
CLI entrypoint for the Google Meet bot, audio capture, and Groq transcription pipeline.

Usage:
    python main.py setup-login
    python main.py join https://meet.google.com/xxx-yyyy-zzz
    python main.py transcribe path/to/audio.wav
"""

import argparse
from datetime import datetime
import logging
import os
from pathlib import Path
import re
import sys
import time
from typing import Optional

from meeting.audio_recorder import AudioRecorder, AudioRecorderError
from meeting.bot import MeetingBot, MeetingBotError
from meeting.transcriber import (
    TranscriptionError,
    save_meeting_outputs,
    summarize_transcript,
    transcribe_audio,
)
from shared.config import config

log = logging.getLogger("meeting_bot.cli")


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        force=True,
    )


def _meeting_slug(meeting_url: str) -> str:
    match = re.search(r"meet\.google\.com/([a-z0-9-]+)", meeting_url, re.IGNORECASE)
    return match.group(1) if match else "meeting"


def _create_session_dir(base_dir: str | Path, label: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    session_dir = Path(base_dir) / f"{stamp}_{label}"
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


def _run_transcribe_and_save(
    wav_path: Path,
    output_dir: Path,
    participant_names: Optional[list[str]] = None,
    generate_summary: bool = True,
) -> int:
    try:
        transcription = transcribe_audio(
            wav_path,
            participant_names=participant_names,
        )
    except TranscriptionError as exc:
        log.error(f"Transcription failed: {exc}")
        return 1

    summary = ""
    if generate_summary and transcription.get("text"):
        try:
            summary = summarize_transcript(
                transcription["formatted_text"] or transcription["text"],
                participant_names=participant_names,
            )
        except Exception as exc:
            log.warning(f"Summary generation failed (transcript still saved): {exc}")

    saved = save_meeting_outputs(output_dir, transcription, summary=summary)
    print("\nSaved outputs:")
    if wav_path.exists():
        print(f"  Audio     : {wav_path}")
    for key, path in saved.items():
        print(f"  {key:10s}: {path}")

    if not transcription.get("text"):
        print("\nNote: Transcript is empty (no spoken audio was captured).")
    elif summary:
        print(f"\n--- Summary ---\n{summary}\n")
    return 0


def cmd_setup_login(args: argparse.Namespace) -> int:
    if args.browser:
        os.environ["BROWSER"] = args.browser
    bot = MeetingBot()
    bot.setup_login()
    return 0


def _wait_until_meeting_ends(
    bot: MeetingBot,
    poll_interval: float,
    alone_timeout: float,
) -> None:
    """Poll until the meeting ends or the bot stays alone for `alone_timeout` seconds."""
    alone_since: Optional[float] = None
    last_count: Optional[int] = None
    while bot.is_in_meeting():
        get_count = getattr(bot, "get_participant_count", None)
        if callable(get_count):
            count = get_count()
            if count != last_count:
                log.info(f"Detected participant count: {count}")
                last_count = count

        if alone_timeout > 0:
            if bot.is_alone_in_meeting():
                now = time.monotonic()
                if alone_since is None:
                    alone_since = now
                    log.info(
                        f"Bot is alone in the meeting — auto-leaving in {alone_timeout:.0f}s "
                        "if nobody joins…"
                    )
                elif now - alone_since >= alone_timeout:
                    log.info(
                        f"Bot has been alone for {alone_timeout:.0f}s — leaving meeting automatically."
                    )
                    return
            else:
                if alone_since is not None:
                    log.info("Another participant is present — cancelling auto-leave timer.")
                alone_since = None
        time.sleep(poll_interval)
    log.info("Meeting ended or bot was removed.")


def cmd_join(args: argparse.Namespace) -> int:
    if args.name:
        config.bot.name = args.name
    if args.headless:
        config.bot.headless = True
    if args.browser:
        os.environ["BROWSER"] = args.browser

    alone_timeout = (
        args.alone_timeout
        if args.alone_timeout is not None
        else config.bot.alone_timeout_seconds
    )

    if not args.no_audio and not config.groq.api_key:
        log.warning(
            "GROQ_API_KEY is not set in .env — audio will still be recorded, "
            "but Groq transcription will be skipped unless GROQ_API_KEY is set."
        )

    session_dir = _create_session_dir(
        args.output_dir or config.output.dir,
        _meeting_slug(args.meeting_url),
    )
    audio_path = session_dir / "audio.wav"
    bot = MeetingBot()
    recorder: Optional[AudioRecorder] = None

    try:
        bot.join(args.meeting_url)

        if not args.no_audio:
            try:
                recorder = AudioRecorder(audio_path)
                recorder.start()
            except AudioRecorderError as exc:
                log.error(f"Audio capture unavailable: {exc}")
                recorder = None

        print("\nBot is in the meeting. Press Ctrl+C to leave and generate transcript.\n")
        _wait_until_meeting_ends(bot, args.poll_interval, alone_timeout)

    except KeyboardInterrupt:
        log.info("Interrupted by user — leaving meeting and finalizing recording…")
    except MeetingBotError as exc:
        log.error(f"Bot error: {exc}")
        return 1
    finally:
        participants = bot.get_participant_names()
        recording_result = None
        if recorder is not None:
            try:
                recording_result = recorder.stop()
            except Exception as exc:
                log.warning(f"Error stopping audio recorder: {exc}")
        bot.leave()

    if args.no_audio or recording_result is None or not audio_path.exists():
        log.info("No audio file recorded; skipping transcription.")
        return 0

    if not config.groq.api_key:
        print(f"\nAudio saved to {audio_path} (set GROQ_API_KEY in .env to transcribe).")
        return 0

    return _run_transcribe_and_save(
        wav_path=audio_path,
        output_dir=session_dir,
        participant_names=participants,
        generate_summary=not args.no_summary,
    )


def cmd_transcribe(args: argparse.Namespace) -> int:
    wav_path = Path(args.wav_path)
    out_dir = (
        Path(args.output_dir)
        if args.output_dir
        else _create_session_dir(config.output.dir, wav_path.stem)
    )
    return _run_transcribe_and_save(
        wav_path=wav_path,
        output_dir=out_dir,
        generate_summary=not args.no_summary,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Google Meet bot with WASAPI audio capture and Groq transcription."
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    login_p = sub.add_parser(
        "setup-login",
        help="Open the bot browser profile to sign into Google once.",
    )
    login_p.add_argument("--browser", choices=["auto", "edge", "chrome"], default=None)
    login_p.set_defaults(func=cmd_setup_login)

    join_p = sub.add_parser(
        "join",
        help="Join a Google Meet URL, record audio until call ends, and transcribe via Groq.",
    )
    join_p.add_argument("meeting_url", help="Google Meet URL (e.g. https://meet.google.com/xxx-yyyy-zzz)")
    join_p.add_argument("--name", default=None, help="Override guest display name (BOT_NAME)")
    join_p.add_argument("--headless", action="store_true", help="Run browser headless")
    join_p.add_argument("--browser", choices=["auto", "edge", "chrome"], default=None)
    join_p.add_argument("--output-dir", default=None, help="Directory for output session folder")
    join_p.add_argument("--no-audio", action="store_true", help="Join without recording audio")
    join_p.add_argument("--no-summary", action="store_true", help="Skip Groq LLM summary")
    join_p.add_argument(
        "--poll-interval",
        type=float,
        default=3.0,
        help="Seconds between in-meeting checks (default: 3.0)",
    )
    join_p.add_argument(
        "--alone-timeout",
        type=float,
        default=None,
        help=(
            "Seconds to wait before auto-leaving when alone in the meeting "
            "(0 disables; default from ALONE_TIMEOUT_SECONDS, 20.0s)"
        ),
    )
    join_p.set_defaults(func=cmd_join)

    tr_p = sub.add_parser(
        "transcribe",
        help="Transcribe and summarize an existing WAV file using Groq.",
    )
    tr_p.add_argument("wav_path", help="Path to a .wav audio file")
    tr_p.add_argument("--output-dir", default=None, help="Directory for transcript and summary")
    tr_p.add_argument("--no-summary", action="store_true", help="Skip Groq LLM summary")
    tr_p.set_defaults(func=cmd_transcribe)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(verbose=args.verbose)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
