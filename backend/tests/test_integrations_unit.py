"""Integrations: credential encryption, code-mapping path/URL building and Jira ADF conversion."""

import pytest
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError

from integrations import crypto
from integrations.clients import (
    ProviderError,
    normalize_jira_site,
    parse_github_reference,
    parse_jira_reference,
    text_to_adf,
)
from integrations.codemapping import github_blob_url, mapped_path, resolve_frame
from integrations.models import CodeMapping, Integration, Repository

# --- encryption -------------------------------------------------------------------------------


def test_encrypt_roundtrip_with_secret_key_derivation(settings):
    settings.WARDEN_ENCRYPTION_KEY = ""
    token = crypto.encrypt("ghp_supersecret")
    assert token and "ghp_supersecret" not in token
    assert crypto.decrypt(token) == "ghp_supersecret"
    assert crypto.encrypt("") == "" and crypto.decrypt("") == ""


@pytest.mark.parametrize("key", [Fernet.generate_key().decode(), "una frase larga cualquiera"])
def test_dedicated_key_fernet_or_passphrase(settings, key):
    settings.WARDEN_ENCRYPTION_KEY = key
    token = crypto.encrypt("jira-token")
    assert crypto.decrypt(token) == "jira-token"
    settings.WARDEN_ENCRYPTION_KEY = "otra clave"
    settings.WARDEN_ENCRYPTION_KEY_PREVIOUS = ""
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(token)


def test_values_from_secret_key_still_decrypt_after_setting_dedicated_key(settings):
    settings.WARDEN_ENCRYPTION_KEY = ""
    old = crypto.encrypt("legacy")
    settings.WARDEN_ENCRYPTION_KEY = "nueva-clave"
    assert crypto.decrypt(old) == "legacy"


@pytest.mark.django_db
def test_rotation_command(settings, org):
    settings.WARDEN_ENCRYPTION_KEY = "clave-1"
    integration = Integration(organization=org, provider="github", name="GitHub · pattern")
    integration.secret = "ghp_rotate"
    integration.new_webhook_secret()
    integration.save()
    stored = Integration.objects.get().secret_encrypted
    assert "ghp_rotate" not in stored

    settings.WARDEN_ENCRYPTION_KEY = "clave-2"
    settings.WARDEN_ENCRYPTION_KEY_PREVIOUS = "clave-1"
    call_command("warden_rotate_secrets")
    settings.WARDEN_ENCRYPTION_KEY_PREVIOUS = ""
    integration = Integration.objects.get()
    assert integration.secret_encrypted != stored
    assert integration.secret == "ghp_rotate"
    assert len(integration.webhook_secret) == 48

    settings.WARDEN_ENCRYPTION_KEY = "clave-3"
    with pytest.raises(CommandError):
        call_command("warden_rotate_secrets")


# --- code mappings ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stack_root", "source_root", "frame", "expected"),
    [
        ("apps/", "backend/apps/", {"filename": "apps/orders/views.py"}, "backend/apps/orders/views.py"),
        ("apps", "backend/apps", {"filename": "apps/orders/views.py"}, "backend/apps/orders/views.py"),
        ("apps", "backend/apps", {"filename": "appstore/views.py"}, None),
        ("/srv/app/", "", {"filename": "x.py", "abs_path": "/srv/app/svc/x.py"}, "svc/x.py"),
        (
            "webpack:///./src/",
            "frontend/src/",
            {"filename": "./src/pages/Home.tsx", "abs_path": "webpack:///./src/pages/Home.tsx"},
            "frontend/src/pages/Home.tsx",
        ),
        ("webpack:///", "web", {"abs_path": "webpack:///./src/a.ts"}, "web/src/a.ts"),
        ("app:///", "mobile", {"abs_path": "app:///index.bundle"}, "mobile/index.bundle"),
        ("", "service", {"filename": "src/main.py"}, "service/src/main.py"),
        ("", "", {"filename": "./src/main.py"}, "src/main.py"),
        ("", "", {"abs_path": "https://cdn.example.com/app.js"}, None),
        (
            "https://cdn.example.com/static/",
            "web/public/static",
            {"abs_path": "https://cdn.example.com/static/js/app.js?v=3#x"},
            "web/public/static/js/app.js",
        ),
        ("C:/build/", "src", {"abs_path": "C:\\build\\pkg\\mod.py"}, "src/pkg/mod.py"),
        ("apps/", "", {"filename": "apps/../../etc/passwd"}, None),
        ("apps/", "lib", {"filename": "apps/../x.py"}, "x.py"),
        ("", "", {"filename": "<anonymous>"}, None),
        ("", "", {"filename": "[native code]"}, None),
        ("apps/", "backend", {"filename": "apps/"}, None),
        ("apps/", "backend", {}, None),
    ],
)
def test_mapped_path(stack_root, source_root, frame, expected):
    assert mapped_path(stack_root, source_root, frame) == expected


