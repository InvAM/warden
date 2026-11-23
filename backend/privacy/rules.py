"""Built-in personal-data detectors, custom-rule validation and the compiled per-project rule set.

Built-in detectors use the stdlib `re` (written to match in linear time). Custom patterns run on the `regex`
package with a timeout (the scrubber passes the remaining time budget of the payload), so a pathological custom
pattern can never hang ingestion: it times out and the payload is dropped.
"""

import ipaddress
import re
import secrets
from dataclasses import dataclass, field

import regex

# Replacement texts (Spanish, short and recognisable in the UI).
FILTERED = "[filtrado]"
REPLACEMENTS = {
    "email": "[email]",
    "card": "[tarjeta]",
    "phone": "[telefono]",
    "ruc": "[ruc]",
    "dni": "[dni]",
    "ip": "[ip]",
}

# Rule ids used by the counters (custom rules are `custom:<id>`).
RULE_LABELS = {
    "email": "Correos electrónicos",
    "card": "Tarjetas de pago",
    "phone": "Teléfonos (Perú)",
    "ruc": "RUC",
    "dni": "DNI",
    "ip": "Direcciones IP",
    "user": "Datos del usuario",
    "denylist": "Claves bloqueadas",
}

MAX_CUSTOM_RULES = 20
MAX_PATTERN_LENGTH = 500
MAX_RULE_NAME = 64
MAX_REPLACEMENT = 64
MAX_DENYLIST = 100
MAX_DENYLIST_KEY = 100
# Time allowed to the ReDoS probe of each custom pattern when it is saved.
PROBE_TIMEOUT = 0.05

_A = r"(?<![A-Za-z0-9])"  # not glued to a preceding letter/digit (ids, hashes)
_Z = r"(?![A-Za-z0-9])"

_EMAIL = (
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+(?:@|%40)"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,24}"
    r"(?![A-Za-z0-9-])"
)
# 13-19 digits: contiguous, or grouped 4-4-4-x / 4-6-5 with spaces or dashes. Luhn-checked in the callback.
_CARD = (
    _A + r"(?:[0-9]{13,19}"
    r"|[0-9]{4}[ -][0-9]{4}[ -][0-9]{4}[ -][0-9]{1,4}(?:[ -][0-9]{1,3})?"
    r"|[0-9]{4}[ -][0-9]{6}[ -][0-9]{4,5})" + _Z
)
_RUC = _A + r"(?:10|15|17|20)[0-9]{9}" + _Z
# Mobile 9xx xxx xxx with optional +51/0051/51 prefix, or any +51 number (landlines: area code + 6-7 digits).
_PHONE = (
    _A
    + r"(?:(?:\+|00)?51[ .-]?)?9[0-9]{2}[ .-]?[0-9]{3}[ .-]?[0-9]{3}"
    + _Z
    + r"|(?<![A-Za-z0-9+])\+51[ .-]?\(?0?[1-8][0-9]?\)?[ .-]?[0-9]{3}[ .-]?[0-9]{3,4}"
    + _Z
)
_DNI = _A + r"[0-9]{8}" + _Z
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_IPV4 = r"(?<![A-Za-z0-9.])" + rf"(?:{_OCTET}\.){{3}}{_OCTET}" + r"(?![A-Za-z0-9]|\.[0-9])"
# Candidates only; validated with `ipaddress` in the callback ("12:30:45" is not an address).
_IPV6 = r"(?<![A-Za-z0-9:])(?=[0-9A-Fa-f:]*[0-9])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![A-Za-z0-9:])"


def luhn_ok(digits: str) -> bool:
    if not 13 <= len(digits) <= 19 or not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = ord(ch) - 48
        if i % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _valid_ipv6(text: str) -> bool:
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return False
    return len(text) >= 3


def builtin_pattern(emails=True, cards=True, phones=True, ruc=True, dni=False, ips=True):
    """One alternation with a named group per enabled rule (single pass per string)."""
    parts = []
    if emails:
        parts.append(f"(?P<email>{_EMAIL})")
    if cards:
        parts.append(f"(?P<card>{_CARD})")
    if ruc:
        parts.append(f"(?P<ruc>{_RUC})")
    if phones:
        parts.append(f"(?P<phone>{_PHONE})")
    if dni:
        parts.append(f"(?P<dni>{_DNI})")
    if ips:
        parts.append(f"(?P<ip>{_IPV4})")
        parts.append(f"(?P<ip6>{_IPV6})")
    if not parts:
        return None
    # Stdlib `re` (4x faster than `regex` here): every unbounded quantifier starts right after a fixed-width
    # lookbehind, so matching is linear in the text length and needs no timeout.
    return re.compile("|".join(parts))


def builtin_replacement(match) -> tuple[str, str] | None:
    """(rule id, replacement) for a match of `builtin_pattern`, or None when the validator rejects it."""
    rule = match.lastgroup
    text = match.group()
    if rule == "card":
        if not luhn_ok("".join(ch for ch in text if ch.isdigit())):
            return None
    elif rule == "ip6":
        if not _valid_ipv6(text):
            return None
        rule = "ip"
    return rule, REPLACEMENTS[rule]


# --- custom rules -----------------------------------------------------------------------------


class RuleError(ValueError):
    pass


_PROBES = [
    "a" * 3000 + "!",
    "1" * 3000 + "x",
    "aaaa@" * 600 + "!",
    " " * 3000 + "x",
    "ab" * 1500 + "\n",
]


