# CareLoop AI — Database Security & Least-Privilege Requirements (Phase 10B)

## 1. Current Security Controls Implemented
- **Server-Side Credential Hygiene:** Database credentials (`DATABASE_URL`), OpenAI keys, Smallest.ai keys, and demo auth secrets are loaded exclusively via Pydantic `SecretStr` settings (`backend/app/core/config.py`) and never exposed in API payloads, error strings, or logs. Runtime SQL scripts never contain hardcoded passwords.
- **Anonymous Client Lockdown (Supabase PostgREST):** Migration `0001_phase2_core_schema` enables Row Level Security (`ENABLE ROW LEVEL SECURITY`) on all 15 internal CareLoop tables and revokes all table privileges from `anon` and `authenticated`. Phase 10B revocations/grants remain strictly scoped to CareLoop-owned objects.
- **Database-Level Tenant Isolation:** Child tables enforce composite foreign keys `(hospital_id, <parent>_id)` referencing parent `(hospital_id, id)` unique constraints so cross-tenant references are rejected by PostgreSQL itself.
- **Fail-Closed Application Authorization Context:** Private API routes require a verified `AuthContext` (`app/core/auth.py`). Arbitrary client headers (`X-Hospital-Id`, `X-Patient-Id`, `X-Role`) and `user_metadata` role claims are never trusted.
- **Immutable Supabase Subject Mapping (`supabase_identity_links` + Hardened `SECURITY DEFINER` Resolver):** `public.careloop_resolve_supabase_actor` requires an immutable verified JWT `sub` linked in server-controlled `public.supabase_identity_links`, pins `search_path = pg_catalog, public, pg_temp`, cross-checks `hospital_id`, `hospital_code`, verified `email`/`phone`, `staff_code`, `patient_mrn`, and active flags, and rejects ambiguous, inactive, or mismatched identities.
- **Environment-Gated Synthetic Demo Auth & Fault Injection:** Synthetic demo bearer tokens (`POST /api/v1/auth/demo-token`, protected by `X-Demo-Bootstrap-Key`) and reliability fault injection (`X-CareLoop-Fault`) are strictly restricted to `development` and `test` environments (`settings.is_demo_auth_active`, `settings.is_fault_injection_active`) and automatically disabled in `staging` and `production`.
- **No Service-Role Key Required:** FastAPI connects directly to PostgreSQL over SSL (`DATABASE_URL`) using SQLAlchemy 2 + Psycopg 3 without requiring `SUPABASE_SERVICE_ROLE_KEY`.

## 2. Phase 10B Least-Privilege Runtime Architecture (`database/sql/`)
1. **Separate Migration Role vs. Runtime Web Role (`careloop_app`) vs. Worker Role (`careloop_worker`):**
   - `careloop_app` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS`) serves the FastAPI web tier with strictly scoped privileges:
     - `staff_profiles`: `SELECT` only (runtime mutations prohibited; administrative owner/migration role only).
     - `knowledge_documents`: `SELECT` only (patients see `APPROVED` + `is_active = true` only).
     - `knowledge_chunks`: `SELECT` + column-scoped `UPDATE (embedding, embedding_model, metadata_json, updated_at)` restricted via RLS to authorized staff (`RECEPTIONIST`, `COORDINATOR`, `SUPERVISOR`) on approved active documents.
     - `audit_events`: append-only (`SELECT`, `INSERT`; no `UPDATE`/`DELETE`).
     - `patients`, `patient_consents`, `appointments`, `patient_journeys`, `action_intents`, `recovery_tasks`, `handoff_tasks`: `SELECT`, `INSERT`, `UPDATE` (no `DELETE`/`TRUNCATE`/`DDL`), with strict patient ownership on `patients`, `patient_consents`, `appointments`, `patient_journeys`, `action_intents`, `recovery_tasks` (patients cannot `UPDATE` recovery tasks), `handoff_tasks` (patients cannot `UPDATE`/acknowledge handoffs; staff acknowledgements require assigned owner or `SUPERVISOR`/`COORDINATOR`), and `audit_events` (patients scoped to own actor/journey inserts/readbacks only).
     - `supabase_identity_links`: default-deny (no direct access for `careloop_app`, `careloop_worker`, `anon`, or `authenticated`).
   - `careloop_worker` (`NOBYPASSRLS`) serves `RecoveryWorker` with explicit per-hospital tenant + worker context (`app.current_hospital_id`, `app.current_actor_type = 'RECOVERY_WORKER'`, `app.current_worker_id`) and minimal grants excluding `patients`, `patient_consents`, `knowledge_documents`, `knowledge_chunks`, and `supabase_identity_links`.
2. **Transaction-Scoped Tenant Context + Pool Reset:**
   - SQLAlchemy `begin` listener binds `app.current_hospital_id`, `app.current_actor_type`, `app.current_actor_id`, and `app.current_worker_id` via `set_config(..., true)` (transaction-local) and `checkin` executes `RESET` + `commit` to prevent pooled connection leakage.
3. **Preflight, Repeatability & Rollback:**
   - [phase10b_preflight_inspect.sql](file:///C:/careloop/database/sql/phase10b_preflight_inspect.sql): read-only preflight inspection.
   - [phase10a_least_privilege_rls.sql](file:///C:/careloop/database/sql/phase10a_least_privilege_rls.sql): transactional (`BEGIN; ... COMMIT;`), safely repeatable migration.
   - [phase10b_rollback_rls.sql](file:///C:/careloop/database/sql/phase10b_rollback_rls.sql): exact rollback preserving all data and restoring pre-10A permissions.
