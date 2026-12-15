"""Sign-in with an Active Directory user name and password, for members of mapped AD groups.

How it works. The person's own user name and password are used for one LDAP bind to a domain
controller, over LDAPS only (TLS, with the certificate checked against the trusted CAs and the server's
name - never plain LDAP, and there is no switch to turn the check off). If the bind succeeds, the same
connection - still as that person, read-only - looks up who they are and whether they are a member,
directly or through nested groups, of any AD group that is mapped to a role. No service account is
needed and nothing is stored: the password is used for the bind and dropped, and is never logged.

A bind refused by AD counts against the account in AD itself, so repeated failures here could lock a
person out of the domain. Attempts are therefore limited per user name and per address before AD is
asked at all (see ``begin_attempt``); keep the limit below the domain's own lockout threshold.
"""
from __future__ import annotations

import hashlib
import re
import ssl
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import structlog

from app.core.config import Settings, get_settings

log = structlog.get_logger("auth.ad")

IN_CHAIN = "1.2.840.113556.1.4.1941"  # LDAP_MATCHING_RULE_IN_CHAIN: membership through nested groups too
# AD's own reasons for refusing a bind (the "data" code in its message): for the audit trail, never shown
BIND_REFUSALS = {
    "525": "user not found", "52e": "wrong user name or password", "530": "not permitted to sign in at this time",
    "531": "not permitted to sign in from here", "532": "password expired", "533": "account disabled",
    "701": "account expired", "773": "password must be changed", "775": "account locked out",
}
# sAMAccountName: what AD itself allows, less the characters that have meaning to us
_SAM = re.compile(r"^[^\x00-\x1f\"/\\\[\]:;|=,+*?<>@\s][^\x00-\x1f\"/\\\[\]:;|=,+*?<>@]{0,103}$")
_UPN = re.compile(r"^[^\x00-\x1f\s@\\]{1,104}@[A-Za-z0-9]([A-Za-z0-9.-]{0,253}[A-Za-z0-9])?$")
_NETBIOS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")


class AdError(Exception):
    """``kind``: ``credentials`` (AD refused the bind, or the name is not one AD could hold), ``unavailable``
    (no domain controller could be reached and verified) or ``lookup`` (signed in, but the directory did not
    answer as expected). ``detail`` is for the log and the audit trail - never for the person signing in."""

    def __init__(self, kind: str, detail: str, account: str = ""):
        super().__init__(detail)
        self.kind, self.detail = kind, detail
        # the name that was refused, only where AD itself recognised it as an account - so that whatever
        # else someone may have typed into the user name box is never written down
        self.account = account


@dataclass
class AdUser:
    guid: str  # objectGUID: stays the same when the account is renamed or moved
    username: str  # sAMAccountName
    dn: str
    display_name: str = ""
    email: str = ""
    upn: str = ""
    groups: list[str] = field(default_factory=list)  # the mapped groups (as they are written in the mapping) the user is in
    server: str = ""


@dataclass
class Name:
    bind: str  # what is sent to AD as the user name
    sam: str | None  # the account name, when the typed name gives it
    upn: str | None


def parse_username(typed: str, domain: str) -> Name:
    """``jsmith``, ``jsmith@corp.example`` or ``CORP\\jsmith`` - anything else is refused before AD is asked."""
    name = typed.strip()
    if "\\" in name:
        netbios, _, sam = name.partition("\\")
        if _NETBIOS.match(netbios) and _SAM.match(sam):
            return Name(bind=f"{netbios}\\{sam}", sam=sam, upn=None)
    elif "@" in name:
        if _UPN.match(name):
            return Name(bind=name, sam=None, upn=name)
    elif _SAM.match(name) and domain:
        return Name(bind=f"{name}@{domain}", sam=name, upn=None)
    raise AdError("credentials", "the user name is not in a form Active Directory uses")


def base_dn(cfg: Settings) -> str:
    """Where users and groups are looked up: as configured, else the domain itself (corp.example -> DC=corp,DC=example)."""
    return cfg.ad_base_dn.strip() or ",".join(f"DC={part}" for part in cfg.ad_domain.strip().split(".") if part)


def servers(cfg: Settings) -> list[tuple[str, int]]:
    """(host, port) of each configured domain controller. Only ``ldaps://`` is accepted."""
    out = []
    for raw in cfg.ad_server_list:
        u = urlsplit(raw if "://" in raw else f"ldaps://{raw}")
        if u.scheme != "ldaps" or not u.hostname:
            raise AdError("unavailable", f"'{raw}' is not an ldaps:// address: passwords are only sent over LDAPS")
        out.append((u.hostname, u.port or 636))
    return out


