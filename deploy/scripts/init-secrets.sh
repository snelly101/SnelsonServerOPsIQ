#!/usr/bin/env bash
# Generates local secret files (never overwrites existing ones). Run once from deploy/.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p secrets certs
gen() { [ -s "secrets/$1" ] || { printf '%s' "$2" > "secrets/$1"; echo "created secrets/$1"; }; }
rand() { python3 -c "import secrets; print(secrets.token_urlsafe($1), end='')"; }
fernet() { python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end='')"; }

gen postgres_password "$(rand 32)"
gen redis_password "$(rand 32)"
gen session_secret "$(rand 48)"
gen credential_keys "$(fernet)"
gen database_url "postgresql+psycopg://opsiq:$(cat secrets/postgres_password)@postgres:5432/opsiq"
gen redis_url "redis://:$(cat secrets/redis_password)@redis:6379/0"
[ -e secrets/entra_client_secret ] || { : > secrets/entra_client_secret; echo "EDIT secrets/entra_client_secret (Entra app client secret)"; }
[ -e secrets/smtp_password ] || : > secrets/smtp_password
[ -e certs/ca-bundle.pem ] || { cp /etc/ssl/certs/ca-certificates.crt certs/ca-bundle.pem; echo "created certs/ca-bundle.pem from system trust store - append your enterprise root/issuing CA certificates"; }
[ -e certs/server.crt ] || echo "PLACE the TLS certificate and key at certs/server.crt and certs/server.key (key must be readable by the nginx container user, uid 101: chown 101 certs/server.key && chmod 0400 certs/server.key)"
# the CA bundle holds public certificates only and must be readable by the container user (umask above is 077)
chmod 0644 certs/ca-bundle.pem
# container user 10001 must be able to read the secrets
chmod 0444 secrets/* 2>/dev/null || true
chmod 0700 secrets
echo "IMPORTANT: back up secrets/credential_keys separately from the database backups - without it stored integration credentials cannot be decrypted."
