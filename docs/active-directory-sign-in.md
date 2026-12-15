# Active Directory sign-in

People can sign in to S.A.M. with their Active Directory user name and password. Only members
of the AD groups you choose are let in, and the group decides their role. It is **off by
default** and can be switched on alongside Microsoft Entra ID sign-in and local accounts, or on
its own.

## How it works

1. The person types their user name (`jsmith`, `jsmith@corp.example` or `CORP\jsmith`) and
   password on the S.A.M. sign-in page.
2. S.A.M. connects to a domain controller over **LDAPS** and signs in to the directory *as that
   person*. If Active Directory refuses the password, so does S.A.M.
3. Still as that person, and read-only, S.A.M. asks the directory who they are and whether they
   belong - directly or through nested groups - to any AD group that is mapped to a S.A.M. role.
4. A member gets a S.A.M. session with the highest role their groups give. Anyone else is
   refused with the same message as a wrong password.

There is no service account and nothing to store: the password is used for that one sign-in to
the directory and then dropped. It is never written to the database, the audit trail or a log.

### What to weigh before switching it on

* Unlike Entra ID single sign-on, the password is typed into S.A.M. and passes through it on its
  way to the directory. S.A.M. does not keep it, but it does see it.
* There is no MFA and no Conditional Access on this path. Where Entra ID sign-in is available,
  it is the stronger choice; keep the AD groups small.
