import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
import wave

import audio_recorder
from audio_recorder import AudioRecorder, AudioRecorderError, split_wav_if_needed
from config.settings import config
import main as cli_main
from meeting_bot import MeetingBot
from transcriber import (
    TranscriptionError,
    format_timestamp,
    save_meeting_outputs,
    summarize_transcript,
    transcribe_audio,
)


def _write_test_wav(path: Path, duration_sec: float = 1.0, rate: int = 8000, channels: int = 1) -> None:
    n_frames = int(duration_sec * rate)
    sample_bytes = b"\x01\x00" * channels * n_frames
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(sample_bytes)


class _FakeTranscriptions:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        idx = len(self.calls)
        return SimpleNamespace(
            text=f"chunk {idx} text",
            segments=[
                {"start": 0.0, "end": 0.5, "text": f"hello part {idx}"},
            ],
        )


class _FakeCompletions:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="## Overview\nTest summary.")
                )
            ]
        )


class _FakeGroqClient:
    def __init__(self):
        self.audio = SimpleNamespace(transcriptions=_FakeTranscriptions())
        self.chat = SimpleNamespace(completions=_FakeCompletions())


class PipelineTests(unittest.TestCase):
    def test_format_timestamp(self):
        self.assertEqual(format_timestamp(0), "00:00")
        self.assertEqual(format_timestamp(65), "01:05")
        self.assertEqual(format_timestamp(3661), "01:01:01")

    def test_split_wav_if_needed_splits_and_preserves_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "sample.wav"
            _write_test_wav(src, duration_sec=2.0, rate=8000, channels=1)  # ~32 KB PCM
            chunks = split_wav_if_needed(src, max_bytes=16000)
            self.assertGreater(len(chunks), 1)

            total_frames = 0
            for chunk in chunks:
                with wave.open(str(chunk), "rb") as wf:
                    total_frames += wf.getnframes()
            self.assertEqual(total_frames, 16000)

    def test_transcribe_audio_offsets_chunk_timestamps_and_cleans_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "meeting.wav"
            _write_test_wav(src, duration_sec=2.0, rate=8000, channels=1)
            fake_client = _FakeGroqClient()

            result = transcribe_audio(
                src,
                participant_names=["Alice", "Bob"],
                max_chunk_mb=0.015,
                client=fake_client,
            )
            self.assertGreater(len(fake_client.audio.transcriptions.calls), 1)
            self.assertGreater(result["segments"][1]["start"], 0.5)
            self.assertIn("Participants detected: Alice, Bob", result["formatted_text"])
            # Temporary chunk files should be deleted
            leftover = list(Path(tmp).glob("*_part*.wav"))
            self.assertEqual(leftover, [])

    def test_transcribe_audio_empty_wav_returns_empty_without_calling_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "empty.wav"
            _write_test_wav(src, duration_sec=0.0, rate=8000, channels=1)
            fake_client = _FakeGroqClient()

            result = transcribe_audio(src, client=fake_client)
            self.assertEqual(result["text"], "")
            self.assertEqual(fake_client.audio.transcriptions.calls, [])

    def test_transcribe_audio_missing_file_raises(self):
        with self.assertRaises(TranscriptionError):
            transcribe_audio("nonexistent_file_12345.wav", client=_FakeGroqClient())

    def test_summarize_and_save_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_client = _FakeGroqClient()
            summary = summarize_transcript(
                "[00:00 - 00:05] Hello team.",
                participant_names=["Alice"],
                client=fake_client,
            )
            self.assertIn("## Overview", summary)

            saved = save_meeting_outputs(
                tmp,
                {
                    "text": "Hello team.",
                    "formatted_text": "[00:00 - 00:05] Hello team.",
                    "segments": [{"start": 0.0, "end": 5.0, "text": "Hello team."}],
                },
                summary=summary,
            )
            self.assertTrue(saved["transcript_txt"].is_file())
            self.assertTrue(saved["transcript_json"].is_file())
            self.assertTrue(saved["summary_md"].is_file())
            loaded_json = json.loads(saved["transcript_json"].read_text(encoding="utf-8"))
            self.assertEqual(loaded_json["text"], "Hello team.")

    def test_cli_parser_subcommands(self):
        parser = cli_main.build_parser()
        args_login = parser.parse_args(["setup-login"])
        self.assertEqual(args_login.command, "setup-login")

        args_join = parser.parse_args(
            ["join", "https://meet.google.com/abc-defg-hij", "--no-audio", "--alone-timeout", "45"]
        )
        self.assertEqual(args_join.command, "join")
        self.assertTrue(args_join.no_audio)
        self.assertEqual(args_join.alone_timeout, 45.0)

        args_tr = parser.parse_args(["transcribe", "sample.wav", "--no-summary"])
        self.assertEqual(args_tr.command, "transcribe")
        self.assertTrue(args_tr.no_summary)

    def test_is_alone_in_meeting_via_participant_count_and_page_text(self):
        bot = MeetingBot()

        bot.driver = SimpleNamespace(page_source="<html>You're the only one here</html>")
        bot.get_participant_count = lambda: 2  # banner takes precedence over count
        self.assertTrue(bot.is_alone_in_meeting())

        bot.driver = SimpleNamespace(page_source="<html>Active meeting</html>")
        bot.get_participant_count = lambda: 1
        self.assertTrue(bot.is_alone_in_meeting())

        bot.get_participant_count = lambda: 2
        self.assertFalse(bot.is_alone_in_meeting())

        bot.get_participant_count = lambda: None
        self.assertFalse(bot.is_alone_in_meeting())

    def test_get_participant_count_ignores_toolbar_clock_and_reads_badge(self):
        class _El:
            def __init__(self, aria="", text="", siblings=None):
                self._aria = aria
                self.text = text
                self._siblings = siblings or []

            def get_attribute(self, name):
                return self._aria if name == "aria-label" else ""

            def find_elements(self, by, selector):
                return self._siblings

        class _FakeDriver:
            def __init__(self, badge_text):
                self._btn = _El(
                    aria="People",
                    text="",
                    siblings=[_El(text="20:14"), _El(text=badge_text)],
                )

            def find_elements(self, by, selector):
                if "People" in selector:
                    return [self._btn]
                return []

        bot = MeetingBot()
        bot.driver = _FakeDriver("1")
        self.assertEqual(bot.get_participant_count(), 1)
        bot.driver = _FakeDriver("2")
        self.assertEqual(bot.get_participant_count(), 2)

    def test_get_participant_count_drops_to_one_after_seeing_multiple_tiles(self):
        class _Tile:
            def __init__(self, pid):
                self._pid = pid

            def get_attribute(self, name):
                return self._pid if name == "data-participant-id" else ""

        class _TileDriver:
            def __init__(self, pids):
                self._pids = pids
                self.page_source = "<html>Active call</html>"

            def find_elements(self, by, selector):
                if selector == "[data-participant-id]":
                    return [_Tile(pid) for pid in self._pids]
                return []

        bot = MeetingBot()
        bot.driver = _TileDriver(["bot-id", "sahil-id"])
        self.assertEqual(bot.get_participant_count(), 2)
        self.assertFalse(bot.is_alone_in_meeting())

        # When the other participant leaves and Meet hides the People badge,
        # count should drop to 1 instead of returning None.
        bot.driver = _TileDriver(["bot-id"])
        self.assertEqual(bot.get_participant_count(), 1)
        self.assertTrue(bot.is_alone_in_meeting())

    def test_wait_until_meeting_ends_auto_leaves_after_alone_timeout(self):
        class _FakeBot:
            def __init__(self, alone_sequence):
                self._seq = list(alone_sequence)
                self.polls = 0

            def is_in_meeting(self):
                return self.polls < 10

            def is_alone_in_meeting(self):
                idx = min(self.polls, len(self._seq) - 1)
                self.polls += 1
                return self._seq[idx]

        # Starts with someone else (False), then alone -> leaves after 0.05s
        fake_bot = _FakeBot([False, True, True, True, True])
        cli_main._wait_until_meeting_ends(fake_bot, poll_interval=0.02, alone_timeout=0.05)
        self.assertGreaterEqual(fake_bot.polls, 3)
        self.assertLess(fake_bot.polls, 10)

    def test_alone_timeout_default_is_positive_float(self):
        self.assertIsInstance(config.bot.alone_timeout_seconds, float)
        self.assertGreater(config.bot.alone_timeout_seconds, 0.0)

    def test_linux_pulse_recorder_writes_stats_and_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "pulse.wav"

            class _FakeProc:
                def __init__(self):
                    self.stderr = SimpleNamespace(read=lambda: b"", close=lambda: None)
                    self.signals = []
                    self.terminated = False

                def poll(self):
                    return None if not self.terminated else 0

                def send_signal(self, sig):
                    self.signals.append(sig)
                    _write_test_wav(out, duration_sec=0.5, rate=48000, channels=2)
                    self.terminated = True

                def wait(self, timeout=None):
                    return 0

            fake_proc = _FakeProc()
            with (
                patch("audio_recorder._is_windows", return_value=False),
                patch("audio_recorder.shutil.which", return_value="/usr/bin/ffmpeg"),
                patch("audio_recorder.subprocess.Popen", return_value=fake_proc) as popen_mock,
            ):
                rec = AudioRecorder(out, pulse_source="meet_sink.monitor")
                rec.start()
                result = rec.stop()

            cmd = popen_mock.call_args.args[0]
            self.assertIn("pulse", cmd)
            self.assertIn("meet_sink.monitor", cmd)
            self.assertEqual(result.frames_written, 24000)
            self.assertAlmostEqual(result.duration_seconds, 0.5, places=2)
            self.assertEqual(result.device_name, "pulse:meet_sink.monitor")

    def test_linux_pulse_recorder_missing_ffmpeg_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "pulse.wav"
            with (
                patch("audio_recorder._is_windows", return_value=False),
                patch("audio_recorder.shutil.which", return_value=None),
            ):
                rec = AudioRecorder(out)
                with self.assertRaises(AudioRecorderError):
                    rec.start()


if __name__ == "__main__":
    unittest.main()
