-- Run once as the owner of an empty database, after putting two long, different passwords in place of the capitals.
-- The bots own the jobs. The portal may only look at two views of them, and keeps its accounts in a place of its own.
CREATE ROLE bots LOGIN PASSWORD 'BOTS-PASSWORD';
CREATE ROLE portal LOGIN PASSWORD 'PORTAL-PASSWORD';
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO bots;
GRANT USAGE ON SCHEMA public TO portal;
CREATE SCHEMA portal;
GRANT USAGE, CREATE ON SCHEMA portal TO portal;
ALTER ROLE portal SET search_path = portal, public;