def test_github_blob_url_quoting_and_anchor():
    assert (
        github_blob_url("pattern/shop", "release/2.0", "src/my file#1.py", 42)
        == "https://github.com/pattern/shop/blob/release/2.0/src/my%20file%231.py#L42"
    )
    assert github_blob_url("pattern/shop", "main", "a.py", None).endswith("/blob/main/a.py")
    assert github_blob_url("pattern/shop", "main", "a.py", 0).endswith("/a.py")


@pytest.mark.django_db
def test_resolve_frame_prefers_longest_stack_root(org, project):
    integration = Integration.objects.create(organization=org, provider="github", name="gh")
    repo_a = Repository.objects.create(organization=org, integration=integration, full_name="pattern/a", url="u")
    repo_b = Repository.objects.create(organization=org, integration=integration, full_name="pattern/b", url="u")
    generic = CodeMapping.objects.create(project=project, repository=repo_a, stack_root="", branch="main")
    specific = CodeMapping.objects.create(
        project=project, repository=repo_b, stack_root="apps/billing/", source_root="billing", branch="dev"
    )
    from integrations.codemapping import ordered_mappings

    mappings = ordered_mappings(project)
    assert mappings == [specific, generic]
    link = resolve_frame(mappings, {"filename": "apps/billing/tasks.py", "lineno": 7, "in_app": True})
    assert link["url"] == "https://github.com/pattern/b/blob/dev/billing/tasks.py#L7"
    assert link["mappingId"] == specific.pk
    assert resolve_frame(mappings, {"filename": "apps/core.py"})["repository"] == "pattern/a"
    assert resolve_frame(mappings, {"filename": "apps/core.py", "in_app": False}) is None


# --- references / Jira -----------------------------------------------------------------------


def test_parse_references():
    assert parse_github_reference("pattern/shop#12") == ("pattern/shop", 12)
    assert parse_github_reference("https://github.com/pattern/shop/issues/7") == ("pattern/shop", 7)
    assert parse_github_reference("#3", "pattern/shop") == ("pattern/shop", 3)
    with pytest.raises(ProviderError):
        parse_github_reference("shop#12")
    with pytest.raises(ProviderError):
        parse_github_reference("https://evil.com/pattern/shop/issues/1")
    assert parse_jira_reference("ops-12") == "OPS-12"
    assert parse_jira_reference("https://pattern.atlassian.net/browse/OPS-9?focused=1") == "OPS-9"
    with pytest.raises(ProviderError):
        parse_jira_reference("OPS")


def test_normalize_jira_site():
    assert normalize_jira_site("pattern.atlassian.net") == "https://pattern.atlassian.net"
    assert normalize_jira_site("https://Pattern.atlassian.net/jira/software") == "https://pattern.atlassian.net"
    for bad in ("http://pattern.atlassian.net", "https://evil.example.com", "https://u:p@pattern.atlassian.net", ""):
        with pytest.raises(ProviderError):
            normalize_jira_site(bad)
    assert normalize_jira_site("https://jira.internal.example", allow_any_host=True) == "https://jira.internal.example"


def test_text_to_adf():
    doc = text_to_adf("Hola [BACK-1](https://w.example/x)\nlínea 2\n\n```\nframe a\nframe b\n```\nVer https://x.io/a")
    assert doc["type"] == "doc" and doc["version"] == 1
    first, code, last = doc["content"]
    assert first["type"] == "paragraph"
    assert first["content"][1] == {
        "type": "text",
        "text": "BACK-1",
        "marks": [{"type": "link", "attrs": {"href": "https://w.example/x"}}],
    }
    assert {"type": "hardBreak"} in first["content"]
    assert code == {"type": "codeBlock", "content": [{"type": "text", "text": "frame a\nframe b"}]}
    assert last["content"][1]["marks"][0]["attrs"]["href"] == "https://x.io/a"
    assert text_to_adf("")["content"] == [{"type": "paragraph", "content": []}]
