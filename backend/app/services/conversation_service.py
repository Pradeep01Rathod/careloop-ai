"""Deterministic persistent conversation controller with safety gateway and typed tools."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import re
import time
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.openai_client import (
    AIModelIntentOutput,
    IntentExtractionResult,
    OpenAIIntentClient,
)
from app.ai.rag_service import RAGService
from app.ai.tool_registry import (
    BookAppointmentToolInput,
    CancelAppointmentToolInput,
    FindDoctorsInput,
    GetActionStatusInput,
    GetAppointmentInput,
    GetAvailableSlotsInput,
    HospitalToolRegistry,
    ListDepartmentsInput,
    RequestHumanHandoffInput,
    RescheduleAppointmentToolInput,
)
from app.core.auth import AuthContext
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    CareLoopError,
    ConcurrentBookingConflictError,
    DatabaseUnavailableError,
    InvalidInputError,
    JourneyNotFoundError,
    PatientNotFoundError,
    UnauthorizedError,
    UnknownTransactionOutcomeError,
)
from app.db.base import utc_now
from app.db.exceptions import sanitize_db_error
from app.db.session import managed_transaction
from app.models import AuditEvent, Patient, PatientJourney
from app.repositories.appointment_repository import AppointmentRepository
from app.repositories.recovery_repository import RecoveryRepository
from app.safety.clinical_safety import ClinicalSafetyGateway
from app.schemas.appointment import (
    AppointmentBookRequest,
    AppointmentCancelRequest,
    AppointmentRescheduleRequest,
)
from app.schemas.common import IST, to_ist
from app.schemas.conversation import (
    ConversationMessageRequest,
    ConversationResponse,
    ConversationStartRequest,
    ConversationStatusResponse,
    ConversationTelemetry,
    PendingConfirmationView,
)
from app.schemas.knowledge import KnowledgeSourceRef
from app.schemas.patient import (
    PatientConsentInput,
    PatientIdentifyRequest,
    PatientRegisterRequest,
    normalize_phone,
)
from app.voice.localization import (
    MULTILINGUAL_CHANGE_WORDS,
    MULTILINGUAL_DEPT_ALIASES,
    extract_option_index_from_voice,
    format_localized_turn,
    is_multilingual_no,
    is_multilingual_yes,
)

_STATE_TO_DB_JOURNEY_STATE: dict[str, str] = {
    "GREETING": "STARTED",
    "INTENT_DISCOVERY": "INTENT_CAPTURED",
    "IDENTITY_VERIFICATION": "IDENTITY_PENDING",
    "PATIENT_REGISTRATION": "IDENTITY_PENDING",
    "DEPARTMENT_SELECTION": "INTENT_CAPTURED",
    "DOCTOR_SELECTION": "INTENT_CAPTURED",
    "SLOT_SELECTION": "INTENT_CAPTURED",
    "AWAITING_CONFIRMATION": "AWAITING_CONFIRMATION",
    "EXECUTING_ACTION": "COMMIT_PENDING",
    "PENDING_VERIFICATION": "COMMIT_UNKNOWN",
    "VERIFIED_COMPLETION": "VERIFIED_BOOKING",
    "RECOVERY_IN_PROGRESS": "COMMIT_UNKNOWN",
    "HUMAN_HANDOFF": "HUMAN_HANDOFF",
    "URGENT_ESCALATION": "URGENT_ESCALATION",
}

_PHONE_RE = re.compile(r"(\+?\d[\d\s-]{6,16}\d)")
_MRN_RE = re.compile(r"\b(MRN-[A-Z0-9-]+)\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_TIME_RE = re.compile(r"\b(\d{1,2}:\d{2})\b")
_OPTION_NUM_RE = re.compile(r"^(?:option\s*)?#?(\d{1,2})\.?$", re.IGNORECASE)
_CONFIRM_WORDS = frozenset({"yes", "confirm", "confirmed", "proceed", "book it", "go ahead", "ok", "okay", "sure"})
_DENY_WORDS = frozenset({"no", "cancel", "stop", "don't", "do not", "never mind"})
_BACK_WORDS = frozenset({"back", "go back", "previous", "previous step"})
_CHANGE_WORDS = ("change", "instead", "actually", "different", "switch")


def _extract_phone_from_text(text: str) -> str | None:
    # Avoid misinterpreting YYYY-MM-DD dates as phone numbers
    without_dates = _ISO_DATE_RE.sub(" ", text)
    match = _PHONE_RE.search(without_dates)
    if not match:
        return None
    try:
        return normalize_phone(match.group(1))
    except ValueError:
        return None


def _extract_dob_from_text(text: str) -> date | None:
    match = _ISO_DATE_RE.search(text)
    if not match:
        return None
    try:
        parsed = date.fromisoformat(match.group(1))
        if parsed <= date.today():
            return parsed
    except ValueError:
        return None
    return None


def _extract_mrn_from_text(text: str) -> str | None:
    match = _MRN_RE.search(text)
    return match.group(1).upper() if match else None


def _is_yes(text: str) -> bool:
    return is_multilingual_yes(text)


def _is_no(text: str) -> bool:
    return is_multilingual_no(text)


def _wants_back(text: str) -> bool:
    cleaned = re.sub(r"[^\w\s]", "", text.lower()).strip()
    return cleaned in _BACK_WORDS


def _wants_correction(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in MULTILINGUAL_CHANGE_WORDS)


class ConversationService:
    """Persistent deterministic AI receptionist controller."""

    def __init__(
        self,
        *,
        openai_client: OpenAIIntentClient | None = None,
        safety_gateway: ClinicalSafetyGateway | None = None,
        tool_registry: HospitalToolRegistry | None = None,
        rag_service: RAGService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._ai = openai_client or OpenAIIntentClient(self._settings)
        self._safety = safety_gateway or ClinicalSafetyGateway(self._settings)
        self._tools = tool_registry or HospitalToolRegistry()
        self._rag = rag_service or RAGService(
            safety_gateway=self._safety, settings=self._settings
        )
        self._appt_repo = AppointmentRepository()
        self._recovery_repo = RecoveryRepository()

    def _default_checkpoint(
        self,
        *,
        auth: AuthContext,
        patient: Patient | None = None,
    ) -> dict[str, Any]:
        draft: dict[str, Any] = {}
        if patient is not None:
            draft["patient_id"] = str(patient.id)
            draft["patient_name"] = patient.full_name
            draft["patient_mrn"] = patient.mrn
        elif auth.actor_type == "PATIENT":
            draft["patient_id"] = str(auth.actor_id)
        return {
            "logical_state": "GREETING",
            "previous_logical_state": None,
            "active_intent": None,
            "turn_seq": 0,
            "draft": draft,
            "last_options": [],
            "pending_confirmation": None,
            "verified_action_result": None,
            "recovery_status": None,
            "handoff_status": None,
            "next_required_information": "how_can_i_help",
            "processed_messages": {},
        }

    def _build_response(
        self,
        journey: PatientJourney,
        cp: dict[str, Any],
        *,
        assistant_response: str,
        duplicate_replay: bool = False,
        message_id: str | None = None,
        telemetry: ConversationTelemetry | None = None,
    ) -> ConversationResponse:
        pending_raw = cp.get("pending_confirmation")
        pending_view = (
            PendingConfirmationView.model_validate(pending_raw)
            if isinstance(pending_raw, dict)
            else None
        )
        sources_raw = cp.get("last_knowledge_sources") or []
        sources_view = [
            KnowledgeSourceRef.model_validate(s)
            for s in sources_raw
            if isinstance(s, dict)
        ]
        return ConversationResponse(
            conversation_id=journey.id,
            journey_id=journey.id,
            hospital_id=journey.hospital_id,
            patient_id=journey.patient_id,
            language=journey.language or "en",
            current_state=str(cp.get("logical_state") or "GREETING"),
            previous_state=cp.get("previous_logical_state"),
            db_journey_state=journey.current_state,
            active_intent=cp.get("active_intent"),
            assistant_response=assistant_response,
            next_required_information=cp.get("next_required_information"),
            pending_confirmation=pending_view,
            verified_action_result=cp.get("verified_action_result"),
            recovery_status=cp.get("recovery_status"),
            handoff_status=cp.get("handoff_status"),
            knowledge_sources=sources_view,
            duplicate_replay=duplicate_replay,
            message_id=message_id,
            telemetry=telemetry or ConversationTelemetry(),
        )

    def _authorize_journey_access(
        self, auth: AuthContext, journey: PatientJourney
    ) -> None:
        auth.require_hospital(journey.hospital_id)
        if auth.actor_type == "PATIENT":
            if journey.patient_id is not None and journey.patient_id != auth.actor_id:
                raise UnauthorizedError(
                    "Patients may only access their own conversations."
                )

    async def start_conversation(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        payload: ConversationStartRequest,
    ) -> ConversationResponse:
        target_hospital = payload.hospital_id or auth.hospital_id
        auth.require_hospital(target_hospital)

        resolved_patient_id: uuid.UUID | None = payload.patient_id
        if auth.actor_type == "PATIENT":
            if resolved_patient_id is not None and resolved_patient_id != auth.actor_id:
                raise UnauthorizedError(
                    "Patients may only start conversations for themselves."
                )
            resolved_patient_id = auth.actor_id

        with session_factory() as session:
            with managed_transaction(session):
                patient_obj: Patient | None = None
                if resolved_patient_id is not None:
                    patient_obj = session.execute(
                        select(Patient).where(
                            Patient.id == resolved_patient_id,
                            Patient.hospital_id == target_hospital,
                            Patient.is_active.is_(True),
                        )
                    ).scalar_one_or_none()
                    if patient_obj is None:
                        raise PatientNotFoundError()

                cp = self._default_checkpoint(auth=auth, patient=patient_obj)
                journey = PatientJourney(
                    hospital_id=target_hospital,
                    patient_id=resolved_patient_id,
                    channel=payload.channel,
                    current_state="STARTED",
                    language=payload.language,
                    urgency_level="ROUTINE",
                    checkpoint_data=cp,
                )
                session.add(journey)
                session.flush()
                self._recovery_repo.add_audit_event(
                    session,
                    AuditEvent(
                        hospital_id=target_hospital,
                        journey_id=journey.id,
                        actor_type=auth.actor_type,
                        actor_id=auth.actor_id,
                        event_type="CONVERSATION_STARTED",
                        entity_type="patient_journey",
                        entity_id=journey.id,
                        details={"channel": payload.channel},
                    ),
                )
                conversation_id = journey.id

        if payload.initial_message:
            return await self.process_message(
                session_factory,
                auth=auth,
                conversation_id=conversation_id,
                payload=ConversationMessageRequest(
                    message=payload.initial_message,
                    message_id=payload.message_id,
                ),
            )

        with session_factory() as session:
            journey = session.get(PatientJourney, conversation_id)
            assert journey is not None
            lang = journey.language or "en"
            welcome_en = (
                "Welcome to NavaCare General Hospital (Synthetic Demo). "
                "I can help you register as a new patient, verify your record, "
                "book, reschedule, or cancel an appointment. How may I assist you today?"
            )
            return self._build_response(
                journey,
                dict(journey.checkpoint_data or {}),
                assistant_response=format_localized_turn(
                    "welcome_start", lang, fallback_en=welcome_en
                ),
            )

    def get_conversation(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        conversation_id: uuid.UUID,
    ) -> ConversationResponse:
        with session_factory() as session:
            journey = session.get(PatientJourney, conversation_id)
            if journey is None:
                raise JourneyNotFoundError("Conversation was not found.")
            self._authorize_journey_access(auth, journey)
            cp = dict(journey.checkpoint_data or {})
            last_msg = cp.get("last_assistant_response") or (
                "Conversation ready. How may I assist you?"
            )
            return self._build_response(journey, cp, assistant_response=str(last_msg))

    def get_conversation_status(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        conversation_id: uuid.UUID,
    ) -> ConversationStatusResponse:
        with session_factory() as session:
            journey = session.get(PatientJourney, conversation_id)
            if journey is None:
                raise JourneyNotFoundError("Conversation was not found.")
            self._authorize_journey_access(auth, journey)
            cp = dict(journey.checkpoint_data or {})
            pending_raw = cp.get("pending_confirmation")
            pending_view = (
                PendingConfirmationView.model_validate(pending_raw)
                if isinstance(pending_raw, dict)
                else None
            )
            return ConversationStatusResponse(
                conversation_id=journey.id,
                journey_id=journey.id,
                hospital_id=journey.hospital_id,
                patient_id=journey.patient_id,
                language=journey.language or "en",
                current_state=str(cp.get("logical_state") or "GREETING"),
                db_journey_state=journey.current_state,
                active_intent=cp.get("active_intent"),
                urgency_level=journey.urgency_level,
                requires_human_handoff=journey.requires_human_handoff,
                next_required_information=cp.get("next_required_information"),
                pending_confirmation=pending_view,
                verified_action_result=cp.get("verified_action_result"),
                recovery_status=cp.get("recovery_status"),
                handoff_status=cp.get("handoff_status"),
                last_activity_at=journey.last_activity_at,
            )

    def _invalidate_confirmation(self, cp: dict[str, Any]) -> None:
        cp["pending_confirmation"] = None

    def _set_state(
        self, journey: PatientJourney, cp: dict[str, Any], new_state: str
    ) -> None:
        old_logical = str(cp.get("logical_state") or "GREETING")
        if old_logical != new_state:
            cp["previous_logical_state"] = old_logical
            cp["logical_state"] = new_state
        db_state = _STATE_TO_DB_JOURNEY_STATE.get(new_state, "INTENT_CAPTURED")
        if new_state == "VERIFIED_COMPLETION":
            intent = cp.get("active_intent")
            if intent == "RESCHEDULE_APPOINTMENT":
                db_state = "RESCHEDULED"
            elif intent == "CANCEL_APPOINTMENT":
                db_state = "CANCELLED"
            elif intent in {"NEW_PATIENT_REGISTRATION", "RETURNING_PATIENT_IDENTIFICATION"}:
                db_state = "IDENTITY_VERIFIED"
            else:
                db_state = "VERIFIED_BOOKING"
        journey.previous_state = journey.current_state
        journey.current_state = db_state

    def _record_processed_message(
        self,
        cp: dict[str, Any],
        message_id: str | None,
        response: ConversationResponse,
    ) -> None:
        if not message_id:
            return
        processed = dict(cp.get("processed_messages") or {})
        # Keep bounded cache of last 25 message responses without storing raw user input
        if len(processed) >= 25:
            oldest_key = next(iter(processed))
            processed.pop(oldest_key, None)
        processed[message_id] = response.model_dump(mode="json")
        cp["processed_messages"] = processed

    def _fallback_parse_intent(
        self,
        text: str,
        *,
        current_state: str,
        active_intent: str | None,
    ) -> AIModelIntentOutput:
        """Deterministic fallback intent parser when OpenAI is unavailable or returns invalid output."""
        lowered = text.lower().strip()
        phone_hint = _extract_phone_from_text(text)
        dob_obj = _extract_dob_from_text(text)
        mrn_hint = _extract_mrn_from_text(text)

        conf: str = "none"
        if _is_yes(text):
            conf = "confirm"
        elif _wants_back(text):
            conf = "back"
        elif _wants_correction(text):
            conf = "correct"
        elif _is_no(text):
            conf = "deny"

        intent = "UNKNOWN"
        if any(w in lowered for w in ("hello", "hi", "hey", "good morning", "good evening", "ನಮಸ್ಕಾರ", "नमस्ते")):
            intent = "GREETING"
        elif "status" in lowered or "check my" in lowered or ("verify" in lowered and "booking" in lowered) or "ಸ್ಥಿತಿ" in lowered or "स्थिति" in lowered:
            intent = "CHECK_ACTION_STATUS"
        elif "human" in lowered or "staff" in lowered or "agent" in lowered or "representative" in lowered or "speak to" in lowered or "ಸಿಬ್ಬಂದಿ" in lowered or "स्टाफ" in lowered:
            intent = "HUMAN_ASSISTANCE"
        elif "reschedule" in lowered or "move my appointment" in lowered or "ಮರುನಿಗದಿ" in lowered or "रीशेड्यूल" in lowered:
            intent = "RESCHEDULE_APPOINTMENT"
        elif ("cancel" in lowered and "appointment" in lowered) or "ರದ್ದು" in lowered or "रद्द" in lowered:
            intent = "CANCEL_APPOINTMENT"
        elif "new patient" in lowered or "register" in lowered or "ಹೊಸ ರೋಗಿ" in lowered or "नया रोगी" in lowered:
            intent = "NEW_PATIENT_REGISTRATION"
        elif "returning" in lowered or "existing patient" in lowered or (mrn_hint and dob_obj):
            intent = "RETURNING_PATIENT_IDENTIFICATION"
        elif "book" in lowered or "appointment" in lowered or "schedule" in lowered or "ಅಪಾಯಿಂಟ್" in lowered or "ಬುಕ್" in lowered or "अपॉइंटमेंट" in lowered or "बुक" in lowered:
            intent = "BOOK_APPOINTMENT"
        elif "department" in lowered or "ವಿಭಾಗ" in lowered or "विभाग" in lowered:
            intent = "FIND_DEPARTMENT"
        elif "doctor" in lowered or "ವೈದ್ಯ" in lowered or "डॉक्टर" in lowered:
            intent = "FIND_DOCTOR"
        elif "slot" in lowered or "available" in lowered or "availability" in lowered or "ಸಮಯ" in lowered or "स्लॉट" in lowered:
            intent = "CHECK_AVAILABILITY"
        elif any(w in lowered for w in ("billing", "insurance", "policy", "visiting hours", "lab report", "report", "ecg", "fasting", "prepare", "preparation", "timings", "hours", "upi", "fee", "cafeteria", "parking")):
            intent = "GENERAL_HOSPITAL_QUERY"
        elif active_intent:
            intent = active_intent

        return AIModelIntentOutput(
            intent=intent,  # type: ignore[arg-type]
            confidence=0.6,
            confirmation_decision=conf,  # type: ignore[arg-type]
            phone_hint=phone_hint,
            mrn_hint=mrn_hint,
            dob_hint=dob_obj.isoformat() if dob_obj else None,
        )

    def _run_tool(
        self,
        tool_name: str,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        current_state: str,
        raw_input: dict[str, Any],
        explicitly_confirmed: bool = False,
    ) -> Any:
        return self._tools.execute(
            tool_name,
            session_factory=session_factory,
            auth=auth,
            current_state=current_state,
            raw_input=raw_input,
            explicitly_confirmed=explicitly_confirmed,
        )

    def _match_department(
        self,
        depts: list[Any],
        *,
        text: str,
        hint: str | None,
    ) -> tuple[Any | None, list[Any]]:
        idx = extract_option_index_from_voice(text)
        if idx is not None and 0 <= idx < len(depts):
            return depts[idx], []
        search_space = f"{hint or ''} {text}".lower()
        for alias, code in MULTILINGUAL_DEPT_ALIASES.items():
            if alias in search_space:
                match = next((d for d in depts if d.code.upper() == code), None)
                if match is not None:
                    return match, []
        exact = [
            d
            for d in depts
            if re.search(rf"\b{re.escape(d.code.lower())}\b", search_space)
            or d.name.lower() in search_space
        ]
        if len(exact) == 1:
            return exact[0], []
        if len(exact) > 1:
            return None, exact
        # Partial token match
        tokens = [t for t in re.findall(r"[a-z]{4,}", search_space) if t not in {"book", "appointment", "department", "doctor", "want", "need", "please", "with"}]
        partial = [
            d
            for d in depts
            if any(t in d.name.lower() or t in (d.description or "").lower() for t in tokens)
        ]
        if len(partial) == 1:
            return partial[0], []
        if len(partial) > 1:
            return None, partial
        return None, []

    def _match_doctor(
        self,
        doctors: list[Any],
        *,
        text: str,
        hint: str | None,
        last_options: list[dict[str, str]],
    ) -> tuple[Any | None, list[Any]]:
        idx = extract_option_index_from_voice(text)
        if idx is not None and last_options and 0 <= idx < len(last_options):
            target_id = last_options[idx].get("id")
            match = next((d for d in doctors if str(d.id) == target_id), None)
            if match is not None:
                return match, []
        search_space = f"{hint or ''} {text}".lower()
        exact = [
            d
            for d in doctors
            if d.employee_code.lower() in search_space
            or d.full_name.lower() in search_space
        ]
        if len(exact) == 1:
            return exact[0], []
        # Match by surname or distinctive name token
        cleaned_tokens = [
            t
            for t in re.findall(r"[a-z]{3,}", search_space)
            if t not in {"doctor", "book", "with", "synthetic", "please", "select", "want", "appointment"}
        ]
        matches = [
            d for d in doctors if any(t in d.full_name.lower() for t in cleaned_tokens)
        ]
        if len(matches) == 1:
            return matches[0], []
        if len(matches) > 1:
            return None, matches
        return None, []

    def _match_slot(
        self,
        slots: list[Any],
        *,
        text: str,
        date_hint: str | None,
        time_hint: str | None,
        last_options: list[dict[str, str]],
    ) -> Any | None:
        idx = extract_option_index_from_voice(text)
        if idx is not None and last_options and 0 <= idx < len(last_options):
            target_id = last_options[idx].get("id")
            match = next((s for s in slots if str(s.id) == target_id), None)
            if match is not None:
                return match

        date_str = None
        iso_m = _ISO_DATE_RE.search(text)
        if iso_m:
            date_str = iso_m.group(1)
        elif date_hint and _ISO_DATE_RE.match(date_hint):
            date_str = date_hint
        elif "tomorrow" in text.lower() or (date_hint and "tomorrow" in date_hint.lower()):
            date_str = (datetime.now(IST).date() + timedelta(days=1)).isoformat()

        time_str = None
        tm = _TIME_RE.search(text)
        if tm:
            hh, mm = tm.group(1).split(":")
            time_str = f"{int(hh):02d}:{mm}"
        elif time_hint:
            tm2 = _TIME_RE.search(time_hint)
            if tm2:
                hh, mm = tm2.group(1).split(":")
                time_str = f"{int(hh):02d}:{mm}"

        candidates = slots
        if date_str:
            candidates = [
                s for s in candidates if to_ist(s.slot_start).date().isoformat() == date_str
            ]
        if time_str:
            candidates = [
                s for s in candidates if to_ist(s.slot_start).strftime("%H:%M") == time_str
            ]
        if len(candidates) == 1:
            return candidates[0]
        if time_str and len(candidates) > 1:
            return candidates[0]
        return None

    def _transition_to_slot_or_doctor_or_dept(
        self,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        journey: PatientJourney,
        cp: dict[str, Any],
        user_text: str,
        ai_out: AIModelIntentOutput,
    ) -> tuple[str, str]:
        """Advance booking/reschedule selection one focused question at a time."""
        draft = cp["draft"]
        hosp_id = journey.hospital_id

        # Handle Reschedule / Cancel appointment resolution first
        if cp.get("active_intent") in {"RESCHEDULE_APPOINTMENT", "CANCEL_APPOINTMENT"}:
            if not draft.get("appointment_id"):
                with session_factory() as session:
                    appts = self._appt_repo.list_patient_confirmed_appointments(
                        session,
                        hospital_id=hosp_id,
                        patient_id=uuid.UUID(str(draft["patient_id"])),
                    )
                if not appts:
                    self._set_state(journey, cp, "INTENT_DISCOVERY")
                    cp["active_intent"] = None
                    cp["next_required_information"] = "how_can_i_help"
                    return (
                        "I did not find any active confirmed appointments under your record to modify. "
                        "Would you like to book a new appointment instead?",
                        "how_can_i_help",
                    )
                if len(appts) > 1:
                    opt_m = _OPTION_NUM_RE.match(user_text.strip())
                    chosen = None
                    if opt_m:
                        idx = int(opt_m.group(1)) - 1
                        if 0 <= idx < len(appts):
                            chosen = appts[idx]
                    if chosen is None:
                        lines = [
                            f"{i + 1}. {a[0].booking_reference} with {a[3].full_name} on {to_ist(a[4].slot_start).strftime('%Y-%m-%d %H:%M IST')}"
                            for i, a in enumerate(appts[:5])
                        ]
                        cp["last_options"] = [{"id": str(a[0].id)} for a in appts[:5]]
                        return (
                            "Which active appointment would you like to update? Please reply with the option number:\n"
                            + "\n".join(lines),
                            "appointment_selection",
                        )
                    appt, _h, dept, doc, slot = chosen
                else:
                    appt, _h, dept, doc, slot = appts[0]

                draft["appointment_id"] = str(appt.id)
                draft["booking_reference"] = appt.booking_reference
                draft["department_id"] = str(dept.id)
                draft["department_name"] = dept.name
                draft["doctor_id"] = str(doc.id)
                draft["doctor_name"] = doc.full_name
                draft["current_slot_start"] = to_ist(slot.slot_start).strftime("%Y-%m-%d %H:%M IST")

            if cp.get("active_intent") == "CANCEL_APPOINTMENT":
                idemp_key = f"conv-cancel-{journey.id}-{cp['turn_seq']}-{uuid.uuid4().hex[:8]}"
                summary = (
                    f"Cancel appointment {draft['booking_reference']} with {draft['doctor_name']} "
                    f"scheduled at {draft['current_slot_start']}."
                )
                cp["pending_confirmation"] = {
                    "action_type": "CANCEL_APPOINTMENT",
                    "summary": summary,
                    "idempotency_key": idemp_key,
                    "details": {
                        "appointment_id": draft["appointment_id"],
                        "booking_reference": draft["booking_reference"],
                    },
                }
                self._set_state(journey, cp, "AWAITING_CONFIRMATION")
                cp["next_required_information"] = "explicit_confirmation"
                return (
                    f"Please confirm: {summary} Reply 'yes' to confirm cancellation or 'no' to keep your appointment.",
                    "explicit_confirmation",
                )

        # Department Selection (for booking)
        if not draft.get("department_id"):
            dept_hint = ai_out.department_hint or draft.pop("pending_department_hint", None)
            depts_out = self._run_tool(
                "list_departments",
                session_factory=session_factory,
                auth=auth,
                current_state=cp["logical_state"],
                raw_input={"hospital_id": str(hosp_id)},
            )
            matched, ambiguous = self._match_department(
                depts_out.items, text=user_text, hint=dept_hint
            )
            if ambiguous:
                lines = [f"{i + 1}. {d.name}" for i, d in enumerate(ambiguous)]
                cp["last_options"] = [{"id": str(d.id)} for d in ambiguous]
                self._set_state(journey, cp, "DEPARTMENT_SELECTION")
                cp["next_required_information"] = "department_selection"
                return (
                    "Multiple departments match your request. Which department would you prefer?\n"
                    + "\n".join(lines),
                    "department_selection",
                )
            if matched is None:
                lines = [f"{i + 1}. {d.name}" for i, d in enumerate(depts_out.items)]
                cp["last_options"] = [{"id": str(d.id)} for d in depts_out.items]
                self._set_state(journey, cp, "DEPARTMENT_SELECTION")
                cp["next_required_information"] = "department_selection"
                return (
                    format_localized_turn(
                        "ask_department",
                        journey.language or "en",
                        fallback_en=(
                            "Which clinical department would you like to visit? Please reply with the name or number:\n"
                            + "\n".join(lines)
                        ),
                        options="\n".join(lines),
                    ),
                    "department_selection",
                )
            draft["department_id"] = str(matched.id)
            draft["department_name"] = matched.name
            draft["department_code"] = matched.code
            cp["last_options"] = []

        # Doctor Selection
        if not draft.get("doctor_id"):
            doc_hint = ai_out.doctor_hint or draft.pop("pending_doctor_hint", None)
            docs_out = self._run_tool(
                "find_doctors",
                session_factory=session_factory,
                auth=auth,
                current_state=cp["logical_state"],
                raw_input={
                    "hospital_id": str(hosp_id),
                    "department_id": draft["department_id"],
                },
            )
            matched_doc, ambiguous_docs = self._match_doctor(
                docs_out.items,
                text=user_text,
                hint=doc_hint,
                last_options=cp.get("last_options") or [],
            )
            if ambiguous_docs:
                lines = [
                    f"{i + 1}. {d.full_name} ({d.specialization})"
                    for i, d in enumerate(ambiguous_docs)
                ]
                cp["last_options"] = [{"id": str(d.id)} for d in ambiguous_docs]
                self._set_state(journey, cp, "DOCTOR_SELECTION")
                cp["next_required_information"] = "doctor_selection"
                return (
                    "Multiple doctors match that name. Which doctor would you like?\n"
                    + "\n".join(lines),
                    "doctor_selection",
                )
            if matched_doc is None:
                lines = [
                    f"{i + 1}. {d.full_name} — {d.specialization}"
                    for i, d in enumerate(docs_out.items)
                ]
                cp["last_options"] = [{"id": str(d.id)} for d in docs_out.items]
                self._set_state(journey, cp, "DOCTOR_SELECTION")
                cp["next_required_information"] = "doctor_selection"
                return (
                    format_localized_turn(
                        "ask_doctor",
                        journey.language or "en",
                        fallback_en=(
                            f"Available doctors in {draft['department_name']}:\n"
                            + "\n".join(lines)
                            + "\nWhich doctor would you like to consult?"
                        ),
                        department_name=draft["department_name"],
                        options="\n".join(lines),
                    ),
                    "doctor_selection",
                )
            draft["doctor_id"] = str(matched_doc.id)
            draft["doctor_name"] = matched_doc.full_name
            cp["last_options"] = []

        # Slot Selection (for BOOK_APPOINTMENT or RESCHEDULE_APPOINTMENT)
        target_slot_key = (
            "new_slot_id"
            if cp.get("active_intent") == "RESCHEDULE_APPOINTMENT"
            else "slot_id"
        )
        if not draft.get(target_slot_key):
            slots_out = self._run_tool(
                "get_available_slots",
                session_factory=session_factory,
                auth=auth,
                current_state=cp["logical_state"],
                raw_input={
                    "hospital_id": str(hosp_id),
                    "department_id": draft["department_id"],
                    "doctor_id": draft["doctor_id"],
                    "limit": 20,
                },
            )
            available_items = list(slots_out.items)
            if cp.get("active_intent") == "RESCHEDULE_APPOINTMENT":
                # Exclude current slot if somehow listed
                available_items = [
                    s
                    for s in available_items
                    if to_ist(s.slot_start).strftime("%Y-%m-%d %H:%M IST")
                    != draft.get("current_slot_start")
                ]
            if not available_items:
                self._set_state(journey, cp, "DOCTOR_SELECTION")
                draft.pop("doctor_id", None)
                draft.pop("doctor_name", None)
                return (
                    f"No future available slots were found for {draft['doctor_name']}. "
                    "Would you like to choose another doctor or request staff assistance?",
                    "doctor_selection",
                )

            matched_slot = self._match_slot(
                available_items,
                text=user_text,
                date_hint=ai_out.preferred_date_hint,
                time_hint=ai_out.preferred_time_hint,
                last_options=cp.get("last_options") or [],
            )
            if matched_slot is None:
                top_slots = available_items[:6]
                lines = [
                    f"{i + 1}. {to_ist(s.slot_start).strftime('%Y-%m-%d %H:%M IST')}"
                    for i, s in enumerate(top_slots)
                ]
                cp["last_options"] = [{"id": str(s.id)} for s in top_slots]
                self._set_state(journey, cp, "SLOT_SELECTION")
                cp["next_required_information"] = "slot_selection"
                return (
                    format_localized_turn(
                        "ask_slot",
                        journey.language or "en",
                        fallback_en=(
                            f"Available future slots for {draft['doctor_name']} (Asia/Kolkata):\n"
                            + "\n".join(lines)
                            + "\nWhich slot number or date/time would you like?"
                        ),
                        doctor_name=draft["doctor_name"],
                        options="\n".join(lines),
                    ),
                    "slot_selection",
                )

            slot_ist = to_ist(matched_slot.slot_start).strftime("%Y-%m-%d %H:%M IST")
            draft[target_slot_key] = str(matched_slot.id)
            draft[f"{target_slot_key}_start"] = slot_ist
            cp["last_options"] = []

        # Build explicit confirmation summary
        if cp.get("active_intent") == "RESCHEDULE_APPOINTMENT":
            idemp_key = f"conv-resched-{journey.id}-{cp['turn_seq']}-{uuid.uuid4().hex[:8]}"
            summary = (
                f"Reschedule appointment {draft['booking_reference']} with {draft['doctor_name']} "
                f"from {draft['current_slot_start']} to {draft['new_slot_id_start']}."
            )
            cp["pending_confirmation"] = {
                "action_type": "RESCHEDULE_APPOINTMENT",
                "summary": summary,
                "idempotency_key": idemp_key,
                "details": {
                    "appointment_id": draft["appointment_id"],
                    "new_slot_id": draft["new_slot_id"],
                    "new_slot_start": draft["new_slot_id_start"],
                },
            }
        else:
            idemp_key = f"conv-book-{journey.id}-{cp['turn_seq']}-{uuid.uuid4().hex[:8]}"
            summary = (
                f"Book {draft['department_name']} appointment with {draft['doctor_name']} "
                f"on {draft['slot_id_start']} for patient {draft.get('patient_name', draft['patient_id'])}."
            )
            cp["pending_confirmation"] = {
                "action_type": "BOOK_APPOINTMENT",
                "summary": summary,
                "idempotency_key": idemp_key,
                "details": {
                    "hospital_id": str(hosp_id),
                    "patient_id": draft["patient_id"],
                    "department_id": draft["department_id"],
                    "doctor_id": draft["doctor_id"],
                    "slot_id": draft["slot_id"],
                    "slot_start": draft["slot_id_start"],
                },
            }

        self._set_state(journey, cp, "AWAITING_CONFIRMATION")
        cp["next_required_information"] = "explicit_confirmation"
        if cp.get("active_intent") == "RESCHEDULE_APPOINTMENT":
            confirm_msg = f"Please confirm: {summary} Reply 'yes' to confirm, or tell me what you would like to change."
        else:
            confirm_msg = format_localized_turn(
                "ask_confirm_book",
                journey.language or "en",
                fallback_en=(
                    f"Please confirm: {summary} Reply 'yes' to confirm, or tell me what you would like to change."
                ),
                patient_name=draft.get("patient_name", draft["patient_id"]),
                department_name=draft["department_name"],
                doctor_name=draft["doctor_name"],
                slot_start=draft["slot_id_start"],
            )
        return (confirm_msg, "explicit_confirmation")

    def _handle_registration_turn(
        self,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        journey: PatientJourney,
        cp: dict[str, Any],
        user_text: str,
        ai_out: AIModelIntentOutput,
    ) -> tuple[str, str]:
        draft = cp["draft"]
        self._set_state(journey, cp, "PATIENT_REGISTRATION")

        # Extract surface values from current turn
        if not draft.get("reg_full_name"):
            candidate_name = ai_out.patient_name_hint
            if not candidate_name and not _extract_phone_from_text(user_text) and not _extract_dob_from_text(user_text):
                # Accept clean name input when specifically prompted
                if cp.get("next_required_information") == "patient_full_name":
                    candidate_name = " ".join(user_text.strip().split())
            if candidate_name and len(candidate_name) >= 2:
                draft["reg_full_name"] = candidate_name

        if not draft.get("reg_phone"):
            phone = ai_out.phone_hint or _extract_phone_from_text(user_text)
            if phone:
                try:
                    draft["reg_phone"] = normalize_phone(phone)
                except ValueError:
                    pass

        if not draft.get("reg_dob"):
            dob_val = _extract_dob_from_text(ai_out.dob_hint or "") or _extract_dob_from_text(user_text)
            if dob_val:
                draft["reg_dob"] = dob_val.isoformat()

        if cp.get("next_required_information") == "registration_consent":
            if _is_yes(user_text) or ai_out.confirmation_decision == "confirm":
                draft["reg_consent_granted"] = True
            elif _is_no(user_text):
                return (
                    "Appointment orchestration consent is required to register and schedule appointments. "
                    "Would you like to grant consent, or speak with reception staff?",
                    "registration_consent",
                )

        # Ask one focused question at a time
        if not draft.get("reg_full_name"):
            cp["next_required_information"] = "patient_full_name"
            return ("What is the patient's full name?", "patient_full_name")

        if not draft.get("reg_phone"):
            cp["next_required_information"] = "patient_phone"
            return (
                f"Thank you, {draft['reg_full_name']}. What is the patient's phone number (e.g. +91-98000-12345)?",
                "patient_phone",
            )

        if not draft.get("reg_dob"):
            cp["next_required_information"] = "patient_dob"
            return (
                "What is the patient's date of birth in YYYY-MM-DD format?",
                "patient_dob",
            )

        if not draft.get("reg_consent_granted"):
            cp["next_required_information"] = "registration_consent"
            return (
                "Do you grant consent for NavaCare General Hospital (Synthetic Demo) to store this synthetic profile and coordinate appointments? (Reply 'yes' to confirm)",
                "registration_consent",
            )

        # Register via allowlisted tool
        reg_req = PatientRegisterRequest(
            hospital_id=journey.hospital_id,
            full_name=draft["reg_full_name"],
            phone=draft["reg_phone"],
            date_of_birth=date.fromisoformat(draft["reg_dob"]),
            is_synthetic=True,
            consents=[
                PatientConsentInput(
                    consent_type="APPOINTMENT_ORCHESTRATION",
                    status="GRANTED",
                    policy_version="v1",
                    channel="DESK" if journey.channel == "DESK" else "WEB",
                )
            ],
        )
        reg_out = self._run_tool(
            "register_patient",
            session_factory=session_factory,
            auth=auth,
            current_state="PATIENT_REGISTRATION",
            raw_input=reg_req.model_dump(mode="json"),
            explicitly_confirmed=True,
        )
        patient = reg_out.patient
        journey.patient_id = patient.id
        draft["patient_id"] = str(patient.id)
        draft["patient_name"] = patient.full_name
        draft["patient_mrn"] = patient.mrn
        cp["verified_action_result"] = {
            "action": "PATIENT_REGISTERED",
            "patient_id": str(patient.id),
            "mrn": patient.mrn,
        }
        cp["active_intent"] = "BOOK_APPOINTMENT"
        self._set_state(journey, cp, "DEPARTMENT_SELECTION")
        # Prompt for department (one focused question)
        depts_out = self._run_tool(
            "list_departments",
            session_factory=session_factory,
            auth=auth,
            current_state="DEPARTMENT_SELECTION",
            raw_input={"hospital_id": str(journey.hospital_id)},
        )
        lines = [f"{i + 1}. {d.name}" for i, d in enumerate(depts_out.items)]
        cp["last_options"] = [{"id": str(d.id)} for d in depts_out.items]
        cp["next_required_information"] = "department_selection"
        return (
            f"Registration verified for {patient.full_name} (MRN: {patient.mrn}). "
            "Which clinical department would you like to book an appointment with?\n"
            + "\n".join(lines),
            "department_selection",
        )

    def _handle_identification_turn(
        self,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        journey: PatientJourney,
        cp: dict[str, Any],
        user_text: str,
        ai_out: AIModelIntentOutput,
    ) -> tuple[str, str]:
        draft = cp["draft"]
        self._set_state(journey, cp, "IDENTITY_VERIFICATION")

        phone = (
            _extract_phone_from_text(ai_out.phone_hint)
            if ai_out.phone_hint
            else None
        ) or _extract_phone_from_text(user_text)
        mrn = ai_out.mrn_hint or _extract_mrn_from_text(user_text)
        dob = _extract_dob_from_text(ai_out.dob_hint or "") or _extract_dob_from_text(user_text)

        if phone and not (dob and cp.get("next_required_information") == "date_of_birth"):
            try:
                draft["id_phone"] = normalize_phone(phone)
            except ValueError:
                pass
        if mrn:
            draft["id_mrn"] = mrn.upper()
        if dob:
            draft["id_dob"] = dob.isoformat()

        has_primary = bool(draft.get("id_phone") or draft.get("id_mrn"))
        has_secondary = bool(draft.get("id_dob") or (draft.get("id_phone") and draft.get("id_mrn")))

        if not has_primary:
            cp["next_required_information"] = "phone_or_mrn"
            return (
                format_localized_turn(
                    "ask_phone_or_mrn",
                    journey.language or "en",
                    fallback_en=(
                        "To verify your synthetic patient record (never by name alone), please provide your registered phone number or MRN."
                    ),
                ),
                "phone_or_mrn",
            )
        if not has_secondary:
            cp["next_required_information"] = "date_of_birth"
            return (
                format_localized_turn(
                    "ask_dob",
                    journey.language or "en",
                    fallback_en=(
                        "Thank you. As a second verification factor, please provide your date of birth (YYYY-MM-DD)."
                    ),
                ),
                "date_of_birth",
            )

        try:
            id_req = PatientIdentifyRequest(
                hospital_id=journey.hospital_id,
                phone=draft.get("id_phone"),
                mrn=draft.get("id_mrn"),
                date_of_birth=date.fromisoformat(draft["id_dob"]) if draft.get("id_dob") else None,
            )
            id_out = self._run_tool(
                "identify_patient",
                session_factory=session_factory,
                auth=auth,
                current_state="IDENTITY_VERIFICATION",
                raw_input=id_req.model_dump(mode="json"),
            )
        except PatientNotFoundError:
            draft.pop("id_phone", None)
            draft.pop("id_mrn", None)
            draft.pop("id_dob", None)
            cp["next_required_information"] = "phone_or_mrn"
            return (
                "No active patient record matched those verification details. "
                "Please re-enter your registered phone number (or MRN) and date of birth, "
                "or let me know if you are a new patient.",
                "phone_or_mrn",
            )

        patient = id_out.patient
        journey.patient_id = patient.id
        draft["patient_id"] = str(patient.id)
        draft["patient_name"] = patient.full_name
        draft["patient_mrn"] = patient.mrn

        if cp.get("active_intent") in {"RESCHEDULE_APPOINTMENT", "CANCEL_APPOINTMENT", "BOOK_APPOINTMENT"}:
            return self._transition_to_slot_or_doctor_or_dept(
                session_factory=session_factory,
                auth=auth,
                journey=journey,
                cp=cp,
                user_text="",
                ai_out=ai_out,
            )

        self._set_state(journey, cp, "INTENT_DISCOVERY")
        cp["next_required_information"] = "how_can_i_help"
        return (
            f"Identity verified for {patient.full_name} ({patient.mrn}). "
            "Would you like to book, reschedule, or cancel an appointment?",
            "how_can_i_help",
        )

    def _execute_confirmed_mutation(
        self,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        journey: PatientJourney,
        cp: dict[str, Any],
    ) -> tuple[str, str]:
        pending = cp.get("pending_confirmation")
        assert isinstance(pending, dict)
        action_type = pending["action_type"]
        idemp_key = pending["idempotency_key"]
        details = pending["details"]
        self._set_state(journey, cp, "EXECUTING_ACTION")

        try:
            if action_type == "BOOK_APPOINTMENT":
                tool_in = BookAppointmentToolInput(
                    request=AppointmentBookRequest(
                        hospital_id=uuid.UUID(details["hospital_id"]),
                        patient_id=uuid.UUID(details["patient_id"]),
                        department_id=uuid.UUID(details["department_id"]),
                        doctor_id=uuid.UUID(details["doctor_id"]),
                        slot_id=uuid.UUID(details["slot_id"]),
                        journey_id=journey.id,
                        channel=journey.channel,  # type: ignore[arg-type]
                    ),
                    idempotency_key=idemp_key,
                )
                out = self._run_tool(
                    "book_appointment",
                    session_factory=session_factory,
                    auth=auth,
                    current_state="EXECUTING_ACTION",
                    raw_input=tool_in.model_dump(mode="json"),
                    explicitly_confirmed=True,
                )
                appt = out.appointment
                slot_ist = to_ist(appt.slot.slot_start).strftime("%Y-%m-%d %H:%M IST")
                cp["pending_confirmation"] = None
                cp["verified_action_result"] = {
                    "action_intent_id": str(out.action_intent_id),
                    "appointment_id": str(appt.id),
                    "booking_reference": appt.booking_reference,
                    "status": appt.status,
                    "doctor_name": appt.doctor.full_name,
                    "department_name": appt.department.name,
                    "slot_start_ist": slot_ist,
                }
                cp["recovery_status"] = None
                self._set_state(journey, cp, "VERIFIED_COMPLETION")
                cp["next_required_information"] = None
                return (
                    format_localized_turn(
                        "verified_booking",
                        journey.language or "en",
                        fallback_en=(
                            f"Confirmed: Your {appt.department.name} appointment with {appt.doctor.full_name} "
                            f"on {slot_ist} is verified and booked. Booking Reference: {appt.booking_reference}."
                        ),
                        department_name=appt.department.name,
                        doctor_name=appt.doctor.full_name,
                        slot_start=slot_ist,
                        booking_reference=appt.booking_reference,
                    ),
                    "",
                )

            if action_type == "RESCHEDULE_APPOINTMENT":
                tool_in = RescheduleAppointmentToolInput(
                    appointment_id=uuid.UUID(details["appointment_id"]),
                    request=AppointmentRescheduleRequest(
                        new_slot_id=uuid.UUID(details["new_slot_id"]),
                        reason="Rescheduled via CareLoop AI receptionist",
                    ),
                    idempotency_key=idemp_key,
                )
                out = self._run_tool(
                    "reschedule_appointment",
                    session_factory=session_factory,
                    auth=auth,
                    current_state="EXECUTING_ACTION",
                    raw_input=tool_in.model_dump(mode="json"),
                    explicitly_confirmed=True,
                )
                appt = out.appointment
                slot_ist = to_ist(appt.slot.slot_start).strftime("%Y-%m-%d %H:%M IST")
                cp["pending_confirmation"] = None
                cp["verified_action_result"] = {
                    "action_intent_id": str(out.action_intent_id),
                    "appointment_id": str(appt.id),
                    "previous_appointment_id": str(out.previous_appointment_id),
                    "booking_reference": appt.booking_reference,
                    "status": appt.status,
                    "doctor_name": appt.doctor.full_name,
                    "slot_start_ist": slot_ist,
                }
                cp["recovery_status"] = None
                self._set_state(journey, cp, "VERIFIED_COMPLETION")
                cp["next_required_information"] = None
                return (
                    f"Confirmed: Your appointment has been rescheduled with {appt.doctor.full_name} "
                    f"to {slot_ist}. Updated Booking Reference: {appt.booking_reference}.",
                    "",
                )

            if action_type == "CANCEL_APPOINTMENT":
                tool_in = CancelAppointmentToolInput(
                    appointment_id=uuid.UUID(details["appointment_id"]),
                    request=AppointmentCancelRequest(
                        cancellation_reason="Cancelled via CareLoop AI receptionist"
                    ),
                    idempotency_key=idemp_key,
                )
                out = self._run_tool(
                    "cancel_appointment",
                    session_factory=session_factory,
                    auth=auth,
                    current_state="EXECUTING_ACTION",
                    raw_input=tool_in.model_dump(mode="json"),
                    explicitly_confirmed=True,
                )
                appt = out.appointment
                cp["pending_confirmation"] = None
                cp["verified_action_result"] = {
                    "action_intent_id": str(out.action_intent_id),
                    "appointment_id": str(appt.id),
                    "booking_reference": appt.booking_reference,
                    "status": appt.status,
                }
                cp["recovery_status"] = None
                self._set_state(journey, cp, "VERIFIED_COMPLETION")
                cp["next_required_information"] = None
                return (
                    f"Confirmed: Appointment {appt.booking_reference} has been cancelled and the slot has been released.",
                    "",
                )
        except UnknownTransactionOutcomeError as exc:
            action_id = exc.details.get("action_intent_id")
            task_id = exc.details.get("recovery_task_id")
            cp["pending_confirmation"] = None
            cp["recovery_status"] = {
                "action_intent_id": action_id,
                "recovery_task_id": task_id,
                "idempotency_key": idemp_key,
                "execution_status": "COMMIT_UNKNOWN",
            }
            self._set_state(journey, cp, "PENDING_VERIFICATION")
            cp["next_required_information"] = "check_recovery_status"
            return (
                format_localized_turn(
                    "pending_verification",
                    journey.language or "en",
                    fallback_en=(
                        f"Your request was submitted, but final database verification is currently pending "
                        f"(Action ID: {action_id}). No replacement appointment was created. "
                        "Please ask me to check the status shortly."
                    ),
                    action_id=action_id,
                ),
                "check_recovery_status",
            )
        except CareLoopError as exc:
            cp["pending_confirmation"] = None
            cp["draft"].pop("slot_id", None)
            cp["draft"].pop("new_slot_id", None)
            self._set_state(journey, cp, "SLOT_SELECTION")
            cp["next_required_information"] = "slot_selection"
            return (
                f"That action could not be completed ({exc.message}). "
                "Would you like to choose another slot or speak with hospital staff?",
                "slot_selection",
            )

        raise InvalidInputError(f"Unsupported pending action type: {action_type}")

    def _check_recovery_progress(
        self,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        journey: PatientJourney,
        cp: dict[str, Any],
    ) -> tuple[str, str]:
        rec = cp.get("recovery_status")
        if not isinstance(rec, dict) or not rec.get("action_intent_id"):
            return (
                "There is no pending verification or recovery action on this conversation. How can I help you?",
                "how_can_i_help",
            )
        action_id = uuid.UUID(str(rec["action_intent_id"]))
        act_out = self._run_tool(
            "get_action_status",
            session_factory=session_factory,
            auth=auth,
            current_state=cp["logical_state"],
            raw_input={"action_id": str(action_id)},
        )
        if act_out.execution_status == "VERIFIED_COMMITTED" and act_out.result_entity_id:
            appt = self._run_tool(
                "get_appointment",
                session_factory=session_factory,
                auth=auth,
                current_state=cp["logical_state"],
                raw_input={"appointment_id": str(act_out.result_entity_id)},
            )
            slot_ist = to_ist(appt.slot.slot_start).strftime("%Y-%m-%d %H:%M IST")
            cp["verified_action_result"] = {
                "action_intent_id": str(act_out.id),
                "appointment_id": str(appt.id),
                "booking_reference": appt.booking_reference,
                "status": appt.status,
                "doctor_name": appt.doctor.full_name,
                "department_name": appt.department.name,
                "slot_start_ist": slot_ist,
            }
            cp["recovery_status"] = {
                **rec,
                "execution_status": "VERIFIED_COMMITTED",
                "resolution_status": "RECONCILED",
            }
            self._set_state(journey, cp, "VERIFIED_COMPLETION")
            cp["next_required_information"] = None
            return (
                format_localized_turn(
                    "recovery_complete",
                    journey.language or "en",
                    fallback_en=(
                        f"Verification complete: Your appointment with {appt.doctor.full_name} "
                        f"on {slot_ist} is confirmed (Status: {appt.status}). "
                        f"Booking Reference: {appt.booking_reference}."
                    ),
                    doctor_name=appt.doctor.full_name,
                    slot_start=slot_ist,
                    booking_reference=appt.booking_reference,
                ),
                "",
            )

        if act_out.handoff_task is not None or act_out.logical_state == "ESCALATED":
            handoff = act_out.handoff_task
            ack_note = (
                f"acknowledged at {handoff.acknowledged_at.isoformat()}"
                if handoff and handoff.acknowledged_at is not None
                else "awaiting staff acknowledgement (not yet acknowledged)"
            )
            cp["handoff_status"] = (
                handoff.model_dump(mode="json") if handoff else None
            )
            cp["recovery_status"] = {
                **rec,
                "execution_status": act_out.execution_status,
                "logical_state": act_out.logical_state,
            }
            self._set_state(journey, cp, "HUMAN_HANDOFF")
            cp["next_required_information"] = "staff_follow_up"
            return (
                "Verification could not be completed automatically and has been escalated to hospital staff "
                f"(status: {handoff.resolution_status if handoff else 'ESCALATED'}, {ack_note}). "
                "Because recovery evidence was uncertain, this escalation does not mean your earlier request definitely failed; "
                "a staff coordinator will verify and follow up.",
                "staff_follow_up",
            )

        self._set_state(journey, cp, "RECOVERY_IN_PROGRESS")
        cp["next_required_information"] = "check_recovery_status"
        return (
            format_localized_turn(
                "recovery_in_progress",
                journey.language or "en",
                fallback_en=(
                    f"Verification is still in progress (Action ID: {act_out.id}, "
                    f"status: {act_out.execution_status}). No duplicate booking has been created. Please check again shortly."
                ),
                action_id=act_out.id,
                execution_status=act_out.execution_status,
            ),
            "check_recovery_status",
        )

    async def process_message(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        conversation_id: uuid.UUID,
        payload: ConversationMessageRequest,
    ) -> ConversationResponse:
        t_start = time.perf_counter()
        message_id = payload.message_id or f"msg-{uuid.uuid4().hex[:12]}"

        # Step 1: Read snapshot & check duplicate message_id (no DB lock held across LLM)
        with session_factory() as session:
            journey = session.get(PatientJourney, conversation_id)
            if journey is None:
                raise JourneyNotFoundError("Conversation was not found.")
            self._authorize_journey_access(auth, journey)
            cp_snap = dict(journey.checkpoint_data or {})
            processed = cp_snap.get("processed_messages") or {}
            if message_id in processed:
                cached = ConversationResponse.model_validate(processed[message_id])
                cached.duplicate_replay = True
                return cached
            expected_turn_seq = int(cp_snap.get("turn_seq") or 0)
            current_state_snap = str(cp_snap.get("logical_state") or "GREETING")
            active_intent_snap = cp_snap.get("active_intent")
            has_pending_snap = isinstance(cp_snap.get("pending_confirmation"), dict)
            journey_lang = journey.language or "en"
            draft_snap = dict(cp_snap.get("draft") or {})
            safe_ctx = (
                f"lang={journey_lang},"
                f"dept={draft_snap.get('department_name')},"
                f"doc={draft_snap.get('doctor_name')},"
                f"slot={draft_snap.get('slot_id_start') or draft_snap.get('new_slot_id_start')}"
            )

        # Step 2: Pre-LLM Safety Gateway & Prompt Injection Guard
        pre_safety = self._safety.evaluate_pre_llm(payload.message, language=journey_lang)
        ai_result = IntentExtractionResult(
            provider_status="not_called",
            model_used=self._settings.openai_model,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
        )
        ai_out: AIModelIntentOutput | None = None

        if pre_safety.outcome == "SAFE":
            ai_result = await self._ai.extract_intent(
                user_message=payload.message,
                current_state=current_state_snap,
                active_intent=active_intent_snap,
                has_pending_confirmation=has_pending_snap,
                safe_context_summary=safe_ctx,
            )
            if ai_result.parsed is not None:
                ai_out = ai_result.parsed
                post_safety = self._safety.evaluate_post_llm(
                    intent=ai_out.intent,
                    urgency_signals=ai_out.urgency_signals,
                    prompt_injection_detected=ai_out.prompt_injection_detected,
                    is_medical_advice_request=ai_out.is_medical_advice_request,
                    is_potential_emergency=ai_out.is_potential_emergency,
                    language=journey_lang,
                )
            else:
                post_safety = pre_safety
                ai_out = self._fallback_parse_intent(
                    payload.message,
                    current_state=current_state_snap,
                    active_intent=active_intent_snap,
                )
        else:
            post_safety = pre_safety

        # Step 3: Claim turn exclusively via short PostgreSQL row lock (no lock held across tools)
        with session_factory() as claim_session:
            with managed_transaction(claim_session):
                claim_journey = claim_session.execute(
                    select(PatientJourney)
                    .where(PatientJourney.id == conversation_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if claim_journey is None:
                    raise JourneyNotFoundError("Conversation was not found.")
                self._authorize_journey_access(auth, claim_journey)

                cp_claim = dict(claim_journey.checkpoint_data or {})
                cp_claim.setdefault("draft", {})
                processed_claim = cp_claim.get("processed_messages") or {}
                if message_id in processed_claim:
                    cached = ConversationResponse.model_validate(processed_claim[message_id])
                    cached.duplicate_replay = True
                    return cached

                if int(cp_claim.get("turn_seq") or 0) != expected_turn_seq or cp_claim.get(
                    "in_flight_turn"
                ):
                    raise ConcurrentBookingConflictError(
                        "Another message modified this conversation concurrently. Please check conversation status before retrying."
                    )

                cp_claim["in_flight_turn"] = message_id
                claim_journey.checkpoint_data = cp_claim
                journey_snapshot = claim_journey

        # Step 4: Execute safety outcome or deterministic controller & tools (no journey row lock held)
        t_tool_start = time.perf_counter()
        cp = dict(journey_snapshot.checkpoint_data or {})
        cp.setdefault("draft", {})
        cp["last_knowledge_sources"] = []
        audit_events_to_add: list[AuditEvent] = []
        working_journey = PatientJourney(
            id=journey_snapshot.id,
            hospital_id=journey_snapshot.hospital_id,
            patient_id=journey_snapshot.patient_id,
            channel=journey_snapshot.channel,
            language=journey_snapshot.language or "en",
            current_state=journey_snapshot.current_state,
            previous_state=journey_snapshot.previous_state,
            urgency_level=journey_snapshot.urgency_level,
            requires_human_handoff=journey_snapshot.requires_human_handoff,
        )

        try:
            if post_safety.outcome == "URGENT_ESCALATION":
                self._invalidate_confirmation(cp)
                self._set_state(working_journey, cp, "URGENT_ESCALATION")
                working_journey.urgency_level = "EMERGENCY"
                working_journey.requires_human_handoff = True
                cp["next_required_information"] = None
                assistant_reply = (
                    post_safety.response_text
                    or self._safety.build_emergency_guidance(language=journey_lang)
                )
                audit_events_to_add.append(
                    AuditEvent(
                        hospital_id=working_journey.hospital_id,
                        journey_id=working_journey.id,
                        actor_type=auth.actor_type,
                        actor_id=auth.actor_id,
                        event_type="CLINICAL_SAFETY_URGENT_ESCALATION",
                        entity_type="patient_journey",
                        entity_id=working_journey.id,
                        details={"matched_rules": list(post_safety.matched_rules)},
                    )
                )
            elif post_safety.outcome == "PROMPT_INJECTION":
                assistant_reply = (
                    post_safety.response_text or "Request blocked by security policy."
                )
                audit_events_to_add.append(
                    AuditEvent(
                        hospital_id=working_journey.hospital_id,
                        journey_id=working_journey.id,
                        actor_type=auth.actor_type,
                        actor_id=auth.actor_id,
                        event_type="PROMPT_INJECTION_BLOCKED",
                        entity_type="patient_journey",
                        entity_id=working_journey.id,
                        details={"matched_rules": list(post_safety.matched_rules)},
                    )
                )
            elif post_safety.outcome == "MEDICAL_ADVICE_REFUSED":
                assistant_reply = format_localized_turn(
                    "medical_advice_refused",
                    journey_lang,
                    fallback_en=post_safety.response_text or "I cannot provide medical advice.",
                    emergency_number=self._settings.hospital_emergency_number,
                )
            else:
                assert ai_out is not None
                assistant_reply = await self._advance_controller(
                    session_factory=session_factory,
                    auth=auth,
                    journey=working_journey,
                    cp=cp,
                    user_text=payload.message,
                    ai_out=ai_out,
                    audit_events_to_add=audit_events_to_add,
                )
        except Exception:
            # Clear in_flight_turn cleanly if unexpected failure occurs
            try:
                with session_factory() as err_session:
                    with managed_transaction(err_session):
                        j_err = err_session.get(PatientJourney, conversation_id)
                        if j_err is not None:
                            cp_err = dict(j_err.checkpoint_data or {})
                            cp_err.pop("in_flight_turn", None)
                            j_err.checkpoint_data = cp_err
            except Exception:
                pass
            raise

        # Step 5: Persist updated checkpoint atomically
        cp.pop("in_flight_turn", None)
        cp["turn_seq"] = expected_turn_seq + 1
        cp["last_assistant_response"] = assistant_reply

        tool_ms = round((time.perf_counter() - t_tool_start) * 1000.0, 2)
        e2e_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        telemetry = ConversationTelemetry(
            model_used=ai_result.model_used,
            ai_provider_status=ai_result.provider_status,
            ai_latency_ms=ai_result.latency_ms,
            tool_latency_ms=tool_ms,
            end_to_end_latency_ms=e2e_ms,
            prompt_tokens=ai_result.prompt_tokens,
            completion_tokens=ai_result.completion_tokens,
            total_tokens=ai_result.total_tokens,
        )

        with session_factory() as save_session:
            with managed_transaction(save_session):
                saved_journey = save_session.execute(
                    select(PatientJourney)
                    .where(PatientJourney.id == conversation_id)
                    .with_for_update()
                ).scalar_one()
                saved_journey.patient_id = working_journey.patient_id
                saved_journey.previous_state = working_journey.previous_state
                saved_journey.current_state = working_journey.current_state
                saved_journey.urgency_level = working_journey.urgency_level
                saved_journey.requires_human_handoff = (
                    working_journey.requires_human_handoff
                )
                saved_journey.intent_type = cp.get("active_intent")
                saved_journey.last_activity_at = utc_now()

                resp = self._build_response(
                    saved_journey,
                    cp,
                    assistant_response=assistant_reply,
                    duplicate_replay=False,
                    message_id=message_id,
                    telemetry=telemetry,
                )
                self._record_processed_message(cp, message_id, resp)
                saved_journey.checkpoint_data = cp
                for ev in audit_events_to_add:
                    self._recovery_repo.add_audit_event(save_session, ev)

        # Create urgent handoff record outside the journey row lock if urgent escalation triggered
        if post_safety.outcome == "URGENT_ESCALATION":
            try:
                handoff_out = self._run_tool(
                    "request_human_handoff",
                    session_factory=session_factory,
                    auth=auth,
                    current_state="URGENT_ESCALATION",
                    raw_input=RequestHumanHandoffInput(
                        hospital_id=resp.hospital_id,
                        journey_id=resp.journey_id,
                        patient_id=resp.patient_id,
                        escalation_reason="POTENTIAL_URGENCY",
                        summary=(
                            "Urgent symptom keywords/signals detected during conversation. "
                            "Immediate emergency guidance was delivered; staff follow-up queued."
                        ),
                        priority="URGENT",
                        queue_name="EMERGENCY_TRIAGE_QUEUE",
                    ).model_dump(mode="json"),
                )
                with session_factory() as s_upd:
                    with managed_transaction(s_upd):
                        j_upd = s_upd.get(PatientJourney, conversation_id)
                        if j_upd is not None:
                            cp_upd = dict(j_upd.checkpoint_data or {})
                            cp_upd["handoff_status"] = handoff_out.model_dump(mode="json")
                            j_upd.checkpoint_data = cp_upd
                            resp.handoff_status = cp_upd["handoff_status"]
            except Exception:
                # Emergency guidance has already been delivered regardless of handoff infra
                pass

        return resp

    async def _advance_controller(
        self,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        journey: PatientJourney,
        cp: dict[str, Any],
        user_text: str,
        ai_out: AIModelIntentOutput,
        audit_events_to_add: list[AuditEvent] | None = None,
    ) -> str:
        cur_state = str(cp.get("logical_state") or "GREETING")
        draft = cp["draft"]

        # Handle pending verification / recovery status checks
        if (
            cur_state in {"PENDING_VERIFICATION", "RECOVERY_IN_PROGRESS"}
            or ai_out.intent == "CHECK_ACTION_STATUS"
        ):
            if cp.get("recovery_status"):
                reply, _ = self._check_recovery_progress(
                    session_factory=session_factory,
                    auth=auth,
                    journey=journey,
                    cp=cp,
                )
                return reply

        # Explicit human assistance request
        if ai_out.intent == "HUMAN_ASSISTANCE":
            self._invalidate_confirmation(cp)
            handoff_out = self._run_tool(
                "request_human_handoff",
                session_factory=session_factory,
                auth=auth,
                current_state=cur_state,
                raw_input=RequestHumanHandoffInput(
                    hospital_id=journey.hospital_id,
                    journey_id=journey.id,
                    patient_id=journey.patient_id,
                    escalation_reason="PATIENT_REQUESTED_HUMAN",
                    summary="Patient requested assistance from hospital staff.",
                    priority="MEDIUM",
                    queue_name="RECEPTION_DESK",
                ).model_dump(mode="json"),
            )
            cp["handoff_status"] = handoff_out.model_dump(mode="json")
            self._set_state(journey, cp, "HUMAN_HANDOFF")
            cp["next_required_information"] = "staff_follow_up"
            ack_text = (
                "not yet acknowledged by staff"
                if handoff_out.acknowledged_at is None
                else f"acknowledged at {handoff_out.acknowledged_at.isoformat()}"
            )
            return (
                f"I have created a staff handoff request in queue {handoff_out.queue_name} "
                f"(ID: {handoff_out.id}, status: {handoff_out.resolution_status}, {ack_text}). "
                "A team member will assist you shortly."
            )

        # Grounded hospital knowledge RAG query with honest fallback & staff handoff offer
        if ai_out.intent == "GENERAL_HOSPITAL_QUERY":
            rag_res = await self._rag.answer_hospital_query(
                session_factory,
                hospital_id=journey.hospital_id,
                question=user_text,
                language=journey.language or "en",
            )
            if rag_res.injection_filtered and audit_events_to_add is not None:
                audit_events_to_add.append(
                    AuditEvent(
                        hospital_id=journey.hospital_id,
                        journey_id=journey.id,
                        actor_type=auth.actor_type,
                        actor_id=auth.actor_id,
                        event_type="RAG_DOCUMENT_INJECTION_FILTERED",
                        entity_type="patient_journey",
                        entity_id=journey.id,
                        details={"grounded": rag_res.grounded},
                    )
                )
            if rag_res.grounded and rag_res.sources:
                cp["last_knowledge_sources"] = [
                    s.model_dump(mode="json") for s in rag_res.sources
                ]
                if audit_events_to_add is not None:
                    audit_events_to_add.append(
                        AuditEvent(
                            hospital_id=journey.hospital_id,
                            journey_id=journey.id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="KNOWLEDGE_RAG_ANSWERED",
                            entity_type="patient_journey",
                            entity_id=journey.id,
                            details={
                                "doc_codes": [s.doc_code for s in rag_res.sources],
                                "source_references": [
                                    s.source_reference for s in rag_res.sources
                                ],
                            },
                        )
                    )
                return rag_res.answer
            return rag_res.answer

        # Handle AWAITING_CONFIRMATION state strictly
        if cur_state == "AWAITING_CONFIRMATION" and isinstance(
            cp.get("pending_confirmation"), dict
        ):
            # Any correction, new hint, denial, or back request MUST invalidate confirmation
            has_new_detail = any(
                [
                    ai_out.department_hint,
                    ai_out.doctor_hint,
                    ai_out.preferred_date_hint,
                    ai_out.preferred_time_hint,
                    _wants_correction(user_text),
                    _wants_back(user_text),
                    ai_out.confirmation_decision in {"correct", "back", "deny"},
                ]
            )
            if has_new_detail and not (_is_yes(user_text) or ai_out.confirmation_decision == "confirm"):
                self._invalidate_confirmation(cp)
                target = (ai_out.correction_target or "").lower()
                if "department" in target or ai_out.department_hint:
                    draft.pop("department_id", None)
                    draft.pop("department_name", None)
                    draft.pop("doctor_id", None)
                    draft.pop("doctor_name", None)
                    draft.pop("slot_id", None)
                    draft.pop("new_slot_id", None)
                    self._set_state(journey, cp, "DEPARTMENT_SELECTION")
                elif "doctor" in target or ai_out.doctor_hint:
                    draft.pop("doctor_id", None)
                    draft.pop("doctor_name", None)
                    draft.pop("slot_id", None)
                    draft.pop("new_slot_id", None)
                    self._set_state(journey, cp, "DOCTOR_SELECTION")
                elif ai_out.confirmation_decision == "deny" or _is_no(user_text):
                    self._set_state(journey, cp, "INTENT_DISCOVERY")
                    cp["next_required_information"] = "how_can_i_help"
                    return (
                        "Understood—I cancelled the pending confirmation and made no changes. "
                        "What would you like to update or do next?"
                    )
                else:
                    draft.pop("slot_id", None)
                    draft.pop("new_slot_id", None)
                    self._set_state(journey, cp, "SLOT_SELECTION")

                reply, _ = self._transition_to_slot_or_doctor_or_dept(
                    session_factory=session_factory,
                    auth=auth,
                    journey=journey,
                    cp=cp,
                    user_text=user_text,
                    ai_out=ai_out,
                )
                return f"I have updated your request and cleared the previous confirmation. {reply}"

            if _is_yes(user_text) or ai_out.confirmation_decision == "confirm":
                reply, _ = self._execute_confirmed_mutation(
                    session_factory=session_factory,
                    auth=auth,
                    journey=journey,
                    cp=cp,
                )
                return reply

            return (
                f"Please reply 'yes' to confirm: {cp['pending_confirmation']['summary']} "
                "Or tell me what you would like to change."
            )

        # Back navigation
        if _wants_back(user_text) or ai_out.confirmation_decision == "back":
            self._invalidate_confirmation(cp)
            if cur_state == "SLOT_SELECTION":
                draft.pop("doctor_id", None)
                draft.pop("doctor_name", None)
                draft.pop("slot_id", None)
                draft.pop("new_slot_id", None)
                self._set_state(journey, cp, "DOCTOR_SELECTION")
            elif cur_state == "DOCTOR_SELECTION":
                draft.pop("department_id", None)
                draft.pop("department_name", None)
                draft.pop("doctor_id", None)
                self._set_state(journey, cp, "DEPARTMENT_SELECTION")
            reply, _ = self._transition_to_slot_or_doctor_or_dept(
                session_factory=session_factory,
                auth=auth,
                journey=journey,
                cp=cp,
                user_text="",
                ai_out=ai_out,
            )
            return reply

        # Route intent discovery / active flow
        if ai_out.intent == "GREETING" and cur_state == "GREETING":
            self._set_state(journey, cp, "INTENT_DISCOVERY")
            cp["next_required_information"] = "how_can_i_help"
            return format_localized_turn(
                "greeting",
                journey.language or "en",
                fallback_en=(
                    "Hello! Welcome to NavaCare General Hospital (Synthetic Demo). "
                    "Are you a new patient looking to register, or an existing patient looking to book, reschedule, or cancel an appointment?"
                ),
            )

        explicit_reg_phrase = any(
            w in user_text.lower() for w in ("new patient", "register", "sign up")
        )
        if (
            (ai_out.intent == "NEW_PATIENT_REGISTRATION" and (cur_state != "IDENTITY_VERIFICATION" or explicit_reg_phrase))
            or cur_state == "PATIENT_REGISTRATION"
        ):
            cp["active_intent"] = "NEW_PATIENT_REGISTRATION"
            reply, _ = self._handle_registration_turn(
                session_factory=session_factory,
                auth=auth,
                journey=journey,
                cp=cp,
                user_text=user_text,
                ai_out=ai_out,
            )
            return reply

        if ai_out.intent == "RETURNING_PATIENT_IDENTIFICATION" or cur_state == "IDENTITY_VERIFICATION":
            if ai_out.department_hint and not draft.get("pending_department_hint"):
                draft["pending_department_hint"] = ai_out.department_hint
                cp["active_intent"] = "BOOK_APPOINTMENT"
            if ai_out.doctor_hint and not draft.get("pending_doctor_hint"):
                draft["pending_doctor_hint"] = ai_out.doctor_hint
                cp["active_intent"] = "BOOK_APPOINTMENT"
            if not cp.get("active_intent"):
                cp["active_intent"] = "RETURNING_PATIENT_IDENTIFICATION"
            if not draft.get("patient_id"):
                reply, _ = self._handle_identification_turn(
                    session_factory=session_factory,
                    auth=auth,
                    journey=journey,
                    cp=cp,
                    user_text=user_text,
                    ai_out=ai_out,
                )
                return reply

        # Handle booking / rescheduling / cancelling / department / doctor / slot
        if ai_out.intent in {
            "BOOK_APPOINTMENT",
            "RESCHEDULE_APPOINTMENT",
            "CANCEL_APPOINTMENT",
            "FIND_DEPARTMENT",
            "FIND_DOCTOR",
            "CHECK_AVAILABILITY",
        } or cur_state in {"DEPARTMENT_SELECTION", "DOCTOR_SELECTION", "SLOT_SELECTION"}:
            if ai_out.intent in {"BOOK_APPOINTMENT", "RESCHEDULE_APPOINTMENT", "CANCEL_APPOINTMENT"}:
                if cp.get("active_intent") != ai_out.intent:
                    self._invalidate_confirmation(cp)
                    cp["active_intent"] = ai_out.intent
                    if ai_out.intent == "BOOK_APPOINTMENT":
                        draft.pop("appointment_id", None)
                        draft.pop("new_slot_id", None)
            elif not cp.get("active_intent"):
                cp["active_intent"] = "BOOK_APPOINTMENT"

            # Apply any inline department/doctor change if user jumped back
            if ai_out.department_hint and draft.get("department_id"):
                depts_out = self._run_tool(
                    "list_departments",
                    session_factory=session_factory,
                    auth=auth,
                    current_state=cur_state,
                    raw_input={"hospital_id": str(journey.hospital_id)},
                )
                m_dept, _ = self._match_department(
                    depts_out.items, text="", hint=ai_out.department_hint
                )
                if m_dept and str(m_dept.id) != draft.get("department_id"):
                    draft["department_id"] = str(m_dept.id)
                    draft["department_name"] = m_dept.name
                    draft.pop("doctor_id", None)
                    draft.pop("doctor_name", None)
                    draft.pop("slot_id", None)

            # Ensure patient identity before booking/rescheduling/cancelling
            if not draft.get("patient_id"):
                # Capture any dept/doctor hint while asking identity
                if ai_out.department_hint:
                    draft["pending_department_hint"] = ai_out.department_hint
                if ai_out.doctor_hint:
                    draft["pending_doctor_hint"] = ai_out.doctor_hint
                reply, _ = self._handle_identification_turn(
                    session_factory=session_factory,
                    auth=auth,
                    journey=journey,
                    cp=cp,
                    user_text=user_text,
                    ai_out=ai_out,
                )
                return reply

            reply, _ = self._transition_to_slot_or_doctor_or_dept(
                session_factory=session_factory,
                auth=auth,
                journey=journey,
                cp=cp,
                user_text=user_text,
                ai_out=ai_out,
            )
            return reply

        self._set_state(journey, cp, "INTENT_DISCOVERY")
        cp["next_required_information"] = "how_can_i_help"
        return (
            "I can help you register as a new patient, verify your identity, or book, reschedule, or cancel an appointment. "
            "Which would you like to do?"
        )
