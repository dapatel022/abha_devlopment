#!/bin/sh
# One-shot MinIO setup for the order network (run by the minio-init service; safe to run again).
#  - two PRIVATE buckets: the service's and the test suite's (anonymous access: none);
#  - one restricted user per bucket (GetObject/PutObject on its own bucket only) — the API, the worker and the tests
#    never hold the root credentials (like the database's network_app role).
# Credentials arrive as environment variables from the repository-root .env; nothing is printed.
set -eu
mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
for bucket in order-network-reports order-network-reports-test; do
  mc mb --ignore-existing "local/$bucket" >/dev/null
  mc anonymous set none "local/$bucket" >/dev/null
  # Plan 04B round 2 (security N-3): versioning — an overwrite (or a delete marker) keeps the original version, so a
  # stolen service key cannot destroy a report. The service user still cannot read old versions, list or delete.
  mc version enable "local/$bucket" >/dev/null
done
mc admin policy create local order-network-app /policies/policy-app.json >/dev/null
mc admin policy create local order-network-test /policies/policy-test.json >/dev/null
mc admin user add local "$MINIO_APP_ACCESS_KEY" "$MINIO_APP_SECRET_KEY" >/dev/null
mc admin user add local "$MINIO_TEST_ACCESS_KEY" "$MINIO_TEST_SECRET_KEY" >/dev/null
mc admin policy attach local order-network-app --user "$MINIO_APP_ACCESS_KEY" >/dev/null 2>&1 || true
mc admin policy attach local order-network-test --user "$MINIO_TEST_ACCESS_KEY" >/dev/null 2>&1 || true
echo "minio-init: buckets private, restricted users ready"
