"""Access feature: SAML 2.0 SSO with real signed assertions (self-signed IdP certificate made here)."""

import base64
import uuid
import zlib
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from access import saml
from access.models import AuditLogEntry, SamlConfig, SamlNonce, SamlNonceKind
from accounts.models import User
from orgs.models import Invitation, Membership, Organization, Role

IDP_ENTITY = "https://idp.example.com/saml/metadata"
IDP_SSO = "https://idp.example.com/saml/sso"
ACS = "https://warden.example.com/api/auth/saml/pattern/acs"
SP_ENTITY = "https://warden.example.com/api/auth/saml/pattern/metadata"
SAML_NS = "urn:oasis:names:tc:SAML:2.0:assertion"
SAMLP_NS = "urn:oasis:names:tc:SAML:2.0:protocol"
XS_NS = "http://www.w3.org/2001/XMLSchema"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"


def _keypair(common_name: str):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return key_pem, cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture(scope="module")
def idp_keys():
    return _keypair("Test IdP")


@pytest.fixture(scope="module")
def rogue_keys():
    return _keypair("Rogue IdP")


@pytest.fixture
def saml_config(org, owner, idp_keys):
    return SamlConfig.objects.create(
        organization=org,
        enabled=True,
        idp_entity_id=IDP_ENTITY,
        idp_sso_url=IDP_SSO,
        idp_x509_cert=idp_keys[1],
        attribute_name="displayName",
    )


@pytest.fixture
def reasons(monkeypatch):
    """Rejection reasons logged by the ACS (to check a response fails for the expected reason)."""
    seen = []
    monkeypatch.setattr(saml.logger, "info", lambda msg, *args: seen.append(msg % args))
    return seen


def _ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_response(
    keys,
    *,
    email="new.person@pattern.pe",
    name="Nueva Persona",
    audience=SP_ENTITY,
    in_response_to=None,
    not_on_or_after=None,
    issuer=IDP_ENTITY,
    destination=ACS,
    sign="assertion",
    tamper=None,
) -> str:
    now = datetime.now(UTC)
    nooa = _ts(not_on_or_after or now + timedelta(minutes=5))
    irt = f' InResponseTo="{in_response_to}"' if in_response_to else ""
    assertion = f"""<saml:Assertion xmlns:saml="{SAML_NS}" xmlns:xs="{XS_NS}" xmlns:xsi="{XSI_NS}"
 ID="_a{uuid.uuid4().hex}" Version="2.0" IssueInstant="{_ts(now)}">
<saml:Issuer>{issuer}</saml:Issuer>
<saml:Subject>
<saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">{email}</saml:NameID>
<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">
<saml:SubjectConfirmationData NotOnOrAfter="{nooa}" Recipient="{destination}"{irt}/>
</saml:SubjectConfirmation>
</saml:Subject>
<saml:Conditions NotBefore="{_ts(now - timedelta(minutes=1))}" NotOnOrAfter="{nooa}">
<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>
</saml:Conditions>
<saml:AuthnStatement AuthnInstant="{_ts(now)}" SessionIndex="_s{uuid.uuid4().hex}">
<saml:AuthnContext><saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport</saml:AuthnContextClassRef></saml:AuthnContext>
</saml:AuthnStatement>
<saml:AttributeStatement>
<saml:Attribute Name="displayName">
<saml:AttributeValue xsi:type="xs:string">{name}</saml:AttributeValue></saml:Attribute>
<saml:Attribute Name="mail">
<saml:AttributeValue xsi:type="xs:string">{email}</saml:AttributeValue></saml:Attribute>
</saml:AttributeStatement>
</saml:Assertion>"""
    key, cert = keys
    if sign == "assertion":
        assertion = OneLogin_Saml2_Utils.add_sign(assertion, key, cert).decode()
        assertion = assertion.split("?>", 1)[-1].strip() if assertion.startswith("<?xml") else assertion
    response = f"""<samlp:Response xmlns:samlp="{SAMLP_NS}" xmlns:saml="{SAML_NS}"
 ID="_r{uuid.uuid4().hex}" Version="2.0" IssueInstant="{_ts(now)}" Destination="{destination}"{irt}>
<saml:Issuer>{issuer}</saml:Issuer>
<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>
{assertion}
</samlp:Response>"""
    if sign == "response":
        response = OneLogin_Saml2_Utils.add_sign(response, key, cert).decode()
    if tamper:
        response = tamper(response)
    return base64.b64encode(response.encode()).decode()


