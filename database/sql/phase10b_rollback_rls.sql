-- ============================================================================
-- CareLoop AI — Phase 10B Exact Rollback SQL
-- Restores the pre-Phase-10A permission state (RLS enabled, default-deny for
-- anon/authenticated, no careloop_app/careloop_worker roles or helper functions).
-- Preserves all existing clinical/synthetic/identity-link data (zero DROP TABLE / TRUNCATE / DELETE).
-- ============================================================================

BEGIN;

-- 1. Drop all Phase 10A/10B RLS policies on CareLoop-owned tables
DROP POLICY IF EXISTS careloop_app_read_hospitals ON public.hospitals;
DROP POLICY IF EXISTS careloop_app_read_departments ON public.departments;
DROP POLICY IF EXISTS careloop_app_read_doctors ON public.doctors;
DROP POLICY IF EXISTS careloop_app_select_slots ON public.appointment_slots;
DROP POLICY IF EXISTS careloop_worker_select_slots ON public.appointment_slots;
DROP POLICY IF EXISTS careloop_app_update_slots ON public.appointment_slots;
DROP POLICY IF EXISTS careloop_worker_update_slots ON public.appointment_slots;

DROP POLICY IF EXISTS careloop_app_staff_profiles_tenant ON public.staff_profiles;
DROP POLICY IF EXISTS careloop_app_staff_profiles_select ON public.staff_profiles;
DROP POLICY IF EXISTS careloop_worker_staff_profiles_select ON public.staff_profiles;

DROP POLICY IF EXISTS careloop_app_patients_scope ON public.patients;
DROP POLICY IF EXISTS careloop_app_patients_select ON public.patients;
DROP POLICY IF EXISTS careloop_app_patients_insert ON public.patients;
DROP POLICY IF EXISTS careloop_app_patients_update ON public.patients;
DROP POLICY IF EXISTS careloop_app_patient_consents_scope ON public.patient_consents;

DROP POLICY IF EXISTS careloop_app_appointments_scope ON public.appointments;
DROP POLICY IF EXISTS careloop_worker_appointments_scope ON public.appointments;

DROP POLICY IF EXISTS careloop_app_journeys_scope ON public.patient_journeys;
DROP POLICY IF EXISTS careloop_worker_journeys_scope ON public.patient_journeys;

DROP POLICY IF EXISTS careloop_app_action_intents_tenant ON public.action_intents;
DROP POLICY IF EXISTS careloop_app_action_intents_scope ON public.action_intents;
DROP POLICY IF EXISTS careloop_worker_action_intents_scope ON public.action_intents;

DROP POLICY IF EXISTS careloop_app_recovery_tasks_tenant ON public.recovery_tasks;
DROP POLICY IF EXISTS careloop_app_recovery_tasks_select ON public.recovery_tasks;
DROP POLICY IF EXISTS careloop_app_recovery_tasks_insert ON public.recovery_tasks;
DROP POLICY IF EXISTS careloop_app_recovery_tasks_update ON public.recovery_tasks;
DROP POLICY IF EXISTS careloop_worker_recovery_tasks_scope ON public.recovery_tasks;

DROP POLICY IF EXISTS careloop_app_handoff_tasks_tenant ON public.handoff_tasks;
DROP POLICY IF EXISTS careloop_app_handoff_tasks_select ON public.handoff_tasks;
DROP POLICY IF EXISTS careloop_app_handoff_tasks_insert ON public.handoff_tasks;
DROP POLICY IF EXISTS careloop_app_handoff_tasks_update ON public.handoff_tasks;
DROP POLICY IF EXISTS careloop_worker_handoff_tasks_scope ON public.handoff_tasks;

DROP POLICY IF EXISTS careloop_app_audit_events_tenant ON public.audit_events;
DROP POLICY IF EXISTS careloop_app_audit_events_select ON public.audit_events;
DROP POLICY IF EXISTS careloop_app_audit_events_insert ON public.audit_events;
DROP POLICY IF EXISTS careloop_worker_audit_events_select ON public.audit_events;
DROP POLICY IF EXISTS careloop_worker_audit_events_insert ON public.audit_events;

DROP POLICY IF EXISTS careloop_app_knowledge_docs_tenant ON public.knowledge_documents;
DROP POLICY IF EXISTS careloop_app_knowledge_docs_select ON public.knowledge_documents;

DROP POLICY IF EXISTS careloop_app_knowledge_chunks_tenant ON public.knowledge_chunks;
DROP POLICY IF EXISTS careloop_app_knowledge_chunks_select ON public.knowledge_chunks;
DROP POLICY IF EXISTS careloop_app_knowledge_chunks_embedding_update ON public.knowledge_chunks;

-- 2. Drop CareLoop RLS helper & identity resolver functions
DROP FUNCTION IF EXISTS public.careloop_patient_can_update_slot(uuid, uuid, text, boolean);
DROP FUNCTION IF EXISTS public.careloop_resolve_supabase_actor(uuid, uuid, text, text, boolean, text, boolean, text, text);
DROP FUNCTION IF EXISTS public.careloop_resolve_supabase_actor(uuid, uuid, text, text, text, text);
DROP FUNCTION IF EXISTS public.careloop_current_hospital_id();
DROP FUNCTION IF EXISTS public.careloop_current_actor_type();
DROP FUNCTION IF EXISTS public.careloop_current_actor_id();
DROP FUNCTION IF EXISTS public.careloop_current_worker_id();

-- 3. Revoke all CareLoop-only object privileges from runtime roles & preserve pre-10A default-deny on anon/authenticated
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
        'knowledge_chunks'
    ];
BEGIN
    FOREACH tbl IN ARRAY careloop_tables
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM anon', tbl);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM authenticated', tbl);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'careloop_app') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM careloop_app', tbl);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'careloop_worker') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM careloop_worker', tbl);
        END IF;
    END LOOP;

    IF to_regclass('public.supabase_identity_links') IS NOT NULL THEN
        ALTER TABLE public.supabase_identity_links ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON TABLE public.supabase_identity_links FROM PUBLIC;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            REVOKE ALL ON TABLE public.supabase_identity_links FROM anon;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            REVOKE ALL ON TABLE public.supabase_identity_links FROM authenticated;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'careloop_app') THEN
            REVOKE ALL ON TABLE public.supabase_identity_links FROM careloop_app;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'careloop_worker') THEN
            REVOKE ALL ON TABLE public.supabase_identity_links FROM careloop_worker;
        END IF;
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'careloop_app') THEN
        REVOKE USAGE ON SCHEMA public FROM careloop_app;
        IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
            REVOKE USAGE ON SCHEMA extensions FROM careloop_app;
        END IF;
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'careloop_worker') THEN
        REVOKE USAGE ON SCHEMA public FROM careloop_worker;
        IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
            REVOKE USAGE ON SCHEMA extensions FROM careloop_worker;
        END IF;
    END IF;
END
$$;

-- 4. Drop runtime database roles cleanly
DROP ROLE IF EXISTS careloop_app;
DROP ROLE IF EXISTS careloop_worker;

COMMIT;
