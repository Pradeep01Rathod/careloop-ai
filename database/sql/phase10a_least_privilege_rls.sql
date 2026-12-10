-- ============================================================================
-- CareLoop AI — Phase 10B Hardened Least-Privilege Role & Tenant RLS Migration
-- DO NOT EXECUTE AGAINST SHARED/PUBLIC DATABASES WITHOUT EXPLICIT APPROVAL.
-- Transactional, safely repeatable, scoped to CareLoop-owned objects only.
-- Does NOT drop, reset, or truncate any tables or synthetic demonstration rows.
-- ============================================================================

BEGIN;

-- 1. Create dedicated non-privileged runtime roles (NOBYPASSRLS, no hardcoded passwords).
-- Generate and configure strong passwords via ALTER ROLE during the approved deployment step.
DO $$
DECLARE
    v_role pg_roles%ROWTYPE;
BEGIN
    SELECT * INTO v_role FROM pg_roles WHERE rolname = 'careloop_app';
    IF NOT FOUND THEN
        CREATE ROLE careloop_app WITH
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOBYPASSRLS;
    ELSE
        IF v_role.rolsuper THEN
            RAISE EXCEPTION 'Existing careloop_app role must not have SUPERUSER privilege';
        END IF;
        IF NOT v_role.rolcanlogin OR v_role.rolcreatedb OR v_role.rolcreaterole OR v_role.rolinherit OR v_role.rolbypassrls THEN
            ALTER ROLE careloop_app WITH
                LOGIN
                NOCREATEDB
                NOCREATEROLE
                NOINHERIT
                NOBYPASSRLS;
        END IF;
    END IF;

    SELECT * INTO v_role FROM pg_roles WHERE rolname = 'careloop_worker';
    IF NOT FOUND THEN
        CREATE ROLE careloop_worker WITH
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOBYPASSRLS;
    ELSE
        IF v_role.rolsuper THEN
            RAISE EXCEPTION 'Existing careloop_worker role must not have SUPERUSER privilege';
        END IF;
        IF NOT v_role.rolcanlogin OR v_role.rolcreatedb OR v_role.rolcreaterole OR v_role.rolinherit OR v_role.rolbypassrls THEN
            ALTER ROLE careloop_worker WITH
                LOGIN
                NOCREATEDB
                NOCREATEROLE
                NOINHERIT
                NOBYPASSRLS;
        END IF;
    END IF;
END
$$;

