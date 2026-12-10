# CareLoop AI — API Reference (Phase 3)

**Base URL (Local Development):** `http://127.0.0.1:8000`  
**Swagger UI:** `http://127.0.0.1:8000/docs`  
**Timezone Standard:** All scheduled timestamps are timezone-aware and serialized in `Asia/Kolkata` (`+05:30`).  
**Environment Notice:** All records are synthetic demonstration data. Phase 3 is not production-ready.

---

## 1. System & Readiness Endpoints

| Method | Path | Auth | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Public | Process liveness check (`200 OK`). |
| `GET` | `/ready` | Public | Honest dependency readiness (`503` while OpenAI/Smallest.ai/Supabase REST remain unverified; reports `database_ready: true` when `SELECT 1` passes). |

---

## 2. Authentication & Authorization Context

### Synthetic Demo Authentication (Development & Test Only)

- **Endpoint:** `POST /api/v1/auth/demo-token`
- **Availability:** Enabled **only** when `app_env` is `development` or `test` and `demo_auth_enabled=True`. Disabled (`401 UNAUTHENTICATED`) in `staging` and `production`.
- **Required Header:** `X-Demo-Bootstrap-Key: <DEMO_AUTH_BOOTSTRAP_KEY>`
- **Request Body (`DemoTokenRequest`):**
  - Staff: `{"hospital_code": "NAVACARE-BLR-SYNTH", "actor_type": "STAFF", "staff_code": "STF-SYN-001"}`
  - Patient: `{"hospital_code": "NAVACARE-BLR-SYNTH", "actor_type": "PATIENT", "mrn": "MRN-SYN-1001", "phone": "+91-90000-10001"}`
- **Token Usage:** Send `Authorization: Bearer <access_token>` on private endpoints.
- **Security Guarantee:** Arbitrary client headers (`X-Hospital-Id`, `X-Patient-Id`, `X-Role`) are never trusted. Every authenticated request re-verifies the active hospital and actor in PostgreSQL and derives permissions server-side into `AuthContext`.

### Role Permissions Matrix

| Actor / Role | Permissions |
| :--- | :--- |
| `RECEPTIONIST`, `COORDINATOR`, `SUPERVISOR` | `patients:register`, `patients:identify`, `appointments:create`, `appointments:read`, `appointments:reschedule`, `appointments:cancel`, `recovery:read`, `recovery:retry`, `fault_injection:trigger` |
| `NURSE_TRIAGE`, `BILLING_DESK` | `patients:identify`, `appointments:read`, `recovery:read` |
| `PATIENT` (self-scoped only) | `patients:identify:self`, `appointments:create:self`, `appointments:read:self`, `appointments:reschedule:self`, `appointments:cancel:self` |

---

## 3. Public Hospital Discovery APIs (Non-PII)

### `GET /api/v1/hospitals`
- **Query Params:** `code` (optional exact hospital code)
- **Behavior:** Returns only `is_active = true` hospitals.

### `GET /api/v1/departments`
- **Query Params:** `hospital_id` (UUID, optional), `code` (str, optional)
- **Behavior:** Returns only active departments belonging to active hospitals.

### `GET /api/v1/doctors`
- **Query Params:** `hospital_id` (UUID), `department_id` (UUID), `language` (str), `specialization` (str substring)
- **Behavior:** Returns only active doctors in active departments and hospitals.

### `GET /api/v1/slots`
- **Query Params:** `hospital_id` (UUID), `department_id` (UUID), `doctor_id` (UUID), `date` (`YYYY-MM-DD` in `Asia/Kolkata`), `limit` (`1..500`, default `200`)
- **Behavior:** Returns strictly `status = "AVAILABLE"` slots with `slot_start > utc_now()` for active hospitals, departments, and doctors. Unavailable (`BOOKED`, `HELD`, `BLOCKED`, `CANCELLED`) and past slots are never returned.
- **Demo Maintenance Utility:** Expired synthetic slots are never rewritten automatically; use `python -m app.db.refresh_demo_slots --days-ahead 3` in `backend/` to non-destructively insert upcoming `AVAILABLE` slots (`ON CONFLICT DO NOTHING`).

