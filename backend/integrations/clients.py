"""Thin HTTP clients for GitHub and Jira Cloud (all calls through `requests`, always with timeouts).

Errors are raised as `ProviderError` with a Spanish message that the API returns as `detail`.
"""

import base64
import logging
import re
from urllib.parse import quote, urlsplit

import requests

logger = logging.getLogger("warden.integrations")

TIMEOUT = (5, 15)  # connect, read (seconds)
USER_AGENT = "Warden/1.0 (+https://pattern.pe)"


class ProviderError(Exception):
    """A failed call to GitHub / Jira. `status` is the upstream HTTP status (0 = network error)."""

    def __init__(self, detail: str, status: int = 0):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def _message(response: requests.Response) -> str:
    """Best-effort error text from a GitHub (`message`, `errors[]`) or Jira (`errorMessages`, `errors{}`) body."""
    try:
        data = response.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    parts = [str(data["message"])] if isinstance(data.get("message"), str) else []
    parts += [str(m) for m in data.get("errorMessages") or [] if m]
    errors = data.get("errors")
    if isinstance(errors, dict):
        parts += [f"{k}: {v}" for k, v in errors.items()]
    elif isinstance(errors, list):
        for err in errors:
            if isinstance(err, dict):
                parts.append(err.get("message") or " ".join(str(err.get(k, "")) for k in ("field", "code")).strip())
    return "; ".join(p for p in parts if p)


class _Client:
    service = ""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    def _request(self, method: str, url: str, **kwargs):
        try:
            response = self.session.request(method, url, timeout=TIMEOUT, allow_redirects=False, **kwargs)
        except requests.Timeout:
            raise ProviderError(f"{self.service} no respondió a tiempo. Intenta de nuevo.") from None
        except requests.RequestException as exc:
            logger.info("%s request failed: %s", self.service, exc)
            raise ProviderError(f"No se pudo conectar con {self.service}.") from None
        if response.status_code >= 400:
            raise self._error(response)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise ProviderError(f"{self.service} devolvió una respuesta inválida.", response.status_code) from None

    def _error(self, response: requests.Response) -> ProviderError:
        status = response.status_code
        upstream = _message(response)
        if status == 401:
            text = f"Las credenciales de {self.service} no son válidas o expiraron."
        elif status == 403:
            text = f"{self.service} rechazó la operación: el token no tiene permisos suficientes"
            if response.headers.get("X-RateLimit-Remaining") == "0":
                text = f"Se alcanzó el límite de uso de la API de {self.service}. Intenta más tarde"
            text += "."
        elif status == 404:
            text = f"No se encontró el recurso en {self.service} (o el token no tiene acceso)."
        elif status in (400, 422):
            text = f"{self.service} rechazó los datos enviados"
            text += f": {upstream[:300]}" if upstream else "."
        else:
            text = f"{self.service} respondió con un error ({status})."
        return ProviderError(text, status)


# --- GitHub ---------------------------------------------------------------------------------------

_REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")


def valid_repo_name(full_name: str) -> bool:
    return bool(_REPO_RE.match(full_name or "")) and ".." not in full_name


def repo_info(data: dict) -> dict:
    return {
        "fullName": data.get("full_name"),
        "externalId": str(data.get("id") or ""),
        "url": data.get("html_url") or f"https://github.com/{data.get('full_name')}",
        "defaultBranch": data.get("default_branch") or "main",
        "private": bool(data.get("private")),
        "description": data.get("description") or "",
    }


def github_issue_info(data: dict, repo: str) -> dict:
    return {
        "key": f"{repo}#{data.get('number')}",
        "externalId": str(data.get("number")),
        "repo": repo,
        "title": data.get("title") or "",
        "url": data.get("html_url") or f"https://github.com/{repo}/issues/{data.get('number')}",
        "status": data.get("state") or "",
        "closed": data.get("state") == "closed",
    }


