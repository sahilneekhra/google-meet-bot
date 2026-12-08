import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import wave

from audio_recorder import split_wav_if_needed
import main as cli_main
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

        args_join = parser.parse_args(["join", "https://meet.google.com/abc-defg-hij", "--no-audio"])
        self.assertEqual(args_join.command, "join")
        self.assertTrue(args_join.no_audio)

        args_tr = parser.parse_args(["transcribe", "sample.wav", "--no-summary"])
        self.assertEqual(args_tr.command, "transcribe")
        self.assertTrue(args_tr.no_summary)


if __name__ == "__main__":
    unittest.main()
