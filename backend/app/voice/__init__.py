"""CareLoop AI Phase 6 voice integration package."""

from app.voice.audio_validation import ValidatedAudio, pcm16_to_wav, validate_audio_payload
from app.voice.session_manager import VoiceSessionManager, get_voice_session_manager
from app.voice.smallest_client import (
    STTResult,
    SmallestCapabilityInfo,
    SmallestVerificationRecord,
    SmallestVoiceClient,
    TTSResult,
    get_cached_smallest_verification,
    set_cached_smallest_verification,
)

__all__ = [
    "STTResult",
    "SmallestCapabilityInfo",
    "SmallestVerificationRecord",
    "SmallestVoiceClient",
    "TTSResult",
    "ValidatedAudio",
    "VoiceSessionManager",
    "get_cached_smallest_verification",
    "get_voice_session_manager",
    "pcm16_to_wav",
    "set_cached_smallest_verification",
    "validate_audio_payload",
]
