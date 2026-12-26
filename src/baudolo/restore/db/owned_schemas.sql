-- One CREATE SCHEMA per schema the login may drop, spelled as pg_dump does.
SET search_path = '';
SELECT 'CREATE SCHEMA ' || quote_ident(n.nspname) || ';'
  FROM pg_namespace n JOIN pg_roles login ON login.rolname = current_user
 WHERE n.nspowner = login.oid
    OR (NOT login.rolsuper AND pg_has_role(login.oid, n.nspowner, 'USAGE'));
