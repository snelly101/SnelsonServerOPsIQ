# Local accounts

S.A.M. is designed to sign users in through Microsoft Entra ID. Local accounts (an e-mail
address and a password held by S.A.M.) are an **opt-in alternative**, intended for getting a new
installation running before the Entra app registration exists, or as a deliberately kept
break-glass account. They are **off by default**.

Local accounts are not covered by your tenant's MFA or Conditional Access. Keep the number
small, and switch the feature off once Entra sign-in works unless you have a reason to keep it.

## Enabling

In `deploy/.env`:

```
OPSIQ_LOCAL_AUTH_ENABLED=true
```

Leave `OPSIQ_ENTRA_TENANT_ID` and `OPSIQ_ENTRA_CLIENT_ID` empty if Entra is not set up yet (a
half-filled Entra configuration is rejected at start-up). Then apply it:

```bash
sudo docker compose up -d
```

Both methods can be enabled together; the sign-in page then shows "Sign in with Microsoft" and
the local form.

## Creating the first administrator

There is no default account and no default password. Create the first one from the host:

```bash
sudo docker compose exec api python -m app.cli create-local-user --email you@yourdomain.com --name "Your Name" --role administrator
```

The command prints a 20-character one-time password. Sign in with it and you are required to
choose your own password before anything else is accessible. After that, create further
accounts under **Administration → Users & Roles → Add local account**; each new account also
gets a one-time password, shown once to the administrator.

## Rules that apply

| | |
|---|---|
| Password length | at least 12 characters (`OPSIQ_LOCAL_AUTH_MIN_PASSWORD_LENGTH`); must not contain the user name or be highly repetitive |
| Storage | scrypt hash with a per-password random salt; never logged, never returned by the API, never written to the audit log |
| Temporary passwords | random, shown once, must be changed at first sign-in |
| Lockout | 5 consecutive failures lock the account for 15 minutes (`OPSIQ_LOCAL_AUTH_MAX_FAILURES`, `OPSIQ_LOCAL_AUTH_LOCKOUT_MINUTES`) |
| Rate limiting | sign-in and password change share the strict sign-in limits at nginx and in the API |
| Failure message | identical for unknown account, wrong password and locked account |
| Password change / reset | ends every other session of that account |
| Roles | set on the account by an administrator (Entra role mappings do not apply) |
| Audit | account creation, sign-in, failed sign-in, lockout, password change and reset are all audited |

## Forgotten password or locked account

An administrator uses **Reset password** on the Users & Roles page: a new one-time password is
issued, the account is unlocked and its sessions end. If no administrator can sign in:

```bash
sudo docker compose exec api python -m app.cli reset-local-password --email you@yourdomain.com
```

There is no self-service "forgot password" e-mail flow.

## Moving to Entra ID later

1. Complete [entra-app-registration.md](entra-app-registration.md) and set the tenant ID, client
   ID and client secret. Restart with both methods enabled.
2. Sign in with Microsoft and confirm your Entra account receives the administrator role.
3. Set `OPSIQ_LOCAL_AUTH_ENABLED=false` and run `sudo docker compose up -d`.

From that moment local sign-in returns "not found" and existing local sessions are refused.
The local user records are kept (deactivated in effect) so that history, issue assignments and
audit entries made under them remain attributable. An Entra user is a separate user record even
if it has the same e-mail address: work assigned to the local account is not moved
automatically, so reassign open issues if needed.
