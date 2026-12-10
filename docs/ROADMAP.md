# CareLoop AI — Implementation Roadmap

## Phase 1: Project Foundation, Configuration & Health Endpoints (Completed)
- Verify local toolchain (Python 3.12, Node.js, npm, Git).
- Establish repository structure, `.gitignore`, architecture docs, and roadmap.
- Create isolated Python virtual environment (`backend/.venv`) with Phase 1 dependencies.
- Implement FastAPI entry point, Pydantic Settings (`backend/app/core/config.py`), `.env.example`, `GET /health`, and honest `GET /ready`.
- Add and execute pytest verification tests.

## Phase 2: Supabase PostgreSQL Schema, Migrations & Synthetic Data (Completed)
- Configure Alembic + SQLAlchemy 2 + Psycopg 3 async/sync engine.
- Implement normalized multi-tenant schema (`hospitals`, `departments`, `doctors`, `patients`, `patient_consents`, `appointment_slots`, `appointments`, `patient_journeys`, `action_intents`, `recovery_tasks`, `handoff_tasks`, `audit_events`, `knowledge_documents`, `knowledge_chunks` with `pgvector`).
- Enforce uniqueness/exclusion constraints for slot double-booking prevention and RLS policies.
- Seed clearly labeled synthetic hospital data (departments, doctors, schedules, policies).
- Upgrade `GET /ready` to verify real PostgreSQL connectivity.

## Phase 3: Patient Registration, Scheduling & Transactional Appointment APIs (Completed)
- Implement hospital, department, doctor, and future `Asia/Kolkata` slot discovery APIs (`/api/v1/hospitals`, `/departments`, `/doctors`, `/slots`).
- Implement fail-closed authorization context (`AuthContext`) with development/test-only synthetic demo bearer auth.
- Implement synthetic patient registration, consent persistence, and multi-factor identification boundary (`/api/v1/patients`, `/api/v1/patients/identify`).
- Implement atomic booking, retrieval, deterministic-lock-ordered rescheduling, and slot-releasing cancellation (`/api/v1/appointments`, `/{id}`, `/{id}/reschedule`, `/{id}/cancel`) with `ActionIntent` idempotency, fresh-transaction read-back verification, and `AuditEvent` logging.

## Phase 4: Verified Action Engine & Recovery Ledger (Completed)
- Upgrade appointment booking, rescheduling, and cancellation to durable `TX0 -> TX1 -> TX2` action intents with pre-assigned deterministic identifiers.
- Implement PostgreSQL-backed `RecoveryWorker` (`SELECT ... FOR UPDATE SKIP LOCKED`, worker leases, expired lease reclamation, monotonic `retry_count` fencing, bounded exponential backoff with jitter, and abandoned action discovery).
- Implement evidence-based reconciliation for booking, rescheduling, and cancellation (including historical reconciliation after later reschedule/cancel) and accountable `HandoffTask` escalation.
- Implement protected recovery/action/journey observability & manual retry APIs plus dev/test-only fault injection.

## Phase 5: AI Conversation Controller, Safety Gateway & Typed Tool Execution (Completed)
- Implement async OpenAI `gpt-5-nano` (`minimal` reasoning effort, max 512 completion tokens) structured intent extraction with bounded retries, telemetry, and cached readiness verification.
- Implement deterministic 14-state conversation controller persisted in `patient_journeys.checkpoint_data` with one-question-at-a-time prompting, confirmation invalidation on correction, and concurrent message protection.
- Implement Clinical Safety Gateway (conservative urgency detection, non-diagnostic boundary, prompt-injection blocking) and typed allowlisted `HospitalToolRegistry` (13 tools).
- Implement protected `/api/v1/conversations*` and `/api/v1/ai/verify` endpoints.

## Phase 6: Smallest.ai Voice Integration & Multilingual Testing (Next)
- **Phase A (Turn-Based):** Audio upload, Pulse STT transcription, AI journey turn, Lightning v3.1 Pro TTS (`meher`, WAV 24 kHz), latency instrumentation.
- **Phase B (Streaming):** WebSocket audio transport, VAD, barge-in cancellation, reconnection, and regional language verification (English + Kannada / Hindi fallback based on provider verification).

## Phase 7: Hospital Knowledge RAG, Staff Handoff & Operational Workflows
- Ingest synthetic hospital policies/FAQs into `knowledge_chunks` using `text-embedding-3-small` (1536 dims).
- Implement grounded retrieval with confidence checks and prompt-injection isolation.
- Implement staff handoff queues, accept/resolve endpoints, queue tokens, billing/report status, and follow-ups.

## Phase 8: React Frontend & Supervisor Dashboard
- Initialize React + TypeScript + Vite + Tailwind CSS + shadcn/ui + TanStack Query frontend.
- Build **Interface A** (Patient Voice Reception), **Interface B** (Hospital Command Center), and **Interface C** (Patient Journey Explorer).

## Phase 9: Reliability Lab, Automated Testing & Evaluation
- Build **Interface D** (Reliability Lab) invoking real backend failure/timeout/replay/contention paths (demo/test environments only).
- Execute the 50+ scenario evaluation suite measuring false confirmations (target: 0), duplicate bookings (target: 0), recovery rate, urgency escalation, and latency/cost metrics.

## Phase 10: Deployment, Documentation & Jury Demonstration
- Complete `PRODUCT_BRIEF.md`, `SECURITY.md`, `EVALUATION.md`, and production-readiness checklist.
- Rehearse the three mandatory demonstration journeys (New Patient, Returning Patient, Urgent Patient) and live reliability fault recovery.
