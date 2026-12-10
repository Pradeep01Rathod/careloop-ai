"""Typed, allowlisted hospital tool registry reusing transactional CareLoop services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Literal
import uuid

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext
from app.core.exceptions import CareLoopError, InvalidInputError, UnauthorizedError
from app.db.base import utc_now
from app.db.session import managed_transaction
from app.models import AuditEvent, HandoffTask, PatientJourney
from app.repositories.recovery_repository import RecoveryRepository
from app.schemas.appointment import (
    AppointmentBookRequest,
    AppointmentBookingResponse,
    AppointmentCancelRequest,
    AppointmentCancelResponse,
    AppointmentReadResponse,
    AppointmentRescheduleRequest,
    AppointmentRescheduleResponse,
)
from app.schemas.discovery import (
    DepartmentListResponse,
    DoctorListResponse,
    HospitalListResponse,
    SlotListResponse,
)
from app.schemas.patient import (
    PatientIdentifyRequest,
    PatientIdentifyResponse,
    PatientRegisterRequest,
    PatientResponse,
)
from app.schemas.recovery import (
    ActionIntentResponse,
    HandoffTaskSummary,
    PatientJourneyResponse,
)
from app.services.appointment_service import AppointmentService
from app.services.discovery_service import DiscoveryService
from app.services.patient_service import PatientService
from app.services.recovery_service import RecoveryService, _to_handoff_summary

ALL_CONVERSATION_STATES: frozenset[str] = frozenset(
    {
        "GREETING",
        "INTENT_DISCOVERY",
        "IDENTITY_VERIFICATION",
        "PATIENT_REGISTRATION",
        "DEPARTMENT_SELECTION",
        "DOCTOR_SELECTION",
        "SLOT_SELECTION",
        "AWAITING_CONFIRMATION",
        "EXECUTING_ACTION",
        "PENDING_VERIFICATION",
        "VERIFIED_COMPLETION",
        "RECOVERY_IN_PROGRESS",
        "HUMAN_HANDOFF",
        "URGENT_ESCALATION",
    }
)


class ListHospitalsInput(BaseModel):
    code: str | None = None


class ListDepartmentsInput(BaseModel):
    hospital_id: uuid.UUID
    code: str | None = None


class FindDoctorsInput(BaseModel):
    hospital_id: uuid.UUID
    department_id: uuid.UUID | None = None
    language: str | None = None
    specialization: str | None = None


class GetAvailableSlotsInput(BaseModel):
    hospital_id: uuid.UUID
    department_id: uuid.UUID | None = None
    doctor_id: uuid.UUID | None = None
    slot_date: date | None = None
    limit: int = Field(default=50, ge=1, le=200)


class GetAppointmentInput(BaseModel):
    appointment_id: uuid.UUID


class BookAppointmentToolInput(BaseModel):
    request: AppointmentBookRequest
    idempotency_key: str = Field(min_length=1, max_length=128)


class RescheduleAppointmentToolInput(BaseModel):
    appointment_id: uuid.UUID
    request: AppointmentRescheduleRequest
    idempotency_key: str = Field(min_length=1, max_length=128)


class CancelAppointmentToolInput(BaseModel):
    appointment_id: uuid.UUID
    request: AppointmentCancelRequest
    idempotency_key: str = Field(min_length=1, max_length=128)


class GetActionStatusInput(BaseModel):
    action_id: uuid.UUID


class GetJourneyStatusInput(BaseModel):
    journey_id: uuid.UUID


class RequestHumanHandoffInput(BaseModel):
    hospital_id: uuid.UUID
    journey_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    escalation_reason: str = Field(min_length=2, max_length=128)
    summary: str = Field(min_length=4, max_length=500)
    priority: Literal["LOW", "MEDIUM", "HIGH", "URGENT"] = "MEDIUM"
    queue_name: str = Field(default="RECEPTION_DESK", max_length=64)


@dataclass(frozen=True)
class ToolDefinition:
    """Allowlisted typed tool metadata and permission/state guardrails."""

    name: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    required_staff_permission: str | None
    required_patient_permission: str | None
    allowed_states: frozenset[str]
    is_mutation: bool
    requires_confirmation: bool
    executor: Callable[
        [sessionmaker[Session], AuthContext, BaseModel],
        BaseModel,
    ]


class HospitalToolRegistry:
    """Strictly allowlisted registry executing typed CareLoop hospital operations."""

    def __init__(
        self,
        *,
        discovery: DiscoveryService | None = None,
        patients: PatientService | None = None,
        appointments: AppointmentService | None = None,
        recovery: RecoveryService | None = None,
        recovery_repo: RecoveryRepository | None = None,
    ) -> None:
        self._discovery = discovery or DiscoveryService()
        self._patients = patients or PatientService()
        self._appointments = appointments or AppointmentService()
        self._recovery = recovery or RecoveryService()
        self._recovery_repo = recovery_repo or RecoveryRepository()
        self._tools: dict[str, ToolDefinition] = self._build_registry()

    def _exec_list_hospitals(
        self, sf: sessionmaker[Session], _auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = ListHospitalsInput.model_validate(data)
        return self._discovery.list_hospitals(sf, code=inp.code)

    def _exec_list_departments(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = ListDepartmentsInput.model_validate(data)
        auth.require_hospital(inp.hospital_id)
        return self._discovery.list_departments(
            sf, hospital_id=inp.hospital_id, code=inp.code
        )

    def _exec_find_doctors(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = FindDoctorsInput.model_validate(data)
        auth.require_hospital(inp.hospital_id)
        return self._discovery.list_doctors(
            sf,
            hospital_id=inp.hospital_id,
            department_id=inp.department_id,
            language=inp.language,
            specialization=inp.specialization,
        )

    def _exec_get_available_slots(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = GetAvailableSlotsInput.model_validate(data)
        auth.require_hospital(inp.hospital_id)
        return self._discovery.list_available_slots(
            sf,
            hospital_id=inp.hospital_id,
            department_id=inp.department_id,
            doctor_id=inp.doctor_id,
            slot_date=inp.slot_date,
            limit=inp.limit,
        )

    def _exec_register_patient(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = PatientRegisterRequest.model_validate(data)
        return self._patients.register_patient(sf, auth=auth, payload=inp)

    def _exec_identify_patient(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = PatientIdentifyRequest.model_validate(data)
        return self._patients.identify_patient(sf, auth=auth, payload=inp)

    def _exec_book_appointment(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = BookAppointmentToolInput.model_validate(data)
        return self._appointments.book_appointment(
            sf,
            auth=auth,
            payload=inp.request,
            idempotency_key=inp.idempotency_key,
        )

    def _exec_get_appointment(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = GetAppointmentInput.model_validate(data)
        return self._appointments.get_appointment(
            sf, auth=auth, appointment_id=inp.appointment_id
        )

    def _exec_reschedule_appointment(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = RescheduleAppointmentToolInput.model_validate(data)
        return self._appointments.reschedule_appointment(
            sf,
            auth=auth,
            appointment_id=inp.appointment_id,
            payload=inp.request,
            idempotency_key=inp.idempotency_key,
        )

    def _exec_cancel_appointment(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = CancelAppointmentToolInput.model_validate(data)
        return self._appointments.cancel_appointment(
            sf,
            auth=auth,
            appointment_id=inp.appointment_id,
            payload=inp.request,
            idempotency_key=inp.idempotency_key,
        )

    def _exec_get_action_status(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = GetActionStatusInput.model_validate(data)
        return self._recovery.get_action_status(
            sf, auth=auth, action_id=inp.action_id
        )

    def _exec_get_journey_status(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = GetJourneyStatusInput.model_validate(data)
        return self._recovery.get_journey_status(
            sf, auth=auth, journey_id=inp.journey_id
        )

    def _exec_request_human_handoff(
        self, sf: sessionmaker[Session], auth: AuthContext, data: BaseModel
    ) -> BaseModel:
        inp = RequestHumanHandoffInput.model_validate(data)
        auth.require_hospital(inp.hospital_id)
        if inp.patient_id is not None and auth.actor_type == "PATIENT":
            if auth.actor_id != inp.patient_id:
                raise UnauthorizedError(
                    "Patients may only request handoff for their own journey."
                )

        now = utc_now()
        with sf() as session:
            with managed_transaction(session):
                locked_journey = session.execute(
                    select(PatientJourney)
                    .where(
                        PatientJourney.id == inp.journey_id,
                        PatientJourney.hospital_id == inp.hospital_id,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                existing = session.execute(
                    select(HandoffTask).where(
                        HandoffTask.hospital_id == inp.hospital_id,
                        HandoffTask.journey_id == inp.journey_id,
                        HandoffTask.escalation_reason == inp.escalation_reason,
                        HandoffTask.resolution_status.notin_(["RESOLVED", "CANCELLED"]),
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return _to_handoff_summary(existing)

                staff = self._recovery_repo.find_eligible_staff_owner(
                    session, hospital_id=inp.hospital_id
                )
                handoff = HandoffTask(
                    hospital_id=inp.hospital_id,
                    journey_id=inp.journey_id,
                    patient_id=inp.patient_id,
                    escalation_reason=inp.escalation_reason,
                    summary=inp.summary,
                    priority=inp.priority,
                    queue_name=inp.queue_name,
                    assigned_staff_id=staff.id if staff is not None else None,
                    assigned_at=now if staff is not None else None,
                    acknowledged_at=None,  # Never auto-acknowledged
                    resolution_status="ASSIGNED" if staff is not None else "OPEN",
                    escalation_deadline=now
                    + timedelta(minutes=5 if inp.priority == "URGENT" else 15),
                )
                session.add(handoff)
                session.flush()

                journey = session.get(PatientJourney, inp.journey_id)
                if journey is not None and journey.hospital_id == inp.hospital_id:
                    journey.requires_human_handoff = True
                    journey.previous_state = journey.current_state
                    journey.current_state = (
                        "URGENT_ESCALATION"
                        if inp.priority == "URGENT"
                        else "HUMAN_HANDOFF"
                    )
                    if inp.priority == "URGENT":
                        journey.urgency_level = "EMERGENCY"
                    journey.last_activity_at = now

                self._recovery_repo.add_audit_event(
                    session,
                    AuditEvent(
                        hospital_id=inp.hospital_id,
                        journey_id=inp.journey_id,
                        actor_type=auth.actor_type,
                        actor_id=auth.actor_id,
                        event_type="CONVERSATION_HANDOFF_CREATED",
                        entity_type="handoff_task",
                        entity_id=handoff.id,
                        details={
                            "escalation_reason": inp.escalation_reason,
                            "priority": inp.priority,
                            "queue_name": inp.queue_name,
                            "assigned_staff_id": str(handoff.assigned_staff_id)
                            if handoff.assigned_staff_id
                            else None,
                        },
                    ),
                )
                return _to_handoff_summary(handoff)

    def _build_registry(self) -> dict[str, ToolDefinition]:
        return {
            "list_hospitals": ToolDefinition(
                name="list_hospitals",
                input_schema=ListHospitalsInput,
                output_schema=HospitalListResponse,
                required_staff_permission=None,
                required_patient_permission=None,
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_list_hospitals,
            ),
            "list_departments": ToolDefinition(
                name="list_departments",
                input_schema=ListDepartmentsInput,
                output_schema=DepartmentListResponse,
                required_staff_permission=None,
                required_patient_permission=None,
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_list_departments,
            ),
            "find_doctors": ToolDefinition(
                name="find_doctors",
                input_schema=FindDoctorsInput,
                output_schema=DoctorListResponse,
                required_staff_permission=None,
                required_patient_permission=None,
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_find_doctors,
            ),
            "get_available_slots": ToolDefinition(
                name="get_available_slots",
                input_schema=GetAvailableSlotsInput,
                output_schema=SlotListResponse,
                required_staff_permission=None,
                required_patient_permission=None,
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_get_available_slots,
            ),
            "register_patient": ToolDefinition(
                name="register_patient",
                input_schema=PatientRegisterRequest,
                output_schema=PatientResponse,
                required_staff_permission="patients:register",
                required_patient_permission=None,
                allowed_states=frozenset(
                    {"PATIENT_REGISTRATION", "AWAITING_CONFIRMATION", "EXECUTING_ACTION"}
                ),
                is_mutation=True,
                requires_confirmation=True,
                executor=self._exec_register_patient,
            ),
            "identify_patient": ToolDefinition(
                name="identify_patient",
                input_schema=PatientIdentifyRequest,
                output_schema=PatientIdentifyResponse,
                required_staff_permission="patients:identify",
                required_patient_permission="patients:identify:self",
                allowed_states=frozenset({"IDENTITY_VERIFICATION", "INTENT_DISCOVERY"}),
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_identify_patient,
            ),
            "book_appointment": ToolDefinition(
                name="book_appointment",
                input_schema=BookAppointmentToolInput,
                output_schema=AppointmentBookingResponse,
                required_staff_permission="appointments:create",
                required_patient_permission="appointments:create:self",
                allowed_states=frozenset({"AWAITING_CONFIRMATION", "EXECUTING_ACTION"}),
                is_mutation=True,
                requires_confirmation=True,
                executor=self._exec_book_appointment,
            ),
            "get_appointment": ToolDefinition(
                name="get_appointment",
                input_schema=GetAppointmentInput,
                output_schema=AppointmentReadResponse,
                required_staff_permission="appointments:read",
                required_patient_permission="appointments:read:self",
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_get_appointment,
            ),
            "reschedule_appointment": ToolDefinition(
                name="reschedule_appointment",
                input_schema=RescheduleAppointmentToolInput,
                output_schema=AppointmentRescheduleResponse,
                required_staff_permission="appointments:reschedule",
                required_patient_permission="appointments:reschedule:self",
                allowed_states=frozenset({"AWAITING_CONFIRMATION", "EXECUTING_ACTION"}),
                is_mutation=True,
                requires_confirmation=True,
                executor=self._exec_reschedule_appointment,
            ),
            "cancel_appointment": ToolDefinition(
                name="cancel_appointment",
                input_schema=CancelAppointmentToolInput,
                output_schema=AppointmentCancelResponse,
                required_staff_permission="appointments:cancel",
                required_patient_permission="appointments:cancel:self",
                allowed_states=frozenset({"AWAITING_CONFIRMATION", "EXECUTING_ACTION"}),
                is_mutation=True,
                requires_confirmation=True,
                executor=self._exec_cancel_appointment,
            ),
            "get_action_status": ToolDefinition(
                name="get_action_status",
                input_schema=GetActionStatusInput,
                output_schema=ActionIntentResponse,
                required_staff_permission="recovery:read",
                required_patient_permission="appointments:read:self",
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_get_action_status,
            ),
            "get_journey_status": ToolDefinition(
                name="get_journey_status",
                input_schema=GetJourneyStatusInput,
                output_schema=PatientJourneyResponse,
                required_staff_permission="recovery:read",
                required_patient_permission="appointments:read:self",
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=False,
                requires_confirmation=False,
                executor=self._exec_get_journey_status,
            ),
            "request_human_handoff": ToolDefinition(
                name="request_human_handoff",
                input_schema=RequestHumanHandoffInput,
                output_schema=HandoffTaskSummary,
                required_staff_permission=None,
                required_patient_permission=None,
                allowed_states=ALL_CONVERSATION_STATES,
                is_mutation=True,
                requires_confirmation=False,
                executor=self._exec_request_human_handoff,
            ),
        }

    def list_tool_names(self) -> tuple[str, ...]:
        return tuple(self._tools.keys())

    def get_definition(self, tool_name: str) -> ToolDefinition | None:
        return self._tools.get(tool_name)

    def execute(
        self,
        tool_name: str,
        *,
        session_factory: sessionmaker[Session],
        auth: AuthContext,
        current_state: str,
        raw_input: dict[str, Any] | BaseModel,
        explicitly_confirmed: bool = False,
    ) -> BaseModel:
        """Validate allowlist, state, permissions, confirmation, and input/output schemas."""
        tool = self._tools.get(tool_name)
        if tool is None:
            raise UnauthorizedError(f"Tool '{tool_name}' is not allowlisted.")

        if current_state not in tool.allowed_states:
            raise UnauthorizedError(
                f"Tool '{tool_name}' is not permitted in conversation state '{current_state}'."
            )

        if auth.actor_type == "STAFF":
            if tool.required_staff_permission is not None:
                auth.require_permission(tool.required_staff_permission)
        elif auth.actor_type == "PATIENT":
            if (
                tool.required_staff_permission is not None
                and tool.required_patient_permission is None
            ):
                raise UnauthorizedError(
                    f"Patients are not authorized to invoke '{tool_name}'."
                )
            if tool.required_patient_permission is not None:
                auth.require_permission(tool.required_patient_permission)
        else:
            raise UnauthorizedError("Unsupported actor type.")

        if tool.requires_confirmation and not explicitly_confirmed:
            raise InvalidInputError(
                f"Tool '{tool_name}' requires explicit patient confirmation before execution."
            )

        try:
            validated_in = (
                raw_input
                if isinstance(raw_input, tool.input_schema)
                else tool.input_schema.model_validate(raw_input)
            )
        except CareLoopError:
            raise
        except Exception as exc:
            raise InvalidInputError(
                f"Tool input validation failed for '{tool_name}'."
            ) from exc

        result = tool.executor(session_factory, auth, validated_in)
        return tool.output_schema.model_validate(result)
