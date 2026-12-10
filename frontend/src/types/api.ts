/**
 * Typed frontend API contracts aligned 1:1 with CareLoop AI FastAPI schemas.
 * Strictly browser-safe: no database credentials or provider API keys.
 */

export type VoiceLanguage = "en" | "kn" | "hi";

export interface ErrorDetail {
  code: string;
  message: string;
  details: Record<string, unknown>;
}

export interface ErrorResponse {
  error: ErrorDetail;
}

// --- Knowledge & Source References ---

export interface KnowledgeSourceRef {
  document_id: string;
  chunk_id: string;
  doc_code: string;
  title: string;
  category: string;
  version: number;
  source_reference: string;
  similarity: number;
  excerpt: string;
}

export interface KnowledgeDocumentSummary {
  id: string;
  hospital_id: string;
  department_id: string | null;
  doc_code: string;
  title: string;
  category: string;
  version: number;
  source_reference: string;
  approval_status: string;
  approved_at: string | null;
  is_active: boolean;
  chunk_count: number;
  embedded_chunk_count: number;
}

export interface KnowledgeDocumentListResponse {
  items: KnowledgeDocumentSummary[];
  total: number;
}

export interface KnowledgeQueryRequest {
  question: string;
  language?: VoiceLanguage;
  top_k?: number;
  similarity_threshold?: number;
}

export interface KnowledgeQueryResponse {
  hospital_id: string;
  question: string;
  language: string;
  grounded: boolean;
  answer: string;
  sources: KnowledgeSourceRef[];
  injection_filtered: boolean;
  offer_human_handoff: boolean;
  embedding_latency_ms: number;
  retrieval_latency_ms: number;
  generation_latency_ms: number;
}

// --- Patient Text & Voice Conversations ---

export interface PendingConfirmationView {
  action_type: string;
  summary: string;
  idempotency_key: string;
  details: Record<string, unknown>;
}

