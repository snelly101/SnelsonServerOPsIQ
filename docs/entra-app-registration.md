# Microsoft Entra ID application registration (single sign-on)

This registration is for **people signing in to S.A.M.**. It needs no Graph application
permissions and no admin consent beyond sign-in.

Create **separate** app registrations for data collection (Intune, Entra ID, Microsoft 365 -
see [integrations/intune.md](integrations/intune.md), [integrations/entra.md](integrations/entra.md),
[integrations/m365.md](integrations/m365.md)). Reasons: the collection apps hold powerful
tenant-wide *application* read permissions and their secrets live encrypted in the S.A.M.
database, whereas the SSO app holds none; separating them keeps least privilege, lets you
rotate or revoke one without affecting the other, and keeps sign-in logs distinct from
collection activity.

## Steps

1. **Entra admin centre → App registrations → New registration**
   * Name: `SnelsonServer S.A.M. (SSO)`
   * Supported account types: *Accounts in this organizational directory only* (single tenant)
   * Redirect URI: platform **Web**, `https://<OPSIQ_PUBLIC_URL host>/api/auth/callback`
2. Note the **Application (client) ID** and **Directory (tenant) ID** →
   `OPSIQ_ENTRA_CLIENT_ID`, `OPSIQ_ENTRA_TENANT_ID` in `deploy/.env`.
3. **Certificates & secrets → New client secret.** Put the secret *value* in
   `deploy/secrets/entra_client_secret`. Record the expiry and plan rotation
   ([credential-rotation.md](credential-rotation.md)).
4. **Authentication:** leave implicit grant and "ID tokens" hybrid flow options unticked - S.A.M.
   uses the authorisation-code flow with PKCE. No front-channel logout URL is used.
5. **App roles → Create app role** (allowed member types: Users/Groups) for each role. The
   **Value** must be exactly:

   | Display name | Value |
   |---|---|
   | Administrator | `administrator` |
   | IT Manager | `it_manager` |
   | Engineer | `engineer` |
   | Auditor | `auditor` |
   | Viewer | `viewer` |

6. **Enterprise applications → SnelsonServer S.A.M. (SSO) → Users and groups:** assign users or
   groups to roles. Recommended: **Properties → Assignment required = Yes**.
7. *(Optional, instead of or as well as app roles)* **Token configuration → Add groups claim**
   (Security groups, ID token, Group ID). Then map group object ids to roles, either with
   `OPSIQ_ENTRA_ROLE_MAP={"<group-object-id>":"engineer"}` or in Administration → Users & Roles
   (role mappings). App-role *values* that are not one of the five names can be mapped the same
   way.
8. API permissions: the default delegated `User.Read` is not required by S.A.M.; the scopes
   requested are `openid profile email` only.

## How roles are resolved

At each sign-in S.A.M. validates the ID token (signature, issuer, audience, tenant id, nonce)
and takes:

* any `roles` claim values equal to an S.A.M. role name, plus
* any `roles` or `groups` claim values that appear in the role map (environment variable and
  database mappings).

The highest-ranked role wins (administrator > it_manager > engineer > auditor > viewer). The
role is refreshed on every sign-in. An administrator can pin a user's role in S.A.M.
(`role_source = override`), which then ignores Entra until reset.

**Default deny.** A user with no matching role or group is refused (`OPSIQ_DEFAULT_ROLE` is
empty by default). Setting it to e.g. `viewer` grants that role to every tenant user who can
complete sign-in - only do this with "Assignment required" enabled.

Limitation: if a user is in more groups than Entra will emit in a token (the "groups overage"
case), the `groups` claim is omitted and S.A.M. does not call Graph to resolve it. Use app
roles, or the "groups assigned to the application" option for the groups claim.

## Conditional Access and MFA

Enforce MFA, compliant-device or location requirements with a Conditional Access policy that
targets this enterprise application. S.A.M. performs no MFA itself, and optional local accounts ([local-accounts.md](local-accounts.md), off by default) are not covered by Conditional Access.
S.A.M. sessions last up to `OPSIQ_SESSION_TTL_MINUTES` (default 8 h) with an idle timeout
(default 60 min); disabling a user in Entra prevents new sign-ins but does not end an existing
S.A.M. session - deactivate the user in Users & Roles as well if that matters.

## Verify

Sign in. Administration → Audit History should show `auth.sign_in` with your role. A refused
sign-in is audited as `auth.sign_in_denied`.
