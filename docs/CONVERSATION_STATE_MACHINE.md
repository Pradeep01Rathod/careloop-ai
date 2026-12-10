# CareLoop AI — Persistent Conversation State Machine (Phase 5)

## 1. Logical States & Database Mapping (`patient_journeys`)

Conversation state is durably persisted in `patient_journeys.current_state` and `patient_journeys.checkpoint_data` (`JSONB`) so process restarts never lose journey progress or pending confirmations.

| Logical State (`checkpoint_data.logical_state`) | DB `patient_journeys.current_state` | Purpose |
| :--- | :--- | :--- |
| `GREETING` | `STARTED` | Initial conversation creation |
| `INTENT_DISCOVERY` | `INTENT_CAPTURED` | Clarifying whether caller wants registration, identification, booking, reschedule, cancel, or status |
| `PATIENT_REGISTRATION` | `IDENTITY_PENDING` | Collecting name -> phone -> DOB -> consent one focused question at a time |
| `IDENTITY_VERIFICATION` | `IDENTITY_PENDING` | Collecting multi-factor verifier (phone/MRN + DOB; never name alone) |
| `DEPARTMENT_SELECTION` | `INTENT_CAPTURED` | Selecting active clinical department |
| `DOCTOR_SELECTION` | `INTENT_CAPTURED` | Selecting active doctor in department |
| `SLOT_SELECTION` | `INTENT_CAPTURED` | Selecting valid future `Asia/Kolkata` `AVAILABLE` slot |
| `AWAITING_CONFIRMATION` | `AWAITING_CONFIRMATION` | Presenting concise summary + holding fresh `idempotency_key` awaiting explicit `'yes'` |
| `EXECUTING_ACTION` | `COMMIT_PENDING` | Running allowlisted transactional tool (`TX0 -> TX1 -> TX2`) |
| `PENDING_VERIFICATION` | `COMMIT_UNKNOWN` | Post-commit readback/DB outcome uncertain; Recovery Ledger queued |
| `RECOVERY_IN_PROGRESS` | `COMMIT_UNKNOWN` | Patient checked status while recovery task is still reconciling |
| `VERIFIED_COMPLETION` | `VERIFIED_BOOKING` / `RESCHEDULED` / `CANCELLED` / `IDENTITY_VERIFIED` | Database-verified completion with grounded `booking_reference` |
| `HUMAN_HANDOFF` | `HUMAN_HANDOFF` | Escalated to staff queue/owner (`acknowledged_at` reported honestly) |
| `URGENT_ESCALATION` | `URGENT_ESCALATION` | Clinical Safety Gateway interrupted flow with emergency guidance (`112`) |

---

## 2. State Transitions & Confirmation Invalidation

```text
GREETING -> INTENT_DISCOVERY
  |-> PATIENT_REGISTRATION -> DEPARTMENT_SELECTION
  |-> IDENTITY_VERIFICATION -> DEPARTMENT_SELECTION / SLOT_SELECTION / AWAITING_CONFIRMATION (cancel)
  |-> DEPARTMENT_SELECTION -> DOCTOR_SELECTION -> SLOT_SELECTION -> AWAITING_CONFIRMATION
        ^                                                                   |
        |--- (any correction / "change" / "no" invalidates confirmation) ---+
                                                                            | (explicit "yes")
                                                                            v
                                                                     EXECUTING_ACTION
                                                            /               |               \
                                              VERIFIED_COMPLETION   PENDING_VERIFICATION   HUMAN_HANDOFF
                                                                            |
                                                                 RECOVERY_IN_PROGRESS -> VERIFIED_COMPLETION / HUMAN_HANDOFF
```

- **One Focused Question at a Time:** Each turn prompts only for the next missing field or disambiguates ambiguous matches.
- **Confirmation Invalidation:** Changing department, doctor, date, or slot—or replying `"change"`/`"back"`/`"no"`—clears `pending_confirmation` (`idempotency_key` discarded) so a stale summary can never be accidentally confirmed.
- **Concurrency & Duplicate Message Protection:** Stable `message_id` values replay cached responses (`duplicate_replay=true`). Concurrent distinct messages serialize via short `SELECT ... FOR UPDATE` turn-claim (`in_flight_turn` + `turn_seq`) without holding DB row locks during OpenAI network calls.
