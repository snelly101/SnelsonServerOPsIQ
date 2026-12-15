"""Active Directory sign-in: a domain user name and password, for members of mapped AD groups.

The directory is a stand-in LDAPS server (tests/ldap_directory.py), so these tests go through the real
LDAP client, real TLS and real certificate checks. Synthetic accounts only."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core import ad, security
from app.core.config import Settings, get_settings
from app.core.db import session_scope
from app.models import AuditLog, RoleMapping, User
from tests.helpers import login
from tests.ldap_directory import Directory, kinds, make_ca, make_server_cert

PASSWORD = "Correct-Horse-Battery-1"  # noqa: S105 - a synthetic account in a stand-in directory
REFUSED = "That user name and password were not accepted"


@pytest.fixture
def pki(tmp_path):
    ca_cert, ca_key, ca_path = make_ca(tmp_path)
    cert, key = make_server_cert(tmp_path, ca_cert, ca_key, ["localhost"])
    return SimpleNamespace(folder=tmp_path, ca_cert=ca_cert, ca_key=ca_key, ca_path=ca_path, cert=cert, key=key)


def _populate(d: Directory) -> Directory:
    d.admins = d.add_group("SAM-Admins")
    d.engineers = d.add_group("SAM-Engineers")
    d.viewers = d.add_group("SAM-Viewers")
    d.night = d.add_group("Night Shift (Ops)", member_of=(d.engineers,))  # a group inside a mapped group
    d.add_user("aadmin", PASSWORD, display="Ada Admin", mail="ada.admin@corp.example", member_of=(d.admins, d.viewers))
    d.add_user("nnight", PASSWORD, display="Nia Night", member_of=(d.night,))
    d.add_user("vview", PASSWORD, display="Vic View", mail="vic.view@corp.example", member_of=(d.viewers,))
    d.add_user("outsider", PASSWORD, display="Olu Outsider")
    d.add_user("ddisabled", PASSWORD, member_of=(d.admins,), refuse="533")
    d.add_user("llocked", PASSWORD, member_of=(d.admins,), refuse="775")
    return d


@pytest.fixture
def directory(pki):
    d = _populate(Directory(pki.cert, pki.key))
    yield d
    d.close()


def _settings(d: Directory, pki, **over) -> Settings:
    return Settings(**{"ad_auth_enabled": True, "ad_servers": f"ldaps://localhost:{d.port}", "ad_domain": "corp.example",
                       "ca_bundle": str(pki.ca_path), "ad_timeout_seconds": 5, **over})


ROLE_MAP = {"SAM-Admins": "administrator", "CN=SAM-Engineers,OU=Groups,DC=corp,DC=example": "engineer", "SAM-Viewers": "viewer"}


@pytest.fixture
def ad_on(monkeypatch, directory, pki):
    cfg = get_settings()
    for k, v in {"ad_auth_enabled": True, "ad_servers": f"ldaps://localhost:{directory.port}", "ad_domain": "corp.example",
                 "ca_bundle": str(pki.ca_path), "ad_timeout_seconds": 5, "ad_role_map": dict(ROLE_MAP),
                 "ad_max_failures": 3, "ad_lockout_minutes": 30}.items():
        monkeypatch.setattr(cfg, k, v)
    return directory


def _signin(client, username, password=PASSWORD, address=None):
    r = client.post("/api/auth/ad-login", json={"username": username, "password": password},
                    headers={"X-Real-IP": address} if address else None)
    if r.status_code == 200:
        client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return r


def _audit(action: str) -> list[AuditLog]:
    with session_scope() as s:
        rows = s.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.at)).scalars().all()
        s.expunge_all()
        return rows


# ----------------------------------------------------------------------------- off unless switched on
def test_ad_sign_in_is_off_by_default(client):
    assert Settings().ad_auth_enabled is False
    assert client.get("/api/auth/config").json()["ad_auth_enabled"] is False
    assert client.post("/api/auth/ad-login", json={"username": "aadmin", "password": PASSWORD}).status_code == 404


def test_configuration_is_refused_when_it_would_be_unsafe_or_cannot_work():
    on = {"ad_auth_enabled": True, "ad_servers": "ldaps://dc01.corp.example", "ad_domain": "corp.example"}
    Settings(**on).validate_for_runtime()
    with pytest.raises(RuntimeError, match="OPSIQ_AD_SERVERS must name"):
        Settings(**{**on, "ad_servers": " "}).validate_for_runtime()
    with pytest.raises(RuntimeError, match="only sent over LDAPS"):  # never a password over plain LDAP
        Settings(**{**on, "ad_servers": "ldaps://dc01.corp.example, ldap://dc02.corp.example"}).validate_for_runtime()
    with pytest.raises(RuntimeError, match="OPSIQ_AD_DOMAIN"):
        Settings(**{**on, "ad_domain": "CORP"}).validate_for_runtime()
    with pytest.raises(RuntimeError, match="is not a role"):
        Settings(**{**on, "ad_role_map": {"SAM-Admins": "superuser"}}).validate_for_runtime()
    # in production, AD sign-in alone is a complete way to sign in
    base = dict(environment="production", session_secret="s" * 40, credential_keys="k", public_url="https://o.example",
                dev_auth_enabled=False, entra_tenant_id="", entra_client_id="", entra_client_secret="")
    Settings(**base, **on).validate_for_runtime()
    with pytest.raises(RuntimeError, match="Active Directory sign-in"):
        Settings(**base).validate_for_runtime()


# ----------------------------------------------------------------------------- names and refusals
@pytest.mark.parametrize("typed,bind,sam,upn", [
    ("jsmith", "jsmith@corp.example", "jsmith", None),
    ("  jsmith ", "jsmith@corp.example", "jsmith", None),
    ("jo.smith@corp.example", "jo.smith@corp.example", None, "jo.smith@corp.example"),
    ("CORP\\jsmith", "CORP\\jsmith", "jsmith", None),
    ("svc sam$", "svc sam$@corp.example", "svc sam$", None),
])
def test_user_names_are_read_in_the_three_forms_people_type(typed, bind, sam, upn):
    name = ad.parse_username(typed, "corp.example")
    assert (name.bind, name.sam, name.upn) == (bind, sam, upn)


@pytest.mark.parametrize("typed", [
    "", "   ", "*", "jsmith)(|(cn=*", "js*", "a@b@c", "CORP\\", "\\jsmith", "CORP\\js\\mith", "jsmith@", "@corp.example",
    "jsmith\x00", "CN=jsmith,OU=Staff,DC=corp,DC=example", "x" * 200,
])
def test_anything_else_is_refused_before_the_directory_is_asked(typed):
    with pytest.raises(ad.AdError) as e:
        ad.parse_username(typed, "corp.example")
    assert e.value.kind == "credentials"


def test_the_reason_active_directory_gives_for_a_refusal_is_read_for_the_audit_trail():
    msg = "80090308: LdapErr: DSID-0C09044E, comment: AcceptSecurityContext error, data {}, v4563"
    assert ad.refusal(msg.format("52e")) == "wrong user name or password"
    assert ad.refusal(msg.format("525")) == "user not found"
    assert ad.refusal(msg.format("533")) == "account disabled"
    assert ad.refusal(msg.format("775")) == "account locked out"
    assert ad.refusal(msg.format("532")) == "password expired"
    assert ad.refusal(msg.format("9999")) == "refused by the directory (code 9999)"
    assert ad.refusal("") == "refused by the directory"


def test_only_ldaps_addresses_are_accepted_and_the_look_up_base_follows_the_domain():
    cfg = Settings(ad_servers="ldaps://dc01.corp.example, dc02.corp.example:3269", ad_domain="corp.example")
    assert ad.servers(cfg) == [("dc01.corp.example", 636), ("dc02.corp.example", 3269)]
    assert ad.base_dn(cfg) == "DC=corp,DC=example"
    assert ad.base_dn(Settings(ad_domain="corp.example", ad_base_dn="OU=UK,DC=corp,DC=example")) == "OU=UK,DC=corp,DC=example"
    with pytest.raises(ad.AdError, match="only sent over LDAPS"):
        ad.servers(Settings(ad_servers="ldap://dc01.corp.example"))


# ----------------------------------------------------------------------------- against the directory
def test_a_member_is_signed_in_over_verified_tls_and_described_by_the_directory(directory, pki):
    found = ad.authenticate("aadmin", PASSWORD, list(ROLE_MAP), _settings(directory, pki))
    account = directory.users["aadmin"]
    assert found.guid == str(account["guid"]) and found.username == "aadmin" and found.dn == account["dn"]
    assert (found.display_name, found.email, found.upn) == ("Ada Admin", "ada.admin@corp.example", "aadmin@corp.example")
    assert found.groups == ["SAM-Admins", "SAM-Viewers"] and found.server == "localhost"
    assert directory.binds == [("aadmin@corp.example", True)]  # one bind, as the person, and nothing else


@pytest.mark.parametrize("typed", ["aadmin", "aadmin@corp.example", "CORP\\aadmin", "AADMIN"])
def test_each_form_of_the_name_reaches_the_same_account(directory, pki, typed):
    assert ad.authenticate(typed, PASSWORD, ["SAM-Admins"], _settings(directory, pki)).guid == str(directory.users["aadmin"]["guid"])


def test_membership_counts_through_nested_groups_and_group_names_are_sent_literally(directory, pki):
    cfg = _settings(directory, pki)
    found = ad.authenticate("nnight", PASSWORD, [directory.engineers, directory.night, "SAM-Admins"], cfg)
    assert found.groups == [directory.engineers, directory.night]  # in Engineers only through "Night Shift (Ops)"
    # the parentheses in the group's name arrived as part of the name, not as filter syntax
    asked = [f for _, _, f in directory.searches if f[0] == "ext"]
    assert ("ext", "memberof", ad.IN_CHAIN, directory.night) in asked


def test_a_group_name_is_never_a_pattern_and_an_ambiguous_or_unknown_name_grants_nothing(directory, pki):
    directory.add_group("SAM-Admins", ou="Somewhere Else")  # a second group with the same name
    found = ad.authenticate("aadmin", PASSWORD, ["SAM-*", "*", "SAM-Admins", "No-Such-Group", "SAM-Viewers"], _settings(directory, pki))
    assert found.groups == ["SAM-Viewers"]
    assert not any("substring" in kinds(f) or "present" in kinds(f) for _, _, f in directory.searches)


def test_the_account_is_the_one_active_directory_says_signed_in_whatever_was_typed(directory, pki):
    directory.add_user("jsmith", PASSWORD, upn="jo.smith@corp.example", member_of=(directory.viewers,))
    cfg = _settings(directory, pki)
    assert ad.authenticate("jo.smith@corp.example", PASSWORD, ["SAM-Viewers"], cfg).username == "jsmith"
    directory.answers_who_am_i = False  # then it is looked up by the name it signed in with
    found = ad.authenticate("jo.smith@corp.example", PASSWORD, ["SAM-Viewers"], cfg)
    assert found.username == "jsmith" and found.groups == ["SAM-Viewers"]


@pytest.mark.parametrize("username,password,reason", [
    ("aadmin", "not-the-password", "wrong user name or password"),
    ("nobody", PASSWORD, "user not found"),
    ("ddisabled", PASSWORD, "account disabled"),
    ("llocked", PASSWORD, "account locked out"),
])
def test_a_sign_in_active_directory_refuses_is_refused_with_its_reason_kept_for_the_audit_trail(directory, pki, username, password, reason):
    with pytest.raises(ad.AdError) as e:
        ad.authenticate(username, password, list(ROLE_MAP), _settings(directory, pki))
    assert (e.value.kind, e.value.detail) == ("credentials", reason)
    assert e.value.account == ("" if username == "nobody" else f"{username}@corp.example")


def test_an_empty_password_is_refused_without_contacting_the_directory(directory, pki):
    # a bind with a name and no password is accepted by a directory - as nobody. It must never be sent.
    with pytest.raises(ad.AdError) as e:
        ad.authenticate("aadmin", "", list(ROLE_MAP), _settings(directory, pki))
    assert e.value.kind == "credentials" and directory.binds == [] and directory.passwords_seen == []


def test_a_refused_password_is_not_offered_to_the_next_domain_controller(directory, pki):
    second = _populate(Directory(pki.cert, pki.key))
    try:
        cfg = _settings(directory, pki, ad_servers=f"ldaps://localhost:{directory.port},ldaps://localhost:{second.port}")
        with pytest.raises(ad.AdError):
            ad.authenticate("aadmin", "not-the-password", list(ROLE_MAP), cfg)
        assert len(directory.binds) == 1 and second.binds == []  # each refusal counts against the account in AD
    finally:
        second.close()


def test_the_next_domain_controller_is_used_when_one_cannot_be_reached(directory, pki):
    down = Directory(pki.cert, pki.key)
    down.close()
    cfg = _settings(directory, pki, ad_servers=f"ldaps://localhost:{down.port},ldaps://localhost:{directory.port}", ad_timeout_seconds=3)
    assert ad.authenticate("vview", PASSWORD, list(ROLE_MAP), cfg).groups == ["SAM-Viewers"]


def test_the_password_is_not_sent_to_a_server_whose_certificate_is_for_another_name(directory, pki):
    # the certificate is for "localhost"; the same server reached by its address does not match it
    with pytest.raises(ad.AdError) as e:
        ad.authenticate("aadmin", PASSWORD, list(ROLE_MAP), _settings(directory, pki, ad_servers=f"ldaps://127.0.0.1:{directory.port}"))
    assert e.value.kind == "unavailable" and "CERTIFICATE_VERIFY_FAILED" in e.value.detail
    assert directory.binds == [] and directory.passwords_seen == []


def test_the_password_is_not_sent_to_a_server_whose_certificate_is_not_from_a_trusted_ca(directory, pki, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    _, _, other_ca = make_ca(other, "Some Other CA")
    with pytest.raises(ad.AdError) as e:
        ad.authenticate("aadmin", PASSWORD, list(ROLE_MAP), _settings(directory, pki, ca_bundle=str(other_ca)))
    assert e.value.kind == "unavailable" and "CERTIFICATE_VERIFY_FAILED" in e.value.detail
    assert directory.binds == [] and directory.passwords_seen == []


def test_the_password_is_not_sent_to_a_server_that_does_not_speak_tls(pki):
    plain = _populate(Directory(None, None))
    try:
        with pytest.raises(ad.AdError) as e:
            ad.authenticate("aadmin", PASSWORD, list(ROLE_MAP), _settings(plain, pki))
        assert e.value.kind == "unavailable" and plain.binds == [] and plain.passwords_seen == []
    finally:
        plain.close()


def test_a_ca_bundle_that_cannot_be_read_stops_the_sign_in_rather_than_falling_back(directory, pki, tmp_path):
    with pytest.raises(ad.AdError) as e:
        ad.authenticate("aadmin", PASSWORD, list(ROLE_MAP), _settings(directory, pki, ca_bundle=str(tmp_path / "missing.pem")))
    assert e.value.kind == "unavailable" and "missing.pem" in e.value.detail and directory.binds == []


def test_an_account_outside_the_look_up_base_is_a_directory_problem_not_a_wrong_password(directory, pki):
    with pytest.raises(ad.AdError) as e:
        ad.authenticate("aadmin", PASSWORD, list(ROLE_MAP), _settings(directory, pki, ad_base_dn="OU=Elsewhere,DC=corp,DC=example"))
    assert e.value.kind == "lookup"


# ----------------------------------------------------------------------------- signing in to S.A.M.
def test_a_member_of_a_mapped_group_signs_in_with_the_highest_role_their_groups_give(client, ad_on):
    r = _signin(client, "aadmin")
    assert r.status_code == 200 and r.json()["must_change_password"] is False
    me = client.get("/api/auth/me").json()
    assert (me["auth_source"], me["role"], me["display_name"], me["email"]) == ("ad", "administrator", "Ada Admin", "ada.admin@corp.example")
    assert client.get("/api/role-mappings").status_code == 200  # an administrator's permission, as for any administrator
    with session_scope() as s:
        user = s.execute(select(User).where(User.auth_source == "ad")).scalar_one()
        assert user.entra_oid == f"ad:{ad_on.users['aadmin']['guid']}" and user.password_hash is None and user.role_source == "entra"
    (entry,) = _audit("auth.sign_in")
    assert entry.after == {"role": "administrator", "method": "ad", "groups": ["SAM-Admins", "SAM-Viewers"], "domain_controller": "localhost"}


def test_nested_membership_and_a_group_mapped_by_distinguished_name_give_the_role(client, ad_on):
    assert _signin(client, "CORP\\nnight").status_code == 200
    assert client.get("/api/auth/me").json()["role"] == "engineer"
    assert client.get("/api/role-mappings").status_code == 403  # and no more than an engineer's permissions


def test_the_right_password_without_a_mapped_group_gets_the_same_answer_as_a_wrong_one(client, ad_on):
    outsider = _signin(client, "outsider")
    wrong = _signin(client, "vview", "not-the-password")
    unknown = _signin(client, "nobody")
    assert outsider.status_code == wrong.status_code == unknown.status_code == 401
    assert outsider.json() == wrong.json() == unknown.json() and REFUSED in outsider.json()["detail"]
    assert client.get("/api/auth/me").status_code == 401
    with session_scope() as s:
        assert s.execute(select(User).where(User.auth_source == "ad")).first() is None  # no account is created for them
    # the audit trail does tell them apart
    (denied,) = _audit("auth.sign_in_denied")
    assert denied.after == {"reason": "not a member of an AD group that is mapped to a role", "username": "outsider"}
    # ... and names the account only where Active Directory recognised it: nothing else typed there is kept
    assert [a.after for a in _audit("auth.ad_sign_in_failed")] == [
        {"reason": "wrong user name or password", "username": "vview@corp.example"}, {"reason": "user not found"}]


def test_after_the_allowed_refusals_active_directory_is_no_longer_asked_even_with_the_right_password(client, ad_on):
    for _ in range(3):
        assert _signin(client, "vview", "not-the-password").status_code == 401
    assert len(ad_on.binds) == 3
    for password in ("not-the-password", PASSWORD):
        r = _signin(client, "VView ", password)  # the same account however it is typed
        assert r.status_code == 401 and REFUSED in r.json()["detail"]
    assert len(ad_on.binds) == 3  # the account's bad-password count in AD stops at the limit
    assert _audit("auth.ad_sign_in_failed")[-1].after == {"reason": "too many refused attempts: Active Directory was not asked"}
    assert _signin(client, "aadmin").status_code == 200  # another person is not affected
    security.rds().delete(*security.rds().keys("opsiq:adfail:u:*"))  # the window passes
    assert _signin(client, "vview").status_code == 200


def test_attempts_arriving_together_cannot_take_more_than_the_allowed_number_to_active_directory():
    cfg = get_settings()
    allowed: list[bool] = []
    start = threading.Barrier(24)

    def attempt():
        start.wait()
        allowed.append(ad.begin_attempt(security.rds(), "vview", "192.0.2.10", cfg))

    threads = [threading.Thread(target=attempt) for _ in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(allowed) == cfg.ad_max_failures == 3


def test_attempts_turned_away_do_not_keep_the_account_shut_out_for_longer(client, ad_on):
    for _ in range(3):
        _signin(client, "vview", "not-the-password")
    (key,) = security.rds().keys("opsiq:adfail:u:*")
    assert 0 < security.rds().ttl(key) <= 30 * 60
    security.rds().expire(key, 100)
    for _ in range(5):
        assert _signin(client, "vview").status_code == 401
    assert security.rds().ttl(key) <= 100 and int(security.rds().get(key)) == 3


def test_a_good_sign_in_starts_the_count_afresh(client, ad_on):
    for _ in range(2):
        for _ in range(2):
            assert _signin(client, "vview", "not-the-password").status_code == 401
        assert _signin(client, "vview").status_code == 200
    assert len(ad_on.binds) == 6 and security.rds().keys("opsiq:adfail:u:*") == []


def test_one_address_cannot_try_a_password_against_name_after_name(client, ad_on):
    for i in range(15):
        assert _signin(client, f"guess{i}", "Spring2026!", address="198.51.100.7").status_code == 401
    assert len(ad_on.binds) == 15
    assert _signin(client, "vview", address="198.51.100.7").status_code == 401  # even a right password, from that address
    assert len(ad_on.binds) == 15
    assert _signin(client, "vview", address="198.51.100.8").status_code == 200  # other addresses are not affected


def test_an_unreachable_directory_is_reported_as_such_and_is_not_counted_against_the_person(client, ad_on, monkeypatch):
    working = get_settings().ad_servers
    down = Directory(None, None)
    down.close()
    monkeypatch.setattr(get_settings(), "ad_servers", f"ldaps://localhost:{down.port}")
    monkeypatch.setattr(get_settings(), "ad_timeout_seconds", 2)
    for _ in range(5):
        r = _signin(client, "vview")
        assert r.status_code == 503 and "could not be reached" in r.json()["detail"]
    assert _audit("auth.ad_sign_in_failed")[-1].after["reason"] == "directory unavailable"
    monkeypatch.setattr(get_settings(), "ad_servers", working)
    assert _signin(client, "vview").status_code == 200


def test_nobody_can_sign_in_and_the_directory_is_not_asked_when_no_group_is_mapped(client, ad_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "ad_role_map", {})
    assert _signin(client, "aadmin").status_code == 401
    assert ad_on.binds == []
    assert "no AD group is mapped" in _audit("auth.ad_sign_in_failed")[-1].after["reason"]


def test_the_role_follows_the_groups_at_each_sign_in_and_leaving_them_ends_access(client, ad_on):
    assert _signin(client, "vview").status_code == 200
    assert client.get("/api/auth/me").json()["role"] == "viewer"
    ad_on.users["vview"]["member_of"].append(ad_on.night)  # now also an engineer, through the nested group
    assert _signin(client, "vview").status_code == 200
    assert client.get("/api/auth/me").json()["role"] == "engineer"
    (change,) = _audit("user.role_change")
    assert (change.before, change.after) == ({"role": "viewer"}, {"role": "engineer", "source": "ad"})
    with session_scope() as s:
        assert len(s.execute(select(User).where(User.auth_source == "ad")).scalars().all()) == 1  # the same account
    ad_on.users["vview"]["member_of"].clear()
    client.post("/api/auth/logout")
    assert _signin(client, "vview").status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_a_role_set_by_hand_is_kept_but_the_groups_still_decide_who_gets_in(client, ad_on):
    assert _signin(client, "vview").status_code == 200
    with session_scope() as s:
        user = s.execute(select(User).where(User.auth_source == "ad")).scalar_one()
        user.role, user.role_source = "it_manager", "override"
    assert _signin(client, "vview").status_code == 200
    assert client.get("/api/auth/me").json()["role"] == "it_manager"
    ad_on.users["vview"]["member_of"].clear()
    client.post("/api/auth/logout")
    assert _signin(client, "vview").status_code == 401


def test_an_account_deactivated_in_sam_cannot_sign_in_and_its_open_session_ends(client, ad_on):
    assert _signin(client, "vview").status_code == 200
    with session_scope() as s:
        s.execute(select(User).where(User.auth_source == "ad")).scalar_one().is_active = False
    assert client.get("/api/auth/me").status_code == 401
    assert _signin(client, "vview").status_code == 401
    assert _audit("auth.sign_in_denied")[-1].after == {"reason": "account disabled in S.A.M."}


def test_open_sessions_end_when_ad_sign_in_is_switched_off(client, ad_on, monkeypatch):
    assert _signin(client, "aadmin").status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    monkeypatch.setattr(get_settings(), "ad_auth_enabled", False)
    assert client.get("/api/auth/me").status_code == 401
    assert _signin(client, "aadmin").status_code == 404


def test_an_ad_account_has_no_password_here_to_change(client, ad_on):
    assert _signin(client, "aadmin").status_code == 200
    r = client.post("/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "Another-Long-Password-9"})
    assert r.status_code == 400 and "Active Directory" in r.json()["detail"]


def test_the_password_is_not_stored_logged_or_written_to_the_audit_trail(client, ad_on, capfd, caplog):
    assert _signin(client, "aadmin").status_code == 200
    assert _signin(client, "vview", "Wrong-But-Private-7").status_code == 401
    out, err = capfd.readouterr()
    assert PASSWORD not in out + err + caplog.text and "Wrong-But-Private-7" not in out + err + caplog.text
    with session_scope() as s:
        for a in s.execute(select(AuditLog)).scalars():
            assert PASSWORD not in f"{a.before}{a.after}" and "Wrong-But-Private-7" not in f"{a.before}{a.after}"
        user = s.execute(select(User).where(User.auth_source == "ad")).scalar_one()
        assert user.password_hash is None
    for key in security.rds().keys("*"):
        key = key if isinstance(key, str) else key.decode()
        assert "vview" not in key  # the user name is not kept in the clear in the attempt counters either
        value = security.rds().get(key)
        assert PASSWORD not in str(value) and "Wrong-But-Private-7" not in str(value)


def test_a_password_typed_into_the_user_name_box_is_not_written_to_the_audit_trail(client, ad_on):
    assert _signin(client, "Wrong-Box-Secret-42", "aadmin").status_code == 401  # the two boxes the wrong way round
    assert _audit("auth.ad_sign_in_failed")[-1].after == {"reason": "user not found"}
    with session_scope() as s:
        assert not any("Wrong-Box-Secret-42" in f"{a.actor_name}{a.object_id}{a.before}{a.after}" for a in s.execute(select(AuditLog)).scalars())


def test_requests_that_cannot_be_a_sign_in_are_refused_before_anything_is_asked(client, ad_on):
    assert client.post("/api/auth/ad-login", json={"username": "", "password": PASSWORD}).status_code == 422
    assert client.post("/api/auth/ad-login", json={"username": "aadmin", "password": ""}).status_code == 422
    assert client.post("/api/auth/ad-login", json={"username": "aadmin", "password": "x" * 300}).status_code == 422
    assert _signin(client, "aadmin)(|(cn=*").status_code == 401
    assert ad_on.binds == []


# ----------------------------------------------------------------------------- group mappings
def test_an_administrator_maps_an_ad_group_to_a_role_and_its_members_can_then_sign_in(client, ad_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "ad_role_map", {})
    login(client)
    r = client.post("/api/role-mappings", json={"claim_type": "ad_group", "claim_value": f"  {ad_on.viewers}  ", "role": "auditor",
                                                "description": "Service desk"})
    assert r.status_code == 200 and r.json()["claim_value"] == ad_on.viewers  # stored without the stray spaces
    assert client.post("/api/role-mappings", json={"claim_type": "ad_group", "claim_value": "SAM\nAdmins", "role": "viewer"}).status_code == 422
    assert client.post("/api/role-mappings", json={"claim_type": "ad_group", "claim_value": "CN=" + "x" * 600, "role": "viewer"}).status_code == 422
    client.post("/api/auth/logout")
    client.headers.pop("X-CSRF-Token", None)
    assert _signin(client, "vview").status_code == 200
    assert client.get("/api/auth/me").json()["role"] == "auditor"
    assert _signin(client, "nnight").status_code == 401  # not in the one mapped group


def test_a_mapping_added_here_takes_precedence_over_the_configured_one_and_only_ad_mappings_count(client, ad_on):
    with session_scope() as s:
        s.add(RoleMapping(claim_type="ad_group", claim_value="SAM-Viewers", role="engineer"))
        s.add(RoleMapping(claim_type="group", claim_value="SAM-Engineers", role="administrator"))  # an Entra mapping
        s.flush()
        assert security.ad_group_roles(s) == {**ROLE_MAP, "SAM-Viewers": "engineer"}


def test_an_ad_group_mapping_is_never_matched_against_an_entra_sign_in():
    with session_scope() as s:
        s.add(RoleMapping(claim_type="ad_group", claim_value="SAM-Admins", role="administrator"))
        s.add(RoleMapping(claim_type="group", claim_value="11111111-2222-3333-4444-555555555555", role="engineer"))
        s.flush()
        assert security.resolve_role(s, {"groups": ["SAM-Admins"], "roles": ["SAM-Admins"]}) is None
        assert security.resolve_role(s, {"groups": ["11111111-2222-3333-4444-555555555555"]}) == "engineer"
