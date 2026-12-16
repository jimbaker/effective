#!/usr/bin/env bash
# Bootstrap the local Absurd substrate for `effective` (sandbox Postgres).
#
# Requires a running local Postgres. Idempotent: safe to re-run. Makes the role and the database,
# then `effective store init` applies the vendored, pinned schema
# (src/effective/engines/absurd_schema/PIN.txt), migrating an older install in place.
#
# Needs no superuser step: absurd has had no uuid-ossp dependency since 0.5.0, so there is no
# `CREATE EXTENSION`. The role/database creation assumes rights over the local cluster.
#
#   bash scripts/setup_absurd.sh
set -eo pipefail

DB=effective
ROLE=effective
PW=effective
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DSN="postgresql://${ROLE}:${PW}@localhost:5432/${DB}"

echo "==> role ${ROLE}"
psql -d postgres -v ON_ERROR_STOP=1 <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='${ROLE}') THEN
    CREATE ROLE ${ROLE} LOGIN PASSWORD '${PW}';
  END IF;
END \$\$;
-- CREATEDB is for the PARALLEL test lane, which makes one database per xdist worker from a
-- template. The role never had it — the database below is created by the invoking user with
-- `createdb -O`, so nothing noticed. It reads as already-true on the pg-test container, where
-- the image makes `effective` a superuser; that is the container's doing, not this script's.
ALTER ROLE ${ROLE} CREATEDB;
SQL

echo "==> database ${DB}"
if [[ "$(psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='${DB}'")" != "1" ]]; then
  createdb -O "${ROLE}" "${DB}"
fi

echo "==> Absurd's schema, the queue 'default', and our tables (effective store init)"
# The pinned schema is vendored in the package (src/effective/engines/absurd_schema): the verb
# installs it on a fresh database or applies its migrations one release at a time, creates the
# queue, and applies effective.migrate, so these steps exist in one place.
( cd "${ROOT}" && uv run effective store init --store "${DSN}" >/dev/null )

# The TEMPLATE the parallel test lane copies, taken from `${DB}` the moment it is up to date.
# Refreshed on every run because `just migrate` reaches `${DB}` and not the template, and a
# template behind the migrations is a parallel run testing an old schema. `tests/conftest.py`
# checks `effective_migrations` against the tree and refuses rather than letting that pass.
#
# Unlike the pg-test container this database is NOT marked disposable, so conftest will refuse to
# fan out onto it — deliberately. A dev database is not a fixture, and the parallel lane creates
# and drops databases beside its template.
#
# BUILD FIRST, SWAP AFTER — the order is the whole point. `CREATE DATABASE … TEMPLATE` requires
# ZERO other sessions on the source, so `just serve`, the drain, the Shiny board or an open psql
# all make it fail, and this script's header promises it is idempotent and safe to re-run.
# Dropping the old template first and only then discovering the source is busy leaves the cluster
# with NO template, which is worse than leaving a stale one. Checking `pg_stat_activity` first
# only narrows that window — a session arriving between the check and the CREATE still loses it
# (reproduced by review). Creating under a scratch name is order-independent: if the CREATE
# fails, nothing has been destroyed and the existing template is untouched.
echo "==> template ${DB}_template (per-worker copies for -n auto)"
ADMIN="${DSN%/*}/postgres"
PGPASSWORD="${PW}" psql "${ADMIN}" -v ON_ERROR_STOP=1 -q \
  -c "DROP DATABASE IF EXISTS ${DB}_template_new WITH (FORCE);"
if PGPASSWORD="${PW}" psql "${ADMIN}" -v ON_ERROR_STOP=1 -q \
     -c "CREATE DATABASE ${DB}_template_new TEMPLATE ${DB};" 2>/dev/null; then
  PGPASSWORD="${PW}" psql "${ADMIN}" -v ON_ERROR_STOP=1 -q \
    -c "DROP DATABASE IF EXISTS ${DB}_template WITH (FORCE);" \
    -c "ALTER DATABASE ${DB}_template_new RENAME TO ${DB}_template;"
else
  PGPASSWORD="${PW}" psql "${ADMIN}" -q -c "DROP DATABASE IF EXISTS ${DB}_template_new;" || true
  echo "    ${DB} is in use — template left as it was (close other sessions and re-run"
  echo "    if you need the parallel test lane, \`just test\`'s -n auto)."
fi

echo "Absurd substrate ready: ${DSN}"