---

## 4. Patient Registration & Identification (Authenticated)

### `POST /api/v1/patients`
- **Auth:** Staff with `patients:register` in the target `hospital_id`.
- **Body (`PatientRegisterRequest`):** `hospital_id`, `full_name`, `phone`, optional `date_of_birth`, `gender`, `preferred_language` (default `"en"`), `mrn` (auto-generated if omitted), `is_synthetic` (must be `true`), `consents` (optional list of `{consent_type, status, policy_version, channel, evidence_ref}`).
- **Guarantees:**
  - Normalizes phone numbers and rejects duplicate `(hospital_id, phone)` or `(hospital_id, mrn)` with `409 DUPLICATE_PATIENT`.
  - Persists patient + consent rows + `PATIENT_REGISTERED` `AuditEvent` atomically.
- **Response (`201 Created`):** `{ "patient": {...}, "consents": [...] }`.

### `POST /api/v1/patients/identify`
- **Auth:** Staff with `patients:identify`, or `PATIENT` verifying their own record.
- **Body (`PatientIdentifyRequest`):** `hospital_id` plus at least two independent factors: `(phone + date_of_birth)`, `(mrn + date_of_birth)`, or `(mrn + phone)`, with optional `full_name`.
- **Identity Boundary:** Name-only identification is strictly rejected (`422 INVALID_INPUT`). Returns `verification_level: "SYNTHETIC_DEMO_MULTI_FACTOR"` (explicitly not production KYC). Mismatches return `404 PATIENT_NOT_FOUND` without disclosing partial field matches.

---

## 5. Transactional Appointment Engine (Authenticated)

All mutating appointment endpoints enforce:
1. Required `Idempotency-Key` header (or `idempotency_key` body field).
2. Deterministic SHA-256 `request_fingerprint` persisted in `action_intents` (`uq_action_intents_hospital_idempotency_key`).
3. PostgreSQL row-level locking (`SELECT ... FOR UPDATE`) and database unique/partial indexes (`uq_appointments_active_slot`, `uq_appointments_active_patient_doctor`).
4. Atomic commit in Transaction 1 (`TX1`) including `AuditEvent` and `PatientJourney` update.
5. **Fresh-transaction read-back verification (`TX2`)** before returning confirmation and setting `ActionIntent.execution_status = "VERIFIED_COMMITTED"`.
6. If `TX1` commits but `TX2` verification fails, `ActionIntent` is marked `COMMIT_UNKNOWN` and HTTP `503 UNKNOWN_TRANSACTION_OUTCOME` is returned—never fabricating confirmation or creating a duplicate booking.

### `POST /api/v1/appointments`
- **Headers:** `Authorization: Bearer ...`, `Idempotency-Key: <unique-key>`
- **Body (`AppointmentBookRequest`):** `hospital_id`, `patient_id`, `department_id`, `doctor_id`, `slot_id`, optional `journey_id`, `reason_for_visit`, `channel` (`VOICE|CHAT|WEB|DESK`).
- **Responses:**
  - `201 Created`: Newly booked and read-back verified (`verified: true`, `verification_status: "VERIFIED_COMMITTED"`, `idempotent_replay: false`).
  - `200 OK`: Idempotent replay with matching key & fingerprint (`idempotent_replay: true`).

### `GET /api/v1/appointments/{appointment_id}`
- **Auth:** Staff with `appointments:read` in the appointment's hospital, or owning patient (`appointments:read:self`). Cross-hospital and cross-patient requests fail with `403 UNAUTHORIZED`.
- **Response (`200 OK`):** Full appointment summary with nested `hospital`, `department`, `doctor`, and `slot` (`Asia/Kolkata` timestamps).