export interface ConversationTelemetry {
  model_used: string | null;
  ai_provider_status: string;
  ai_latency_ms: number;
  tool_latency_ms: number;
  end_to_end_latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface ConversationStartRequest {
  hospital_id?: string;
  patient_id?: string;
  channel?: "VOICE" | "CHAT" | "WEB" | "DESK";
  language?: VoiceLanguage;
  initial_message?: string;
  message_id?: string;
}

export interface ConversationMessageRequest {
  message: string;
  message_id?: string;
}

export interface ConversationResponse {
  conversation_id: string;
  journey_id: string;
  hospital_id: string;
  patient_id: string | null;
  language: string;
  current_state: string;
  previous_state: string | null;
  db_journey_state: string;
  active_intent: string | null;
  assistant_response: string;
  next_required_information: string | null;
  pending_confirmation: PendingConfirmationView | null;
  verified_action_result: Record<string, unknown> | null;
  recovery_status: Record<string, unknown> | null;
  handoff_status: Record<string, unknown> | null;
  knowledge_sources: KnowledgeSourceRef[];
  duplicate_replay: boolean;
  message_id: string | null;
  telemetry: ConversationTelemetry;
}

export interface ConversationStatusResponse {
  conversation_id: string;
  journey_id: string;
  hospital_id: string;
  patient_id: string | null;
  language: string;
  current_state: string;
  db_journey_state: string;
  active_intent: string | null;
  urgency_level: string;
  requires_human_handoff: boolean;
  next_required_information: string | null;
  pending_confirmation: PendingConfirmationView | null;
  verified_action_result: Record<string, unknown> | null;
  recovery_status: Record<string, unknown> | null;
  handoff_status: Record<string, unknown> | null;
  last_activity_at: string;
}

export interface VoiceLatencyTelemetry {
  stt_latency_ms: number;
  ai_latency_ms: number;
  tool_latency_ms: number;
  tts_latency_ms: number;
  end_to_end_latency_ms: number;
  stt_provider_status: string;
  ai_provider_status: string;
  tts_provider_status: string;
  model_used: string | null;
  stt_model: string;
  tts_model: string;
  voice_id: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface VoiceConversationStartRequest {
  hospital_id?: string;
  patient_id?: string;
  language?: VoiceLanguage;
  initial_message?: string;
  message_id?: string;
  synthesize_greeting?: boolean;
}

export interface VoiceTurnResponse {
  conversation_id: string;
  journey_id: string;
  hospital_id: string;
  patient_id: string | null;
  language: string;
  transcript: string;
  current_state: string;
  previous_state: string | null;
  db_journey_state: string;
  active_intent: string | null;
  assistant_response: string;
  next_required_information: string | null;
  verified_action_result: Record<string, unknown> | null;
  recovery_status: Record<string, unknown> | null;
  handoff_status: Record<string, unknown> | null;
  knowledge_sources: KnowledgeSourceRef[];
  duplicate_replay: boolean;
  message_id: string | null;
  interrupted: boolean;
  generation: number;
  tts_fallback_used: boolean;
  audio_format: string;
  audio_sample_rate: number;
  audio_bytes_length: number;
  audio_base64: string | null;
  voice_telemetry: VoiceLatencyTelemetry;
  conversation: ConversationResponse | null;
}

export interface VoiceStatusResponse {
  conversation_status: ConversationStatusResponse;
  voice_session: {
    current_generation: number;
    active_turn_in_progress: boolean;
    active_phase: string | null;
    last_interruption: Record<string, unknown> | null;
  };
}

export interface VoiceInterruptResponse {
  conversation_id: string;
  interrupted: boolean;
  active_turn_cancelled: boolean;
  cancelled_generation: number;
  stopped_phase: string;
  reason: string;
  timestamp: string;
}

// --- Appointment Confirmation & Recovery Status ---

export interface AppointmentSummary {
  id: string;
  booking_reference: string;
  status: string;
  hospital_id: string;
  patient_id: string;
  department_id: string;
  doctor_id: string;
  slot_id: string;
}

export interface RecoveryTaskSummary {
  id: string;
  hospital_id: string;
  journey_id: string;
  action_intent_id: string | null;
  workflow_state: string;
  action_execution_status: string;
  idempotency_key: string;
  retry_count: number;
  max_retries: number;
  failure_category: string;
  next_retry_at: string | null;
  lease_expires_at: string | null;
  worker_id: string | null;
  resolution_status: string;
  last_error: string | null;
  last_attempted_at: string | null;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
  attempt_history: Array<Record<string, unknown>>;
}

export interface ActionIntentResponse {
  id: string;
  hospital_id: string;
  journey_id: string;
  patient_id: string | null;
  action_type: string;
  idempotency_key: string;
  request_fingerprint: string;
  execution_status: string;
  logical_state: string;
  attempt_count: number;
  result_entity_type: string | null;
  result_entity_id: string | null;
  verified_at: string | null;
  error_code: string | null;
  error_detail: string | null;
  created_at: string;
  updated_at: string;
  recovery_task: RecoveryTaskSummary | null;
  handoff_task: Record<string, unknown> | null;
}

// --- Accountable Staff Handoff Queue ---

export interface HandoffAuditEntry {
  id: string;
  event_type: string;
  actor_type: string;
  actor_id: string | null;
  details: Record<string, unknown>;
  occurred_at: string;
}

export interface HandoffTaskDetail {
  id: string;
  hospital_id: string;
  journey_id: string;
  patient_id: string | null;
  department_id: string | null;
  escalation_reason: string;
  summary: string | NoneOrString;
  priority: "LOW" | "MEDIUM" | "HIGH" | "URGENT" | string;
  queue_name: string;
  assigned_staff_id: string | null;
  assigned_staff_name: string | null;
  assigned_staff_role: string | null;
  assigned_at: string | null;
  acknowledged_at: string | null;
  resolution_status: string;
  escalation_deadline: string;
  is_overdue: boolean;
  resolved_at: string | null;
  resolution_notes: string | null;
  created_at: string;
  updated_at: string;
  audit_history: HandoffAuditEntry[];
}

type NoneOrString = string | null;

export interface HandoffTaskListResponse {
  items: HandoffTaskDetail[];
  total: number;
  overdue_count: number;
}

export interface HandoffAssignRequest {
  staff_id: string;
  queue_name?: string;
  note?: string;
}

export interface HandoffAcknowledgeRequest {
  note?: string;
}

export interface HandoffResolveRequest {
  resolution_notes: string;
}

export interface HandoffOverdueEscalationResponse {
  escalated_count: number;
  escalated_tasks: HandoffTaskDetail[];
}

export interface HandoffStaffOption {
  id: string;
  staff_code: string;
  full_name: string;
  role: string;
  on_duty: boolean;
}

export interface HandoffStaffListResponse {
  items: HandoffStaffOption[];
  total: number;
}

export interface RecoveryTaskListResponse {
  items: RecoveryTaskSummary[];
  total: number;
}

export interface RecoveryRetryResponse {
  task: RecoveryTaskSummary;
  action_execution_status: string;
  logical_state: string;
  reconciliation_outcome: string;
  verified_entity_id: string | null;
  handoff_task: Record<string, unknown> | null;
}

export interface PatientJourneyResponse {
  id: string;
  hospital_id: string;
  patient_id: string | null;
  channel: string;
  current_state: string;
  previous_state: string | null;
  intent_type: string | null;
  language: string;
  urgency_level: string;
  requires_human_handoff: boolean;
  started_at: string;
  last_activity_at: string;
  ended_at: string | null;
  actions: ActionIntentResponse[];
  recovery_tasks: RecoveryTaskSummary[];
  handoff_tasks: Array<Record<string, unknown>>;
}

export interface DemoTokenRequest {
  hospital_code: string;
  actor_type: "STAFF" | "PATIENT";
  staff_code?: string;
  mrn?: string;
  phone?: string;
}

export interface DemoTokenResponse {
  access_token: string;
  token_type: "bearer";
  auth_mode: "synthetic_demo";
  expires_in_seconds: number;
  hospital_id: string;
  actor_type: "STAFF" | "PATIENT";
  actor_id: string;
  role: string;
  notice: string;
}

export interface AuthMeResponse {
  hospital_id: string;
  actor_type: "STAFF" | "PATIENT";
  actor_id: string;
  role: string;
  auth_mode: "synthetic_demo" | "supabase_jwt";
}

export interface HospitalItem {
  id: string;
  code: string;
  name: string;
  timezone: string;
  phone: string | null;
  address: string | null;
  is_synthetic: boolean;
}

export interface DepartmentItem {
  id: string;
  hospital_id: string;
  code: string;
  name: string;
  description: string | null;
  floor_location: string | null;
}

export interface DoctorItem {
  id: string;
  hospital_id: string;
  department_id: string;
  employee_code: string;
  full_name: string;
  specialization: string;
  qualification: string | null;
  consultation_duration_minutes: number;
  languages_spoken: string[];
}

export interface SlotItem {
  id: string;
  hospital_id: string;
  department_id: string;
  doctor_id: string;
  slot_start: string;
  slot_end: string;
  slot_start_ist: string;
  slot_end_ist: string;
  status: string;
}

// --- Operational Readiness & Health ---

export type DependencyState =
  | "not_configured"
  | "configured_unverified"
  | "connected"
  | "error";

export interface HealthResponse {
  status: "ok";
  service: string;
  version: string;
  environment: string;
  timestamp: string;
}

export interface ReadinessResponse {
  status: "ready" | "not_ready";
  ready: boolean;
  database_ready: boolean;
  service: string;
  version: string;
  environment: string;
  checks: {
    database: DependencyState;
    supabase: DependencyState;
    openai: DependencyState;
    smallest_ai: DependencyState;
  };
  note: string;
  timestamp: string;
}

// --- Direct Appointment Booking & Readback Verification ---

export interface AppointmentBookRequest {
  hospital_id: string;
  patient_id: string;
  department_id: string;
  doctor_id: string;
  slot_id: string;
  journey_id?: string | null;
  reason_for_visit?: string | null;
  channel?: "VOICE" | "CHAT" | "WEB" | "DESK";
  idempotency_key?: string | null;
}

export interface AppointmentReadResponse {
  id: string;
  booking_reference: string;
  status: string;
  hospital_id: string;
  patient_id: string;
  journey_id: string | null;
  rescheduled_from_appointment_id: string | null;
  reason_for_visit: string | null;
  booked_at: string;
  cancelled_at: string | null;
  cancellation_reason: string | null;
  hospital: {
    id: string;
    code: string;
    name: string;
    timezone: string;
  };
  department: {
    id: string;
    code: string;
    name: string;
    floor_location: string | null;
  };
  doctor: {
    id: string;
    employee_code: string;
    full_name: string;
    specialization: string;
    consultation_duration_minutes: number;
  };
  slot: {
    id: string;
    slot_start: string;
    slot_end: string;
    timezone: string;
    status: string;
  };
}

export interface AppointmentBookingResponse {
  verified: boolean;
  verification_status: "VERIFIED_COMMITTED";
  idempotent_replay: boolean;
  action_intent_id: string;
  idempotency_key: string;
  appointment: AppointmentReadResponse;
}
