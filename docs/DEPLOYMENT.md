# CareLoop AI — Deployment Architecture & Phase 10B Runbook

**Notice:** Synthetic demonstration data only (`NAVACARE-BLR-SYNTH`). Never deploy with real patient records without full clinical governance, HIPAA/DISHA compliance review, and production observability.

**Approval Gate:** Do **NOT** execute SQL against `public` or deploy until explicit final database approval is granted.

---

## 1. Architecture Separation (Vercel + Render + Supabase)

| Component | Host / Service | Build / Startup Command | Role / Database Credentials |
| :--- | :--- | :--- | :--- |
| **Frontend SPA** | Vercel (`frontend/`) | Build: `npm run build` / Output: `dist` | Public `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY` only (zero backend secrets) |
| **Backend Web API** | Render Web Service (`backend/`) | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` | Connects as least-privilege `careloop_app` (`NOBYPASSRLS`) via `DATABASE_URL` |
| **Recovery Worker** | Render Background Worker (`backend/`) | `python -m app.workers.recovery_worker --poll-interval 2.0` | Connects as least-privilege `careloop_worker` (`NOBYPASSRLS`) via `DATABASE_URL` |
| **Database Migrations** | Controlled CLI / CI step (`backend/`) | `alembic upgrade head` | Separate owner/migration credentials (`MIGRATION_DATABASE_URL`) never given to web/worker containers |

---

## 2. Required Environment Variable Names (No Secret Values Committed)

### Render Backend Web Service (`careloop-ai-backend`)
- `APP_ENV=production`
- `DEMO_AUTH_ENABLED=false`
- `FAULT_INJECTION_ENABLED=false`
- `DATABASE_URL` *(least-privilege `careloop_app` PostgreSQL SSL URI)*
- `SUPABASE_URL` *(used for asymmetric JWKS `/.well-known/jwks.json` & issuer verification)*
- `SUPABASE_JWT_SECRET` *(HS256 Supabase JWT signing secret when asymmetric JWKS is used/configured)*
- `SUPABASE_JWT_AUDIENCE=authenticated`
- `CORS_ALLOWED_ORIGINS` *(comma-separated Vercel production origin(s), e.g., `https://careloop-ai.vercel.app`; wildcard `*` and `localhost` are rejected)*
- `OPENAI_API_KEY`, `OPENAI_MODEL=gpt-5-nano`, `EMBEDDING_MODEL=text-embedding-3-small`
- `SMALLEST_API_KEY`, `SMALLEST_TTS_MODEL=lightning_v3.1_pro`, `SMALLEST_VOICE_ID=meher`
- `RATE_LIMIT_ENABLED=true`, `RATE_LIMIT_REQUESTS_PER_MINUTE=120`, `RATE_LIMIT_VOICE_PER_MINUTE=30`

### Render Background Recovery Worker (`careloop-ai-recovery-worker`)
- `APP_ENV=production`, `DEMO_AUTH_ENABLED=false`, `FAULT_INJECTION_ENABLED=false`
- `DATABASE_URL` *(least-privilege `careloop_worker` PostgreSQL SSL URI; scopes each cycle per active `hospital_id` with `app.current_worker_id`)*

### Vercel Frontend (`frontend/`)
- `VITE_API_BASE_URL` *(HTTPS URL of Render backend web service)*
- `VITE_SUPABASE_URL` *(Supabase project URL for browser email/password sign-in)*
- `VITE_SUPABASE_ANON_KEY` *(Browser-safe Supabase `anon` key only; never `SUPABASE_SERVICE_ROLE_KEY`)*

---

## 3. Exact Phase 10B Deployment Execution Checklist (After Explicit Approval)

