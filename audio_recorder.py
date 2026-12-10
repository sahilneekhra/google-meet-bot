"""
Cross-platform system audio loopback recorder and WAV chunker.

- Windows: captures playback audio via WASAPI loopback (`pyaudiowpatch`).
- Linux / Docker: captures PulseAudio monitor audio via `ffmpeg` (default source: `meet_sink.monitor`).

Also splits large WAV files into chunks below Groq Whisper's upload limit.
"""

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Optional
import wave

try:
    import pyaudiowpatch as pyaudio
    PYAUDIO_AVAILABLE = True
except ImportError:
    pyaudio = None
    PYAUDIO_AVAILABLE = False

log = logging.getLogger("meeting_bot.audio")


class AudioRecorderError(Exception):
    """Raised when loopback audio capture cannot start or complete."""


@dataclass
class RecordingResult:
    """Summary of a completed WAV recording."""

    path: Path
    duration_seconds: float
    frames_written: int
    bytes_written: int
    sample_rate: int
    channels: int
    device_name: str


def _find_loopback_device(pa: "pyaudio.PyAudio") -> dict:
    """Return the WASAPI loopback device matching the default Windows output device."""
    try:
        wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    except OSError as exc:
        raise AudioRecorderError(
            "Windows WASAPI audio host API is not available on this system."
        ) from exc

    default_out_idx = wasapi_info.get("defaultOutputDevice", -1)
    if default_out_idx >= 0:
        default_speakers = pa.get_device_info_by_index(default_out_idx)
        if not default_speakers.get("isLoopbackDevice"):
            for loopback in pa.get_loopback_device_info_generator():
                if default_speakers["name"] in loopback["name"]:
                    return loopback
        else:
            return default_speakers

    loopbacks = list(pa.get_loopback_device_info_generator())
    if not loopbacks:
        raise AudioRecorderError(
            "No WASAPI loopback audio devices found. Ensure an audio output device is active."
        )
    return loopbacks[0]


def _is_windows() -> bool:
    return sys.platform == "win32"


