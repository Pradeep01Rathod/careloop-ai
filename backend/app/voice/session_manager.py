"""In-process voice turn generation fence and barge-in interruption manager.

Tracks active voice synthesis/playback turns per conversation_id so that when a
patient interrupts (barge-in), outdated audio streams are aborted immediately and
stale responses cannot be emitted. Database mutations remain strictly protected by
ActionIntent idempotency and PostgreSQL row locks.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
import threading
import uuid

from app.db.base import utc_now


@dataclass
class ActiveVoiceTurn:
    """Handle for an in-flight voice turn that can be interrupted safely across tasks/threads."""

    conversation_id: uuid.UUID
    generation: int
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    thread_cancel_event: threading.Event = field(default_factory=threading.Event)
    loop: asyncio.AbstractEventLoop | None = None
    started_at: datetime = field(default_factory=utc_now)
    interrupted: bool = False
    interrupted_reason: str | None = None
    phase: str = "initialized"
    mutation_committed: bool = False

    def is_interrupted(self) -> bool:
        return (
            self.interrupted
            or self.thread_cancel_event.is_set()
            or self.cancel_event.is_set()
        )

    def mark_interrupted(self, reason: str = "patient_barge_in") -> None:
        self.interrupted = True
        self.interrupted_reason = reason
        self.thread_cancel_event.set()
        if self.loop is not None and not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self.cancel_event.set)
            except RuntimeError:
                pass
        else:
            self.cancel_event.set()


class VoiceSessionManager:
    """Coordinates active voice generations and barge-in cancellation per conversation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._generations: dict[uuid.UUID, int] = {}
        self._active_turns: dict[uuid.UUID, ActiveVoiceTurn] = {}
        self._last_interrupted: dict[uuid.UUID, dict[str, object]] = {}

    async def begin_turn(
        self, conversation_id: uuid.UUID, *, interrupt_previous: bool = True
    ) -> ActiveVoiceTurn:
        """Register a new voice turn generation, optionally interrupting any active turn."""
        running_loop = asyncio.get_running_loop()
        with self._lock:
            prev = self._active_turns.get(conversation_id)
            if interrupt_previous and prev is not None and not prev.is_interrupted():
                prev.mark_interrupted("superseded_by_new_voice_turn")
                self._last_interrupted[conversation_id] = {
                    "generation": prev.generation,
                    "reason": prev.interrupted_reason,
                    "phase": prev.phase,
                    "interrupted_at": utc_now().isoformat(),
                }
            next_gen = self._generations.get(conversation_id, 0) + 1
            self._generations[conversation_id] = next_gen
            turn = ActiveVoiceTurn(
                conversation_id=conversation_id,
                generation=next_gen,
                loop=running_loop,
            )
            self._active_turns[conversation_id] = turn
            return turn

    async def interrupt(
        self, conversation_id: uuid.UUID, *, reason: str = "patient_barge_in"
    ) -> dict[str, object]:
        """Interrupt any active voice turn/playback for a conversation immediately."""
        with self._lock:
            current_gen = self._generations.get(conversation_id, 0)
            active = self._active_turns.get(conversation_id)
            was_active = False
            stopped_phase = None
            if active is not None and not active.is_interrupted():
                active.mark_interrupted(reason)
                was_active = True
                stopped_phase = active.phase
                self._last_interrupted[conversation_id] = {
                    "generation": active.generation,
                    "reason": reason,
                    "phase": active.phase,
                    "interrupted_at": utc_now().isoformat(),
                }
            else:
                self._generations[conversation_id] = current_gen + 1
                self._last_interrupted[conversation_id] = {
                    "generation": current_gen,
                    "reason": reason,
                    "phase": "idle",
                    "interrupted_at": utc_now().isoformat(),
                }
            return {
                "conversation_id": str(conversation_id),
                "interrupted": True,
                "active_turn_cancelled": was_active,
                "cancelled_generation": active.generation if active else current_gen,
                "stopped_phase": stopped_phase or "idle",
                "reason": reason,
            }

    async def finish_turn(self, turn: ActiveVoiceTurn) -> None:
        with self._lock:
            current = self._active_turns.get(turn.conversation_id)
            if current is turn:
                self._active_turns.pop(turn.conversation_id, None)

    async def get_status(self, conversation_id: uuid.UUID) -> dict[str, object]:
        with self._lock:
            active = self._active_turns.get(conversation_id)
            return {
                "current_generation": self._generations.get(conversation_id, 0),
                "active_turn_in_progress": active is not None and not active.is_interrupted(),
                "active_phase": active.phase if active else None,
                "last_interruption": self._last_interrupted.get(conversation_id),
            }


_DEFAULT_VOICE_SESSION_MANAGER = VoiceSessionManager()


def get_voice_session_manager() -> VoiceSessionManager:
    """Return shared in-process voice session interruption manager."""
    return _DEFAULT_VOICE_SESSION_MANAGER
