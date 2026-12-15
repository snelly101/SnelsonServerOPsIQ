# ADR 0014: Active Directory sign-in binds as the person, over verified LDAPS, with no service account

**Status:** accepted

## Context
Some people who need S.A.M. are known to the on-premises Active Directory and are organised
there in groups. They asked to sign in with their AD user name and password, with access decided
by AD group membership. Entra ID single sign-on remains the preferred method, but it is not
always available to everyone who needs the application.

## Decision
Sign-in with an AD user name and password is available when `OPSIQ_AD_AUTH_ENABLED=true`, and
off otherwise. S.A.M. performs one LDAP simple bind to a domain controller **as the person
signing in** and, on that same connection, reads who they are and whether they are a member
(`LDAP_MATCHING_RULE_IN_CHAIN`, so nested groups count) of an AD group mapped to a role.

* **No service account.** Nothing privileged is stored, and the look-ups can see only what the
  person themselves may read.
* **LDAPS only.** The certificate chain and the host name are verified with Python's standard
  TLS context against the configured CA bundle; there is no switch to relax this, `ldap://`
  addresses are rejected at start-up, and the password is not sent until the handshake has
  been verified.
* **Deny by default.** A correct password is not enough: without membership of a mapped group
  there is no session and no user record. If no group is mapped, the directory is not asked.
* **Attempts are counted before the directory is asked**, in one atomic step per user name and
  per address, because every refused bind also counts towards the account's lockout in AD. The
  count is given back when the attempt was not a refusal (directory unreachable, look-up
  failed) and cleared by a successful sign-in.
* **One answer for every refusal** on the person's side; AD's own reason goes to the audit
  trail.
* The S.A.M. user is keyed on the account's `objectGUID` (`ad:<guid>`), so renames and moves
  keep the same user. Role mappings of type `ad_group` are never matched against Entra claims.

## Consequences
The password passes through S.A.M. (it is never stored, logged or audited), and this path has
no MFA or Conditional Access - stated in the documentation. Domain controllers must offer LDAPS
with a certificate for their DNS name. Group changes and disabled accounts take effect at the
next sign-in, not on open sessions (deactivating the S.A.M. user ends those at once). Membership
held only as a primary group, and accounts in other domains of a forest, are not recognised.
Adds the `ldap3` dependency (pure Python).
