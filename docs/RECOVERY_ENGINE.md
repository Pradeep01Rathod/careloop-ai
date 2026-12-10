# CareLoop AI — Verified Action Engine & Recovery Ledger (Phase 4)

**Tagline:** No promise without proof. No handoff without an owner. Never retry an uncertain mutation blindly.

---

## 1. Durable Action State Machine (`action_intents`)

Every mutating hospital operation (`BOOK_APPOINTMENT`, `RESCHEDULE_APPOINTMENT`, `CANCEL_APPOINTMENT`) executes across three explicit transaction phases (`TX0 -> TX1 -> TX2`) rather than a single ephemeral transaction:

1. **`TX0` (Pre-Mutation Durability):**
   - Validates active hospital/actor/target entity ownership.
   - Pre-assigns deterministic identifiers (`planned_appointment_id`, `planned_booking_reference`) before attempting any hospital state mutation.
   - Persists `ActionIntent` in `action_intents` (`execution_status = "PENDING"`, `payload.logical_state = "RECEIVED"`) and links `PatientJourney`.
   - Protected by `uq_action_intents_hospital_idempotency_key` (`(hospital_id, idempotency_key)`).
2. **`TX1` (Atomic Hospital Mutation):**
   - Transitions `ActionIntent` to `execution_status = "IN_PROGRESS"` (`logical_state = "IN_PROGRESS"`), incrementing `attempt_count`.
   - Acquires PostgreSQL row locks (`SELECT ... FOR UPDATE`, ordered by ascending UUID across multiple slots to prevent deadlocks).
   - Executes the hospital mutation (`Appointment`, `AppointmentSlot`, `PatientJourney`, `AuditEvent`) atomically.
   - Definitive business rejections (`SlotUnavailableError`, `DuplicateBookingError`, `AppointmentStateError`) cleanly mark `ActionIntent` as `FAILED` (`FAILED_FINAL`).
   - Transient DB/network errors or crashes during `TX1` enqueue a `RecoveryTask` and return `503 UNKNOWN_TRANSACTION_OUTCOME`.
3. **`TX2` (Fresh-Transaction Read-Back Verification):**
   - Opens a brand-new PostgreSQL transaction after `TX1` commits.
   - Verifies committed appointment and slot states from PostgreSQL before transitioning `ActionIntent` to `VERIFIED_COMMITTED` (`verified_at = now()`).
   - If `TX2` fails, marks `COMMIT_UNKNOWN`, enqueues `RecoveryTask`, and returns `503 UNKNOWN_TRANSACTION_OUTCOME`—never returning false confirmation.

### Logical State Mapping (Reusing `0001_phase2_core_schema` Constraints)

| Logical State | `action_intents.execution_status` | `recovery_tasks.resolution_status` | Meaning |
| :--- | :--- | :--- | :--- |
| `RECEIVED` | `PENDING` | *(none)* | Durable intent recorded in `TX0` before mutation |
| `IN_PROGRESS` | `IN_PROGRESS` | *(none)* or `IN_PROGRESS` | `TX1` or worker reconciliation actively executing |
| `COMMIT_UNKNOWN` | `COMMIT_UNKNOWN` | `PENDING` / `IN_PROGRESS` | Outcome unverified after interruption; queued for reconciliation |
| `VERIFIED_COMMITTED` | `VERIFIED_COMMITTED` | `RECONCILED` (if recovered) | Fresh read-back or evidence reconciliation confirmed commit |
| `FAILED_RETRYABLE` | `COMMIT_UNKNOWN` / `IN_PROGRESS` | `PENDING` | Transient recovery failure scheduled with exponential backoff |
| `FAILED_FINAL` | `FAILED` | `EXHAUSTED` / *(none)* | Definitive rejection or permanent unrecoverable failure |
| `ESCALATED` | `FAILED` | `ESCALATED_TO_HANDOFF` | Exceeded retry budget or insufficient evidence; handed off to staff |

---

## 2. Persistent Recovery Ledger & Evidence-Based Reconciliation

