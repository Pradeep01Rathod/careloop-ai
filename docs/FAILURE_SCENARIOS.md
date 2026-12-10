# CareLoop AI — Audited Failure Windows & Fault Injection Scenarios (Phase 4)

## 1. Failure Windows Audited in `appointment_service.py`

| Failure Window | Pre-Phase 4 Gap | Phase 4 Solution | Verified Outcome |
| :--- | :--- | :--- | :--- |
| **Crash before `TX1`** | `ActionIntent` only inserted inside `TX1`; crash left zero record | `TX0` persists durable `ActionIntent` (`PENDING`/`RECEIVED`) with `planned_appointment_id` before `TX1` | Abandoned action reconciler or recovery task executes safe retry or marks final |
| **Crash during `TX1` / `BEFORE_COMMIT`** | Rolled back `ActionIntent` with `TX1` | `ActionIntent` persists in `IN_PROGRESS`; `TX1` rolls back cleanly with zero orphaned slot reservation | Worker confirms `VERIFIED_NOT_COMMITTED` and safely completes if slot still `AVAILABLE` |
| **Connection loss during `COMMIT`** | Returned generic `503 DATABASE_UNAVAILABLE` without queuing recovery | Marks `COMMIT_UNKNOWN`, creates `RecoveryTask`, returns `503 UNKNOWN_TRANSACTION_OUTCOME` (or discovered on reconnect) | Evidence check distinguishes committed vs rolled-back without duplicate booking |
| **Commit succeeded, readback failed (`TX2`)** | Marked `COMMIT_UNKNOWN` without creating `RecoveryTask` | Atomically marks `COMMIT_UNKNOWN`, upserts `RecoveryTask`, returns `503 UNKNOWN_TRANSACTION_OUTCOME` | Worker reconciles via Case A (`VERIFIED_COMMITTED`); replay returns original booking ref |
| **Readback succeeded, response lost** | Client saw network timeout | `TX2` already committed `VERIFIED_COMMITTED` | Idempotent retry returns `200 OK` with original confirmation |
| **Process killed before `RecoveryTask` created** | `ActionIntent` stranded in `IN_PROGRESS` | `discover_abandoned_actions` scans stale `PENDING`/`IN_PROGRESS`/`COMMIT_UNKNOWN` intents | Reconciler creates single `RecoveryTask` (`ON CONFLICT DO NOTHING`) |
| **Concurrent / duplicate recovery workers** | No worker implementation | `SELECT ... FOR UPDATE SKIP LOCKED` + `retry_count` monotonic fencing token | Exactly one worker reconciles each task; stale workers rejected (`RECOVERY_STALE_WORKER_REJECTED`) |
| **Historical action re-checked after reschedule/cancel** | Naive check on `slot.status == 'BOOKED'` would falsely retry | Queries `appointments` by `planned_appointment_id` across **all statuses** + `audit_events` | Recognizes original operation committed without disturbing newer reschedule/cancellation |

---

## 2. Development & Test-Only Fault Injection Matrix

Fault injection (`app/core/fault_injection.py`) is **strictly disabled** outside `development` and `test` environments (`settings.is_fault_injection_active`) and is restricted to authenticated hospital staff with `fault_injection:trigger` permission (never available to anonymous or patient callers).

| Fault Point (`X-CareLoop-Fault`) | Injection Boundary | Expected API & Recovery Behavior |
| :--- | :--- | :--- |
| `BEFORE_TX` | After `TX0` durable commit, before `TX1` begins | API returns `503 UNKNOWN_TRANSACTION_OUTCOME`; `RecoveryTask` enqueued; worker safely executes booking |
| `BEFORE_COMMIT` | Inside `TX1` after slot lock & insert, before `COMMIT` | `TX1` rolls back cleanly (slot stays `AVAILABLE`); worker completes safe retry or escalates if slot taken |
| `AFTER_COMMIT_BEFORE_READBACK` | After `TX1` commits, before `TX2` readback runs | Appointment is committed in DB; API returns `503`; worker reconciles to `VERIFIED_COMMITTED` (`0` duplicates) |
| `AFTER_READBACK_BEFORE_RESPONSE` | After `TX2` sets `VERIFIED_COMMITTED`, before HTTP response | DB already `VERIFIED_COMMITTED`; retry with same `Idempotency-Key` returns `200` confirmation |
| `TEMP_DB_FAILURE` | Inside `TX1` or worker attempt | Transient failure triggers bounded exponential backoff + retry until `max_retries` |
| `WORKER_INTERRUPTION` | Inside worker immediately after claiming lease | Lease remains `IN_PROGRESS` until `lease_expires_at`, then reclaimed by healthy worker |
| `WORKER_LEASE_EXPIRATION` | Simulates stalled worker exceeding `lease_seconds` | Second worker reclaims expired lease; stale first worker fenced and rejected |
| `PERMANENT_RECOVERY_FAILURE` | Inside worker reconciliation | Immediately escalates to accountable `HandoffTask` (`ESCALATED_TO_HANDOFF`, `acknowledged_at = null`) |