class GitHubClient(_Client):
    """GitHub REST API v3. `token` is a (fine-grained or classic) personal access token or an App
    installation token: both are sent as a Bearer token, only the validation endpoint differs."""

    service = "GitHub"
    api_url = "https://api.github.com"

    def __init__(self, token: str, auth: str = "pat"):
        super().__init__()
        self.auth = auth
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        )

    def _repo_url(self, full_name: str, suffix: str = "") -> str:
        if not valid_repo_name(full_name):
            raise ProviderError("Nombre de repositorio inválido (usa owner/nombre).", 400)
        owner, name = full_name.split("/", 1)
        return f"{self.api_url}/repos/{quote(owner)}/{quote(name)}{suffix}"

    def validate(self) -> dict:
        """Check the token and return `{login, name, accountType}`."""
        if self.auth == "app":
            self._request("GET", f"{self.api_url}/installation/repositories", params={"per_page": 1})
            return {"login": "GitHub App", "name": "GitHub App", "accountType": "app"}
        user = self._request("GET", f"{self.api_url}/user")
        return {"login": user.get("login"), "name": user.get("name") or user.get("login"), "accountType": "user"}

    def list_repos(self, max_pages: int = 5) -> list[dict]:
        repos: list[dict] = []
        for page in range(1, max_pages + 1):
            if self.auth == "app":
                data = self._request(
                    "GET", f"{self.api_url}/installation/repositories", params={"per_page": 100, "page": page}
                )
                batch = (data or {}).get("repositories") or []
            else:
                batch = (
                    self._request(
                        "GET",
                        f"{self.api_url}/user/repos",
                        params={"per_page": 100, "page": page, "sort": "pushed"},
                    )
                    or []
                )
            repos += [repo_info(r) for r in batch if isinstance(r, dict)]
            if len(batch) < 100:
                break
        return repos

    def get_repo(self, full_name: str) -> dict:
        return repo_info(self._request("GET", self._repo_url(full_name)))

    def list_labels(self, full_name: str) -> list[str]:
        data = self._request("GET", self._repo_url(full_name, "/labels"), params={"per_page": 100}) or []
        return [label.get("name") for label in data if isinstance(label, dict) and label.get("name")]

    def list_assignees(self, full_name: str) -> list[str]:
        data = self._request("GET", self._repo_url(full_name, "/assignees"), params={"per_page": 100}) or []
        return [user.get("login") for user in data if isinstance(user, dict) and user.get("login")]

    def create_issue(self, full_name: str, title: str, body: str, labels=(), assignees=()) -> dict:
        payload: dict = {"title": title, "body": body}
        if labels:
            payload["labels"] = list(labels)
        if assignees:
            payload["assignees"] = list(assignees)
        data = self._request("POST", self._repo_url(full_name, "/issues"), json=payload)
        return github_issue_info(data, full_name)

    def get_file(self, full_name: str, path: str, ref: str, max_bytes: int = 1_000_000) -> str | None:
        """Text of a file of the repository at `ref`, or None when it is a folder, binary or too large."""
        data = self._request(
            "GET", self._repo_url(full_name, f"/contents/{quote(path.lstrip('/'), safe='/')}"), params={"ref": ref}
        )
        if not isinstance(data, dict) or data.get("type") != "file" or data.get("encoding") != "base64":
            return None
        if int(data.get("size") or 0) > max_bytes:
            return None
        try:
            return base64.b64decode(data.get("content") or "").decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None

    def get_issue(self, full_name: str, number: int | str) -> dict:
        data = self._request("GET", self._repo_url(full_name, f"/issues/{int(number)}"))
        if "pull_request" in data:
            raise ProviderError("Ese número corresponde a un pull request, no a un issue.", 400)
        return github_issue_info(data, full_name)


_GITHUB_REF_RE = re.compile(
    r"^(?:https?://github\.com/)?(?P<repo>[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})(?:#|/issues/)(?P<number>\d{1,9})/?$"
)


def parse_github_reference(reference: str, default_repo: str | None = None) -> tuple[str, int]:
    """`owner/repo#12`, `https://github.com/owner/repo/issues/12`, or `#12` / `12` with a default repo."""
    reference = (reference or "").strip()
    match = _GITHUB_REF_RE.match(reference)
    if match:
        return match.group("repo"), int(match.group("number"))
    bare = reference.lstrip("#")
    if default_repo and bare.isdigit() and len(bare) <= 9:
        return default_repo, int(bare)
    raise ProviderError("Referencia inválida: usa owner/repo#123 o la URL del issue.", 400)


# --- Jira Cloud -----------------------------------------------------------------------------------

_JIRA_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,49}-\d{1,9}$")


def normalize_jira_site(site_url: str, allow_any_host: bool = False) -> str:
    """Validate a Jira Cloud site URL and return `https://<host>` (no path)."""
    value = (site_url or "").strip()
    if "://" not in value:
        value = f"https://{value}"
    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise ProviderError("La URL del sitio de Jira debe ser https://<tu-sitio>.atlassian.net.", 400)
    if not allow_any_host and not (host.endswith(".atlassian.net") or host.endswith(".jira.com")):
        raise ProviderError("Sólo se admite Jira Cloud (https://<tu-sitio>.atlassian.net).", 400)
    port = f":{parts.port}" if parts.port else ""
    return f"https://{host}{port}"


def parse_jira_reference(reference: str) -> str:
    """`PROJ-12` or `https://site.atlassian.net/browse/PROJ-12` -> `PROJ-12`."""
    reference = (reference or "").strip()
    if "/browse/" in reference:
        reference = reference.split("/browse/", 1)[1].split("?", 1)[0].strip("/")
    reference = reference.upper()
    if not _JIRA_KEY_RE.match(reference):
        raise ProviderError("Referencia inválida: usa la clave del issue (PROJ-123) o su URL.", 400)
    return reference


