#!/usr/bin/env bash
# Runs once, when the data volume is first created.
#
# Two roles, never swapped:
#   network_owner  owns the databases and runs migrations (DDL). Not a superuser.
#   network_app    what the running service connects as. DML only, granted by
#                  migration 0001's default privileges. Not a superuser, and
#                  migration 0002 revokes UPDATE/DELETE on the audit table from it.
set -euo pipefail

: "${NETWORK_OWNER_PASSWORD:?NETWORK_OWNER_PASSWORD must be set in .env}"
: "${NETWORK_APP_PASSWORD:?NETWORK_APP_PASSWORD must be set in .env}"

psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \
  -v owner_pw="$NETWORK_OWNER_PASSWORD" -v app_pw="$NETWORK_APP_PASSWORD" <<'SQL'
CREATE ROLE network_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'owner_pw';
CREATE ROLE network_app   LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD :'app_pw';
CREATE DATABASE order_network      OWNER network_owner;
CREATE DATABASE order_network_test OWNER network_owner;
REVOKE ALL ON DATABASE order_network      FROM PUBLIC;
REVOKE ALL ON DATABASE order_network_test FROM PUBLIC;
GRANT CONNECT ON DATABASE order_network TO network_app;
-- TEMPORARY only where tests need it:
GRANT CONNECT, TEMPORARY ON DATABASE order_network_test TO network_app;
-- Nobody but the superuser connects to the maintenance database.
REVOKE CONNECT, TEMPORARY ON DATABASE postgres FROM PUBLIC;
SQL

# PostgreSQL 15+: the public schema belongs to the database owner, and ordinary
# roles cannot create objects in it. Make that explicit in both databases.
for db in order_network order_network_test; do
  psql -v ON_ERROR_STOP=1 --username postgres --dbname "$db" <<'SQL'
ALTER SCHEMA public OWNER TO network_owner;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL
done