def refusal_code(message: str) -> str:
    """The "data 52e" code in AD's message for a refused bind ('' when it gives none)."""
    m = re.search(r"data\s+([0-9a-fA-F]{3,4})\b", message or "")
    return m.group(1).lower() if m else ""


def refusal(message: str) -> str:
    """Why AD refused a bind, in words."""
    code = refusal_code(message)
    return BIND_REFUSALS.get(code, f"refused by the directory (code {code})" if code else "refused by the directory")


def is_dn(value: str) -> bool:
    return bool(re.match(r"^\s*[A-Za-z][A-Za-z0-9-]*\s*=.+,", value))


def _escape(value: str) -> str:
    from ldap3.utils.conv import escape_filter_chars
    return escape_filter_chars(value)


def tls_context(cfg: Settings) -> ssl.SSLContext:
    """TLS exactly as Python verifies it for HTTPS: the chain against the trusted CAs (the configured
    bundle, as for every other outbound connection), the certificate's name against the host being
    connected to, TLS 1.2 or newer."""
    try:
        ctx = ssl.create_default_context(cafile=cfg.ca_bundle or None)
    except OSError as e:
        raise AdError("unavailable", f"CA bundle {cfg.ca_bundle} cannot be read ({e.strerror or e})") from e
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _tls(ctx: ssl.SSLContext):
    """The library's own Tls class turns the standard host-name check off and applies one of its own.
    This one hands the socket to the verified context instead, so nothing depends on that."""
    from ldap3 import Tls

    class Verified(Tls):
        def wrap_socket(self, connection, do_handshake=False):  # noqa: ARG002 - always a full, verified handshake
            if not ctx.check_hostname or ctx.verify_mode != ssl.CERT_REQUIRED:
                raise ssl.SSLError("refusing to connect: certificate verification is not switched on")
            connection.socket = ctx.wrap_socket(connection.socket, server_side=False, do_handshake_on_connect=True,
                                                server_hostname=connection.server.host)

    return Verified(validate=ssl.CERT_REQUIRED)


def _first(entry: dict[str, Any], attr: str) -> str:
    v = (entry.get("attributes") or {}).get(attr)
    if isinstance(v, list | tuple):
        v = v[0] if v else ""
    return str(v or "")


def authenticate(username: str, password: str, groups: list[str], cfg: Settings | None = None) -> AdUser:
    """Bind to AD as this person and report who they are and which of ``groups`` (names or distinguished
    names) they belong to, directly or through nested groups. Raises AdError."""
    from ldap3 import BASE, NONE, SIMPLE, SUBTREE, Connection, Server
    from ldap3.core.exceptions import LDAPException

    cfg = cfg or get_settings()
    name = parse_username(username, cfg.ad_domain.strip())
    if not password:
        # an empty password makes an LDAP bind anonymous, and an anonymous bind succeeds
        raise AdError("credentials", "no password given")
    tls = _tls(tls_context(cfg))
    unreachable: list[str] = []
    for host, port in servers(cfg):
        conn = Connection(Server(host, port=port, use_ssl=True, tls=tls, get_info=NONE, connect_timeout=cfg.ad_timeout_seconds),
                          user=name.bind, password=password, authentication=SIMPLE, read_only=True, auto_referrals=False,
                          raise_exceptions=False, receive_timeout=cfg.ad_timeout_seconds)
        try:
            conn.open()
            bound = conn.bind()
        except (LDAPException, OSError) as e:  # not reachable, or its certificate could not be verified: try the next
            unreachable.append(f"{host}: {type(e).__name__}: {str(e)[:200]}")
            continue
        try:
            if not bound:
                # refused: do not offer the same wrong password to another controller - each try counts in AD
                why = str(conn.result.get("message") or conn.result.get("description") or "")
                # every code but "user not found" means AD knows the account
                known = refusal_code(why) in BIND_REFUSALS and refusal_code(why) != "525"
                raise AdError("credentials", refusal(why), account=name.bind if known else "")
            return _describe(conn, name, groups, base_dn(cfg), host, BASE, SUBTREE)
        except (LDAPException, OSError) as e:
            raise AdError("lookup", f"{host}: {type(e).__name__}: {str(e)[:200]}") from e
        finally:
            try:
                conn.unbind()
            except Exception:  # noqa: BLE001, S110 - closing a connection that is already gone
                pass
    raise AdError("unavailable", "; ".join(unreachable) or "no domain controller is configured")