def text_to_adf(text: str) -> dict:
    """Plain text / light Markdown to an Atlassian Document Format document.

    Fenced code blocks (```) become codeBlock nodes, blank lines split paragraphs, single newlines become
    hard breaks and bare http(s) URLs become links."""
    content: list[dict] = []
    lines = (text or "").replace("\r\n", "\n").split("\n")
    paragraph: list[str] = []

    def flush_paragraph():
        if not paragraph:
            return
        nodes: list[dict] = []
        for i, line in enumerate(paragraph):
            if i:
                nodes.append({"type": "hardBreak"})
            nodes += _inline(line)
        if nodes:
            content.append({"type": "paragraph", "content": nodes})
        paragraph.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            flush_paragraph()
            language = line.strip()[3:].strip()
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            node: dict = {"type": "codeBlock", "content": [{"type": "text", "text": "\n".join(code) or " "}]}
            if language:
                node["attrs"] = {"language": language}
            content.append(node)
        elif not line.strip():
            flush_paragraph()
        else:
            paragraph.append(line)
        i += 1
    flush_paragraph()
    return {"type": "doc", "version": 1, "content": content or [{"type": "paragraph", "content": []}]}


_URL_RE = re.compile(r"https?://[^\s<>()\[\]]+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")


def _inline(line: str) -> list[dict]:
    nodes: list[dict] = []
    pos = 0
    pattern = re.compile(f"{_MD_LINK_RE.pattern}|{_URL_RE.pattern}")
    for match in pattern.finditer(line):
        if match.start() > pos:
            nodes.append({"type": "text", "text": line[pos : match.start()]})
        label, href = (match.group(1), match.group(2)) if match.group(1) else (match.group(0), match.group(0))
        nodes.append({"type": "text", "text": label, "marks": [{"type": "link", "attrs": {"href": href}}]})
        pos = match.end()
    if pos < len(line):
        nodes.append({"type": "text", "text": line[pos:]})
    return nodes


def jira_issue_info(data: dict, site: str) -> dict:
    fields = data.get("fields") or {}
    status = fields.get("status") or {}
    category = (status.get("statusCategory") or {}).get("key") or ""
    key = data.get("key") or ""
    return {
        "key": key,
        "externalId": str(data.get("id") or ""),
        "repo": "",
        "title": fields.get("summary") or "",
        "url": f"{site}/browse/{key}",
        "status": status.get("name") or "",
        "closed": category == "done",
    }


class JiraClient(_Client):
    service = "Jira"

    def __init__(self, site_url: str, email: str, api_token: str):
        super().__init__()
        self.site = site_url.rstrip("/")
        self.session.auth = (email, api_token)
        self.session.headers["Accept"] = "application/json"

    def _url(self, path: str) -> str:
        return f"{self.site}/rest/api/3{path}"

    def validate(self) -> dict:
        me = self._request("GET", self._url("/myself"))
        return {"accountId": me.get("accountId"), "name": me.get("displayName") or me.get("emailAddress") or ""}

    def list_projects(self) -> list[dict]:
        data = self._request("GET", self._url("/project/search"), params={"maxResults": 100, "orderBy": "name"})
        return [
            {"id": str(p.get("id")), "key": p.get("key"), "name": p.get("name")}
            for p in (data or {}).get("values") or []
            if isinstance(p, dict)
        ]

    def list_issue_types(self, project_key: str) -> list[dict]:
        if not re.match(r"^[A-Z][A-Z0-9_]{0,49}$", project_key or ""):
            raise ProviderError("Clave de proyecto de Jira inválida.", 400)
        data = self._request("GET", self._url(f"/project/{project_key}"))
        return [
            {"id": str(t.get("id")), "name": t.get("name"), "subtask": bool(t.get("subtask"))}
            for t in (data or {}).get("issueTypes") or []
            if isinstance(t, dict)
        ]

    def create_issue(self, project_key: str, issue_type_id: str, summary: str, description: str, labels=()) -> dict:
        fields: dict = {
            "project": {"key": project_key},
            "issuetype": {"id": str(issue_type_id)},
            "summary": summary[:255],
            "description": text_to_adf(description),
        }
        if labels:
            fields["labels"] = [re.sub(r"\s+", "-", label) for label in labels]
        created = self._request("POST", self._url("/issue"), json={"fields": fields})
        return self.get_issue(created.get("key"))

    def get_issue(self, key: str) -> dict:
        key = parse_jira_reference(key)
        data = self._request("GET", self._url(f"/issue/{key}"), params={"fields": "summary,status"})
        return jira_issue_info(data, self.site)
