-- Owner-filtered pre-clean for `restore --empty`. Emitted as one DROP per row and
-- run via \gexec so each executes as its own top-level statement: a single DO-block
-- would run every DROP in one transaction and exhaust max_locks_per_transaction on
-- large schemas (e.g. gitlab). Also drops user-owned non-public schemas so a dump
-- that CREATE SCHEMAs (e.g. discourse's discourse_functions) does not fail on an
-- already-existing schema. A schema that hosts an extension is emptied object by
-- object instead: dropping it would take the extension along, and an app login
-- cannot always create that again. Objects belonging to an extension are skipped: postgres
-- refuses to drop them one by one ("cannot drop function vector_in(...) because
-- extension vector requires it"), and the dump's CREATE EXTENSION IF NOT EXISTS
-- finds the surviving extension either way. Owning them is not enough to make them
-- droppable - an extension a role installed itself is owned by that role, so the
-- owner filter alone lets pgvector's members through.
SET search_path = '';
WITH owners AS (
  SELECT r.oid
    FROM pg_roles r JOIN pg_roles login ON login.rolname = current_user
   WHERE r.oid = login.oid
      OR (NOT login.rolsuper AND pg_has_role(login.oid, r.oid, 'USAGE'))
), contents AS (
  SELECT d.refobjid AS schema_oid, d.classid, d.objid,
         EXISTS (SELECT 1 FROM pg_depend e
                  WHERE e.classid = d.classid AND e.objid = d.objid
                    AND e.deptype = 'e') AS of_extension
    FROM pg_depend d
   WHERE d.refclassid = 'pg_namespace'::regclass
), owned AS (
  SELECT n.oid, n.nspname,
         EXISTS (SELECT 1 FROM contents c
                  WHERE c.schema_oid = n.oid
                    AND (c.of_extension OR c.classid = 'pg_extension'::regclass)
                ) AS hosts_extension
    FROM pg_namespace n
   WHERE NOT starts_with(n.nspname, 'pg_')
     AND n.nspname NOT IN ('public', 'information_schema')
     AND n.nspowner IN (SELECT oid FROM owners)
     AND NOT EXISTS (
           SELECT 1 FROM pg_depend dep
            WHERE dep.classid = 'pg_namespace'::regclass AND dep.objid = n.oid
              AND dep.deptype = 'e')
), emptied AS (
  SELECT oid FROM pg_namespace WHERE nspname = 'public'
  UNION ALL
  SELECT oid FROM owned WHERE hosts_extension
)
-- DROP ROUTINE takes functions, procedures and aggregates, also one without
-- arguments. pg_shdepend has no row for an object of the bootstrap superuser,
-- whose role always has the oid 10. The key columns of a partitioned table
-- depend on the table itself, hence objsubid 0 below.
SELECT format('DROP %s IF EXISTS %s CASCADE',
              CASE WHEN c.classid = 'pg_proc'::regclass THEN 'ROUTINE'
                   WHEN c.classid = 'pg_statistic_ext'::regclass THEN 'STATISTICS'
                   ELSE upper(named.type) END,
              named.identity)
  FROM contents c
  JOIN emptied ON emptied.oid = c.schema_oid
 CROSS JOIN LATERAL pg_identify_object(c.classid, c.objid, 0) named
 WHERE c.classid IN (
         'pg_class'::regclass, 'pg_proc'::regclass, 'pg_type'::regclass,
         'pg_operator'::regclass, 'pg_opclass'::regclass, 'pg_opfamily'::regclass,
         'pg_collation'::regclass, 'pg_conversion'::regclass,
         'pg_statistic_ext'::regclass, 'pg_ts_config'::regclass,
         'pg_ts_dict'::regclass, 'pg_ts_parser'::regclass,
         'pg_ts_template'::regclass)
   AND NOT c.of_extension
   AND NOT EXISTS (
         SELECT 1 FROM pg_depend part
          WHERE part.classid = c.classid AND part.objid = c.objid
            AND part.objsubid = 0 AND part.deptype = 'i')
   AND COALESCE(
         (SELECT o.refobjid FROM pg_shdepend o
           WHERE o.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
             AND o.classid = c.classid AND o.objid = c.objid AND o.deptype = 'o'),
         10::oid) IN (SELECT oid FROM owners)
UNION ALL
SELECT format('SELECT pg_catalog.lo_unlink(%s)', oid)
  FROM pg_largeobject_metadata
 WHERE lomowner IN (SELECT oid FROM owners)
UNION ALL
SELECT format('DROP SCHEMA IF EXISTS %I CASCADE', nspname)
  FROM owned
 WHERE NOT hosts_extension
\gexec
