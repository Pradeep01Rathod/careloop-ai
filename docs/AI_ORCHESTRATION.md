# CareLoop AI — AI Orchestration & Typed Tool Registry (Phase 5)

**Tagline:** No promise without proof. No handoff without an owner. Clinical safety takes priority over task completion.

---

## 1. Architecture Overview

CareLoop AI is a **deterministic, database-backed autonomous hospital receptionist**—not an unconstrained chatbot. Every patient message follows a strict pipeline:

1. **Pre-LLM Safety & Injection Guard (`ClinicalSafetyGateway.evaluate_pre_llm`):** Checks conservative urgent symptoms, prompt injection/exfiltration attempts, and medical advice requests before any LLM call.
2. **Structured Intent Extraction (`OpenAIIntentClient.extract_intent`):** Calls OpenAI `gpt-5-nano` (`reasoning_effort="minimal"`, `max_completion_tokens=512`, `AsyncOpenAI.chat.completions.parse`) with `AIModelIntentOutput` Pydantic schema. Only bounded intent labels and surface hints are extracted; the model never invents IDs, availability, or booking references.
3. **Post-LLM Safety Check (`ClinicalSafetyGateway.evaluate_post_llm`):** Re-checks model-detected urgency signals, injection attempts, and medical-advice flags.
4. **Deterministic Conversation Controller (`ConversationService`):** Claims turn exclusivity via short `SELECT ... FOR UPDATE` (`in_flight_turn` + `turn_seq` optimistic check) on `patient_journeys`, advances one focused question at a time, invalidates prior confirmations on any change, and executes allowlisted tools.
5. **Typed Hospital Tool Registry (`HospitalToolRegistry`):** Enforces tool allowlisting, state preconditions, `AuthContext` permissions, explicit confirmation requirements, and Pydantic input/output validation before calling existing transactional services.
6. **Grounded Deterministic Responses:** Critical confirmations, pending verifications (`COMMIT_UNKNOWN`), escalations, and refusals use deterministic templates populated strictly from verified PostgreSQL read-back records.

---

## 2. OpenAI Integration & Readiness

- **Configured Model:** `gpt-5-nano` (with `reasoning_effort="minimal"`, `max_completion_tokens=512`, `timeout=20.0s`, `max_retries=2` on transient `RateLimitError`/`APITimeoutError`/`APIConnectionError` only—**never** retrying hospital mutations).
- **Telemetry:** Records `model_used`, `ai_provider_status`, `ai_latency_ms`, `tool_latency_ms`, `end_to_end_latency_ms`, `prompt_tokens`, `completion_tokens`, and `total_tokens` per turn without logging raw patient messages or secrets.
- **Fallback:** When OpenAI times out, rate-limits, or returns invalid output, `ConversationService` falls back cleanly to deterministic surface parsing or asks a focused clarification without crashing or mutating state.
- **Readiness Verification:** `POST /api/v1/ai/verify` runs a bounded probe and caches a timestamped `OpenAIVerificationRecord` (TTL `300s`). `GET /ready` reads this cache without making paid API calls on every readiness poll.

---

## 3. Typed Allowlisted Hospital Tool Registry (`app/ai/tool_registry.py`)

| Tool Name | Mutation | Requires Confirmation | Allowed States | Staff / Patient Permission |
| :--- | :---: | :---: | :--- | :--- |
| `list_hospitals` | No | No | All | Public / Authenticated |
| `list_departments` | No | No | All | Hospital-scoped |
| `find_doctors` | No | No | All | Hospital-scoped |
| `get_available_slots` | No | No | All | Hospital-scoped |
| `register_patient` | Yes | Yes | `PATIENT_REGISTRATION`, `AWAITING_CONFIRMATION`, `EXECUTING_ACTION` | Staff (`patients:register`) only |
| `identify_patient` | No | No | `IDENTITY_VERIFICATION`, `INTENT_DISCOVERY` | Staff (`patients:identify`) / Patient self |
| `book_appointment` | Yes | Yes | `AWAITING_CONFIRMATION`, `EXECUTING_ACTION` | Staff (`appointments:create`) / Patient self |
| `get_appointment` | No | No | All | Staff (`appointments:read`) / Patient self |
| `reschedule_appointment` | Yes | Yes | `AWAITING_CONFIRMATION`, `EXECUTING_ACTION` | Staff (`appointments:reschedule`) / Patient self |
| `cancel_appointment` | Yes | Yes | `AWAITING_CONFIRMATION`, `EXECUTING_ACTION` | Staff (`appointments:cancel`) / Patient self |
| `get_action_status` | No | No | All | Staff (`recovery:read`) / Patient self |
| `get_journey_status` | No | No | All | Staff (`recovery:read`) / Patient self |
| `request_human_handoff` | Yes | No | All | Hospital & journey scoped |

Arbitrary SQL, raw HTTP calls, filesystem access, and admin DB commands are strictly excluded from the registry.