-- 2. Server-controlled Supabase Auth subject-to-internal-actor link table.
-- Binds immutable Supabase auth.users.id (JWT sub) to a single internal staff or patient identity.
CREATE TABLE IF NOT EXISTS public.supabase_identity_links (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    supabase_user_id uuid NOT NULL UNIQUE,
    hospital_id uuid NOT NULL REFERENCES public.hospitals(id) ON DELETE RESTRICT,
    actor_type text NOT NULL CHECK (actor_type IN ('STAFF', 'PATIENT')),
    staff_id uuid NULL,
    patient_id uuid NULL,
    expected_email text NULL,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_supabase_identity_links_actor_fk CHECK (
        (actor_type = 'STAFF' AND staff_id IS NOT NULL AND patient_id IS NULL)
        OR (actor_type = 'PATIENT' AND patient_id IS NOT NULL AND staff_id IS NULL)
    ),
    CONSTRAINT fk_supabase_identity_links_staff FOREIGN KEY (hospital_id, staff_id)
        REFERENCES public.staff_profiles(hospital_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_supabase_identity_links_patient FOREIGN KEY (hospital_id, patient_id)
        REFERENCES public.patients(hospital_id, id) ON DELETE RESTRICT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_supabase_identity_links_hospital_staff
    ON public.supabase_identity_links (hospital_id, staff_id)
    WHERE staff_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_supabase_identity_links_hospital_patient
    ON public.supabase_identity_links (hospital_id, patient_id)
    WHERE patient_id IS NOT NULL;

ALTER TABLE public.supabase_identity_links ENABLE ROW LEVEL SECURITY;

-- 3. Scope revocations strictly to CareLoop-owned tables (never modify unrelated Supabase objects).
DO $$
DECLARE
    tbl text;
    careloop_tables text[] := ARRAY[
        'hospitals',
        'departments',
        'doctors',
        'staff_profiles',
        'patients',
        'patient_consents',
        'appointment_slots',
        'patient_journeys',
        'appointments',
        'action_intents',
        'recovery_tasks',
        'handoff_tasks',
        'audit_events',
        'knowledge_documents',
        'knowledge_chunks',
        'supabase_identity_links'
    ];
BEGIN
    FOREACH tbl IN ARRAY careloop_tables
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC, careloop_app, careloop_worker', tbl);
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM anon', tbl);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM authenticated', tbl);
        END IF;
    END LOOP;

    IF to_regclass('public.alembic_version') IS NOT NULL THEN
        REVOKE ALL ON TABLE public.alembic_version FROM PUBLIC, careloop_app, careloop_worker;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            REVOKE ALL ON TABLE public.alembic_version FROM anon;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            REVOKE ALL ON TABLE public.alembic_version FROM authenticated;
        END IF;
    END IF;
END
$$;

-- 4. Minimal schema & CareLoop-only table grants
GRANT USAGE ON SCHEMA public TO careloop_app, careloop_worker;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
        GRANT USAGE ON SCHEMA extensions TO careloop_app, careloop_worker;
    END IF;
END
$$;

-- Public clinical catalog discovery (read-only for web API)
GRANT SELECT ON TABLE public.hospitals, public.departments, public.doctors TO careloop_app;

-- Appointment slots: read catalog + column-scoped atomic reservation/release update
GRANT SELECT ON TABLE public.appointment_slots TO careloop_app;
GRANT UPDATE (status, hold_expires_at, version, updated_at)
    ON TABLE public.appointment_slots TO careloop_app;

-- Staff profiles: read-only at runtime; mutations restricted to administrative/owner operations
GRANT SELECT ON TABLE public.staff_profiles TO careloop_app;

-- Patient & clinical workflow tables (no DELETE / TRUNCATE / DDL)
GRANT SELECT, INSERT, UPDATE ON TABLE
    public.patients,
    public.patient_consents,
    public.appointments,
    public.patient_journeys,
    public.action_intents,
    public.recovery_tasks,
    public.handoff_tasks
TO careloop_app;

-- Audit ledger: strictly append-only (SELECT required for INSERT ... RETURNING + staff audit reads)
GRANT SELECT, INSERT ON TABLE public.audit_events TO careloop_app;

-- Knowledge RAG separation: document reads only; chunk updates restricted strictly to embedding sync columns
GRANT SELECT ON TABLE public.knowledge_documents TO careloop_app;
GRANT SELECT ON TABLE public.knowledge_chunks TO careloop_app;
GRANT UPDATE (embedding, embedding_model, metadata_json, updated_at)
    ON TABLE public.knowledge_chunks TO careloop_app;

-- Explicit minimal grants for RecoveryWorker role (no access to patients, consents, knowledge, or identity links)
GRANT SELECT ON TABLE public.hospitals, public.staff_profiles TO careloop_worker;
GRANT SELECT ON TABLE public.appointment_slots TO careloop_worker;
GRANT UPDATE (status, hold_expires_at, version, updated_at)
    ON TABLE public.appointment_slots TO careloop_worker;
GRANT SELECT, UPDATE ON TABLE public.patient_journeys, public.action_intents TO careloop_worker;
GRANT SELECT, INSERT, UPDATE ON TABLE public.appointments, public.recovery_tasks, public.handoff_tasks TO careloop_worker;
GRANT SELECT, INSERT ON TABLE public.audit_events TO careloop_worker;

-- 5. Transaction-local context accessor helpers (SECURITY INVOKER, pinned search_path)
CREATE OR REPLACE FUNCTION public.careloop_current_hospital_id()
RETURNS uuid
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT NULLIF(pg_catalog.current_setting('app.current_hospital_id', true), '')::uuid;
$$;

CREATE OR REPLACE FUNCTION public.careloop_current_actor_type()
RETURNS text
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT NULLIF(pg_catalog.current_setting('app.current_actor_type', true), '');
$$;

CREATE OR REPLACE FUNCTION public.careloop_current_actor_id()
RETURNS uuid
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT NULLIF(pg_catalog.current_setting('app.current_actor_id', true), '')::uuid;
$$;

CREATE OR REPLACE FUNCTION public.careloop_current_worker_id()
RETURNS text
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT NULLIF(pg_catalog.current_setting('app.current_worker_id', true), '');
$$;

REVOKE ALL ON FUNCTION public.careloop_current_hospital_id() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.careloop_current_actor_type() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.careloop_current_actor_id() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.careloop_current_worker_id() FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON FUNCTION public.careloop_current_hospital_id() FROM anon;
        REVOKE ALL ON FUNCTION public.careloop_current_actor_type() FROM anon;
        REVOKE ALL ON FUNCTION public.careloop_current_actor_id() FROM anon;
        REVOKE ALL ON FUNCTION public.careloop_current_worker_id() FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON FUNCTION public.careloop_current_hospital_id() FROM authenticated;
        REVOKE ALL ON FUNCTION public.careloop_current_actor_type() FROM authenticated;
        REVOKE ALL ON FUNCTION public.careloop_current_actor_id() FROM authenticated;
        REVOKE ALL ON FUNCTION public.careloop_current_worker_id() FROM authenticated;
    END IF;
END
$$;
GRANT EXECUTE ON FUNCTION public.careloop_current_hospital_id() TO careloop_app, careloop_worker;
GRANT EXECUTE ON FUNCTION public.careloop_current_actor_type() TO careloop_app, careloop_worker;
GRANT EXECUTE ON FUNCTION public.careloop_current_actor_id() TO careloop_app, careloop_worker;
GRANT EXECUTE ON FUNCTION public.careloop_current_worker_id() TO careloop_app, careloop_worker;

-- 6. Hardened SECURITY DEFINER Supabase JWT identity resolver.
-- Security properties:
-- - Must be owned by the migration/table owner role (never careloop_app, careloop_worker, or PUBLIC).
-- - Pinned search_path = pg_catalog, public, pg_temp with fully qualified table names.
-- - Requires immutable p_sub linked in public.supabase_identity_links (never resolves by email/phone/code/MRN alone).
-- - Cross-checks hospital, verified email/phone, staff_code, patient_mrn, active flags, and rejects any mismatch or ambiguity.
CREATE OR REPLACE FUNCTION public.careloop_resolve_supabase_actor(
    p_sub uuid,
    p_hospital_id uuid DEFAULT NULL,
    p_hospital_code text DEFAULT NULL,
    p_email text DEFAULT NULL,
    p_email_verified boolean DEFAULT false,
    p_phone text DEFAULT NULL,
    p_phone_verified boolean DEFAULT false,
    p_staff_code text DEFAULT NULL,
    p_patient_mrn text DEFAULT NULL
)
RETURNS TABLE(hospital_id uuid, actor_type text, actor_id uuid, actor_role text)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_link public.supabase_identity_links%ROWTYPE;
    v_hospital_code text;
    v_hospital_active boolean;
    v_staff public.staff_profiles%ROWTYPE;
    v_patient public.patients%ROWTYPE;
    v_norm_email text;
    v_norm_phone text;
    v_email_matches integer;
BEGIN
    IF p_sub IS NULL THEN
        RETURN;
    END IF;

    SELECT * INTO v_link
    FROM public.supabase_identity_links l
    WHERE l.supabase_user_id = p_sub;

    IF NOT FOUND OR v_link.is_active IS NOT TRUE THEN
        RETURN;
    END IF;

    SELECT h.code, h.is_active INTO v_hospital_code, v_hospital_active
    FROM public.hospitals h
    WHERE h.id = v_link.hospital_id;

    IF NOT FOUND OR v_hospital_active IS NOT TRUE THEN
        RETURN;
    END IF;

    IF p_hospital_id IS NOT NULL AND p_hospital_id <> v_link.hospital_id THEN
        RETURN;
    END IF;

    IF p_hospital_code IS NOT NULL AND pg_catalog.btrim(p_hospital_code) <> '' THEN
        IF v_hospital_code <> pg_catalog.btrim(p_hospital_code) THEN
            RETURN;
        END IF;
    END IF;

    v_norm_email := NULLIF(pg_catalog.lower(pg_catalog.btrim(COALESCE(p_email, ''))), '');
    v_norm_phone := NULLIF(pg_catalog.regexp_replace(pg_catalog.btrim(COALESCE(p_phone, '')), '[^0-9+]', '', 'g'), '');

    IF v_norm_email IS NOT NULL AND p_email_verified IS NOT TRUE THEN
        RETURN;
    END IF;

    IF v_norm_phone IS NOT NULL AND p_phone_verified IS NOT TRUE THEN
        RETURN;
    END IF;

    IF v_link.expected_email IS NOT NULL AND pg_catalog.btrim(v_link.expected_email) <> '' THEN
        IF v_norm_email IS NULL OR v_norm_email <> pg_catalog.lower(pg_catalog.btrim(v_link.expected_email)) THEN
            RETURN;
        END IF;
    END IF;

    IF v_link.actor_type = 'STAFF' THEN
        IF p_patient_mrn IS NOT NULL AND pg_catalog.btrim(p_patient_mrn) <> '' THEN
            RETURN;
        END IF;

        SELECT * INTO v_staff
        FROM public.staff_profiles s
        WHERE s.hospital_id = v_link.hospital_id
          AND s.id = v_link.staff_id;

        IF NOT FOUND OR v_staff.is_active IS NOT TRUE THEN
            RETURN;
        END IF;

        IF p_staff_code IS NOT NULL AND pg_catalog.btrim(p_staff_code) <> '' THEN
            IF v_staff.staff_code <> pg_catalog.btrim(p_staff_code) THEN
                RETURN;
            END IF;
        END IF;

        IF v_norm_email IS NOT NULL THEN
            IF v_staff.email IS NULL OR pg_catalog.lower(pg_catalog.btrim(v_staff.email)) <> v_norm_email THEN
                RETURN;
            END IF;
            SELECT pg_catalog.count(*)::integer INTO v_email_matches
            FROM public.staff_profiles s2
            WHERE s2.hospital_id = v_link.hospital_id
              AND s2.is_active = true
              AND pg_catalog.lower(pg_catalog.btrim(COALESCE(s2.email, ''))) = v_norm_email;
            IF v_email_matches <> 1 THEN
                RETURN;
            END IF;
        END IF;

        RETURN QUERY SELECT v_link.hospital_id, 'STAFF'::text, v_staff.id, v_staff.role::text;
        RETURN;
    END IF;

    IF v_link.actor_type = 'PATIENT' THEN
        IF p_staff_code IS NOT NULL AND pg_catalog.btrim(p_staff_code) <> '' THEN
            RETURN;
        END IF;

        SELECT * INTO v_patient
        FROM public.patients p
        WHERE p.hospital_id = v_link.hospital_id
          AND p.id = v_link.patient_id;

        IF NOT FOUND OR v_patient.is_active IS NOT TRUE THEN
            RETURN;
        END IF;

        IF p_patient_mrn IS NOT NULL AND pg_catalog.btrim(p_patient_mrn) <> '' THEN
            IF v_patient.mrn <> pg_catalog.btrim(p_patient_mrn) THEN
                RETURN;
            END IF;
        END IF;

        IF v_norm_phone IS NOT NULL THEN
            IF pg_catalog.regexp_replace(v_patient.phone, '[^0-9+]', '', 'g') <> v_norm_phone THEN
                RETURN;
            END IF;
        END IF;

        RETURN QUERY SELECT v_link.hospital_id, 'PATIENT'::text, v_patient.id, 'PATIENT'::text;
        RETURN;
    END IF;
END;
$$;

REVOKE ALL ON FUNCTION public.careloop_resolve_supabase_actor(uuid, uuid, text, text, boolean, text, boolean, text, text)
    FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON FUNCTION public.careloop_resolve_supabase_actor(uuid, uuid, text, text, boolean, text, boolean, text, text) FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON FUNCTION public.careloop_resolve_supabase_actor(uuid, uuid, text, text, boolean, text, boolean, text, text) FROM authenticated;
    END IF;
END
$$;
GRANT EXECUTE ON FUNCTION public.careloop_resolve_supabase_actor(uuid, uuid, text, text, boolean, text, boolean, text, text)
    TO careloop_app;

-- Hardened SECURITY DEFINER slot-ownership helper for patient RLS on appointment_slots.
-- Bypasses patient-scoped appointments RLS strictly inside this boolean predicate so another
-- patient's CONFIRMED appointment on a slot is never hidden, and binds mutations to an active
-- IN_PROGRESS ActionIntent targeting the exact slot UUID.
CREATE OR REPLACE FUNCTION public.careloop_patient_can_update_slot(
    p_hospital_id uuid,
    p_slot_id uuid,
    p_slot_status text,
    p_is_with_check boolean DEFAULT false
)
RETURNS boolean
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    v_hospital_id uuid := public.careloop_current_hospital_id();
    v_actor_type text := public.careloop_current_actor_type();
    v_actor_id uuid := public.careloop_current_actor_id();
BEGIN
    IF p_hospital_id IS NULL
       OR p_slot_id IS NULL
       OR v_hospital_id IS NULL
       OR v_actor_id IS NULL
       OR v_actor_type <> 'PATIENT'
       OR p_hospital_id <> v_hospital_id THEN
        RETURN false;
    END IF;

    -- Unfiltered check (SECURITY DEFINER): reject if ANY other patient holds a CONFIRMED appointment on this slot
    IF EXISTS (
        SELECT 1
        FROM public.appointments a_other
        WHERE a_other.hospital_id = p_hospital_id
          AND a_other.slot_id = p_slot_id
          AND a_other.status = 'CONFIRMED'
          AND a_other.patient_id <> v_actor_id
    ) THEN
        RETURN false;
    END IF;

    IF (NOT p_is_with_check AND p_slot_status = 'AVAILABLE')
       OR (p_is_with_check AND p_slot_status = 'BOOKED') THEN
        -- Reserving an AVAILABLE slot -> BOOKED (must match exact target slot in IN_PROGRESS BOOK/RESCHEDULE intent)
        RETURN EXISTS (
            SELECT 1
            FROM public.action_intents ai
            JOIN public.patient_journeys pj
              ON pj.hospital_id = ai.hospital_id
             AND pj.id = ai.journey_id
            WHERE ai.hospital_id = p_hospital_id
              AND ai.patient_id = v_actor_id
              AND pj.patient_id = v_actor_id
              AND ai.execution_status = 'IN_PROGRESS'
              AND pj.current_state IN ('COMMIT_PENDING', 'VERIFIED_BOOKING', 'RESCHEDULED')
              AND (
                  (ai.action_type = 'BOOK_APPOINTMENT' AND ai.payload->>'slot_id' = p_slot_id::text)
                  OR (ai.action_type = 'RESCHEDULE_APPOINTMENT' AND ai.payload->>'new_slot_id' = p_slot_id::text)
              )
        );
    ELSIF (NOT p_is_with_check AND p_slot_status = 'BOOKED')
          OR (p_is_with_check AND p_slot_status = 'AVAILABLE') THEN
        -- Releasing own BOOKED slot -> AVAILABLE (must match own appointment + exact target slot in IN_PROGRESS CANCEL/RESCHEDULE intent)
        RETURN EXISTS (
            SELECT 1
            FROM public.appointments a_own
            JOIN public.action_intents ai
              ON ai.hospital_id = a_own.hospital_id
             AND ai.patient_id = v_actor_id
            JOIN public.patient_journeys pj
              ON pj.hospital_id = ai.hospital_id
             AND pj.id = ai.journey_id
            WHERE a_own.hospital_id = p_hospital_id
              AND a_own.slot_id = p_slot_id
              AND a_own.patient_id = v_actor_id
              AND ai.execution_status = 'IN_PROGRESS'
              AND pj.patient_id = v_actor_id
              AND pj.current_state IN ('COMMIT_PENDING', 'CANCELLED', 'RESCHEDULED')
              AND (
                  (ai.action_type = 'CANCEL_APPOINTMENT' AND ai.payload->>'slot_id' = p_slot_id::text AND a_own.status IN ('CONFIRMED', 'CANCELLED'))
                  OR (ai.action_type = 'RESCHEDULE_APPOINTMENT' AND ai.payload->>'old_slot_id' = p_slot_id::text AND a_own.status IN ('CONFIRMED', 'RESCHEDULED'))
              )
        );
    END IF;

    RETURN false;
END;
$$;

REVOKE ALL ON FUNCTION public.careloop_patient_can_update_slot(uuid, uuid, text, boolean)
    FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON FUNCTION public.careloop_patient_can_update_slot(uuid, uuid, text, boolean) FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON FUNCTION public.careloop_patient_can_update_slot(uuid, uuid, text, boolean) FROM authenticated;
    END IF;
END
$$;
GRANT EXECUTE ON FUNCTION public.careloop_patient_can_update_slot(uuid, uuid, text, boolean)
    TO careloop_app;

-- 7. Row-Level Security Policies (drop-and-recreate for safe repeatability)

-- 7.1 Public Catalog Tables
DROP POLICY IF EXISTS careloop_app_read_hospitals ON public.hospitals;
CREATE POLICY careloop_app_read_hospitals ON public.hospitals
    FOR SELECT TO careloop_app, careloop_worker
    USING (is_active = true);

DROP POLICY IF EXISTS careloop_app_read_departments ON public.departments;
CREATE POLICY careloop_app_read_departments ON public.departments
    FOR SELECT TO careloop_app
    USING (is_active = true);

DROP POLICY IF EXISTS careloop_app_read_doctors ON public.doctors;
CREATE POLICY careloop_app_read_doctors ON public.doctors
    FOR SELECT TO careloop_app
    USING (is_active = true);

DROP POLICY IF EXISTS careloop_app_select_slots ON public.appointment_slots;
CREATE POLICY careloop_app_select_slots ON public.appointment_slots
    FOR SELECT TO careloop_app
    USING (true);

DROP POLICY IF EXISTS careloop_worker_select_slots ON public.appointment_slots;
CREATE POLICY careloop_worker_select_slots ON public.appointment_slots
    FOR SELECT TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

DROP POLICY IF EXISTS careloop_app_update_slots ON public.appointment_slots;
CREATE POLICY careloop_app_update_slots ON public.appointment_slots
    FOR UPDATE TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = appointment_slots.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND public.careloop_patient_can_update_slot(
                    appointment_slots.hospital_id,
                    appointment_slots.id,
                    appointment_slots.status,
                    false
                )
            )
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND status IN ('AVAILABLE', 'HELD', 'BOOKED', 'BLOCKED', 'CANCELLED')
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = appointment_slots.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND status IN ('AVAILABLE', 'BOOKED')
                AND public.careloop_patient_can_update_slot(
                    appointment_slots.hospital_id,
                    appointment_slots.id,
                    appointment_slots.status,
                    true
                )
            )
        )
    );

