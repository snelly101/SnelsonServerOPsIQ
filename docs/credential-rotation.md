# Credential rotation

## Integration credentials (API keys, service account passwords)

1. Create the new secret in the vendor platform.
2. S.A.M.: Administration → Integrations → instance → **Rotate credentials**
   (`POST /api/integrations/{id}/credentials`, Administrator only). Supplied fields replace the
   stored ones; fields left out are kept (`merge: true`).
3. Run **Test connection**, confirm the next collection succeeds, then revoke the old secret at
   the vendor.

Stored values are never returned by the API or UI - only the field names and
`secrets_rotated_at`. The change is audited as `integration.credentials_rotated` (field names
only). Deleting an integration destroys its stored credentials.

The same applies to a Teams workflow URL on a notification channel: edit the channel and
supply the new URL.

## Credential encryption key

`deploy/secrets/credential_keys` holds one or more comma-separated Fernet keys. The first
encrypts; all decrypt.

```bash
cd /opt/opsiq/deploy
NEW=$(docker compose exec -T api python -m app.cli generate-key)
cp secrets/credential_keys secrets/credential_keys.bak            # keep until finished
printf '%s,%s' "$NEW" "$(cat secrets/credential_keys.bak)" > secrets/credential_keys
docker compose up -d --force-recreate api worker scheduler        # load both keys
docker compose exec -T api python -m app.cli rotate-keys          # re-encrypt everything under the new key
printf '%s' "$NEW" > secrets/credential_keys                      # drop the old key
docker compose up -d --force-recreate api worker scheduler
```

Verify with **Test connection** on an integration. Store the new key in your secure,
separate backup location; database backups taken *before* the rotation still need the old key.
The rotation is audited as `credentials.key_rotation`.

## Session secret

`secrets/session_secret` must be at least 32 characters. Sessions are random identifiers
stored in Redis, so replacing this value does not by itself invalidate them. To force everyone
to sign in again, flush sessions:

```bash
docker compose exec redis sh -c 'redis-cli -a "$(cat /run/secrets/redis_password)" --no-auth-warning --scan --pattern "opsiq:sess:*" | xargs -r redis-cli -a "$(cat /run/secrets/redis_password)" --no-auth-warning del'
```

## Entra SSO client secret

Create a second client secret on the SSO app registration, write its value to
`secrets/entra_client_secret`, `docker compose up -d --force-recreate api`, test a sign-in,
then delete the old secret in Entra. Diarise the expiry - S.A.M. does not monitor its own SSO
secret unless the Entra integration's app-credential check covers that application.

## PostgreSQL password

```bash
NEWPW=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
docker compose exec -T postgres psql -U opsiq -d opsiq -c "alter user opsiq password '$NEWPW'"
printf '%s' "$NEWPW" > secrets/postgres_password
printf 'postgresql+psycopg://opsiq:%s@postgres:5432/opsiq' "$NEWPW" > secrets/database_url
docker compose up -d --force-recreate api worker scheduler
```

## Redis password

Update `secrets/redis_password` and `secrets/redis_url` together, then
`docker compose up -d --force-recreate redis api worker scheduler`. Users stay signed in
(sessions persist in the Redis append-only file); in-flight collection tasks are re-queued.

## TLS certificate

Replace `certs/server.crt` / `certs/server.key`, then `docker compose exec web nginx -s reload`.
Application Health shows the expiry of the certificate served on `OPSIQ_PUBLIC_URL` where it
can read it.