- **Duplicate Task Prevention:** `recovery_tasks` enforces `uq_recovery_tasks_hospital_idempotency_key` via `INSERT ... ON CONFLICT DO NOTHING`.
- **Abandoned Action Discovery:** `RecoveryService.discover_abandoned_actions` scans `action_intents` stuck in `PENDING`, `IN_PROGRESS`, or `COMMIT_UNKNOWN` past `recovery_abandoned_threshold_seconds` with no matching `recovery_tasks` row (handling crashes before `RecoveryTask` creation or DB outages).
- **Evidence-Based Reconciliation (All 3 Operations):**
  1. **Booking (`BOOK_APPOINTMENT`):** Queries `appointments` by `planned_appointment_id` **across all statuses** (`CONFIRMED`, `RESCHEDULED`, `CANCELLED`, `COMPLETED`, `NO_SHOW`) and `audit_events` by `(hospital_id, idempotency_key, 'APPOINTMENT_BOOKED')`. Even if a subsequent reschedule or cancellation changed the appointment's current status, Case A (`VERIFIED_COMMITTED`) detects that the original booking succeeded without touching newer state. If neither appointment nor audit exists (`VERIFIED_NOT_COMMITTED`), retries only if the target slot is still `AVAILABLE` and in the future.
  2. **Rescheduling (`RESCHEDULE_APPOINTMENT`):** Checks `planned_new_appointment_id` (any status) + `old_appointment.status == 'RESCHEDULED'` + `APPOINTMENT_RESCHEDULED` audit. If not committed, retries only if `old_appointment` is still `CONFIRMED` and `new_slot` is `AVAILABLE`; otherwise preserves the original confirmed appointment and escalates.
  3. **Cancellation (`CANCEL_APPOINTMENT`):** Checks `APPOINTMENT_CANCELLED` audit or `CANCELLED` state; never disturbs a slot that may have been rebooked by a subsequent patient. If not committed and still `CONFIRMED`, completes cancellation and releases the slot.

---

## 3. PostgreSQL-Backed Recovery Worker Coordination

- **No Redis/Celery Required:** Uses PostgreSQL directly via `app/workers/recovery_worker.py`.
- **Concurrent-Safe Task Claiming:** Claims due `PENDING` tasks or expired `IN_PROGRESS` leases (`next_retry_at <= now`) using `SELECT ... FOR UPDATE SKIP LOCKED`, immediately incrementing `retry_count` (monotonic fencing token) and setting `next_retry_at = now + lease_seconds`, then **commits and releases all DB locks** before processing.
- **Expired Lease Reclamation & Stale Worker Protection:** Every finalization or backoff update executes a fenced `UPDATE recovery_tasks ... WHERE id = :id AND resolution_status = 'IN_PROGRESS' AND retry_count = :claimed_attempt`. If a stalled worker wakes up after another worker reclaimed its expired lease, `rowcount == 0`, the stale write is aborted, and `RECOVERY_STALE_WORKER_REJECTED` is audited.
- **Bounded Exponential Backoff with Jitter:** `min(max_backoff, base * 2^(attempt-1)) + jitter(0..25%)`, defaulting to `base=2.0s`, `max=60.0s`, `max_retries=5`, `lease=30s`.
- **Accountable Staff Handoff:** On retry exhaustion or insufficient evidence, creates at most one active `HandoffTask` (`SUPERVISOR_RECOVERY_QUEUE`), assigns an active on-duty staff member (`SUPERVISOR` -> `COORDINATOR` -> `RECEPTIONIST`) with `acknowledged_at = NULL`, sets `PatientJourney.requires_human_handoff = True`, and logs `RECOVERY_ESCALATED_TO_HANDOFF`.

---

## 4. Running the Recovery Worker (PowerShell)

```powershell
Set-Location C:\careloop\backend

# Run one discovery + claim + reconciliation cycle and exit
.\.venv\Scripts\python.exe -m app.workers.recovery_worker --once

# Run continuous polling worker (graceful Ctrl+C / SIGTERM shutdown)
.\.venv\Scripts\python.exe -m app.workers.recovery_worker --poll-interval 2.0 --lease-seconds 30
```
