"""A stand-in Active Directory for the sign-in tests: an LDAPS server on 127.0.0.1 that holds a few
synthetic accounts and groups, answers the handful of LDAP operations the sign-in uses the way a domain
controller does, and records everything it was asked. Synthetic data only.

It speaks real LDAP over real TLS, so the tests drive the same client library, certificate checks and
message handling that a real domain controller would see - only the directory behind it is made up.
"""
from __future__ import annotations

import datetime as dt
import socket
import ssl
import threading
import uuid
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

IN_CHAIN = "1.2.840.113556.1.4.1941"
WHO_AM_I = "1.3.6.1.4.1.4203.1.11.3"
CANONICAL = {n.lower(): n for n in ("sAMAccountName", "userPrincipalName", "displayName", "mail", "objectGUID", "cn",
                                    "memberOf", "objectCategory", "objectClass")}


# ----------------------------------------------------------------------------- certificates
def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_ca(folder: Path, cn: str = "Test Enterprise CA"):
    """A private CA: returns (certificate, key, path of its PEM file)."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(_name(cn)).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    path = folder / f"{cn.replace(' ', '-').lower()}.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert, key, path


def make_server_cert(folder: Path, ca_cert, ca_key, dns_names: list[str], stem: str = "dc") -> tuple[Path, Path]:
    """A server certificate for these DNS names, signed by the CA: returns (certificate file, key file)."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(_name(dns_names[0])).issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in dns_names]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    cert_file, key_file = folder / f"{stem}.crt", folder / f"{stem}.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_file, key_file