### `POST /api/v1/appointments/{appointment_id}/reschedule`
- **Headers:** `Authorization: Bearer ...`, `Idempotency-Key: <unique-key>`
- **Body (`AppointmentRescheduleRequest`):** `new_slot_id`, optional `reason`.
- **Guarantees:**
  - Locks both old and new `appointment_slots` rows in **deterministic ascending UUID order** (`ORDER BY id ASC FOR UPDATE`) to prevent deadlocks.
  - Validates the new slot is `AVAILABLE` and in the future **before** marking the old appointment `RESCHEDULED`, releasing `old_slot` (`AVAILABLE`), claiming `new_slot` (`BOOKED`), and inserting the linked replacement `Appointment` (`rescheduled_from_appointment_id`).
  - Failed reschedules roll back cleanly, leaving the original appointment `CONFIRMED` and original slot `BOOKED`.

### `POST /api/v1/appointments/{appointment_id}/cancel`
- **Headers:** `Authorization: Bearer ...`, `Idempotency-Key: <unique-key>`
- **Body (`AppointmentCancelRequest`, optional):** `cancellation_reason`.
- **Guarantees:**
  - Marks appointment `CANCELLED` (`cancelled_at`, `cancellation_reason`, `cancelled_by_type`, `cancelled_by_id`) without deleting the row, releases the slot back to `AVAILABLE`, and logs `APPOINTMENT_CANCELLED` `AuditEvent`.
  - Same `Idempotency-Key` returns the original verified cancellation (`idempotent_replay: true`). Calling cancel with a new key on an already cancelled appointment returns `409 APPOINTMENT_STATE_INVALID`.

---

## 6. Recovery, Action & Journey Observability APIs (Phase 4 — Authenticated)

### `GET /api/v1/actions/{action_id}`
- **Auth:** Staff with `recovery:read` in the action's hospital, or the owning `PATIENT`.
- **Returns:** `execution_status`, `logical_state` (`RECEIVED`, `IN_PROGRESS`, `COMMIT_UNKNOWN`, `VERIFIED_COMMITTED`, `FAILED_RETRYABLE`, `FAILED_FINAL`, `ESCALATED`), `attempt_count`, `result_entity_id`, `verified_at`, linked `recovery_task`, and linked `handoff_task`.

### `GET /api/v1/journeys/{journey_id}`
- **Auth:** Staff with `recovery:read` in the journey's hospital, or the owning `PATIENT`.
- **Returns:** Journey state (`current_state`, `requires_human_handoff`, `urgency_level`) plus linked `actions`, `recovery_tasks`, and `handoff_tasks`.

### `GET /api/v1/recovery/tasks` & `GET /api/v1/recovery/tasks/{task_id}`
- **Auth:** Hospital staff with `recovery:read` only (`PATIENT` denied with `403 UNAUTHORIZED`; cross-hospital denied with `403`).
- **Query Filters (list):** `resolution_status`, `failure_category`, `limit` (`1..200`).

### `POST /api/v1/recovery/tasks/{task_id}/retry`
- **Auth:** Hospital staff with `recovery:retry` (`RECEPTIONIST`, `COORDINATOR`, `SUPERVISOR`).
- **Behavior:** Claims the task under `FOR UPDATE` lease fencing, respects `max_retries` and active leases (`409 RECOVERY_STATE_INVALID` if already `RECONCILED`, `ESCALATED_TO_HANDOFF`, `EXHAUSTED`, active lease, or at retry limit), and executes evidence-based reconciliation.

### Development/Test Fault Injection Header
- **Header:** `X-CareLoop-Fault: <BEFORE_TX|BEFORE_COMMIT|AFTER_COMMIT_BEFORE_READBACK|AFTER_READBACK_BEFORE_RESPONSE|TEMP_DB_FAILURE|PERMANENT_RECOVERY_FAILURE>`
- **Restriction:** Strictly disabled outside `development`/`test` and rejected (`403`) for anonymous/patient callers.

