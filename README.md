# CareLoop AI

**Tagline:** No promise without proof. No handoff without an owner.

CareLoop AI is a voice-first patient journey orchestration platform built for **CODERED'26 — Cassette Labs Track 02, Problem Statement 01 (The Autonomous Hospital Receptionist)**.

## Core Architectural Pillars

1. **Verified Commit Engine:** Never claims a critical booking or rescheduling action succeeded without a committed PostgreSQL transaction, constraint validation, and post-commit read-back verification.
2. **Recovery Ledger:** Persists patient journey states and action intents so interrupted calls, timeouts, disconnects, or restarts reconcile idempotently without duplicate appointments.
3. **Accountable Human Handoff:** Escalates uncertain, clinical, or uncompletable requests to named staff queues with ownership, SLA tracking, and audit trails—while routing urgent/distress situations immediately to emergency pathways.

## Project Status

- **Current Phase:** Phase 5 — AI Conversation Controller, Safety Gateway & Typed Tool Execution (Verified)
- **Synthetic Environment Notice:** CareLoop AI uses synthetic hospital data for hackathon demonstration and is not medically validated or production-ready for real patient care.

## Documentation

- [Project Status](docs/PROJECT_STATUS.md)
- [AI Orchestration](docs/AI_ORCHESTRATION.md)
- [Clinical Safety](docs/CLINICAL_SAFETY.md)
- [Conversation State Machine](docs/CONVERSATION_STATE_MACHINE.md)
- [Recovery Engine](docs/RECOVERY_ENGINE.md)
- [Failure Scenarios](docs/FAILURE_SCENARIOS.md)
- [API Reference](docs/API_REFERENCE.md)
- [Architecture Specification](docs/ARCHITECTURE.md)
- [Implementation Roadmap](docs/ROADMAP.md)
- [Database Security](docs/DATABASE_SECURITY.md)

## Quick Start (Backend — Phase 5)

From `C:\careloop\backend` in PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
# Recovery worker (separate terminal):
python -m app.workers.recovery_worker --poll-interval 2.0
```

- Health endpoint: `http://127.0.0.1:8000/health`
- Readiness endpoint: `http://127.0.0.1:8000/ready`
- Swagger UI: `http://127.0.0.1:8000/docs`
- Phase 3 isolated end-to-end HTTP demo: `& C:\careloop\scripts\demo_phase3_flow.ps1`
- Phase 4 isolated fault-injection & recovery jury demo: `& C:\careloop\scripts\demo_phase4_recovery.ps1`
- Phase 5 isolated live GPT-5 Nano patient journey demos: `& C:\careloop\scripts\demo_phase5_journeys.ps1`
