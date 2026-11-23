"""Privacy feature: unit tests of the scrubber rules (no database)."""

import json
import time

import pytest

from privacy.models import DEFAULT_DENYLIST, PrivacySettings
from privacy.rules import RuleError, compile_custom, compile_ruleset, luhn_ok, validate_custom_rules, validate_denylist
from privacy.scrubber import Scrubber, ScrubTimeout


def scrub_text(text, **settings):
    scrubber = Scrubber(compile_ruleset(PrivacySettings(**settings)))
    return scrubber.text(text), dict(scrubber.counts)


def scrub(payload, **settings):
    scrubber = Scrubber(compile_ruleset(PrivacySettings(**settings)))
    return scrubber.payload(payload), dict(scrubber.counts)


# --- built-in rules ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["ana.perez@gmail.com", "ANA+tienda@pattern.pe", "x_y-z@sub.dominio.com.pe", "mail=ana%40pattern.pe"],
)
def test_emails(text):
    result, counts = scrub_text(f"cliente {text} pidió")
    assert "@" not in result and "%40" not in result
    assert "[email]" in result
    assert counts == {"email": 1}


def test_email_rule_can_be_disabled():
    assert scrub_text("ana@pattern.pe", scrub_emails=False)[0] == "ana@pattern.pe"


@pytest.mark.parametrize("digits", ["4111111111111111", "5500005555555559", "378282246310005", "6011111111111117"])
def test_luhn_valid(digits):
    assert luhn_ok(digits)


@pytest.mark.parametrize("digits", ["4111111111111112", "1234567890123", "12345678901234567890", "abc", "4111"])
def test_luhn_invalid(digits):
    assert not luhn_ok(digits)


@pytest.mark.parametrize(
    "card", ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111", "3782 822463 10005", "3782-822463-10005"]
)
def test_cards_are_luhn_validated(card):
    result, counts = scrub_text(f"pago con {card} ok")
    assert result == "pago con [tarjeta] ok"
    assert counts == {"card": 1}


@pytest.mark.parametrize("text", ["pedido 4111111111111112", "id 1234567890123", "ts 1760918400123"])
def test_non_luhn_numbers_are_kept(text):
    result, counts = scrub_text(text)
    assert result == text
    assert "card" not in counts


@pytest.mark.parametrize(
    "phone",
    ["+51 987 654 321", "+51987654321", "51987654321", "987654321", "987-654-321", "987 654 321", "+51 1 234 5678"],
)
def test_peruvian_phones(phone):
    result, counts = scrub_text(f"llamar al {phone}.")
    assert result == "llamar al [telefono]."
    assert counts == {"phone": 1}


@pytest.mark.parametrize("text", ["pedido 887654321", "hash a987654321b", "build 98765432"])
def test_phone_lookalikes_are_kept(text):
    assert scrub_text(text)[0] == text


@pytest.mark.parametrize("ruc", ["10123456789", "15123456789", "17123456789", "20123456789"])
def test_ruc(ruc):
    result, counts = scrub_text(f"RUC {ruc}")
    assert result == "RUC [ruc]"
    assert counts == {"ruc": 1}


def test_ruc_needs_valid_prefix():
    assert scrub_text("cuenta 30123456789")[0] == "cuenta 30123456789"


def test_dni_is_off_by_default_and_opt_in():
    assert scrub_text("DNI 12345678, fecha 20261019")[0] == "DNI 12345678, fecha 20261019"
    result, counts = scrub_text("DNI 12345678", scrub_dni=True)
    assert result == "DNI [dni]"
    assert counts == {"dni": 1}


@pytest.mark.parametrize("ip", ["192.168.1.10", "8.8.8.8", "2001:db8::1", "fe80::1ff:fe23:4567:890a"])
def test_ip_addresses(ip):
    result, counts = scrub_text(f"desde {ip} hoy")
    assert result == "desde [ip] hoy"
    assert counts == {"ip": 1}


@pytest.mark.parametrize("text", ["a las 12:30:45", "versión 1.2.3", "std::vector", "999.1.1.1"])
def test_ip_lookalikes_are_kept(text):
    assert scrub_text(text)[0] == text


# --- payload walk -----------------------------------------------------------------------------


