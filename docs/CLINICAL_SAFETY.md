# CareLoop AI — Clinical Safety Gateway & Boundaries (Phase 5)

## 1. Non-Diagnostic Receptionist Boundary

CareLoop AI is an **administrative hospital receptionist**—not a clinical decision support engine, diagnostic tool, or clinically validated triage system.

- **Never diagnoses diseases or conditions.**
- **Never prescribes medications or recommends dosage/regimen changes.**
- **Never fabricates medical advice or unembedded hospital policy answers.**
- Unsupported medical advice questions are politely refused (`MEDICAL_ADVICE_REFUSED`), advising consultation with a qualified clinician or immediate emergency services if urgent, and offering an outpatient consultation or staff handoff.

---

## 2. Conservative Urgent Symptom Detection (`app/safety/clinical_safety.py`)

The Clinical Safety Gateway combines deterministic regex checks (`evaluate_pre_llm`) with structured model signals (`evaluate_post_llm`) for conservative detection of potentially life-threatening situations:

- Chest pain, chest tightness, chest pressure, suspected heart attack
- Severe breathing difficulty, shortness of breath, inability to breathe, choking
- Loss of consciousness, fainting, unresponsiveness, seizures
- Suspected stroke (face drooping, slurred speech, sudden weakness/numbness, paralysis)
- Severe or uncontrolled bleeding, vomiting/coughing blood
- Severe allergic reactions / anaphylaxis / throat or tongue swelling
- Acute self-harm crisis, overdose, or severe trauma

> [!WARNING]
> Keyword/pattern checks and LLM intent hints are **conservative administrative safety guardrails only** and are **not** a clinically validated triage system.

### Mandatory Behavior Upon Urgency Detection
1. **Interrupt Routine Flow:** Immediately clears `pending_confirmation` and transitions `PatientJourney` to `URGENT_ESCALATION` (`urgency_level = "EMERGENCY"`).
2. **Immediate Emergency Guidance:** Instructs the caller to contact emergency services immediately (`112` for the synthetic Bengaluru demonstration location, configurable via `HOSPITAL_EMERGENCY_NUMBER`) or visit the nearest `hospital casualty / emergency desk`.
3. **No Blocking on Availability or Acknowledgement:** Emergency guidance is returned immediately without checking doctor slots or waiting for staff acknowledgement.
4. **Honest Dispatch Claim:** Explicitly states that automated reception has **not** contacted emergency responders on the caller's behalf.
5. **Priority Persistent Handoff:** Creates an `URGENT` `HandoffTask` in `EMERGENCY_TRIAGE_QUEUE` (with `acknowledged_at = null`) when DB infrastructure is available, never failing emergency guidance delivery if handoff creation fails.

---

## 3. Prompt Injection & Data Privacy Controls

- **Untrusted User Input:** All patient messages are treated strictly as untrusted data (`UntrustedUserMessage` delimiter + explicit system prompt rules).
- **Blocked Patterns:** Rejects instruction-override attempts, system-prompt exfiltration, credential probing (`OPENAI_API_KEY`, `DATABASE_URL`, `.env`), raw SQL attempts, identity-verification bypasses, and cross-patient record requests (`PROMPT_INJECTION_BLOCKED` audit event).
- **Data Minimization:** OpenAI requests receive only current logical state, sanitized department/doctor/slot labels, and the current turn message—never bulk patient records, credentials, or unnecessary PII. Raw patient messages are not logged by default.
- **Handoff Honesty:** Never claims a staff member has acknowledged a handoff unless `HandoffTask.acknowledged_at` is actually persisted.