class AudioRecorder:
    """Records system audio into a WAV file (WASAPI on Windows, PulseAudio on Linux)."""

    def __init__(
        self,
        output_path: Path | str,
        frames_per_buffer: int = 1024,
        pulse_source: Optional[str] = None,
    ):
        self.output_path = Path(output_path)
        self.frames_per_buffer = frames_per_buffer
        self.pulse_source = pulse_source or os.getenv("PULSE_SOURCE", "meet_sink.monitor")
        self._pa: Optional["pyaudio.PyAudio"] = None
        self._stream = None
        self._wave_file: Optional[wave.Wave_write] = None
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._recording = False
        self._frames_written = 0
        self._sample_rate = 48000
        self._channels = 2
        self._sample_width = 2
        self._device_name = "unknown"

    def start(self) -> None:
        """Start capturing system audio to `self.output_path`."""
        if self._recording:
            return
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        if _is_windows():
            self._start_windows_wasapi()
        else:
            self._start_linux_pulse()

    def _start_windows_wasapi(self) -> None:
        if not PYAUDIO_AVAILABLE:
            raise AudioRecorderError(
                "pyaudiowpatch is not installed. Run: uv add pyaudiowpatch"
            )

        pa = pyaudio.PyAudio()
        try:
            loopback = _find_loopback_device(pa)
            self._device_name = str(loopback["name"])
            self._channels = max(1, int(loopback["maxInputChannels"]))
            self._sample_rate = int(loopback["defaultSampleRate"])
            self._sample_width = pa.get_sample_size(pyaudio.paInt16)
            self._frames_written = 0

            wf = wave.open(str(self.output_path), "wb")
            wf.setnchannels(self._channels)
            wf.setsampwidth(self._sample_width)
            wf.setframerate(self._sample_rate)

            self._pa = pa
            self._wave_file = wf
            self._recording = True

            def _callback(in_data, frame_count, time_info, status):
                with self._lock:
                    if self._recording and self._wave_file is not None and in_data:
                        self._wave_file.writeframes(in_data)
                        self._frames_written += frame_count
                return (None, pyaudio.paContinue)

            self._stream = pa.open(
                format=pyaudio.paInt16,
                channels=self._channels,
                rate=self._sample_rate,
                frames_per_buffer=self.frames_per_buffer,
                input=True,
                input_device_index=int(loopback["index"]),
                stream_callback=_callback,
            )
            self._stream.start_stream()
            log.info(
                f"Recording system audio ({self._sample_rate} Hz, {self._channels} ch) "
                f"from '{self._device_name}' -> {self.output_path}"
            )
        except Exception:
            self._recording = False
            self._cleanup()
            raise

    def _start_linux_pulse(self) -> None:
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            raise AudioRecorderError(
                "ffmpeg is not installed. Install ffmpeg and pulseaudio to capture audio on Linux."
            )

        self._sample_rate = 48000
        self._channels = 2
        self._device_name = f"pulse:{self.pulse_source}"
        self._frames_written = 0

        cmd = [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "pulse",
            "-i",
            self.pulse_source,
            "-acodec",
            "pcm_s16le",
            "-ar",
            str(self._sample_rate),
            "-ac",
            str(self._channels),
            str(self.output_path),
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        time.sleep(0.25)
        if self._proc.poll() is not None:
            err = ""
            if self._proc.stderr is not None:
                err = self._proc.stderr.read().decode("utf-8", errors="replace").strip()
            self._cleanup()
            raise AudioRecorderError(
                f"Failed to start PulseAudio capture from '{self.pulse_source}': {err or 'ffmpeg exited'}"
            )
        self._recording = True
        log.info(
            f"Recording PulseAudio ({self._sample_rate} Hz, {self._channels} ch) "
            f"from '{self.pulse_source}' -> {self.output_path}"
        )

    def stop(self) -> RecordingResult:
        """Stop recording, finalize the WAV file, and return capture statistics."""
        with self._lock:
            self._recording = False
        self._cleanup()

        if self._frames_written == 0 and self.output_path.is_file():
            try:
                with wave.open(str(self.output_path), "rb") as wf:
                    self._frames_written = wf.getnframes()
                    self._sample_rate = wf.getframerate() or self._sample_rate
                    self._channels = wf.getnchannels() or self._channels
            except Exception:
                pass

        duration = (
            self._frames_written / float(self._sample_rate)
            if self._sample_rate > 0
            else 0.0
        )
        bytes_written = self.output_path.stat().st_size if self.output_path.exists() else 0
        log.info(
            f"Audio recording stopped: {duration:.1f}s ({bytes_written:,} bytes) -> {self.output_path}"
        )
        return RecordingResult(
            path=self.output_path,
            duration_seconds=duration,
            frames_written=self._frames_written,
            bytes_written=bytes_written,
            sample_rate=self._sample_rate,
            channels=self._channels,
            device_name=self._device_name,
        )

    def _cleanup(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    sig = getattr(signal, "SIGINT", signal.SIGTERM)
                    self._proc.send_signal(sig)
                    try:
                        self._proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self._proc.terminate()
                        self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            if self._proc.stderr is not None:
                try:
                    self._proc.stderr.close()
                except Exception:
                    pass
            self._proc = None

        if self._stream is not None:
            try:
                if self._stream.is_active():
                    self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

        with self._lock:
            if self._wave_file is not None:
                try:
                    self._wave_file.close()
                except Exception:
                    pass
                self._wave_file = None

        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None


def split_wav_if_needed(
    wav_path: Path | str,
    max_bytes: int = 20 * 1024 * 1024,
) -> list[Path]:
    """
    Split a WAV file into sequential chunk files if its size exceeds `max_bytes`.
    Returns a list of WAV paths (the original path if already small enough).
    """
    src = Path(wav_path)
    if not src.is_file():
        raise FileNotFoundError(f"Audio file not found: {src}")

    if src.stat().st_size <= max_bytes:
        return [src]

    wav_header_reserve = 4096
    usable_bytes = max(1024, max_bytes - wav_header_reserve)
    chunks: list[Path] = []

    with wave.open(str(src), "rb") as reader:
        params = reader.getparams()
        frame_bytes = params.nchannels * params.sampwidth
        frames_per_chunk = max(1, usable_bytes // frame_bytes)

        part_idx = 1
        while True:
            raw = reader.readframes(frames_per_chunk)
            if not raw:
                break
            chunk_path = src.with_name(f"{src.stem}_part{part_idx:03d}{src.suffix}")
            with wave.open(str(chunk_path), "wb") as writer:
                writer.setparams(params)
                writer.writeframes(raw)
            chunks.append(chunk_path)
            part_idx += 1

    return chunks
