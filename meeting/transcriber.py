"""
Groq Whisper transcription and LLM meeting summarization.
"""

import json
import logging
from pathlib import Path
from typing import Any, Optional
import wave

from meeting.audio_recorder import split_wav_if_needed
from shared.config import config

try:
    from groq import Groq
    GROQ_AVAILABLE = True
except ImportError:
    Groq = None
    GROQ_AVAILABLE = False

log = logging.getLogger("meeting_bot.transcriber")


class TranscriptionError(Exception):
    """Raised when Groq transcription or summarization fails."""


def format_timestamp(seconds: float) -> str:
    """Format seconds as MM:SS (or HH:MM:SS for >= 1 hour)."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _wav_duration_seconds(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        rate = wf.getframerate()
        frames = wf.getnframes()
        return (frames / float(rate)) if rate > 0 else 0.0


def _attr_or_key(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _create_groq_client(api_key: Optional[str]) -> "Groq":
    if not GROQ_AVAILABLE:
        raise TranscriptionError("groq package is not installed. Run: uv add groq")
    resolved_key = (api_key if api_key is not None else config.groq.api_key).strip()
    if not resolved_key:
        raise TranscriptionError(
            "GROQ_API_KEY is not set. Add GROQ_API_KEY=... to your .env file."
        )
    return Groq(api_key=resolved_key)


def format_transcript_text(
    segments: list[dict],
    fallback_text: str = "",
    participant_names: Optional[list[str]] = None,
) -> str:
    """Format Whisper segments into a readable timestamped transcript."""
    lines: list[str] = []
    if participant_names:
        lines.append(f"Participants detected: {', '.join(participant_names)}")
        lines.append("")

    if segments:
        for seg in segments:
            start = format_timestamp(float(seg.get("start", 0.0)))
            end = format_timestamp(float(seg.get("end", 0.0)))
            text = str(seg.get("text", "")).strip()
            if text:
                lines.append(f"[{start} - {end}] {text}")
    elif fallback_text.strip():
        lines.append(fallback_text.strip())

    return "\n".join(lines).strip()


def transcribe_audio(
    wav_path: Path | str,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    language: Optional[str] = None,
    participant_names: Optional[list[str]] = None,
    max_chunk_mb: Optional[float] = None,
    client: Optional[Any] = None,
) -> dict[str, Any]:
    """
    Transcribe a WAV recording via Groq Whisper.
    Automatically splits WAV files larger than `max_chunk_mb` and adjusts timestamps.
    """
    src = Path(wav_path)
    if not src.is_file():
        raise TranscriptionError(f"Audio file not found: {src}")

    total_duration = _wav_duration_seconds(src)
    if total_duration <= 0.05:
        log.warning(
            "Recorded audio has no frames (system playback was silent). "
            "Skipping Groq Whisper transcription."
        )
        return {
            "text": "",
            "formatted_text": "",
            "segments": [],
            "participants": list(participant_names or []),
            "duration_seconds": total_duration,
            "model": model or config.groq.whisper_model,
        }

    groq_client = client if client is not None else _create_groq_client(api_key)
    whisper_model = model or config.groq.whisper_model
    lang = language if language is not None else config.groq.language
    chunk_limit_mb = max_chunk_mb if max_chunk_mb is not None else config.output.max_chunk_mb
    max_bytes = int(chunk_limit_mb * 1024 * 1024)

    chunks = split_wav_if_needed(src, max_bytes=max_bytes)
    created_temp_chunks = chunks != [src]

    all_segments: list[dict[str, Any]] = []
    raw_texts: list[str] = []
    offset = 0.0

    prompt_hint = ""
    if participant_names:
        prompt_hint = f"Meeting participants: {', '.join(participant_names)}."

    try:
        for idx, chunk_path in enumerate(chunks, start=1):
            log.info(
                f"Transcribing audio chunk {idx}/{len(chunks)} ({chunk_path.name}) "
                f"with {whisper_model}…"
            )
            with open(chunk_path, "rb") as audio_file:
                kwargs: dict[str, Any] = {
                    "file": (chunk_path.name, audio_file.read()),
                    "model": whisper_model,
                    "response_format": "verbose_json",
                }
                if lang:
                    kwargs["language"] = lang
                if prompt_hint:
                    kwargs["prompt"] = prompt_hint

                resp = groq_client.audio.transcriptions.create(**kwargs)

            chunk_text = str(_attr_or_key(resp, "text", "") or "").strip()
            if chunk_text:
                raw_texts.append(chunk_text)

            chunk_segments = _attr_or_key(resp, "segments", None) or []
            for seg in chunk_segments:
                seg_text = str(_attr_or_key(seg, "text", "") or "").strip()
                if not seg_text:
                    continue
                all_segments.append(
                    {
                        "start": round(float(_attr_or_key(seg, "start", 0.0)) + offset, 2),
                        "end": round(float(_attr_or_key(seg, "end", 0.0)) + offset, 2),
                        "text": seg_text,
                    }
                )

            offset += _wav_duration_seconds(chunk_path)
    finally:
        if created_temp_chunks:
            for chunk_path in chunks:
                try:
                    chunk_path.unlink(missing_ok=True)
                except Exception:
                    pass

    combined_text = " ".join(raw_texts).strip()
    formatted = format_transcript_text(
        all_segments,
        fallback_text=combined_text,
        participant_names=participant_names,
    )
    return {
        "text": combined_text,
        "formatted_text": formatted,
        "segments": all_segments,
        "participants": list(participant_names or []),
        "duration_seconds": round(total_duration, 2),
        "model": whisper_model,
    }


def summarize_transcript(
    transcript_text: str,
    participant_names: Optional[list[str]] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    client: Optional[Any] = None,
) -> str:
    """Summarize a meeting transcript into structured Markdown using a Groq LLM."""
    if not transcript_text.strip():
        return ""

    groq_client = client if client is not None else _create_groq_client(api_key)
    summary_model = model or config.groq.summary_model
    participants_line = (
        f"Participants: {', '.join(participant_names)}\n\n" if participant_names else ""
    )

    log.info(f"Generating meeting summary with {summary_model}…")
    response = groq_client.chat.completions.create(
        model=summary_model,
        temperature=0.2,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a concise meeting assistant. Summarize the transcript into "
                    "Markdown with sections: ## Overview, ## Key Points, ## Decisions, "
                    "and ## Action Items. Do not invent facts not present in the transcript."
                ),
            },
            {
                "role": "user",
                "content": f"{participants_line}Transcript:\n{transcript_text}",
            },
        ],
    )
    choices = getattr(response, "choices", None) or []
    if not choices:
        return ""
    message = getattr(choices[0], "message", None)
    return str(getattr(message, "content", "") or "").strip()


def save_meeting_outputs(
    output_dir: Path | str,
    transcription: dict[str, Any],
    summary: str = "",
) -> dict[str, Path]:
    """Write `transcript.txt`, `transcript.json`, and optional `summary.md` to `output_dir`."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    saved: dict[str, Path] = {}

    txt_path = out / "transcript.txt"
    txt_content = transcription.get("formatted_text") or transcription.get("text") or ""
    txt_path.write_text(txt_content + ("\n" if txt_content else ""), encoding="utf-8")
    saved["transcript_txt"] = txt_path

    json_path = out / "transcript.json"
    json_path.write_text(
        json.dumps(transcription, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    saved["transcript_json"] = json_path

    if summary.strip():
        summary_path = out / "summary.md"
        summary_path.write_text(summary.strip() + "\n", encoding="utf-8")
        saved["summary_md"] = summary_path

    return saved