def compile_custom(pattern: str, probe: bool = True):
    """Compile a custom pattern, rejecting invalid, empty-matching or catastrophic-backtracking ones.

    `probe=False` (ingestion, the pattern was validated when saved) skips the timing probes, which could fail
    spuriously under CPU load; the per-payload timeout still applies."""
    if not isinstance(pattern, str) or not pattern.strip():
        raise RuleError("El patrón no puede estar vacío.")
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise RuleError(f"El patrón admite hasta {MAX_PATTERN_LENGTH} caracteres.")
    try:
        compiled = regex.compile(pattern)
    except (regex.error, ValueError, OverflowError, RecursionError) as exc:
        raise RuleError(f"Expresión regular inválida: {str(exc)[:120]}") from None
    if not probe:
        return compiled
    try:
        if compiled.search("", timeout=PROBE_TIMEOUT) is not None:
            raise RuleError("El patrón no puede coincidir con un texto vacío.")
        for sample in _PROBES:
            compiled.search(sample, timeout=PROBE_TIMEOUT)
    except TimeoutError:
        raise RuleError("El patrón es demasiado costoso (posible backtracking catastrófico).") from None
    return compiled


def new_rule_id() -> str:
    return secrets.token_hex(4)


def validate_custom_rules(rules) -> list[dict]:
    """Normalize the custom rules of a settings payload. Raises RuleError with a Spanish message."""
    if not isinstance(rules, list):
        raise RuleError("`customRules` debe ser una lista.")
    if len(rules) > MAX_CUSTOM_RULES:
        raise RuleError(f"Puedes definir hasta {MAX_CUSTOM_RULES} reglas personalizadas.")
    out, seen = [], set()
    for index, rule in enumerate(rules, start=1):
        if not isinstance(rule, dict):
            raise RuleError(f"Regla {index}: formato inválido.")
        name = str(rule.get("name") or "").strip()
        if not name:
            raise RuleError(f"Regla {index}: el nombre es obligatorio.")
        if len(name) > MAX_RULE_NAME:
            raise RuleError(f"Regla «{name[:30]}»: el nombre admite hasta {MAX_RULE_NAME} caracteres.")
        pattern = rule.get("pattern")
        try:
            compile_custom(pattern)
        except RuleError as exc:
            raise RuleError(f"Regla «{name}»: {exc}") from None
        replacement = rule.get("replacement")
        replacement = FILTERED if replacement in (None, "") else str(replacement)
        if len(replacement) > MAX_REPLACEMENT:
            raise RuleError(f"Regla «{name}»: el reemplazo admite hasta {MAX_REPLACEMENT} caracteres.")
        rule_id = str(rule.get("id") or "").strip()
        if not regex.fullmatch(r"[0-9a-f]{8}", rule_id) or rule_id in seen:
            rule_id = new_rule_id()
        seen.add(rule_id)
        out.append(
            {
                "id": rule_id,
                "name": name,
                "pattern": pattern,
                "replacement": replacement,
                "enabled": bool(rule.get("enabled", True)),
            }
        )
    return out


def validate_denylist(keys) -> list[str]:
    if not isinstance(keys, list):
        raise RuleError("`denylist` debe ser una lista.")
    out = []
    for key in keys:
        if not isinstance(key, str):
            raise RuleError("Cada clave bloqueada debe ser texto.")
        key = key.strip()
        if not key:
            continue
        if len(key) > MAX_DENYLIST_KEY:
            raise RuleError(f"Cada clave bloqueada admite hasta {MAX_DENYLIST_KEY} caracteres.")
        if key.lower() not in {k.lower() for k in out}:
            out.append(key)
    if len(out) > MAX_DENYLIST:
        raise RuleError(f"Puedes bloquear hasta {MAX_DENYLIST} claves.")
    return out


# --- compiled rule set ------------------------------------------------------------------------


@dataclass
class CustomRule:
    id: str
    name: str
    compiled: object
    replacement: str


@dataclass
class RuleSet:
    builtin: object | None  # compiled alternation, or None
    custom: list[CustomRule] = field(default_factory=list)
    denylist: frozenset[str] = frozenset()
    # Quoted key followed by ":" inside text that is not valid JSON (repr of a dict, truncated JSON...).
    denylist_text: object | None = None
    drop_ip: bool = True
    drop_user_fields: bool = True

    @property
    def active(self) -> bool:
        return bool(self.builtin or self.custom or self.denylist or self.drop_ip or self.drop_user_fields)


def compile_ruleset(settings, probe: bool = False) -> RuleSet:
    """Compile a PrivacySettings (saved or default instance). Invalid stored custom rules raise RuleError."""
    builtin = builtin_pattern(
        emails=settings.scrub_emails,
        cards=settings.scrub_cards,
        phones=settings.scrub_phones,
        ruc=settings.scrub_ruc,
        dni=settings.scrub_dni,
        ips=settings.scrub_ip_addresses,
    )
    custom = [
        CustomRule(
            str(rule.get("id") or ""),
            str(rule.get("name") or ""),
            compile_custom(rule.get("pattern"), probe=probe),
            str(rule.get("replacement") or FILTERED),
        )
        for rule in settings.custom_rules or []
        if isinstance(rule, dict) and rule.get("enabled", True)
    ]
    denylist = frozenset()
    denylist_text = None
    if settings.scrub_denylist:
        keys = [k.strip() for k in settings.denylist or [] if isinstance(k, str) and k.strip()]
        denylist = frozenset(k.lower() for k in keys)
        if keys:
            alternation = "|".join(regex.escape(k) for k in sorted(set(keys), key=len, reverse=True))
            denylist_text = regex.compile(rf"""(?i)(['"])(?:{alternation})\1\s*:\s*""")
    return RuleSet(
        builtin=builtin,
        custom=custom,
        denylist=denylist,
        denylist_text=denylist_text,
        drop_ip=settings.scrub_ip_addresses,
        drop_user_fields=settings.scrub_user_fields,
    )