1. **Run Read-Only Preflight Inspection (`public`):**
   - Execute [phase10b_preflight_inspect.sql](file:///C:/careloop/database/sql/phase10b_preflight_inspect.sql) in the Supabase SQL Editor (runs inside `BEGIN READ ONLY; ... COMMIT;`).
   - Verify existing roles (`postgres`, `anon`, `authenticated`), `relrowsecurity = true` on all 15 CareLoop tables, `alembic_version = 0001_phase2_core_schema`, and absence of conflicting policies or grants.

2. **Apply Hardened Least-Privilege RLS SQL (Explicit Approval Required):**
   - Review and execute [phase10a_least_privilege_rls.sql](file:///C:/careloop/database/sql/phase10a_least_privilege_rls.sql) as the owner/admin migration role inside its single `BEGIN; ... COMMIT;` transaction.
   - Note: It creates `careloop_app` and `careloop_worker` **without** hardcoded passwords, creates `public.supabase_identity_links`, scopes revocations strictly to CareLoop-owned tables, installs the hardened `SECURITY DEFINER` `public.careloop_resolve_supabase_actor` function, and attaches per-actor/per-patient/worker RLS policies.

3. **Generate Strong Runtime Credentials Securely (Never Committed to Git):**
   - Generate two independent 32-byte random passwords (e.g. `openssl rand -base64 32`) in your secret manager / secure shell.
   - In an interactive admin SQL session (never stored in migration files), set the passwords:
     ```sql
     ALTER ROLE careloop_app WITH PASSWORD '<GENERATED_CARELOOP_APP_PASSWORD>';
     ALTER ROLE careloop_worker WITH PASSWORD '<GENERATED_CARELOOP_WORKER_PASSWORD>';
     ```
   - Construct the two Render `DATABASE_URL` connection strings (using `careloop_app.<project_ref>` / `careloop_worker.<project_ref>` on the Supabase pooler if applicable) and store them directly in Render Secret Env Vars.

4. **Create Restricted Synthetic Accounts in Supabase Auth & Link Immutable `sub` IDs:**
   - In Supabase Auth (Admin API or Dashboard), create:
     - Synthetic staff coordinator account (`coordinator.synth@navacare.example`, email confirmed, `app_metadata: {"hospital_code": "NAVACARE-BLR-SYNTH", "staff_code": "STF-SYN-002"}`)
     - Synthetic patient account (e.g. `aditi.synth@navacare.example`, email confirmed, `app_metadata: {"hospital_code": "NAVACARE-BLR-SYNTH", "patient_mrn": "MRN-SYN-1001"}`)
   - Note each created user's immutable `auth.users.id` UUID (`<STAFF_AUTH_SUB>`, `<PATIENT_AUTH_SUB>`) and insert server-controlled links as the admin/owner role:
     ```sql
     INSERT INTO public.supabase_identity_links (
         supabase_user_id, hospital_id, actor_type, staff_id, expected_email, is_active
     )
     SELECT '<STAFF_AUTH_SUB>'::uuid, s.hospital_id, 'STAFF', s.id, s.email, true
     FROM public.staff_profiles s
     JOIN public.hospitals h ON h.id = s.hospital_id
     WHERE h.code = 'NAVACARE-BLR-SYNTH' AND s.staff_code = 'STF-SYN-002';

     INSERT INTO public.supabase_identity_links (
         supabase_user_id, hospital_id, actor_type, patient_id, expected_email, is_active
     )
     SELECT '<PATIENT_AUTH_SUB>'::uuid, p.hospital_id, 'PATIENT', p.id, 'aditi.synth@navacare.example', true
     FROM public.patients p
     JOIN public.hospitals h ON h.id = p.hospital_id
     WHERE h.code = 'NAVACARE-BLR-SYNTH' AND p.mrn = 'MRN-SYN-1001';
     ```

5. **Deploy Backend & Worker on Render (`render.yaml`):**
   - Connect repo via Blueprint (`render.yaml`), configure all secret env vars, deploy `careloop-ai-backend` (`careloop_app`) + `careloop-ai-recovery-worker` (`careloop_worker`).
   - Verify `GET /health` (`200 ok`), `GET /ready` (`database_ready: true`), `POST /api/v1/auth/demo-token` returns `401`, and `GET /api/v1/auth/me` validates the Supabase Auth JWT against PostgreSQL.

6. **Deploy Frontend on Vercel (`frontend/`):**
   - Set Root Directory to `frontend`, set `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_ANON_KEY`, deploy, and test synthetic email/password login for both patient and staff flows.

---

## 4. Exact Rollback Procedure (If Required)

- Execute [phase10b_rollback_rls.sql](file:///C:/careloop/database/sql/phase10b_rollback_rls.sql) as the owner/admin role (`BEGIN; ... COMMIT;`).
- It drops all Phase 10A/10B policies and CareLoop helper/resolver functions, revokes all CareLoop object grants from `careloop_app` and `careloop_worker`, drops `careloop_app` and `careloop_worker`, keeps `anon`/`authenticated` revoked on all CareLoop tables with RLS enabled (default-deny), and preserves all existing hospital, clinical, synthetic, and identity-link rows.
- Re-run [phase10b_preflight_inspect.sql](file:///C:/careloop/database/sql/phase10b_preflight_inspect.sql) to confirm the restored pre-10A permission state.
