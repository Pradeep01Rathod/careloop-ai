"""Audio payload validation and WAV/PCM helpers for CareLoop AI voice APIs.

Raw patient audio is validated strictly in-memory and never persisted to disk
or database tables unnecessarily.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import wave

from app.core.config import Settings, get_settings
from app.core.exceptions import InvalidInputError

SUPPORTED_AUDIO_FORMATS: frozenset[str] = frozenset(
    {"wav", "mp3", "ogg", "webm", "flac", "pcm", "m4a"}
)

_MIME_TO_FORMAT: dict[str, str] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/vnd.wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/webm": "webm",
    "audio/flac": "flac",
    "audio/pcm": "pcm",
    "audio/l16": "pcm",
    "audio/mp4": "m4a",
}

_FORMAT_TO_MIME: dict[str, str] = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "webm": "audio/webm",
    "flac": "audio/flac",
    "pcm": "audio/pcm",
    "m4a": "audio/mp4",
}


@dataclass(frozen=True)
class ValidatedAudio:
    """Validated in-memory audio metadata."""

    audio_format: str
    content_type: str
    size_bytes: int
    duration_seconds: float | None = None
    sample_rate: int | None = None
    channels: int | None = None


def _detect_format_from_magic(data: bytes) -> str | None:
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if len(data) >= 4 and data[:4] == b"OggS":
        return "ogg"
    if len(data) >= 4 and data[:4] == b"fLaC":
        return "flac"
    if len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if len(data) >= 3 and (data[:3] == b"ID3" or (data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)):
        return "mp3"
    if len(data) >= 8 and data[4:8] == b"ftyp":
        return "m4a"
    return None


def validate_audio_payload(
    audio_bytes: bytes,
    *,
    content_type: str | None = None,
    filename: str | None = None,
    declared_format: str | None = None,
    duration_hint_seconds: float | None = None,
    settings: Settings | None = None,
) -> ValidatedAudio:
    """Validate audio size, format, header integrity, and duration without saving to disk."""
    cfg = settings or get_settings()
    if not audio_bytes:
        raise InvalidInputError("Audio payload cannot be empty.")

    size_bytes = len(audio_bytes)
    if size_bytes > cfg.voice_max_audio_bytes:
        raise InvalidInputError(
            f"Audio payload exceeds maximum allowed size of {cfg.voice_max_audio_bytes} bytes."
        )

    # Reject obvious text/document payloads immediately
    stripped_head = audio_bytes[:64].lstrip()
    if stripped_head.startswith((b"{", b"[", b"<html", b"<!DOCTYPE", b"%PDF")):
        raise InvalidInputError("Unsupported non-audio payload format.")

    magic_fmt = _detect_format_from_magic(audio_bytes)
    mime_fmt = _MIME_TO_FORMAT.get((content_type or "").split(";")[0].strip().lower())
    ext_fmt = None
    if filename and "." in filename:
        ext_fmt = filename.rsplit(".", 1)[-1].strip().lower()
    decl_fmt = declared_format.strip().lower() if declared_format else None

    if decl_fmt and decl_fmt not in SUPPORTED_AUDIO_FORMATS:
        raise InvalidInputError(
            f"Unsupported audio format '{decl_fmt}'. Supported: {sorted(SUPPORTED_AUDIO_FORMATS)}."
        )
    if content_type and mime_fmt is None and content_type.split(";")[0].strip().lower() not in {
        "application/octet-stream",
        "binary/octet-stream",
    }:
        raise InvalidInputError(f"Unsupported audio content type '{content_type}'.")
    if ext_fmt and ext_fmt not in SUPPORTED_AUDIO_FORMATS:
        raise InvalidInputError(f"Unsupported audio file extension '.{ext_fmt}'.")

    resolved_fmt = magic_fmt or decl_fmt or mime_fmt or ext_fmt
    if resolved_fmt is None or resolved_fmt not in SUPPORTED_AUDIO_FORMATS:
        raise InvalidInputError(
            "Could not verify a supported audio format (wav, mp3, ogg, webm, flac, m4a, pcm)."
        )

    if decl_fmt and magic_fmt and decl_fmt != magic_fmt:
        raise InvalidInputError(
            f"Declared audio format '{decl_fmt}' does not match detected '{magic_fmt}' header."
        )

    duration_s: float | None = duration_hint_seconds
    sample_rate: int | None = None
    channels: int | None = None

    if resolved_fmt == "wav":
        if magic_fmt != "wav" or size_bytes <= 44:
            raise InvalidInputError("Invalid or truncated WAV audio file.")
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                channels = wf.getnchannels()
                sample_rate = wf.getframerate()
                nframes = wf.getnframes()
                sampwidth = wf.getsampwidth()
        except Exception as exc:
            raise InvalidInputError("Malformed WAV audio header.") from exc
        if channels < 1 or sample_rate < 8000 or sampwidth < 1 or nframes <= 0:
            raise InvalidInputError("WAV audio contains invalid stream parameters or zero frames.")
        duration_s = round(nframes / float(sample_rate), 3)

    if duration_s is not None:
        if duration_s <= 0.0:
            raise InvalidInputError("Audio duration must be greater than zero seconds.")
        if duration_s > cfg.voice_max_audio_duration_seconds:
            raise InvalidInputError(
                f"Audio duration ({duration_s}s) exceeds maximum allowed {cfg.voice_max_audio_duration_seconds}s."
            )

    return ValidatedAudio(
        audio_format=resolved_fmt,
        content_type=_FORMAT_TO_MIME.get(resolved_fmt, "audio/wav"),
        size_bytes=size_bytes,
        duration_seconds=duration_s,
        sample_rate=sample_rate,
        channels=channels,
    )


def pcm16_to_wav(
    pcm_bytes: bytes,
    *,
    sample_rate: int = 24000,
    channels: int = 1,
    sample_width: int = 2,
) -> bytes:
    """Wrap raw signed 16-bit PCM bytes into a standard RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()
