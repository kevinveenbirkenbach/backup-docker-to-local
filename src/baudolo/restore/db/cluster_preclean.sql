-- Pre-clean for `restore cluster --empty`. A pg_dumpall stream recreates roles
-- and databases, so replaying it into a populated cluster dies on the first
-- CREATE ROLE. Emitted as one DROP per row and run via \gexec so each executes
-- as its own top-level statement: DROP DATABASE cannot run inside a
-- transaction block, which rules out a single DO block.
-- The phase column pins the order: databases must be gone before their owners
-- can be dropped, and DROP OWNED BY releases what a role still holds in the
-- control database and in template1. template0, template1, the control database
-- itself, the pg_* system roles and the connecting role are kept - the dump does
-- not recreate them and dropping them would end the session. Every other
-- database goes, also one its owner marked as a template: it would pin that
-- owner, and postgres drops it only without the mark.
-- The sweep stays catalog-wide on purpose: a scoped one leaves databases that
-- pin a dumped role in pg_shdepend, and DROP ROLE then fails after the databases
-- are already gone. assert_instance_matches_dump refuses before this runs.
-- template1 may refuse connections. psql ends at a failed \connect, so going
-- there and back first stops the sweep while every database is still there.
-- CASCADE takes everything that depends on what a role owns, also objects of
-- others and a cast, which has no owner: each of them stops a plain DROP OWNED.
\set control_db :DBNAME
\connect template1
\connect :control_db
SET search_path = '';
SELECT statement
  FROM (
    SELECT 1 AS phase,
           format('ALTER DATABASE %I WITH IS_TEMPLATE false', datname) AS statement
      FROM pg_database
     WHERE datistemplate
       AND datname NOT IN ('template0', 'template1', current_database())
    UNION ALL
    SELECT 2, format('DROP DATABASE IF EXISTS %I', datname)
      FROM pg_database
     WHERE datname NOT IN ('template0', 'template1', current_database())
    UNION ALL
    SELECT 3, format('DROP OWNED BY %I CASCADE', rolname)
      FROM pg_roles
     WHERE NOT starts_with(rolname, 'pg_')
       AND rolname <> current_user
  ) drops
 ORDER BY phase
\gexec
\connect template1
SET search_path = '';
SELECT statement
  FROM (
    SELECT 1 AS phase, format('DROP OWNED BY %I CASCADE', rolname) AS statement
      FROM pg_roles
     WHERE NOT starts_with(rolname, 'pg_')
       AND rolname <> current_user
    UNION ALL
    SELECT 2, format('DROP ROLE IF EXISTS %I', rolname)
      FROM pg_roles
     WHERE NOT starts_with(rolname, 'pg_')
       AND rolname <> current_user
  ) drops
 ORDER BY phase
\gexec
