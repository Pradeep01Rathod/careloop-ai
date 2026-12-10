-- ============================================================================
-- CareLoop AI — Phase 10B Read-Only Database Preflight Inspection
-- Safe to run before applying phase10a_least_privilege_rls.sql.
-- Strictly READ ONLY (zero DDL, zero DML, zero side effects).
-- ============================================================================

BEGIN READ ONLY;

-- 1. Existing database roles and privilege flags
SELECT
    r.rolname,
    r.rolsuper,
    r.rolinherit,
    r.rolcreaterole,
    r.rolcreatedb,
    r.rolcanlogin,
    r.rolbypassrls,
    r.rolconnlimit
FROM pg_roles r
WHERE r.rolname IN (
    'postgres',
    'anon',
    'authenticated',
    'service_role',
    'authenticator',
    'careloop_app',
    'careloop_worker'
)
ORDER BY r.rolname;

-- 2. Role memberships involving Supabase or CareLoop roles
SELECT
    role_r.rolname AS role_name,
    member_r.rolname AS member_name,
    grantor_r.rolname AS grantor_name,
    m.admin_option
FROM pg_auth_members m
JOIN pg_roles role_r ON role_r.oid = m.roleid
JOIN pg_roles member_r ON member_r.oid = m.member
JOIN pg_roles grantor_r ON grantor_r.oid = m.grantor
WHERE role_r.rolname IN ('anon', 'authenticated', 'service_role', 'authenticator', 'careloop_app', 'careloop_worker', 'postgres')
   OR member_r.rolname IN ('anon', 'authenticated', 'service_role', 'authenticator', 'careloop_app', 'careloop_worker', 'postgres')
ORDER BY role_r.rolname, member_r.rolname;

-- 3. Schema permissions for public and extensions (CareLoop-relevant roles)
SELECT
    n.nspname AS schema_name,
    pg_get_userbyid(n.nspowner) AS schema_owner,
    COALESCE(grantee.rolname, 'PUBLIC') AS grantee,
    acl.privilege_type,
    acl.is_grantable
FROM pg_namespace n
CROSS JOIN LATERAL aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) AS acl
LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee
WHERE n.nspname IN ('public', 'extensions')
  AND COALESCE(grantee.rolname, 'PUBLIC') IN (
      'PUBLIC', 'postgres', 'anon', 'authenticated', 'service_role', 'careloop_app', 'careloop_worker'
  )
ORDER BY n.nspname, grantee, acl.privilege_type;

-- 4. RLS status across CareLoop-owned tables
SELECT
    n.nspname AS schema_name,
    c.relname AS table_name,
    pg_get_userbyid(c.relowner) AS table_owner,
    c.relrowsecurity AS rls_enabled,
    c.relforcerowsecurity AS rls_forced
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind = 'r'
  AND c.relname IN (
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
      'supabase_identity_links',
      'alembic_version'
  )
ORDER BY c.relname;

-- 5. Effective table & column grants on CareLoop-owned tables
SELECT
    tp.table_schema,
    tp.table_name,
    tp.grantee,
    tp.privilege_type,
    tp.is_grantable
FROM information_schema.table_privileges tp
WHERE tp.table_schema = 'public'
  AND tp.table_name IN (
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
      'supabase_identity_links',
      'alembic_version'
  )
ORDER BY tp.table_name, tp.grantee, tp.privilege_type;

SELECT
    cp.table_schema,
    cp.table_name,
    cp.column_name,
    cp.grantee,
    cp.privilege_type
FROM information_schema.column_privileges cp
WHERE cp.table_schema = 'public'
  AND cp.table_name IN (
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
      'supabase_identity_links',
      'alembic_version'
  )
  AND cp.grantee IN ('careloop_app', 'careloop_worker', 'anon', 'authenticated')
ORDER BY cp.table_name, cp.grantee, cp.column_name, cp.privilege_type;

-- 5b. Default privileges in public schema (pg_default_acl)
SELECT
    pg_get_userbyid(d.defaclrole) AS owner,
    COALESCE(n.nspname, 'GLOBAL') AS schema_name,
    d.defaclobjtype,
    d.defaclacl::text AS default_acl
FROM pg_default_acl d
LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
WHERE n.nspname = 'public'
ORDER BY owner, d.defaclobjtype;

-- 6. Existing RLS policies on CareLoop-owned tables
SELECT
    p.schemaname,
    p.tablename,
    p.policyname,
    p.permissive,
    p.roles,
    p.cmd,
    p.qual,
    p.with_check
FROM pg_policies p
WHERE p.schemaname = 'public'
  AND p.tablename IN (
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
  )
ORDER BY p.tablename, p.policyname;

-- 7. CareLoop function definitions, owners, SECURITY DEFINER, search_path, and EXECUTE grants
SELECT
    n.nspname AS schema_name,
    p.proname AS function_name,
    pg_get_function_identity_arguments(p.oid) AS arguments,
    pg_get_userbyid(p.proowner) AS function_owner,
    p.prosecdef AS security_definer,
    p.proconfig AS function_config,
    COALESCE(grantee.rolname, 'PUBLIC') AS grantee,
    acl.privilege_type
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
LEFT JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) AS acl ON true
LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee
WHERE n.nspname = 'public'
  AND p.proname LIKE 'careloop\_%' ESCAPE '\'
ORDER BY p.proname, grantee;

-- 8. Alembic version & non-sensitive synthetic baseline check
SELECT version_num
FROM public.alembic_version;

COMMIT;