DROP POLICY IF EXISTS careloop_worker_update_slots ON public.appointment_slots;
CREATE POLICY careloop_worker_update_slots ON public.appointment_slots
    FOR UPDATE TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
        AND status IN ('AVAILABLE', 'BOOKED')
    );

-- 7.2 Staff Profiles (read-only for runtime roles; mutations prohibited for careloop_app/careloop_worker)
DROP POLICY IF EXISTS careloop_app_staff_profiles_tenant ON public.staff_profiles;
DROP POLICY IF EXISTS careloop_app_staff_profiles_select ON public.staff_profiles;
CREATE POLICY careloop_app_staff_profiles_select ON public.staff_profiles
    FOR SELECT TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            public.careloop_current_actor_type() = 'STAFF'
            OR (public.careloop_current_actor_type() = 'PATIENT' AND is_active = true AND on_duty = true)
        )
    );

DROP POLICY IF EXISTS careloop_worker_staff_profiles_select ON public.staff_profiles;
CREATE POLICY careloop_worker_staff_profiles_select ON public.staff_profiles
    FOR SELECT TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

-- 7.3 Patients & Consents
DROP POLICY IF EXISTS careloop_app_patients_scope ON public.patients;
DROP POLICY IF EXISTS careloop_app_patients_select ON public.patients;
CREATE POLICY careloop_app_patients_select ON public.patients
    FOR SELECT TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = patients.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND id = public.careloop_current_actor_id()
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_patients_insert ON public.patients;
CREATE POLICY careloop_app_patients_insert ON public.patients
    FOR INSERT TO careloop_app
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = patients.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
              AND sp.role IN ('RECEPTIONIST', 'COORDINATOR', 'SUPERVISOR')
        )
    );