def llm_event():
    return {
        "event_id": "a" * 32,
        "timestamp": 1760918400.5,
        "platform": "python",
        "release": "tienda@1.2.3.4",
        "environment": "production",
        "fingerprint": ["{{ default }}", "ana@pattern.pe"],
        "sdk": {"name": "sentry.python", "version": "2.72.0"},
        "message": "fallo para ana@pattern.pe",
        "logentry": {"message": "fallo para %s", "params": ["ana@pattern.pe"]},
        "exception": {
            "values": [
                {
                    "type": "ValueError",
                    "module": "app.errors",
                    "value": "cliente 987654321 sin saldo",
                    "stacktrace": {
                        "frames": [
                            {
                                "filename": "app/ana@pattern.pe/views.py",
                                "abs_path": "/srv/app/views.py",
                                "module": "app.views",
                                "function": "checkout",
                                "lineno": 987654321,
                                "context_line": "charge('4111 1111 1111 1111')",
                                "pre_context": ["# llamar al 987654321"],
                                "vars": {"email": "ana@pattern.pe", "telefono": 987654321, "ok": True},
                            }
                        ]
                    },
                }
            ]
        },
        "breadcrumbs": {"values": [{"timestamp": 1760918400, "category": "http", "message": "POST ana@pattern.pe"}]},
        "extra": {"agent": {"config": {"Messages": [{"role": "user", "content": "hola"}]}, "store": "t1"}},
        "contexts": {
            "trace": {"trace_id": "4" * 32, "span_id": "1" * 16},
            "gen_ai": {"gen_ai.prompt": "datos del cliente", "gen_ai.response.text": "respuesta"},
            "device": {"memory_size": 17179869184},
        },
        "tags": {"store": "t1", "cliente": "ana@pattern.pe"},
        "request": {
            "url": "https://api.tienda.pe/chat?prompt=hola&store=t1",
            "query_string": [["input", "hola"], ["store", "t1"]],
            "headers": {"X-Forwarded-For": "200.48.1.2", "User-Agent": "python"},
            "data": {"messages": [{"role": "user", "content": "mi correo es ana@pattern.pe"}]},
            "env": {"REMOTE_ADDR": "200.48.1.2", "SERVER_NAME": "api"},
        },
        "user": {"id": "store-1", "email": "ana@pattern.pe", "username": "ana", "ip_address": "200.48.1.2"},
    }


def test_walk_scrubs_every_area_and_keeps_grouping_fields():
    event, counts = scrub(llm_event())
    # Everything but the protected grouping fields (fingerprint, frame filename) is clean.
    dumped = json.dumps({k: v for k, v in event.items() if k != "fingerprint"}, ensure_ascii=False)
    for secret in ('ana@pattern.pe"', "987654321 ", "4111 1111", "200.48.1.2", "hola", "datos del cliente"):
        assert secret not in dumped.replace("app/ana@pattern.pe/views.py", "")

    # Grouping and routing fields are untouched.
    assert event["event_id"] == "a" * 32
    assert event["timestamp"] == 1760918400.5
    assert event["release"] == "tienda@1.2.3.4"
    assert event["fingerprint"] == ["{{ default }}", "ana@pattern.pe"]
    assert event["sdk"] == {"name": "sentry.python", "version": "2.72.0"}
    exc = event["exception"]["values"][0]
    assert (exc["type"], exc["module"]) == ("ValueError", "app.errors")
    frame = exc["stacktrace"]["frames"][0]
    assert frame["filename"] == "app/ana@pattern.pe/views.py"
    assert (frame["abs_path"], frame["module"], frame["function"], frame["lineno"]) == (
        "/srv/app/views.py",
        "app.views",
        "checkout",
        987654321,
    )
    assert event["contexts"]["trace"] == {"trace_id": "4" * 32, "span_id": "1" * 16}
    assert event["contexts"]["device"]["memory_size"] == 17179869184

    # Scrubbed areas.
    assert event["message"] == "fallo para [email]"
    assert event["logentry"]["params"] == ["[email]"]
    assert exc["value"] == "cliente [telefono] sin saldo"
    assert frame["context_line"] == "charge('[tarjeta]')"
    assert frame["pre_context"] == ["# llamar al [telefono]"]
    assert frame["vars"] == {"email": "[email]", "telefono": "[telefono]", "ok": True}
    assert event["breadcrumbs"]["values"][0]["message"] == "POST [email]"
    assert event["breadcrumbs"]["values"][0]["category"] == "http"
    assert event["extra"]["agent"]["config"]["Messages"] == "[filtrado]"
    assert event["extra"]["agent"]["store"] == "t1"
    assert event["contexts"]["gen_ai"] == {"gen_ai.prompt": "[filtrado]", "gen_ai.response.text": "[filtrado]"}
    assert event["tags"] == {"store": "t1", "cliente": "[email]"}
    assert event["request"]["url"] == "https://api.tienda.pe/chat?prompt=[filtrado]&store=t1"
    assert event["request"]["query_string"] == [["input", "[filtrado]"], ["store", "t1"]]
    assert event["request"]["headers"]["X-Forwarded-For"] == "[ip]"
    assert event["request"]["data"] == {"messages": "[filtrado]"}
    assert event["request"]["env"] == {"SERVER_NAME": "api"}
    assert event["user"] == {"id": "store-1"}

    assert counts["denylist"] == 6
    assert counts["user"] == 2
    assert counts["ip"] == 3
    assert counts["email"] >= 4