---

## 7. AI Receptionist Conversation & Verification APIs (Phase 5 — Authenticated)

### `POST /api/v1/conversations`
- **Auth:** Hospital staff or authenticated patient (`hospital_id` and `patient_id` enforced).
- **Body (`ConversationStartRequest`):** optional `hospital_id`, `patient_id`, `channel` (`CHAT|VOICE|WEB|DESK`), `language`, `initial_message`, `message_id`.
- **Returns (`201 Created`):** `ConversationResponse` (`conversation_id`, `journey_id`, `current_state`, `assistant_response`, `next_required_information`, `pending_confirmation`, `verified_action_result`, `recovery_status`, `handoff_status`, `telemetry`).

### `POST /api/v1/conversations/{conversation_id}/messages`
- **Auth:** Staff in the conversation's hospital, or the owning `PATIENT`.
- **Headers:** Optional `X-CareLoop-Fault` (dev/test staff only).
- **Body (`ConversationMessageRequest`):** `message`, optional stable `message_id` for duplicate-safe retries.
- **Concurrency & Replay:** Duplicate `message_id` replays the original response (`duplicate_replay=true`). Concurrent distinct turns serialize via `FOR UPDATE` turn claims (`409` on race, zero double execution).

### `GET /api/v1/conversations/{conversation_id}` & `GET /api/v1/conversations/{conversation_id}/status`
- **Auth:** Staff in the conversation's hospital, or the owning `PATIENT`.
- **Returns:** Persistent conversation checkpoint state, pending confirmation, verified booking/reschedule/cancel references, recovery status, and handoff status.

### `POST /api/v1/ai/verify`
- **Auth:** Staff with `recovery:read`.
- **Behavior:** Runs a minimal live OpenAI `gpt-5-nano` structured output check and caches a timestamped verification record (TTL `300s`) surfaced in `GET /ready`.

---

## 8. Structured Error Format

All errors return:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Client-safe summary without SQL, credentials, or stack traces.",
    "details": {}
  }
}
```

| Error Code | HTTP Status | Trigger |
| :--- | :--- | :--- |
| `INVALID_INPUT` | `422` | Schema validation failure, missing idempotency key, name-only identification, slot/doctor mismatch |
| `UNAUTHENTICATED` | `401` | Missing/invalid/expired bearer token or demo auth disabled in non-dev/test env |
| `UNAUTHORIZED` | `403` | Cross-hospital access, cross-patient access, or insufficient staff role permission |
| `HOSPITAL_NOT_FOUND` / `DEPARTMENT_NOT_FOUND` / `DOCTOR_NOT_FOUND` / `PATIENT_NOT_FOUND` / `APPOINTMENT_NOT_FOUND` | `404` | Entity missing or inactive |
| `DUPLICATE_PATIENT` | `409` | Duplicate phone or MRN in same hospital |
| `SLOT_UNAVAILABLE` | `409` | Slot is not `AVAILABLE` or is in the past |
| `APPOINTMENT_STATE_INVALID` | `409` | Rescheduling/cancelling a non-`CONFIRMED` appointment |
| `DUPLICATE_BOOKING` | `409` | Patient already has a `CONFIRMED` appointment with the same doctor |
| `IDEMPOTENCY_CONFLICT` | `409` | Reused `Idempotency-Key` with different request parameters |
| `CONCURRENT_BOOKING_CONFLICT` | `409` | Concurrent slot claim rejected by PostgreSQL constraint |
| `DATABASE_UNAVAILABLE` | `503` | PostgreSQL connection/query outage (credentials redacted) |
| `UNKNOWN_TRANSACTION_OUTCOME` | `503` | Commit occurred but post-commit read-back verification failed (`COMMIT_UNKNOWN`) |