DROP POLICY IF EXISTS careloop_app_patients_update ON public.patients;
CREATE POLICY careloop_app_patients_update ON public.patients
    FOR UPDATE TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = patients.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
              AND sp.role IN ('RECEPTIONIST', 'COORDINATOR', 'SUPERVISOR')
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = patients.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
              AND sp.role IN ('RECEPTIONIST', 'COORDINATOR', 'SUPERVISOR')
        )
    );

DROP POLICY IF EXISTS careloop_app_patient_consents_scope ON public.patient_consents;
CREATE POLICY careloop_app_patient_consents_scope ON public.patient_consents
    FOR ALL TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = patient_consents.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = patient_consents.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    );

-- 7.4 Appointments
DROP POLICY IF EXISTS careloop_app_appointments_scope ON public.appointments;
CREATE POLICY careloop_app_appointments_scope ON public.appointments
    FOR ALL TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = appointments.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = appointments.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    );

DROP POLICY IF EXISTS careloop_worker_appointments_scope ON public.appointments;
CREATE POLICY careloop_worker_appointments_scope ON public.appointments
    FOR ALL TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

-- 7.5 Patient Journeys (patient ownership enforced; null patient_id inaccessible to patients)
DROP POLICY IF EXISTS careloop_app_journeys_scope ON public.patient_journeys;
CREATE POLICY careloop_app_journeys_scope ON public.patient_journeys
    FOR ALL TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = patient_journeys.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = patient_journeys.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    );