def test_denylist_matches_nested_keys_case_insensitively_and_in_json_strings():
    payload = {
        "extra": {
            "level1": [{"deep": {"PROMPT": "x", "Completion": {"text": "y"}, "keep": "z"}}],
            "serialized": json.dumps({"input": "secreto", "n": 1}),
            "python_repr": "{'messages': [{'role': 'user', 'content': 'secreto'}], 'x': 1}",
        },
        "tags": [["output", "secreto"], ["store", "t1"]],
    }
    result, counts = scrub(payload)
    deep = result["extra"]["level1"][0]["deep"]
    assert deep == {"PROMPT": "[filtrado]", "Completion": "[filtrado]", "keep": "z"}
    assert json.loads(result["extra"]["serialized"]) == {"input": "[filtrado]", "n": 1}
    assert result["extra"]["python_repr"] == "{'messages': [filtrado]"
    assert result["tags"] == [["output", "[filtrado]"], ["store", "t1"]]
    assert counts["denylist"] == 5


def test_denylist_is_editable_and_can_be_disabled():
    payload = {"extra": {"prompt": "x", "secret_note": "y"}}
    result, _ = scrub(json.loads(json.dumps(payload)), denylist=["secret_note"])
    assert result["extra"] == {"prompt": "x", "secret_note": "[filtrado]"}
    result, _ = scrub(json.loads(json.dumps(payload)), scrub_denylist=False)
    assert result["extra"] == payload["extra"]


def test_ip_rule_drops_ip_fields_only_when_enabled():
    event = {"user": {"id": "1", "ip_address": "{{auto}}"}, "request": {"env": {"REMOTE_ADDR": "10.0.0.1"}}}
    result, counts = scrub(json.loads(json.dumps(event)))
    assert result == {"user": {"id": "1"}, "request": {"env": {}}}
    assert counts == {"ip": 1}
    result, _ = scrub(json.loads(json.dumps(event)), scrub_ip_addresses=False)
    assert result["user"]["ip_address"] == "{{auto}}"
    assert result["request"]["env"]["REMOTE_ADDR"] == "10.0.0.1"


def test_span_payloads_keep_ids_and_scrub_descriptions_and_data():
    transaction = {
        "type": "transaction",
        "transaction": "/api/chat",
        "spans": [
            {
                "span_id": "1" * 16,
                "trace_id": "2" * 32,
                "op": "gen_ai.chat",
                "description": "SELECT * FROM users WHERE email = 'ana@pattern.pe'",
                "data": {"gen_ai.request.messages": "[...]", "db.rows": 987654321},
                "start_timestamp": 1760918400.1,
                "timestamp": 1760918400.2,
            }
        ],
    }
    result, counts = scrub(transaction)
    span = result["spans"][0]
    assert span["span_id"] == "1" * 16 and span["trace_id"] == "2" * 32 and span["op"] == "gen_ai.chat"
    assert span["description"] == "SELECT * FROM users WHERE email = '[email]'"
    assert span["data"] == {"gen_ai.request.messages": "[filtrado]", "db.rows": "[telefono]"}
    assert span["start_timestamp"] == 1760918400.1


def test_numbers_outside_user_areas_are_kept():
    payload = {"contexts": {"app": {"app_memory": 987654321}}, "measurements": {"lcp": {"value": 987654321}}}
    result, counts = scrub(json.loads(json.dumps(payload)))
    assert result == payload and not counts


def test_too_deep_payloads_are_never_kept_unscrubbed():
    deep = current = {}
    for _ in range(100):
        current["x"] = {}
        current = current["x"]
    current["email"] = "ana@pattern.pe"
    result, _ = scrub({"extra": deep})
    assert "ana@pattern.pe" not in json.dumps(result)


