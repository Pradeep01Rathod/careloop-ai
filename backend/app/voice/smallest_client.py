"""Reusable async Smallest.ai STT (Pulse) and TTS (Lightning v3.1 Pro) client.

Never exposes SMALLEST_API_KEY, enforces request timeouts, verifies voice and
language capabilities against the provider catalog, and supports WebSocket TTS
streaming with immediate cancellation on patient interruption.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import logging
import time
from typing import Any, Literal

import httpx
import websockets

from app.core.config import Settings, get_settings
from app.core.exceptions import InvalidInputError
from app.core.http_pool import get_shared_async_http_client
from app.db.base import utc_now
from app.voice.audio_validation import pcm16_to_wav

logger = logging.getLogger("careloop.voice.smallest")

ProviderStatus = Literal[
    "ok",
    "not_configured",
    "timeout",
    "rate_limited",
    "auth_error",
    "invalid_output",
    "unavailable",
    "cancelled",
]

SUPPORTED_VOICE_LANGUAGES: dict[str, str] = {
    "en": "english",
    "kn": "kannada",
    "hi": "hindi",
}

_LANGUAGE_ALIASES: dict[str, str] = {
    "en": "en",
    "en-in": "en",
    "en-us": "en",
    "en-gb": "en",
    "english": "en",
    "kn": "kn",
    "kn-in": "kn",
    "kannada": "kn",
    "hi": "hi",
    "hi-in": "hi",
    "hindi": "hi",
}


def normalize_voice_language(language: str | None) -> str:
    """Normalize and validate requested voice language code (`en`, `kn`, `hi`)."""
    raw = (language or "en").strip().lower()
    normalized = _LANGUAGE_ALIASES.get(raw)
    if normalized is None:
        raise InvalidInputError(
            f"Unsupported voice language '{language}'. Supported languages: en, kn, hi."
        )
    return normalized


@dataclass(frozen=True)
class STTResult:
    """Measured Smallest.ai Pulse STT transcription result."""

    provider_status: ProviderStatus
    model_used: str
    language: str
    transcript: str
    latency_ms: float
    audio_duration_seconds: float | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class TTSResult:
    """Measured Smallest.ai Lightning v3.1 Pro TTS synthesis result."""

    provider_status: ProviderStatus
    model_used: str
    voice_id: str
    language: str
    sample_rate: int
    output_format: str
    audio_bytes: bytes
    latency_ms: float
    error_code: str | None = None


@dataclass(frozen=True)
class TTSStreamChunk:
    """Single audio chunk produced by WebSocket TTS streaming."""

    chunk_index: int
    audio_bytes: bytes
    sample_rate: int
    is_final: bool = False


@dataclass(frozen=True)
class SmallestCapabilityInfo:
    """Verified Smallest.ai model, voice, and language capabilities."""

    verified: bool
    stt_model: str
    tts_model: str
    voice_id: str
    voice_found: bool
    voice_languages: tuple[str, ...]
    supported_careloop_languages: tuple[str, ...]
    sample_rate: int
    output_format: str
    latency_ms: float | None = None
    note: str = ""


@dataclass(frozen=True)
class SmallestVerificationRecord:
    """Cached, timestamped Smallest.ai integration verification status."""

    verified: bool
    status: Literal["verified", "error", "not_configured"]
    stt_model: str
    tts_model: str
    voice_id: str
    verified_languages: tuple[str, ...] = field(default_factory=tuple)
    verified_at: datetime | None = None
    latency_ms: float | None = None
    note: str = ""


_LAST_SMALLEST_VERIFICATION: SmallestVerificationRecord | None = None


def get_cached_smallest_verification(
    settings: Settings | None = None,
) -> SmallestVerificationRecord | None:
    """Return cached Smallest.ai verification if within freshness TTL."""
    cfg = settings or get_settings()
    if (
        _LAST_SMALLEST_VERIFICATION is None
        or _LAST_SMALLEST_VERIFICATION.verified_at is None
    ):
        return None
    if utc_now() - _LAST_SMALLEST_VERIFICATION.verified_at > timedelta(
        seconds=cfg.smallest_readiness_ttl_seconds
    ):
        return None
    return _LAST_SMALLEST_VERIFICATION


def set_cached_smallest_verification(
    record: SmallestVerificationRecord | None,
) -> None:
    global _LAST_SMALLEST_VERIFICATION
    _LAST_SMALLEST_VERIFICATION = record


def _map_http_status_to_provider_status(status_code: int) -> tuple[ProviderStatus, str]:
    if status_code in (401, 403):
        return "auth_error", f"SMALLEST_HTTP_{status_code}"
    if status_code == 429:
        return "rate_limited", "SMALLEST_RATE_LIMITED"
    if status_code >= 500:
        return "unavailable", f"SMALLEST_HTTP_{status_code}"
    return "invalid_output", f"SMALLEST_HTTP_{status_code}"


class SmallestVoiceClient:
    """Async Smallest.ai STT, TTS, capability check, and streaming client."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._external_http_client = http_client

    def _auth_headers(self) -> dict[str, str]:
        assert self._settings.smallest_api_key is not None
        return {
            "Authorization": f"Bearer {self._settings.smallest_api_key.get_secret_value()}"
        }

    async def _get_http_client(self, timeout_seconds: float) -> tuple[httpx.AsyncClient, bool]:
        if self._external_http_client is not None:
            return self._external_http_client, False
        pooled = get_shared_async_http_client(timeout_seconds)
        if pooled is not None:
            return pooled, False
        return httpx.AsyncClient(timeout=timeout_seconds), True

    async def verify_capabilities(
        self, *, timeout_seconds: float | None = None
    ) -> SmallestCapabilityInfo:
        """Query Smallest.ai voice catalog to verify voice `meher` and supported languages."""
        cfg = self._settings
        if not cfg.is_smallest_configured or cfg.smallest_api_key is None:
            return SmallestCapabilityInfo(
                verified=False,
                stt_model=cfg.smallest_stt_model,
                tts_model=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                voice_found=False,
                voice_languages=(),
                supported_careloop_languages=(),
                sample_rate=cfg.smallest_tts_sample_rate,
                output_format=cfg.smallest_tts_output_format,
                note="SMALLEST_API_KEY is not configured.",
            )

        timeout = timeout_seconds or cfg.smallest_timeout_seconds
        base = cfg.smallest_api_base_url.rstrip("/")
        url = f"{base}/lightning-v3.1-pro/get_voices"
        client, owns_client = await self._get_http_client(timeout)
        t0 = time.perf_counter()
        try:
            resp = await client.get(url, headers=self._auth_headers(), timeout=timeout)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if resp.status_code != 200:
                return SmallestCapabilityInfo(
                    verified=False,
                    stt_model=cfg.smallest_stt_model,
                    tts_model=cfg.smallest_tts_model,
                    voice_id=cfg.smallest_voice_id,
                    voice_found=False,
                    voice_languages=(),
                    supported_careloop_languages=(),
                    sample_rate=cfg.smallest_tts_sample_rate,
                    output_format=cfg.smallest_tts_output_format,
                    latency_ms=latency_ms,
                    note=f"Voice catalog check returned HTTP {resp.status_code}.",
                )
            data = resp.json()
            voices = data.get("voices", data) if isinstance(data, dict) else data
            target_voice: dict[str, Any] | None = None
            if isinstance(voices, list):
                for item in voices:
                    if isinstance(item, dict):
                        vid = item.get("voiceId") or item.get("voice_id") or item.get("id")
                        if str(vid).lower() == cfg.smallest_voice_id.lower():
                            target_voice = item
                            break
            if target_voice is None:
                return SmallestCapabilityInfo(
                    verified=False,
                    stt_model=cfg.smallest_stt_model,
                    tts_model=cfg.smallest_tts_model,
                    voice_id=cfg.smallest_voice_id,
                    voice_found=False,
                    voice_languages=(),
                    supported_careloop_languages=(),
                    sample_rate=cfg.smallest_tts_sample_rate,
                    output_format=cfg.smallest_tts_output_format,
                    latency_ms=latency_ms,
                    note=f"Configured voice '{cfg.smallest_voice_id}' was not found in Smallest.ai catalog.",
                )

            tags = target_voice.get("tags") or {}
            raw_langs = (
                tags.get("language")
                or target_voice.get("language")
                or target_voice.get("languages")
                or []
            )
            voice_langs = tuple(str(x).strip().lower() for x in raw_langs)
            matched_codes = tuple(
                code
                for code, full_name in SUPPORTED_VOICE_LANGUAGES.items()
                if full_name in voice_langs or code in voice_langs
            )
            return SmallestCapabilityInfo(
                verified=True,
                stt_model=cfg.smallest_stt_model,
                tts_model=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                voice_found=True,
                voice_languages=voice_langs,
                supported_careloop_languages=matched_codes,
                sample_rate=cfg.smallest_tts_sample_rate,
                output_format=cfg.smallest_tts_output_format,
                latency_ms=latency_ms,
                note="Voice and language catalog verified against Smallest.ai.",
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return SmallestCapabilityInfo(
                verified=False,
                stt_model=cfg.smallest_stt_model,
                tts_model=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                voice_found=False,
                voice_languages=(),
                supported_careloop_languages=(),
                sample_rate=cfg.smallest_tts_sample_rate,
                output_format=cfg.smallest_tts_output_format,
                latency_ms=latency_ms,
                note=f"Smallest.ai capability check failed ({type(exc).__name__}).",
            )
        finally:
            if owns_client:
                await client.aclose()

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        language: str = "en",
        content_type: str = "audio/wav",
        timeout_seconds: float | None = None,
    ) -> STTResult:
        """Transcribe audio using Smallest.ai Pulse STT (`model=pulse`)."""
        lang = normalize_voice_language(language)
        cfg = self._settings
        if not cfg.is_smallest_configured or cfg.smallest_api_key is None:
            return STTResult(
                provider_status="not_configured",
                model_used=cfg.smallest_stt_model,
                language=lang,
                transcript="",
                latency_ms=0.0,
                error_code="SMALLEST_NOT_CONFIGURED",
            )

        timeout = timeout_seconds or cfg.smallest_timeout_seconds
        base = cfg.smallest_api_base_url.rstrip("/")
        url = f"{base}/stt/"
        client, owns_client = await self._get_http_client(timeout)
        t0 = time.perf_counter()
        try:
            resp = await client.post(
                url,
                params={"model": cfg.smallest_stt_model, "language": lang},
                headers={**self._auth_headers(), "Content-Type": content_type},
                content=audio_bytes,
                timeout=timeout,
            )
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if resp.status_code != 200:
                p_status, err_code = _map_http_status_to_provider_status(resp.status_code)
                logger.warning(
                    json.dumps(
                        {
                            "event": "smallest_stt_error",
                            "status": p_status,
                            "error_code": err_code,
                            "latency_ms": latency_ms,
                        }
                    )
                )
                return STTResult(
                    provider_status=p_status,
                    model_used=cfg.smallest_stt_model,
                    language=lang,
                    transcript="",
                    latency_ms=latency_ms,
                    error_code=err_code,
                )

            payload = resp.json()
            transcript = str(payload.get("transcription") or payload.get("text") or "").strip()
            meta = payload.get("metadata") or {}
            duration_s = meta.get("duration") if isinstance(meta, dict) else None
            if not transcript:
                return STTResult(
                    provider_status="invalid_output",
                    model_used=cfg.smallest_stt_model,
                    language=lang,
                    transcript="",
                    latency_ms=latency_ms,
                    audio_duration_seconds=float(duration_s) if duration_s is not None else None,
                    error_code="SMALLEST_EMPTY_TRANSCRIPT",
                )

            logger.info(
                json.dumps(
                    {
                        "event": "smallest_stt_completed",
                        "model": cfg.smallest_stt_model,
                        "language": lang,
                        "latency_ms": latency_ms,
                    }
                )
            )
            return STTResult(
                provider_status="ok",
                model_used=cfg.smallest_stt_model,
                language=lang,
                transcript=transcript,
                latency_ms=latency_ms,
                audio_duration_seconds=float(duration_s) if duration_s is not None else None,
            )
        except httpx.TimeoutException:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return STTResult(
                provider_status="timeout",
                model_used=cfg.smallest_stt_model,
                language=lang,
                transcript="",
                latency_ms=latency_ms,
                error_code="SMALLEST_STT_TIMEOUT",
            )
        except httpx.RequestError:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return STTResult(
                provider_status="unavailable",
                model_used=cfg.smallest_stt_model,
                language=lang,
                transcript="",
                latency_ms=latency_ms,
                error_code="SMALLEST_STT_CONNECTION_ERROR",
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return STTResult(
                provider_status="invalid_output",
                model_used=cfg.smallest_stt_model,
                language=lang,
                transcript="",
                latency_ms=latency_ms,
                error_code=f"SMALLEST_STT_{type(exc).__name__}",
            )
        finally:
            if owns_client:
                await client.aclose()

    async def synthesize_speech(
        self,
        text: str,
        *,
        language: str = "en",
        voice_id: str | None = None,
        sample_rate: int | None = None,
        output_format: str | None = None,
        timeout_seconds: float | None = None,
    ) -> TTSResult:
        """Synthesize speech using Smallest.ai Lightning v3.1 Pro (`meher`, WAV, 24000 Hz)."""
        lang = normalize_voice_language(language)
        cleaned_text = text.strip()
        if not cleaned_text:
            raise InvalidInputError("Text for speech synthesis cannot be empty.")

        cfg = self._settings
        eff_voice = voice_id or cfg.smallest_voice_id
        eff_rate = sample_rate or cfg.smallest_tts_sample_rate
        eff_fmt = (output_format or cfg.smallest_tts_output_format).lower()
        if not cfg.is_smallest_configured or cfg.smallest_api_key is None:
            return TTSResult(
                provider_status="not_configured",
                model_used=cfg.smallest_tts_model,
                voice_id=eff_voice,
                language=lang,
                sample_rate=eff_rate,
                output_format=eff_fmt,
                audio_bytes=b"",
                latency_ms=0.0,
                error_code="SMALLEST_NOT_CONFIGURED",
            )

        timeout = timeout_seconds or cfg.smallest_timeout_seconds
        base = cfg.smallest_api_base_url.rstrip("/")
        url = f"{base}/tts"
        client, owns_client = await self._get_http_client(timeout)
        t0 = time.perf_counter()
        try:
            resp = await client.post(
                url,
                headers={**self._auth_headers(), "Content-Type": "application/json"},
                json={
                    "text": cleaned_text[:1500],
                    "voice_id": eff_voice,
                    "model": cfg.smallest_tts_model,
                    "sample_rate": eff_rate,
                    "output_format": eff_fmt,
                    "language": lang,
                },
                timeout=timeout,
            )
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if resp.status_code != 200:
                p_status, err_code = _map_http_status_to_provider_status(resp.status_code)
                logger.warning(
                    json.dumps(
                        {
                            "event": "smallest_tts_error",
                            "status": p_status,
                            "error_code": err_code,
                            "latency_ms": latency_ms,
                        }
                    )
                )
                return TTSResult(
                    provider_status=p_status,
                    model_used=cfg.smallest_tts_model,
                    voice_id=eff_voice,
                    language=lang,
                    sample_rate=eff_rate,
                    output_format=eff_fmt,
                    audio_bytes=b"",
                    latency_ms=latency_ms,
                    error_code=err_code,
                )

            audio_bytes = resp.content
            if not audio_bytes or (eff_fmt == "wav" and audio_bytes[:4] != b"RIFF"):
                return TTSResult(
                    provider_status="invalid_output",
                    model_used=cfg.smallest_tts_model,
                    voice_id=eff_voice,
                    language=lang,
                    sample_rate=eff_rate,
                    output_format=eff_fmt,
                    audio_bytes=b"",
                    latency_ms=latency_ms,
                    error_code="SMALLEST_INVALID_AUDIO_OUTPUT",
                )

            logger.info(
                json.dumps(
                    {
                        "event": "smallest_tts_completed",
                        "model": cfg.smallest_tts_model,
                        "voice_id": eff_voice,
                        "language": lang,
                        "sample_rate": eff_rate,
                        "bytes": len(audio_bytes),
                        "latency_ms": latency_ms,
                    }
                )
            )
            return TTSResult(
                provider_status="ok",
                model_used=cfg.smallest_tts_model,
                voice_id=eff_voice,
                language=lang,
                sample_rate=eff_rate,
                output_format=eff_fmt,
                audio_bytes=audio_bytes,
                latency_ms=latency_ms,
            )
        except httpx.TimeoutException:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return TTSResult(
                provider_status="timeout",
                model_used=cfg.smallest_tts_model,
                voice_id=eff_voice,
                language=lang,
                sample_rate=eff_rate,
                output_format=eff_fmt,
                audio_bytes=b"",
                latency_ms=latency_ms,
                error_code="SMALLEST_TTS_TIMEOUT",
            )
        except httpx.RequestError:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return TTSResult(
                provider_status="unavailable",
                model_used=cfg.smallest_tts_model,
                voice_id=eff_voice,
                language=lang,
                sample_rate=eff_rate,
                output_format=eff_fmt,
                audio_bytes=b"",
                latency_ms=latency_ms,
                error_code="SMALLEST_TTS_CONNECTION_ERROR",
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return TTSResult(
                provider_status="invalid_output",
                model_used=cfg.smallest_tts_model,
                voice_id=eff_voice,
                language=lang,
                sample_rate=eff_rate,
                output_format=eff_fmt,
                audio_bytes=b"",
                latency_ms=latency_ms,
                error_code=f"SMALLEST_TTS_{type(exc).__name__}",
            )
        finally:
            if owns_client:
                await client.aclose()

    async def stream_tts_chunks(
        self,
        text: str,
        *,
        language: str = "en",
        voice_id: str | None = None,
        sample_rate: int | None = None,
        cancel_event: asyncio.Event | None = None,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[TTSStreamChunk]:
        """Stream PCM audio chunks from Smallest.ai WebSocket TTS and abort immediately on interrupt."""
        lang = normalize_voice_language(language)
        cfg = self._settings
        if not cfg.is_smallest_configured or cfg.smallest_api_key is None:
            return

        eff_voice = voice_id or cfg.smallest_voice_id
        eff_rate = sample_rate or cfg.smallest_tts_sample_rate
        timeout = timeout_seconds or cfg.smallest_timeout_seconds
        ws_url = f"{cfg.smallest_ws_base_url.rstrip('/')}/tts/live"
        chunk_idx = 0

        async with websockets.connect(
            ws_url,
            additional_headers=self._auth_headers(),
            open_timeout=min(10.0, timeout),
        ) as ws:
            await ws.send(
                json.dumps(
                    {
                        "voice_id": eff_voice,
                        "text": text.strip()[:1500],
                        "model": cfg.smallest_tts_model,
                        "sample_rate": eff_rate,
                        "output_format": "wav",
                        "language": lang,
                    }
                )
            )
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    await ws.close()
                    return
                recv_task = asyncio.create_task(ws.recv())
                if cancel_event is not None:
                    cancel_task = asyncio.create_task(cancel_event.wait())
                    done, pending = await asyncio.wait(
                        {recv_task, cancel_task},
                        timeout=timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for p in pending:
                        p.cancel()
                    if not done:
                        await ws.close()
                        raise TimeoutError("Smallest.ai WebSocket TTS timed out.")
                    if cancel_task in done and cancel_event.is_set():
                        await ws.close()
                        return
                    raw_msg = recv_task.result()
                else:
                    raw_msg = await asyncio.wait_for(ws.recv(), timeout=timeout)

                if isinstance(raw_msg, bytes):
                    chunk_idx += 1
                    yield TTSStreamChunk(
                        chunk_index=chunk_idx,
                        audio_bytes=raw_msg,
                        sample_rate=eff_rate,
                        is_final=False,
                    )
                    continue

                parsed = json.loads(raw_msg)
                status = str(parsed.get("status") or "").lower()
                data = parsed.get("data") or {}
                b64_audio = data.get("audio") if isinstance(data, dict) else None
                if b64_audio:
                    pcm_chunk = base64.b64decode(b64_audio)
                    chunk_idx += 1
                    yield TTSStreamChunk(
                        chunk_index=chunk_idx,
                        audio_bytes=pcm_chunk,
                        sample_rate=eff_rate,
                        is_final=False,
                    )
                if status in {"complete", "completed", "done"}:
                    yield TTSStreamChunk(
                        chunk_index=chunk_idx + 1,
                        audio_bytes=b"",
                        sample_rate=eff_rate,
                        is_final=True,
                    )
                    return

    async def synthesize_streaming_wav(
        self,
        text: str,
        *,
        language: str = "en",
        cancel_event: asyncio.Event | None = None,
        timeout_seconds: float | None = None,
    ) -> TTSResult:
        """Stream TTS over WebSocket and assemble WAV bytes unless interrupted."""
        lang = normalize_voice_language(language)
        cfg = self._settings
        if not cfg.is_smallest_configured or cfg.smallest_api_key is None:
            return TTSResult(
                provider_status="not_configured",
                model_used=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                language=lang,
                sample_rate=cfg.smallest_tts_sample_rate,
                output_format="wav",
                audio_bytes=b"",
                latency_ms=0.0,
                error_code="SMALLEST_NOT_CONFIGURED",
            )

        t0 = time.perf_counter()
        pcm_parts: list[bytes] = []
        try:
            async for chunk in self.stream_tts_chunks(
                text,
                language=lang,
                cancel_event=cancel_event,
                timeout_seconds=timeout_seconds,
            ):
                if cancel_event is not None and cancel_event.is_set():
                    return TTSResult(
                        provider_status="cancelled",
                        model_used=cfg.smallest_tts_model,
                        voice_id=cfg.smallest_voice_id,
                        language=lang,
                        sample_rate=cfg.smallest_tts_sample_rate,
                        output_format="wav",
                        audio_bytes=b"",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        error_code="VOICE_TURN_INTERRUPTED",
                    )
                if chunk.audio_bytes:
                    pcm_parts.append(chunk.audio_bytes)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if cancel_event is not None and cancel_event.is_set():
                return TTSResult(
                    provider_status="cancelled",
                    model_used=cfg.smallest_tts_model,
                    voice_id=cfg.smallest_voice_id,
                    language=lang,
                    sample_rate=cfg.smallest_tts_sample_rate,
                    output_format="wav",
                    audio_bytes=b"",
                    latency_ms=latency_ms,
                    error_code="VOICE_TURN_INTERRUPTED",
                )
            pcm_all = b"".join(pcm_parts)
            if not pcm_all:
                return TTSResult(
                    provider_status="invalid_output",
                    model_used=cfg.smallest_tts_model,
                    voice_id=cfg.smallest_voice_id,
                    language=lang,
                    sample_rate=cfg.smallest_tts_sample_rate,
                    output_format="wav",
                    audio_bytes=b"",
                    latency_ms=latency_ms,
                    error_code="SMALLEST_WS_EMPTY_AUDIO",
                )
            wav_bytes = (
                pcm_all
                if pcm_all[:4] == b"RIFF"
                else pcm16_to_wav(pcm_all, sample_rate=cfg.smallest_tts_sample_rate)
            )
            return TTSResult(
                provider_status="ok",
                model_used=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                language=lang,
                sample_rate=cfg.smallest_tts_sample_rate,
                output_format="wav",
                audio_bytes=wav_bytes,
                latency_ms=latency_ms,
            )
        except TimeoutError:
            return TTSResult(
                provider_status="timeout",
                model_used=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                language=lang,
                sample_rate=cfg.smallest_tts_sample_rate,
                output_format="wav",
                audio_bytes=b"",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                error_code="SMALLEST_WS_TIMEOUT",
            )
        except Exception as exc:
            return TTSResult(
                provider_status="unavailable",
                model_used=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                language=lang,
                sample_rate=cfg.smallest_tts_sample_rate,
                output_format="wav",
                audio_bytes=b"",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                error_code=f"SMALLEST_WS_{type(exc).__name__}",
            )

    async def verify_integration(
        self, *, languages: tuple[str, ...] = ("en", "kn", "hi")
    ) -> SmallestVerificationRecord:
        """Run a bounded live capability + TTS/STT probe and cache the result."""
        cfg = self._settings
        if not cfg.is_smallest_configured or cfg.smallest_api_key is None:
            record = SmallestVerificationRecord(
                verified=False,
                status="not_configured",
                stt_model=cfg.smallest_stt_model,
                tts_model=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                verified_at=utc_now(),
                note="SMALLEST_API_KEY is not configured.",
            )
            set_cached_smallest_verification(record)
            return record

        t0 = time.perf_counter()
        cap = await self.verify_capabilities()
        if not cap.verified:
            record = SmallestVerificationRecord(
                verified=False,
                status="error",
                stt_model=cfg.smallest_stt_model,
                tts_model=cfg.smallest_tts_model,
                voice_id=cfg.smallest_voice_id,
                verified_at=utc_now(),
                latency_ms=cap.latency_ms,
                note=cap.note,
            )
            set_cached_smallest_verification(record)
            return record

        probe_phrases = {
            "en": "Hello, welcome to NavaCare Hospital.",
            "kn": "ನಮಸ್ಕಾರ, ನವಕೇರ್ ಆಸ್ಪತ್ರೆಗೆ ಸ್ವಾಗತ.",
            "hi": "नमस्ते, नवाकेयर अस्पताल में आपका स्वागत है।",
        }
        verified_langs: list[str] = []
        for lang in languages:
            norm = normalize_voice_language(lang)
            phrase = probe_phrases.get(norm, probe_phrases["en"])
            tts_res = await self.synthesize_speech(phrase, language=norm)
            if tts_res.provider_status != "ok":
                continue
            stt_res = await self.transcribe_audio(
                tts_res.audio_bytes, language=norm, content_type="audio/wav"
            )
            if stt_res.provider_status == "ok" and stt_res.transcript:
                verified_langs.append(norm)

        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ok = len(verified_langs) > 0
        record = SmallestVerificationRecord(
            verified=ok,
            status="verified" if ok else "error",
            stt_model=cfg.smallest_stt_model,
            tts_model=cfg.smallest_tts_model,
            voice_id=cfg.smallest_voice_id,
            verified_languages=tuple(verified_langs),
            verified_at=utc_now(),
            latency_ms=total_ms,
            note=(
                f"Smallest.ai Pulse STT and Lightning v3.1 Pro TTS ({cfg.smallest_voice_id}) "
                f"verified for languages: {', '.join(verified_langs)}."
                if ok
                else "Smallest.ai live TTS/STT probe did not succeed."
            ),
        )
        set_cached_smallest_verification(record)
        return record