DROP POLICY IF EXISTS careloop_worker_journeys_scope ON public.patient_journeys;
CREATE POLICY careloop_worker_journeys_scope ON public.patient_journeys
    FOR ALL TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

-- 7.6 Action Intents (strict patient ownership enforced)
DROP POLICY IF EXISTS careloop_app_action_intents_tenant ON public.action_intents;
DROP POLICY IF EXISTS careloop_app_action_intents_scope ON public.action_intents;
CREATE POLICY careloop_app_action_intents_scope ON public.action_intents
    FOR ALL TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = action_intents.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = action_intents.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    );

DROP POLICY IF EXISTS careloop_worker_action_intents_scope ON public.action_intents;
CREATE POLICY careloop_worker_action_intents_scope ON public.action_intents
    FOR ALL TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

-- 7.7 Recovery Tasks (staff/worker managed; patients may only read/enqueue for own journey, never update)
DROP POLICY IF EXISTS careloop_app_recovery_tasks_tenant ON public.recovery_tasks;
DROP POLICY IF EXISTS careloop_app_recovery_tasks_select ON public.recovery_tasks;
CREATE POLICY careloop_app_recovery_tasks_select ON public.recovery_tasks
    FOR SELECT TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = recovery_tasks.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND EXISTS (
                    SELECT 1 FROM public.patient_journeys pj
                    WHERE pj.hospital_id = recovery_tasks.hospital_id
                      AND pj.id = recovery_tasks.journey_id
                      AND pj.patient_id = public.careloop_current_actor_id()
                )
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_recovery_tasks_insert ON public.recovery_tasks;
CREATE POLICY careloop_app_recovery_tasks_insert ON public.recovery_tasks
    FOR INSERT TO careloop_app
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = recovery_tasks.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND retry_count = 0
                AND resolution_status = 'PENDING'
                AND EXISTS (
                    SELECT 1 FROM public.patient_journeys pj
                    WHERE pj.hospital_id = recovery_tasks.hospital_id
                      AND pj.id = recovery_tasks.journey_id
                      AND pj.patient_id = public.careloop_current_actor_id()
                )
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_recovery_tasks_update ON public.recovery_tasks;
CREATE POLICY careloop_app_recovery_tasks_update ON public.recovery_tasks
    FOR UPDATE TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = recovery_tasks.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
              AND sp.role IN ('RECEPTIONIST', 'COORDINATOR', 'SUPERVISOR')
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = recovery_tasks.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
              AND sp.role IN ('RECEPTIONIST', 'COORDINATOR', 'SUPERVISOR')
        )
    );