* Every refused password counts towards the account's lockout **in Active Directory**. S.A.M.
  limits attempts so that it cannot lock anyone out of the domain on its own (see
  [Attempt limits](#attempt-limits)), but the limit has to be set below your domain's threshold.

## What you need

| | |
|---|---|
| LDAPS on the domain controllers | TCP 636, with a certificate that carries the controller's **DNS name** and chains to a CA in `deploy/certs/ca-bundle.pem`. Plain LDAP (389) and StartTLS are not used, and there is no option to skip certificate checking. |
| Network | The S.A.M. host must resolve the controllers' names and reach them on TCP 636. |
| Groups | One AD security group per role you want to hand out (or one group, if everyone gets the same role). |

Check the certificate from the S.A.M. host before changing anything (run in `deploy/`):

```bash
openssl s_client -connect dc01.corp.example:636 -CAfile certs/ca-bundle.pem -verify_return_error -verify_hostname dc01.corp.example </dev/null
```

`Verify return code: 0 (ok)` is what S.A.M. needs to see. If it reports an unknown issuer,
append your enterprise root CA certificate (Base-64 / PEM) to `certs/ca-bundle.pem`. If it
reports a host name mismatch, use the name that is on the certificate - normally the
controller's full DNS name, not its IP address or the bare domain name.

## Setting it up

1. **Create the groups** in Active Directory - for example `SAM-Administrators`,
   `SAM-Engineers` and `SAM-Viewers` - and add the people (or other groups) to them.

2. **Add the settings** to `deploy/.env`:

   ```
   OPSIQ_AD_AUTH_ENABLED=true
   OPSIQ_AD_SERVERS=ldaps://dc01.corp.example,ldaps://dc02.corp.example
   OPSIQ_AD_DOMAIN=corp.example
   OPSIQ_AD_ROLE_MAP={"SAM-Administrators":"administrator","SAM-Engineers":"engineer","SAM-Viewers":"viewer"}
   ```

   The roles are `administrator`, `it_manager`, `engineer`, `auditor` and `viewer`
   (Administration → Users & Roles → Roles and permissions shows what each may do).

3. **Apply it** (in `deploy/`):

   ```bash
   sudo docker compose up -d
   ```

4. **Check one user from the host** before anyone tries the sign-in page:

   ```bash
   sudo docker compose exec api python -m app.cli test-ad-login jsmith
   ```

   It asks for the password (not shown, not stored), then says which domain controller
   answered, which mapped groups the user is in and the role that gives - or exactly why not.
   It changes nothing in S.A.M. A wrong password typed here counts in Active Directory like any
   other.

5. **Sign in** on the S.A.M. sign-in page with the same user name and password.

## Mapping groups to roles

Groups can be mapped in two places, and both apply:

* `OPSIQ_AD_ROLE_MAP` in `deploy/.env`, as above. This is what lets the first administrator in.
* **Administration → Users & Roles → Role mappings → Add mapping → Active Directory group**, by
  an administrator, without a restart. A mapping added here for the same group replaces the
  configured one.

| | |
|---|---|
| Naming a group | By its name (`SAM-Administrators` - the group's name or pre-Windows 2000 name) or by its full distinguished name (`CN=SAM-Administrators,OU=Groups,DC=corp,DC=example`). The distinguished name is exact; a name that matches more than one group in the domain grants nothing. |
| Nested groups | Count. A member of a group that is itself inside a mapped group is a member. |
| Several groups | The highest role applies. |
| No mapped group | The person cannot sign in, whatever their password. If no group is mapped at all, nobody can, and Active Directory is not asked. |
| Primary group | Membership that exists only as the account's *primary group* (normally `Domain Users`) is not counted. Map a group people are added to. |
| Visibility | The look-ups run as the person signing in, so they must be able to read their own account and the mapped groups - which every domain user can, unless your directory has been locked down beyond the defaults. |
| Other domains | Users and groups are looked up in the domain named by `OPSIQ_AD_DOMAIN` (or under `OPSIQ_AD_BASE_DN` if you set one). Accounts from other domains of a forest are not found. |
| A role set by hand | An administrator can still pin a role on the Users page (shown as *manual override*). The pinned role is kept, but the person must remain in a mapped group to sign in at all. |

## Attempt limits

| | |
|---|---|
| Per user name | After `OPSIQ_AD_MAX_FAILURES` refused attempts (default **3**) S.A.M. stops asking Active Directory about that name for `OPSIQ_AD_LOCKOUT_MINUTES` (default **30**), counted from the last refusal. Further tries in that time are turned away by S.A.M. itself - with the same message - and do not lengthen the wait. A successful sign-in clears the count. |
| Per address | Fifteen refusals (five times the per-name limit) from one address in the window stop all attempts from that address, so one source cannot try a password against name after name. |
| Together | The count is taken before the directory is asked, so attempts arriving at the same moment cannot exceed it. |
| Set it below the domain's threshold | If your domain locks an account after 5 bad passwords, the default of 3 leaves room. If the domain's threshold is 3 or lower, set `OPSIQ_AD_MAX_FAILURES` below it. S.A.M.'s own limit never locks the AD account - it only stops S.A.M. from asking. |
| Directory unreachable | Not counted against the person. They are told Active Directory could not be reached. |
| Rate limiting | The sign-in address also has the strict sign-in limits at nginx. |

## What S.A.M. keeps

| | |
|---|---|
| Password | Nothing. |
| The account | A S.A.M. user record with the display name, e-mail address and the account's `objectGUID`, so that a renamed or moved AD account remains the same S.A.M. user. Issue assignments, reviews and audit entries are attributed to it. |
| Role | Taken from the groups again at every sign-in (unless pinned by an administrator). |
| Audit | Each sign-in, with the groups that granted it and the domain controller that answered; each refusal, with Active Directory's own reason (wrong password, disabled, locked out, expired, not in a mapped group, too many attempts). The reason is in the audit trail only - never on the sign-in page. A refused account is named only where Active Directory recognised it, so anything else typed into the user name box (a password, by mistake) is not written down. |

An AD user is a separate S.A.M. user from an Entra ID or local account with the same e-mail
address; nothing links them automatically.

## When someone leaves

Removing a person from the mapped groups, or disabling their AD account, stops their **next**
sign-in. A session that is already open continues until it ends - after 60 minutes idle or 8
hours at most (`OPSIQ_SESSION_IDLE_MINUTES`, `OPSIQ_SESSION_TTL_MINUTES`). To end it at once,
use **Deactivate** on the Users page: that takes effect on the person's next click.

## If it does not work

Run the check from step 4. What it reports, and what to do:

| It says | Meaning |
|---|---|
| `no domain controller could be reached and verified … CERTIFICATE_VERIFY_FAILED … unable to get local issuer certificate` | The controller's certificate does not chain to a CA in `certs/ca-bundle.pem`. Append your enterprise root CA and run `sudo docker compose up -d`. |
| `… CERTIFICATE_VERIFY_FAILED … Hostname mismatch` (or `IP address mismatch`) | `OPSIQ_AD_SERVERS` uses a name that is not on the certificate. Use the controller's full DNS name. |
| `… Connection refused` or a time-out | LDAPS (TCP 636) is not offered on that controller, or a firewall is in the way. |
| `… invalid server address` | The controller's name does not resolve from the S.A.M. host. |
| `Active Directory refused the sign-in: wrong user name or password` | As it says. `account disabled`, `account locked out`, `password expired` and `password must be changed` are reported the same way. |
| `signed in, but the look-up did not work: 0 accounts found …` | The account is outside `OPSIQ_AD_BASE_DN`, or in another domain. |
| `NOT ALLOWED - the password is right, but the user is in none of the mapped groups` | Add the person to a mapped group, or map a group they are in. The list of mapped groups is printed above it. A group named but not found is logged as `ad_group_not_resolved`. |

On the sign-in page itself the person only ever sees one of two things: that the user name and
password were not accepted (for every reason on their side), or that Active Directory could not
be reached.

## Switching it off

Set `OPSIQ_AD_AUTH_ENABLED=false` and run `sudo docker compose up -d`. AD sign-in then answers
"not found" and open AD sessions are refused at once. The user records are kept, so history
stays attributable. Make sure another way of signing in (Entra ID or a local administrator)
works first - S.A.M. will not start in production with no way to sign in configured.
