# CareLoop AI — System Architecture

## 1. Overview

CareLoop AI is a voice-first patient journey orchestration platform designed around **verifiable execution**, **crash/timeout recovery**, and **accountable human handoff**.

> **Tagline:** No promise without proof. No handoff without an owner.

All hospital operations in the MVP run against a clearly labeled **synthetic hospital environment** backed by Supabase PostgreSQL. CareLoop AI is an administrative orchestration system—not a diagnostic tool, clinical decision engine, or autonomous medical advisor.

---

## 2. Logical Request & Voice Pipeline

```text
Patient Voice / Text Interface
  -> Audio Transport & Voice Activity Handling
  -> Speech-to-Text Adapter (Smallest.ai Pulse)
  -> Clinical Safety Gateway (Urgency, Distress & Boundary Enforcement)
  -> Persistent Journey Controller (Validated State Machine)
  -> Structured Intent Extraction (OpenAI gpt-5-nano, typed schemas)
  -> Validated Hospital Tools & Policy Enforcement
  -> Verified Commit Engine (Idempotency + PostgreSQL Transaction + Read-Back)
  -> Supabase PostgreSQL (+ pgvector)
  -> Response Verification & Approved Template / RAG Grounding
  -> Text-to-Speech Adapter (Smallest.ai Lightning v3.1 Pro, voice: meher)
  -> Patient Audio + Transcript Response
```

### Supporting Subsystems
- **AI Conversation Controller & Safety Gateway (Phase 5 Implemented):** Persistent 14-state deterministic controller (`app/services/conversation_service.py`) backed by `patient_journeys.checkpoint_data`, pre/post-LLM `ClinicalSafetyGateway` (`app/safety/clinical_safety.py`), async OpenAI `gpt-5-nano` structured intent parser (`app/ai/openai_client.py`), and an allowlisted 13-tool `HospitalToolRegistry` (`app/ai/tool_registry.py`).
- **Recovery Worker (Phase 4 Implemented):** Standalone PostgreSQL-backed worker (`app/workers/recovery_worker.py`) polling `recovery_tasks` via `SELECT ... FOR UPDATE SKIP LOCKED`, discovering abandoned `PENDING`/`IN_PROGRESS`/`COMMIT_UNKNOWN` `action_intents`, reclaiming expired leases with monotonic `retry_count` fencing, reconciling booking/reschedule/cancel evidence across all appointment statuses, and escalating unresolvable failures to accountable `handoff_tasks`.
- **Hospital Knowledge Retrieval (RAG):** Uses `text-embedding-3-small` (1536 dimensions) + `pgvector` over approved hospital documents with version tracking, confidence thresholds, and prompt-injection isolation (retrieved text is strictly untrusted data).
- **Staff Handoff Manager:** Creates persistent `handoff_tasks` and `handoff_events` with queue assignment, privacy-minimized summaries, SLA tracking, and overdue escalation.
- **Supervisor Command Center & Journey Explorer:** Live operational visibility, appointment calendar, handoff ownership, recovery logs, and deterministic decision evidence (never exposing hidden model reasoning).
- **Reliability Lab (Demo/Test Only):** Authorized fault-injection endpoints triggering real backend failure modes (pre-commit timeout, post-commit timeout, replay, slot contention, provider failure, DB outage).

---

## 3. Architectural Decisions (Phase 1)

| Decision | Choice | Rationale |
| :--- | :--- | :--- |
| Backend Topology | Modular Monolith (FastAPI) | Minimizes operational complexity for hackathon MVP while preserving strict module boundaries (`core`, `api`, `models`, `services`, `repositories`, `safety`, `recovery`, `rag`, `voice`, `workers`). |
| Database & Vectors | Supabase PostgreSQL + pgvector + SQLAlchemy 2 + Psycopg 3 + Alembic | Single authoritative ACID store for journeys, appointments, idempotency records, recovery ledger, handoffs, and vector retrieval—eliminating distributed transaction drift. |
| LLM Strategy | OpenAI `gpt-5-nano` (`minimal` reasoning effort, max 512 completion tokens) | Low-latency structured intent extraction; never executes raw SQL or unrestricted backend actions. |
| Voice Provider | Smallest.ai (Pulse STT, Lightning v3.1 Pro TTS, `meher`, WAV @ 24 kHz) | Incremental rollout: Phase A turn-based upload/playback before Phase B WebSocket streaming and barge-in. |
| Configuration | Pydantic Settings (`app/core/config.py`) | Strict typed settings, safe `.env` loading, zero secret exposure in responses or logs, and honest readiness reporting when external services are unconfigured. |

---

## 4. Core Engineering Mechanisms

### A. Verified Commit Engine
Critical mutations (booking, rescheduling, cancellation) follow a deterministic contract:
1. Validate request schema, patient consent, and identity verification requirements.
2. Require explicit slot/action confirmation before execution.
3. Persist an `action_intents` record with a client/session `idempotency_key`.
4. Execute inside an ACID PostgreSQL transaction with row/slot-level locking and uniqueness constraints.
5. Read back the committed row from PostgreSQL.
6. Only upon verified read-back does the response layer emit a structured confirmation with reference ID.
7. If transaction outcome is indeterminate (e.g., network/DB timeout), mark state as `COMMIT_UNKNOWN` and enqueue reconciliation—never guess success.

### B. Recovery Ledger
Persists journey checkpoints and pending action intents in PostgreSQL:
- Reconciles `COMMIT_UNKNOWN` intents by checking the authoritative database state before retrying, preventing duplicate bookings.
- Resumes sensitive journeys only after re-verifying patient identity.
- Never promises automatic recovery if the initial intent failed before persistence.

### C. Accountable Human Handoff & Clinical Safety
- **Clinical Safety Gateway** runs before routine workflow processing. Possible emergencies or caller distress immediately trigger emergency-assistance guidance and terminate routine booking—never gated by a staff dashboard acknowledgement timer.
- Non-emergency escalations create a `handoff_tasks` item with queue, owner tracking, reason code, privacy-minimized summary, and escalation SLA.

---

## 5. Multi-Tenant & Security Boundaries

- **Tenant Isolation:** `hospital_id` scoped across clinical/administrative entities, enforced by PostgreSQL composite foreign keys, service-layer `AuthContext` checks, and Supabase RLS lockdown (`anon`/`authenticated` revoked).
- **Authorization Context (Phase 3):** Private patient and appointment endpoints fail closed (`401`) unless authenticated. Local development/testing uses an isolated HMAC-signed synthetic demo bearer mechanism (`app/core/auth.py`) that re-validates active hospitals, staff roles, and patient ownership against PostgreSQL and is automatically disabled outside `development`/`test`.
- **Transactional Appointment Engine (Phase 3):** Implemented across `app/api/v1/`, `app/services/`, `app/repositories/`, and `app/schemas/` using `Idempotency-Key` + SHA-256 `request_fingerprint` in `action_intents`, `SELECT ... FOR UPDATE` row locking (with deterministic ascending UUID lock ordering for reschedules), fresh-transaction read-back verification (`TX2`), `COMMIT_UNKNOWN` fallback marking, and structured `audit_events`.
- **Secret Hygiene:** Server-side only (`DATABASE_URL`, `OPENAI_API_KEY`, `SMALLEST_API_KEY`, `SUPABASE_SERVICE_ROLE_KEY`); structured error handlers redact credentials and never expose SQL or stack traces.
- **No Unverified Readiness:** `/health` confirms process liveness; `/ready` inspects actual configuration and PostgreSQL `SELECT 1` connectivity rather than returning hardcoded healthy states.