DROP POLICY IF EXISTS careloop_worker_recovery_tasks_scope ON public.recovery_tasks;
CREATE POLICY careloop_worker_recovery_tasks_scope ON public.recovery_tasks
    FOR ALL TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

-- 7.8 Handoff Tasks (patients read/create own unacknowledged handoffs only; acknowledgement/resolution strictly staff-authorized)
DROP POLICY IF EXISTS careloop_app_handoff_tasks_tenant ON public.handoff_tasks;
DROP POLICY IF EXISTS careloop_app_handoff_tasks_select ON public.handoff_tasks;
CREATE POLICY careloop_app_handoff_tasks_select ON public.handoff_tasks
    FOR SELECT TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = handoff_tasks.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_handoff_tasks_insert ON public.handoff_tasks;
CREATE POLICY careloop_app_handoff_tasks_insert ON public.handoff_tasks
    FOR INSERT TO careloop_app
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = handoff_tasks.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND patient_id = public.careloop_current_actor_id()
                AND acknowledged_at IS NULL
                AND resolved_at IS NULL
                AND resolution_status IN ('OPEN', 'ASSIGNED')
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_handoff_tasks_update ON public.handoff_tasks;
CREATE POLICY careloop_app_handoff_tasks_update ON public.handoff_tasks
    FOR UPDATE TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND (
            (
                (assigned_staff_id IS NULL OR assigned_staff_id = public.careloop_current_actor_id())
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = handoff_tasks.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR EXISTS (
                SELECT 1 FROM public.staff_profiles sp2
                WHERE sp2.hospital_id = handoff_tasks.hospital_id
                  AND sp2.id = public.careloop_current_actor_id()
                  AND sp2.is_active = true
                  AND sp2.role IN ('SUPERVISOR', 'COORDINATOR')
            )
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND (
            assigned_staff_id IS NULL
            OR assigned_staff_id = public.careloop_current_actor_id()
            OR EXISTS (
                SELECT 1 FROM public.staff_profiles sp2
                WHERE sp2.hospital_id = handoff_tasks.hospital_id
                  AND sp2.id = public.careloop_current_actor_id()
                  AND sp2.is_active = true
                  AND sp2.role IN ('SUPERVISOR', 'COORDINATOR')
            )
        )
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = handoff_tasks.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
        )
        AND (resolved_at IS NULL OR acknowledged_at IS NOT NULL)
    );