# --- custom rules -----------------------------------------------------------------------------


def test_custom_rules_apply_with_their_replacement():
    rules = validate_custom_rules(
        [
            {"name": "Pedido", "pattern": r"ORD-\d{6}", "replacement": "[pedido]", "enabled": True},
            {"name": "Apagada", "pattern": r"tienda", "replacement": "", "enabled": False},
        ]
    )
    assert rules[1]["replacement"] == "[filtrado]"
    result, counts = scrub_text("pedido ORD-123456 de la tienda", custom_rules=rules)
    assert result == "pedido [pedido] de la tienda"
    assert counts == {f"custom:{rules[0]['id']}": 1}


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        ("", "vacío"),
        ("(unclosed", "inválida"),
        ("a*", "texto vacío"),
        ("x" * 501, "500 caracteres"),
        (r"(a|aa)+$", "backtracking"),
        (r"(\w+\s?)+$", "backtracking"),
    ],
)
def test_custom_rule_validation(pattern, message):
    with pytest.raises(RuleError, match=message):
        compile_custom(pattern)


def test_custom_rule_limits():
    with pytest.raises(RuleError, match="hasta 20"):
        validate_custom_rules([{"name": f"r{i}", "pattern": "x"} for i in range(21)])
    with pytest.raises(RuleError, match="nombre es obligatorio"):
        validate_custom_rules([{"name": " ", "pattern": "x"}])
    with pytest.raises(RuleError, match="reemplazo"):
        validate_custom_rules([{"name": "r", "pattern": "x", "replacement": "y" * 65}])
    rules = validate_custom_rules(
        [{"id": "deadbeef", "name": "r", "pattern": "x"}, {"id": "deadbeef", "name": "s", "pattern": "y"}]
    )
    assert rules[0]["id"] == "deadbeef" and rules[1]["id"] != "deadbeef"


def test_denylist_validation():
    assert validate_denylist([" prompt ", "PROMPT", "", "messages"]) == ["prompt", "messages"]
    with pytest.raises(RuleError):
        validate_denylist(["x" * 101])
    with pytest.raises(RuleError):
        validate_denylist("prompt")


def test_catastrophic_custom_rule_times_out_and_fails_closed():
    settings = PrivacySettings(custom_rules=[{"id": "abcdef01", "name": "mala", "pattern": r"(a|aa)+$"}])
    scrubber = Scrubber(compile_ruleset(settings), budget=0.2)
    started = time.monotonic()
    with pytest.raises((TimeoutError, ScrubTimeout)):
        scrubber.payload({"message": "a" * 5000 + "!"})
    assert time.monotonic() - started < 2


def test_exhausted_budget_fails_closed():
    scrubber = Scrubber(compile_ruleset(PrivacySettings()), budget=0)
    with pytest.raises(ScrubTimeout):
        scrubber.payload({"message": "ana@pattern.pe"})


def test_default_denylist_is_the_documented_one():
    assert PrivacySettings().denylist == DEFAULT_DENYLIST
    assert "gen_ai.request.messages" in DEFAULT_DENYLIST


def test_scrub_overhead_on_20kb_payload_is_small():
    event = llm_event()
    event["extra"]["log"] = [
        f"línea {i}: pedido ORD-{i:06d} procesado correctamente en la tienda t1" for i in range(250)
    ]
    size = len(json.dumps(event))
    assert 18_000 < size < 26_000
    ruleset = compile_ruleset(PrivacySettings())
    started = time.perf_counter()
    for _ in range(20):
        Scrubber(ruleset).payload(json.loads(json.dumps(event)))
    per_payload = (time.perf_counter() - started) / 20
    assert per_payload < 0.1  # measured ~3 ms; generous bound for slow CI machines


ADVERSARIAL = {
    "letters": "a" * 200_000,
    "at_signs": "a@" * 100_000,
    "dotted_digits": "1." * 100_000,
    "colons": "a:" * 100_000 + "1",
    "encoded_at": "%40" * 60_000,
}


@pytest.mark.parametrize("name", sorted(ADVERSARIAL))
def test_builtin_patterns_are_linear_on_adversarial_text(name):
    started = time.perf_counter()
    scrub_text(ADVERSARIAL[name], scrub_dni=True)
    assert time.perf_counter() - started < 1.5