# ----------------------------------------------------------------------------- BER, just enough
def tlv(tag: int, content: bytes) -> bytes:
    n = len(content)
    length = bytes([n]) if n < 0x80 else bytes([0x80 | len(n.to_bytes((n.bit_length() + 7) // 8, "big"))]) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + length + content


def integer(n: int, tag: int = 0x02) -> bytes:
    return tlv(tag, n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=True))


def octets(value: bytes | str, tag: int = 0x04) -> bytes:
    return tlv(tag, value.encode() if isinstance(value, str) else value)


def children(content: bytes) -> list[tuple[int, bytes]]:
    out, pos = [], 0
    while pos < len(content):
        tag, length = content[pos], content[pos + 1]
        pos += 2
        if length & 0x80:
            n = length & 0x7F
            length = int.from_bytes(content[pos:pos + n], "big")
            pos += n
        out.append((tag, content[pos:pos + length]))
        pos += length
    return out


def result(tag: int, code: int, message: str = "") -> bytes:
    return tlv(tag, integer(code, 0x0A) + octets("") + octets(message))


def parse_filter(tag: int, content: bytes):
    if tag in (0xA0, 0xA1):
        return ("and" if tag == 0xA0 else "or", [parse_filter(*c) for c in children(content)])
    if tag == 0xA3:
        (_, attr), (_, value) = children(content)
        return ("eq", attr.decode().lower(), value.decode())
    if tag == 0xA9:
        parts = dict(children(content))
        return ("ext", parts.get(0x82, b"").decode().lower(), parts.get(0x81, b"").decode(), parts.get(0x83, b"").decode())
    if tag == 0x87:
        return ("present", content.decode().lower())
    if tag == 0xA4:  # a wildcard search: the sign-in must never send one
        return ("substring", children(content)[0][1].decode().lower())
    return ("unsupported", tag)


def kinds(f) -> set[str]:
    """Every kind of test a filter contains."""
    return {f[0]} | ({k for sub in f[1] for k in kinds(sub)} if f[0] in ("and", "or") else set())


# ----------------------------------------------------------------------------- the directory
class Directory:
    def __init__(self, cert_file: Path | None, key_file: Path | None, *, base: str = "DC=corp,DC=example",
                 domain: str = "corp.example", netbios: str = "CORP"):
        self.base, self.domain, self.netbios = base, domain, netbios
        self.users: dict[str, dict] = {}
        self.groups: dict[str, dict] = {}
        self.binds: list[tuple[str, bool]] = []  # (the name offered, accepted?) - in the order they arrived
        self.searches: list[tuple[str, int, tuple]] = []  # (base, scope, filter)
        self.passwords_seen: list[str] = []
        self.answers_who_am_i = True
        self._ctx = None
        if cert_file:
            self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._ctx.load_cert_chain(cert_file, key_file)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._open = True
        threading.Thread(target=self._serve, daemon=True).start()

    # -- contents
    def add_group(self, cn: str, ou: str = "Groups", member_of: tuple[str, ...] = (), sam: str | None = None) -> str:
        dn = f"CN={cn},OU={ou},{self.base}"
        self.groups[dn] = {"cn": cn, "sam": sam or cn, "member_of": list(member_of)}
        return dn

    def add_user(self, sam: str, password: str, *, display: str = "", mail: str = "", upn: str | None = None,
                 member_of: tuple[str, ...] = (), refuse: str = "", ou: str = "Staff") -> dict:
        user = {"dn": f"CN={display or sam},OU={ou},{self.base}", "password": password, "guid": uuid.uuid4(),
                "upn": upn or f"{sam}@{self.domain}", "display": display, "mail": mail, "member_of": list(member_of),
                "refuse": refuse}
        self.users[sam] = user
        return user

    def close(self) -> None:
        self._open = False
        try:
            self._sock.shutdown(socket.SHUT_RDWR)  # wakes the thread waiting in accept(): the port stops answering now
        except OSError:
            pass
        self._sock.close()

    # -- what a domain controller would answer
    def _groups_of(self, direct: list[str]) -> set[str]:
        seen: set[str] = set()
        todo = list(direct)
        while todo:
            dn = todo.pop()
            if dn.lower() not in seen:
                seen.add(dn.lower())
                todo.extend(self.groups.get(dn, {}).get("member_of", []))
        return seen

    def _entries(self):
        for sam, u in self.users.items():
            yield u["dn"], {"objectcategory": ["person"], "objectclass": ["top", "person", "organizationalPerson", "user"],
                            "samaccountname": [sam], "userprincipalname": [u["upn"]], "cn": [u["display"] or sam],
                            "displayname": [u["display"]] if u["display"] else [], "mail": [u["mail"]] if u["mail"] else [],
                            "objectguid": [u["guid"].bytes_le], "memberof": u["member_of"]}
        for dn, g in self.groups.items():
            yield dn, {"objectcategory": ["group"], "objectclass": ["top", "group"], "samaccountname": [g["sam"]],
                       "cn": [g["cn"]], "memberof": g["member_of"]}

    def _matches(self, f, attrs: dict) -> bool:
        if f[0] == "and":
            return all(self._matches(sub, attrs) for sub in f[1])
        if f[0] == "or":
            return any(self._matches(sub, attrs) for sub in f[1])
        if f[0] == "eq":
            return any(isinstance(v, str) and v.lower() == f[2].lower() for v in attrs.get(f[1], []))
        if f[0] == "ext":
            return f[1] == "memberof" and f[2] == IN_CHAIN and f[3].lower() in self._groups_of(attrs.get("memberof", []))
        if f[0] == "present":
            return bool(attrs.get(f[1]))
        return False

    def _account(self, name: str) -> tuple[str, dict] | None:
        for sam, u in self.users.items():
            if name.lower() in (u["upn"].lower(), f"{sam}@{self.domain}".lower(), f"{self.netbios}\\{sam}".lower()):
                return sam, u
        return None

    # -- the wire
    def _serve(self) -> None:
        while self._open:
            try:
                raw, _ = self._sock.accept()
            except OSError:
                return
            if not self._open:
                raw.close()
                return
            threading.Thread(target=self._session, args=(raw,), daemon=True).start()

    @staticmethod
    def _exactly(conn, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return data

    def _session(self, raw) -> None:
        raw.settimeout(10)
        try:
            conn = self._ctx.wrap_socket(raw, server_side=True) if self._ctx else raw
        except (OSError, ssl.SSLError):  # the client would not accept this server: nothing was said
            raw.close()
            return
        who: str | None = None
        try:
            while True:
                head = self._exactly(conn, 2)
                length = head[1]
                if length & 0x80:
                    length = int.from_bytes(self._exactly(conn, length & 0x7F), "big")
                (_, mid), (op, body), *_ = children(self._exactly(conn, length))
                msg_id = int.from_bytes(mid, "big")

                def send(*ops: bytes, msg_id=msg_id) -> None:
                    conn.sendall(b"".join(tlv(0x30, integer(msg_id) + o) for o in ops))

                if op == 0x42:  # unbind
                    return
                if op == 0x60:  # bind
                    (_, _version), (_, name), (auth_tag, secret) = children(body)
                    name, secret = name.decode(), secret.decode()
                    self.passwords_seen.append(secret)
                    account = self._account(name)
                    if auth_tag != 0x80:
                        code, why = 7, "only a simple bind is offered"
                    elif not name and not secret:
                        code, why = 0, ""  # an anonymous bind succeeds, as on a real directory
                    elif account is None:
                        code, why = 49, "80090308: LdapErr: DSID-0C09044E, comment: AcceptSecurityContext error, data 525, v4563"
                    elif account[1]["refuse"]:
                        code, why = 49, f"80090308: LdapErr: DSID-0C09044E, comment: AcceptSecurityContext error, data {account[1]['refuse']}, v4563"
                    elif not secret:
                        code, why = 0, ""  # a name with no password is an unauthenticated bind: accepted, as nobody
                        account = None
                    elif secret != account[1]["password"]:
                        code, why = 49, "80090308: LdapErr: DSID-0C09044E, comment: AcceptSecurityContext error, data 52e, v4563"
                    else:
                        code, why = 0, ""
                    who = account[0] if code == 0 and account else None
                    self.binds.append((name, code == 0))
                    send(result(0x61, code, why))
                elif op == 0x77:  # extended operation
                    oid = dict(children(body)).get(0x80, b"").decode()
                    if oid == WHO_AM_I and self.answers_who_am_i:
                        send(tlv(0x78, integer(0, 0x0A) + octets("") + octets("")
                                 + octets(f"u:{self.netbios}\\{who}" if who else "", 0x8B)))
                    else:
                        send(result(0x78, 2, "unsupported extended operation"))
                elif op == 0x63:  # search
                    (_, base), (_, scope), _deref, (_, size), _time, _types, (ftag, fbody), (_, wanted) = children(body)
                    base, scope, size = base.decode(), int.from_bytes(scope, "big"), int.from_bytes(size, "big")
                    flt = parse_filter(ftag, fbody)
                    self.searches.append((base, scope, flt))
                    if who is None:
                        send(result(0x65, 1, "000004DC: LdapErr: DSID-0C090A5C, comment: In order to perform this operation "
                                             "a successful bind must be completed on the connection., data 0, v4563"))
                        continue
                    ask = [a.decode() for _, a in children(wanted)]
                    found = [(dn, attrs) for dn, attrs in self._entries()
                             if (dn.lower() == base.lower() if scope == 0 else dn.lower().endswith(base.lower()))
                             and self._matches(flt, attrs)]
                    over = bool(size) and len(found) > size
                    out = []
                    for dn, attrs in (found[:size] if over else found):
                        part = b"".join(tlv(0x30, octets(CANONICAL.get(a.lower(), a)) + tlv(0x31, b"".join(octets(v) for v in attrs[a.lower()])))
                                        for a in ask if attrs.get(a.lower()))
                        out.append(tlv(0x64, octets(dn) + tlv(0x30, part)))
                    if scope == 2 and base.lower() == self.base.lower():
                        # a domain controller adds referrals to the other partitions: they must not be followed
                        out.append(tlv(0x73, octets(f"ldaps://DomainDnsZones.{self.domain}/DC=DomainDnsZones,{self.base}")))
                    send(*out, result(0x65, 4 if over else 0))
                else:
                    send(result(0x65, 2, "unsupported operation"))
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