DROP POLICY IF EXISTS careloop_worker_handoff_tasks_scope ON public.handoff_tasks;
CREATE POLICY careloop_worker_handoff_tasks_scope ON public.handoff_tasks
    FOR ALL TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

-- 7.9 Audit Events (append-only; patients scoped strictly to own actor/journey events)
DROP POLICY IF EXISTS careloop_app_audit_events_tenant ON public.audit_events;
DROP POLICY IF EXISTS careloop_app_audit_events_select ON public.audit_events;
CREATE POLICY careloop_app_audit_events_select ON public.audit_events
    FOR SELECT TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = audit_events.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND (
                    (audit_events.actor_type = 'PATIENT' AND audit_events.actor_id = public.careloop_current_actor_id())
                    OR (
                        audit_events.journey_id IS NOT NULL
                        AND EXISTS (
                            SELECT 1 FROM public.patient_journeys pj
                            WHERE pj.hospital_id = audit_events.hospital_id
                              AND pj.id = audit_events.journey_id
                              AND pj.patient_id = public.careloop_current_actor_id()
                        )
                    )
                )
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_audit_events_insert ON public.audit_events;
CREATE POLICY careloop_app_audit_events_insert ON public.audit_events
    FOR INSERT TO careloop_app
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = audit_events.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND (
                    (audit_events.actor_type = 'PATIENT' AND audit_events.actor_id = public.careloop_current_actor_id())
                    OR (
                        audit_events.actor_type = 'SYSTEM'
                        AND audit_events.actor_id IS NULL
                        AND audit_events.journey_id IS NOT NULL
                        AND EXISTS (
                            SELECT 1 FROM public.patient_journeys pj
                            WHERE pj.hospital_id = audit_events.hospital_id
                              AND pj.id = audit_events.journey_id
                              AND pj.patient_id = public.careloop_current_actor_id()
                        )
                    )
                )
            )
        )
    );

