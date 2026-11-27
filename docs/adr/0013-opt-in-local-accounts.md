# ADR 0013: Opt-in local accounts

**Status:** accepted

## Context
The specification requires Entra ID single sign-on and says general local password
authentication must not be permitted *by default*. In practice the application often has to be
commissioned before the Entra app registration is approved, and some organisations want a
break-glass account that does not depend on the identity provider.

## Decision
Local accounts exist but are disabled unless `OPSIQ_LOCAL_AUTH_ENABLED=true`. Production start-up
requires Entra to be fully configured **or** this explicit opt-in. Passwords are hashed with
scrypt (standard library, no extra dependency); temporary passwords are random, shown once and
must be changed at first sign-in; repeated failures lock the account; a password change or
reset invalidates older sessions by comparing the session creation time with
`password_changed_at`. There is no default account: the first one is created with the CLI on
the host. Switching the setting off refuses local sign-in and existing local sessions at once.

## Consequences
Local accounts bypass tenant MFA and Conditional Access, which is stated in the UI and the
documentation. Local and Entra identities are separate user records; nothing links or migrates
them automatically. No self-service password recovery is provided, to avoid adding an e-mail
based account takeover path.