def _describe(conn: Any, name: Name, groups: list[str], base: str, host: str, BASE: Any, SUBTREE: Any) -> AdUser:  # noqa: N803
    sam = name.sam
    try:  # who AD says is signed in ("u:CORP\\jsmith"), rather than what was typed
        who = conn.extend.standard.who_am_i()
        if isinstance(who, str) and "\\" in who:
            sam = who.rsplit("\\", 1)[1] or sam
    except Exception:  # noqa: BLE001, S110 - not every server answers "who am I"; the typed name is used instead
        pass
    if sam:
        match = f"(sAMAccountName={_escape(sam)})"
    else:
        match = f"(userPrincipalName={_escape(name.upn or '')})"
    conn.search(base, f"(&(objectCategory=person)(objectClass=user){match})", search_scope=SUBTREE, size_limit=2,
                attributes=["objectGUID", "sAMAccountName", "userPrincipalName", "displayName", "mail"])
    entries = [e for e in conn.response or [] if e.get("type") == "searchResEntry"]
    if len(entries) != 1:
        raise AdError("lookup", f"{len(entries)} accounts found for the signed-in user under {base}")
    entry = entries[0]
    raw = (entry.get("raw_attributes") or {}).get("objectGUID") or []
    if not raw or len(raw[0]) != 16:
        raise AdError("lookup", "the account has no objectGUID that could be read")
    user = AdUser(guid=str(uuid.UUID(bytes_le=bytes(raw[0]))), username=_first(entry, "sAMAccountName") or sam or "",
                  dn=entry["dn"], display_name=_first(entry, "displayName"), email=_first(entry, "mail"),
                  upn=_first(entry, "userPrincipalName"), server=host)
    for group in groups:
        dn = group.strip()
        if not is_dn(dn):  # a group given by name: find it
            conn.search(base, f"(&(objectCategory=group)(|(sAMAccountName={_escape(dn)})(cn={_escape(dn)})))",
                        search_scope=SUBTREE, size_limit=2, attributes=["cn"])
            found = [e["dn"] for e in conn.response or [] if e.get("type") == "searchResEntry"]
            if len(found) != 1:
                log.warning("ad_group_not_resolved", group=group, matches=len(found))
                continue  # no such group, or the name is ambiguous: it grants nothing
            dn = found[0]
        conn.search(user.dn, f"(memberOf:{IN_CHAIN}:={_escape(dn)})", search_scope=BASE, attributes=["cn"])
        if any(e.get("type") == "searchResEntry" for e in conn.response or []):
            user.groups.append(group)
    return user


# ----------------------------------------------------------------------------- attempt limits
# Every refused bind counts against the account in AD itself, so an attempt is counted here *before* AD is
# asked, in one atomic step: however many requests arrive at once, AD is never offered more than the limit.
# The count is given back when the attempt turns out not to be a refusal.
_BEGIN = """
local name = tonumber(redis.call('GET', KEYS[1]) or '0')
local addr = tonumber(redis.call('GET', KEYS[2]) or '0')
if name >= tonumber(ARGV[1]) or addr >= tonumber(ARGV[2]) then return 0 end
for i = 1, 2 do
  redis.call('INCR', KEYS[i])
  redis.call('EXPIRE', KEYS[i], ARGV[3])
end
return 1
"""
_GIVE_BACK = """
for i = 1, #KEYS do
  if tonumber(redis.call('GET', KEYS[i]) or '0') > 0 then redis.call('DECR', KEYS[i]) end
end
return 1
"""


def _keys(username: str, address: str) -> tuple[str, str]:
    who = hashlib.sha256(username.strip().lower().encode()).hexdigest()[:32]
    return f"opsiq:adfail:u:{who}", f"opsiq:adfail:ip:{address or 'unknown'}"


def begin_attempt(rds: Any, username: str, address: str, cfg: Settings) -> bool:
    """Count one attempt for this name and this address. False - and nothing counted - when either has had
    its share of refusals within the window: AD is then not asked at all. The window runs from the last
    counted attempt, and attempts turned away here do not extend it."""
    return bool(rds.eval(_BEGIN, 2, *_keys(username, address), cfg.ad_max_failures, cfg.ad_max_failures * 5,
                         cfg.ad_lockout_minutes * 60))


def not_a_refusal(rds: Any, username: str, address: str) -> None:
    """The directory could not be asked, or the look-up failed: not the person's doing, so not counted."""
    rds.eval(_GIVE_BACK, 2, *_keys(username, address))


def accepted(rds: Any, username: str, address: str) -> None:
    """AD accepted the password: the name starts afresh (as its count does in AD), and the address gets this
    attempt back - but keeps its earlier refusals, so one good sign-in does not excuse the rest."""
    by_name, by_address = _keys(username, address)
    rds.delete(by_name)
    rds.eval(_GIVE_BACK, 1, by_address)