DROP POLICY IF EXISTS careloop_worker_audit_events_select ON public.audit_events;
CREATE POLICY careloop_worker_audit_events_select ON public.audit_events
    FOR SELECT TO careloop_worker
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
    );

DROP POLICY IF EXISTS careloop_worker_audit_events_insert ON public.audit_events;
CREATE POLICY careloop_worker_audit_events_insert ON public.audit_events
    FOR INSERT TO careloop_worker
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'RECOVERY_WORKER'
        AND public.careloop_current_worker_id() IS NOT NULL
        AND actor_type = 'RECOVERY_WORKER'
    );

-- 7.10 Knowledge Documents & Chunks (approved-only patient reads; no document writes; staff-only embedding sync)
DROP POLICY IF EXISTS careloop_app_knowledge_docs_tenant ON public.knowledge_documents;
DROP POLICY IF EXISTS careloop_app_knowledge_docs_select ON public.knowledge_documents;
CREATE POLICY careloop_app_knowledge_docs_select ON public.knowledge_documents
    FOR SELECT TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = knowledge_documents.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND approval_status = 'APPROVED'
                AND is_active = true
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_knowledge_chunks_tenant ON public.knowledge_chunks;
DROP POLICY IF EXISTS careloop_app_knowledge_chunks_select ON public.knowledge_chunks;
CREATE POLICY careloop_app_knowledge_chunks_select ON public.knowledge_chunks
    FOR SELECT TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_id() IS NOT NULL
        AND (
            (
                public.careloop_current_actor_type() = 'STAFF'
                AND EXISTS (
                    SELECT 1 FROM public.staff_profiles sp
                    WHERE sp.hospital_id = knowledge_chunks.hospital_id
                      AND sp.id = public.careloop_current_actor_id()
                      AND sp.is_active = true
                )
            )
            OR (
                public.careloop_current_actor_type() = 'PATIENT'
                AND EXISTS (
                    SELECT 1 FROM public.knowledge_documents kd
                    WHERE kd.hospital_id = knowledge_chunks.hospital_id
                      AND kd.id = knowledge_chunks.document_id
                      AND kd.approval_status = 'APPROVED'
                      AND kd.is_active = true
                )
            )
        )
    );

DROP POLICY IF EXISTS careloop_app_knowledge_chunks_embedding_update ON public.knowledge_chunks;
CREATE POLICY careloop_app_knowledge_chunks_embedding_update ON public.knowledge_chunks
    FOR UPDATE TO careloop_app
    USING (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = knowledge_chunks.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
              AND sp.role IN ('RECEPTIONIST', 'COORDINATOR', 'SUPERVISOR')
        )
        AND EXISTS (
            SELECT 1 FROM public.knowledge_documents kd
            WHERE kd.hospital_id = knowledge_chunks.hospital_id
              AND kd.id = knowledge_chunks.document_id
              AND kd.approval_status = 'APPROVED'
              AND kd.is_active = true
        )
    )
    WITH CHECK (
        hospital_id = public.careloop_current_hospital_id()
        AND public.careloop_current_actor_type() = 'STAFF'
        AND EXISTS (
            SELECT 1 FROM public.staff_profiles sp
            WHERE sp.hospital_id = knowledge_chunks.hospital_id
              AND sp.id = public.careloop_current_actor_id()
              AND sp.is_active = true
              AND sp.role IN ('RECEPTIONIST', 'COORDINATOR', 'SUPERVISOR')
        )
        AND EXISTS (
            SELECT 1 FROM public.knowledge_documents kd
            WHERE kd.hospital_id = knowledge_chunks.hospital_id
              AND kd.id = knowledge_chunks.document_id
              AND kd.approval_status = 'APPROVED'
              AND kd.is_active = true
        )
    );

COMMIT;