def post_acs(client, encoded, relay="/pattern/backend", org_slug="pattern"):
    return client.post(f"/api/auth/saml/{org_slug}/acs", {"SAMLResponse": encoded, "RelayState": relay})


def sso_login(client, encoded, relay="/pattern/backend"):
    """POST to the ACS and follow the redirect to the completion step."""
    response = post_acs(client, encoded, relay)
    assert response.status_code == 303, response.headers.get("Location")
    location = response["Location"]
    assert location.startswith("/api/auth/saml/pattern/complete?ticket=")
    return client.get(location)


def error_code(response) -> str | None:
    assert response.status_code == 302
    query = parse_qs(urlsplit(response["Location"]).query)
    assert urlsplit(response["Location"]).path == "/login"
    return query.get("sso_error", [None])[0]


# --- metadata & login redirect ----------------------------------------------------------------


def test_sp_metadata(client, org):
    response = client.get(f"/api/auth/saml/{org.slug}/metadata")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/samlmetadata+xml")
    body = response.content.decode()
    assert f'entityID="{SP_ENTITY}"' in body and f'Location="{ACS}"' in body
    assert client.get("/api/auth/saml/nope/metadata").status_code == 404


def test_login_redirects_to_idp_with_relay_state(client, org, saml_config):
    response = client.get(f"/api/auth/saml/{org.slug}/login", {"next": "/pattern/backend/issues/3"})
    assert response.status_code == 302
    location = urlsplit(response["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == IDP_SSO
    query = parse_qs(location.query)
    assert query["RelayState"] == ["/pattern/backend/issues/3"]
    request_xml = zlib.decompress(base64.b64decode(query["SAMLRequest"][0]), -15).decode()
    nonce = SamlNonce.objects.get(kind=SamlNonceKind.REQUEST)
    assert f'ID="{nonce.value}"' in request_xml and ACS in request_xml and SP_ENTITY in request_xml


@pytest.mark.parametrize("next_url", ["https://evil.example.com/", "//evil.example.com", "/login", "/api/me", None])
def test_login_ignores_unsafe_next(client, org, saml_config, next_url):
    params = {"next": next_url} if next_url else {}
    response = client.get(f"/api/auth/saml/{org.slug}/login", params)
    assert parse_qs(urlsplit(response["Location"]).query)["RelayState"] == ["/pattern"]


def test_login_without_config(client, org):
    assert error_code(client.get(f"/api/auth/saml/{org.slug}/login")) == "not_configured"
    assert error_code(client.get("/api/auth/saml/unknown-org/login")) == "not_configured"
    SamlConfig.objects.create(organization=org, enabled=False, idp_entity_id=IDP_ENTITY, idp_sso_url=IDP_SSO)
    assert error_code(client.get(f"/api/auth/saml/{org.slug}/login")) == "not_configured"


# --- ACS --------------------------------------------------------------------------------------


def test_sp_initiated_login_creates_user_jit(client, org, saml_config, idp_keys):
    client.get(f"/api/auth/saml/{org.slug}/login", {"next": "/pattern/backend"})
    request_id = SamlNonce.objects.get(kind=SamlNonceKind.REQUEST).value
    response = sso_login(client, build_response(idp_keys, in_response_to=request_id))
    assert response.status_code == 302 and response["Location"] == "/pattern/backend"

    user = User.objects.get(email="new.person@pattern.pe")
    assert user.name == "Nueva Persona"
    assert Membership.objects.get(organization=org, user=user).role == Role.MEMBER
    me = client.get("/api/me").json()
    assert me["user"]["email"] == "new.person@pattern.pe"
    assert me["organizations"] == [{"slug": "pattern", "name": "Pattern", "role": "member", "platform": None}]
    assert not SamlNonce.objects.filter(kind=SamlNonceKind.REQUEST).exists()
    assert set(AuditLogEntry.objects.values_list("action", flat=True)) == {"member.add", "sso.login"}
    login_entry = AuditLogEntry.objects.get(action="sso.login")
    assert login_entry.actor == user and login_entry.target_label == user.email


def test_idp_initiated_login_signed_response(client, org, saml_config, idp_keys, member):
    response = sso_login(client, build_response(idp_keys, email=member.email, sign="response"), relay="")
    assert response["Location"] == "/pattern"
    assert client.get("/api/me").json()["user"]["email"] == member.email
    member.refresh_from_db()
    assert member.name == "Nueva Persona"  # the IdP is authoritative for the display name


def test_default_role_and_email_attribute(client, org, saml_config, idp_keys):
    saml_config.default_role = Role.ADMIN
    saml_config.attribute_email = "mail"
    saml_config.save()
    encoded = build_response(idp_keys, email="Mixed.Case@Pattern.pe")
    sso_login(client, encoded)
    user = User.objects.get(email="mixed.case@pattern.pe")
    assert Membership.objects.get(user=user).role == Role.ADMIN


def test_invitation_to_this_org_is_accepted_but_not_others(client, org, saml_config, idp_keys):
    other = Organization.objects.create(name="Other")
    Invitation.objects.create(organization=org, email="new.person@pattern.pe", role=Role.ADMIN)
    Invitation.objects.create(organization=other, email="new.person@pattern.pe", role=Role.MEMBER)
    sso_login(client, build_response(idp_keys))
    user = User.objects.get(email="new.person@pattern.pe")
    assert Membership.objects.get(organization=org, user=user).role == Role.ADMIN
    assert not Membership.objects.filter(organization=other, user=user).exists()
    assert Invitation.objects.filter(organization=other).exists()
    assert not Invitation.objects.filter(organization=org).exists()


def test_bad_signature_is_rejected(client, org, saml_config, idp_keys, rogue_keys, reasons):
    # Signed by another key.
    assert error_code(post_acs(client, build_response(rogue_keys))) == "invalid_response"
    # Signed by the IdP, then tampered with.
    tampered = build_response(idp_keys, tamper=lambda xml: xml.replace("new.person@pattern.pe", "owner@pattern.pe", 1))
    assert error_code(post_acs(client, tampered)) == "invalid_response"
    # Not signed at all.
    assert error_code(post_acs(client, build_response(idp_keys, sign=None))) == "invalid_response"
    assert not User.objects.filter(email="new.person@pattern.pe").exists()
    assert "_auth_user_id" not in client.session
    assert "Signature validation failed" in reasons[0] and "Signature validation failed" in reasons[1]
    assert "No Signature found" in reasons[2]


def test_wrong_audience_is_rejected(client, org, saml_config, idp_keys, reasons):
    encoded = build_response(idp_keys, audience="https://other-sp.example.com/metadata")
    assert error_code(post_acs(client, encoded)) == "invalid_response"
    assert "is not a valid audience" in reasons[0]


def test_wrong_issuer_and_destination_are_rejected(client, org, saml_config, idp_keys, reasons):
    assert error_code(post_acs(client, build_response(idp_keys, issuer="https://evil.example.com"))) == (
        "invalid_response"
    )
    other_acs = "https://warden.example.com/api/auth/saml/other/acs"
    assert error_code(post_acs(client, build_response(idp_keys, destination=other_acs))) == "invalid_response"
    assert "Invalid issuer" in reasons[0] and "was received at" in reasons[1]


def test_expired_assertion_is_rejected(client, org, saml_config, idp_keys, reasons):
    encoded = build_response(idp_keys, not_on_or_after=datetime.now(UTC) - timedelta(hours=1))
    assert error_code(post_acs(client, encoded)) == "invalid_response"
    assert "expired" in reasons[0].lower()


def test_replay_is_rejected(client, org, saml_config, idp_keys, reasons):
    encoded = build_response(idp_keys)
    assert post_acs(client, encoded).status_code == 303
    assert error_code(post_acs(client, encoded)) == "invalid_response"
    assert reasons == [f"replayed SAML assertion for org {org.pk}"]


def test_unknown_in_response_to_is_rejected(client, org, saml_config, idp_keys):
    encoded = build_response(idp_keys, in_response_to="_unknown-request")
    assert error_code(post_acs(client, encoded)) == "invalid_response"


def test_response_for_another_org_is_rejected(client, org, saml_config, idp_keys):
    other = Organization.objects.create(name="Other")
    SamlConfig.objects.create(
        organization=other, enabled=True, idp_entity_id=IDP_ENTITY, idp_sso_url=IDP_SSO, idp_x509_cert=idp_keys[1]
    )
    # Audience and destination name "pattern": posting it to "other" must fail.
    assert error_code(post_acs(client, build_response(idp_keys), org_slug=other.slug)) == "invalid_response"


def test_garbage_and_missing_response(client, org, saml_config):
    assert error_code(post_acs(client, "not-base64!!")) == "invalid_response"
    assert error_code(post_acs(client, base64.b64encode(b"<xml").decode())) == "invalid_response"
    assert error_code(client.post(f"/api/auth/saml/{org.slug}/acs", {})) == "invalid_response"
    assert client.get(f"/api/auth/saml/{org.slug}/acs").status_code == 405


def test_domain_rule_applies(client, org, saml_config, idp_keys):
    assert error_code(post_acs(client, build_response(idp_keys, email="someone@gmail.com"))) == "domain_not_allowed"
    assert error_code(post_acs(client, build_response(idp_keys, email="not-an-email"))) == "no_email"


def test_inactive_user_is_rejected(client, org, saml_config, idp_keys, member):
    member.is_active = False
    member.save()
    assert error_code(post_acs(client, build_response(idp_keys, email=member.email))) == "inactive"


def test_acs_is_csrf_exempt(org, saml_config, idp_keys):
    from django.test import Client

    strict = Client(enforce_csrf_checks=True)
    assert post_acs(strict, build_response(idp_keys)).status_code == 303


def test_ticket_is_single_use_and_signed(client, org, saml_config, idp_keys):
    location = post_acs(client, build_response(idp_keys))["Location"]
    assert client.get(location).status_code == 302
    client.logout()
    assert error_code(client.get(location)) == "expired"
    assert error_code(client.get(f"/api/auth/saml/{org.slug}/complete?ticket=forged")) == "expired"


# --- sessions ---------------------------------------------------------------------------------


@pytest.fixture
def second_org(member):
    other = Organization.objects.create(name="Second")
    Membership.objects.create(organization=other, user=member, role=Role.MEMBER)
    return other


def test_sso_only_session_is_scoped_to_the_org(client, org, saml_config, idp_keys, member, second_org):
    sso_login(client, build_response(idp_keys, email=member.email))
    assert [o["slug"] for o in client.get("/api/me").json()["organizations"]] == ["pattern"]
    assert [o["slug"] for o in client.get("/api/orgs").json()] == ["pattern"]
    assert client.get(f"/api/orgs/{org.slug}").status_code == 200
    assert client.get(f"/api/orgs/{second_org.slug}").status_code == 404


def test_google_session_keeps_other_orgs_after_sso(client, org, saml_config, idp_keys, member, second_org):
    client.force_login(member)
    sso_login(client, build_response(idp_keys, email=member.email))
    assert {o["slug"] for o in client.get("/api/me").json()["organizations"]} == {"pattern", "second"}
    assert client.get(f"/api/orgs/{second_org.slug}").status_code == 200


def test_sso_as_another_user_replaces_the_session(client, org, saml_config, idp_keys, member, owner):
    client.force_login(owner)
    sso_login(client, build_response(idp_keys, email=member.email))
    assert client.get("/api/me").json()["user"]["email"] == member.email


def test_google_login_after_sso_unscopes_the_session(client, org, saml_config, idp_keys, member, second_org, settings):
    sso_login(client, build_response(idp_keys, email=member.email))
    settings.DEBUG = True
    settings.WARDEN_DEV_LOGIN = True
    response = client.post("/api/auth/dev-login", {"email": member.email}, content_type="application/json")
    assert response.status_code == 200
    assert {o["slug"] for o in client.get("/api/me").json()["organizations"]} == {"pattern", "second"}


# --- require SSO ------------------------------------------------------------------------------


def test_require_sso_blocks_non_owner_members_without_sso(api, client, org, saml_config, idp_keys, owner, member):
    saml_config.require_sso = True
    saml_config.save()
    response = api(member).get(f"/api/orgs/{org.slug}/projects")
    assert response.status_code == 403
    assert response.json() == {
        "detail": "Esta organización requiere iniciar sesión con SSO.",
        "code": "sso_required",
        "ssoUrl": f"/api/auth/saml/{org.slug}/login",
    }
    # Owners are exempt (break-glass access).
    assert api(owner).get(f"/api/orgs/{org.slug}/projects").status_code == 200
    # /api/me still lists the organization so the SPA can send the user to the IdP.
    assert api(member).get("/api/me").json()["organizations"][0]["slug"] == org.slug
    # After signing in through the IdP the member gets in.
    client.force_login(member)
    sso_login(client, build_response(idp_keys, email=member.email))
    assert client.get(f"/api/orgs/{org.slug}/projects").status_code == 200


def test_require_sso_ignored_when_sso_disabled(api, org, saml_config, member):
    saml_config.require_sso = True
    saml_config.enabled = False
    saml_config.save()
    assert api(member).get(f"/api/orgs/{org.slug}/projects").status_code == 200


# --- configuration API ------------------------------------------------------------------------


def idp_metadata(cert_pem: str) -> str:
    body = "".join(cert_pem.strip().splitlines()[1:-1])
    return f"""<?xml version="1.0"?>
<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID="{IDP_ENTITY}">
  <md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">
    <md:KeyDescriptor use="signing"><ds:KeyInfo xmlns:ds="http://www.w3.org/2000/09/xmldsig#"><ds:X509Data>
      <ds:X509Certificate>{body}</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>
    <md:NameIDFormat>urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress</md:NameIDFormat>
    <md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect" Location="{IDP_SSO}"/>
  </md:IDPSSODescriptor>
</md:EntityDescriptor>"""


def test_configure_sso_from_metadata_xml(api, client, org, owner, admin_user, idp_keys):
    url = f"/api/orgs/{org.slug}/sso"
    payload = {"enabled": True, "idpMetadataXml": idp_metadata(idp_keys[1]), "requireSso": True}
    assert api(admin_user).put(url, payload, format="json").status_code == 403
    response = api(owner).put(url, payload, format="json")
    assert response.status_code == 200, response.content
    sso = response.json()["sso"]
    assert sso["enabled"] and sso["configured"] and sso["requireSso"]
    assert sso["idpEntityId"] == IDP_ENTITY and sso["idpSsoUrl"] == IDP_SSO
    assert sso["certificates"][0]["subject"] == "CN=Test IdP"
    assert response.json()["sp"] == {
        "entityId": SP_ENTITY,
        "acsUrl": ACS,
        "metadataUrl": SP_ENTITY,
        "loginUrl": "https://warden.example.com/api/auth/saml/pattern/login",
    }
    entry = AuditLogEntry.objects.get(action="sso.update")
    assert "BEGIN CERTIFICATE" not in str(entry.data) and entry.data["requireSso"] is True
    # The stored configuration works end to end.
    sso_login(client, build_response(idp_keys))
    assert api(owner).delete(url).status_code == 204
    assert not SamlConfig.objects.exists()
    assert AuditLogEntry.objects.filter(action="sso.delete").exists()


def test_configure_sso_from_metadata_url(api, org, owner, idp_keys, monkeypatch):
    fetched = []

    def fake_get(url):
        fetched.append(url)
        return idp_metadata(idp_keys[1]).encode()

    monkeypatch.setattr(saml, "_http_get", fake_get)
    monkeypatch.setattr(saml, "_check_public_host", lambda host: None)
    payload = {"enabled": True, "idpMetadataUrl": "https://idp.example.com/metadata.xml"}
    response = api(owner).put(f"/api/orgs/{org.slug}/sso", payload, format="json")
    assert response.status_code == 200, response.content
    assert fetched == ["https://idp.example.com/metadata.xml"]
    config = SamlConfig.objects.get()
    assert config.idp_entity_id == IDP_ENTITY and "BEGIN CERTIFICATE" in config.idp_x509_cert
    assert config.idp_metadata_xml.startswith("<?xml")


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"enabled": True}, "Para activar SSO"),
        ({"idpMetadataXml": "<nope/>"}, "metadatos"),
        ({"idpMetadataUrl": "http://idp.example.com/m.xml"}, "https://"),
        ({"idpMetadataUrl": "https://127.0.0.1/m.xml"}, "interna"),
        ({"idpCertificate": "not a certificate"}, "certificado"),
        ({"idpSsoUrl": "http://idp.example.com/sso"}, "https://"),
    ],
)
def test_configure_sso_validation(api, org, owner, payload, message):
    response = api(owner).put(f"/api/orgs/{org.slug}/sso", payload, format="json")
    assert response.status_code == 400
    assert message in response.json()["detail"]


def test_configure_sso_manual_fields(api, org, owner, idp_keys):
    payload = {
        "enabled": True,
        "idpEntityId": IDP_ENTITY,
        "idpSsoUrl": IDP_SSO,
        "idpCertificate": idp_keys[1],
        "attributeEmail": "mail",
        "attributeName": "displayName",
        "defaultRole": "admin",
    }
    data = api(owner).put(f"/api/orgs/{org.slug}/sso", payload, format="json").json()
    assert data["sso"]["defaultRole"] == "admin" and data["sso"]["attributeEmail"] == "mail"
    bad = dict(payload, defaultRole="owner")
    assert api(owner).put(f"/api/orgs/{org.slug}/sso", bad, format="json").status_code == 400


def test_purge_expired_nonces(org):
    from django.utils import timezone

    SamlNonce.objects.create(kind="request", value="a", organization=org, expires_at=timezone.now() - timedelta(1))
    SamlNonce.objects.create(kind="request", value="b", organization=org, expires_at=timezone.now() + timedelta(1))
    assert saml.purge_expired_nonces() == 1
    assert list(SamlNonce.objects.values_list("value", flat=True)) == ["b"]
