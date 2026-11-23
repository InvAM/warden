"""Logs feature: the LogQL subset parser and its Python-side evaluation helpers."""

import pytest

from logs import logql
from logs.logql import LabelFilter, LineFilter, LogQLError, Matcher


def test_empty_query():
    query = logql.parse("")
    assert query.matchers == [] and query.line_filters == [] and not query.needs_python


def test_selector_and_line_filters():
    query = logql.parse(
        '{app="api", env=~"qa|prod", level!="debug", host!~`db-.*`} '
        '|= "error" != "healthcheck" |~ "time(out)?" !~ `(?i)ignored`'
    )
    assert query.matchers == [
        Matcher("app", "=", "api"),
        Matcher("env", "=~", "qa|prod"),
        Matcher("level", "!=", "debug"),
        Matcher("host", "!~", "db-.*"),
    ]
    assert query.line_filters == [
        LineFilter("|=", ("error",)),
        LineFilter("!=", ("healthcheck",)),
        LineFilter("|~", ("time(out)?",)),
        LineFilter("!~", ("(?i)ignored",)),
    ]
    assert not query.needs_python


def test_escapes_and_or_values():
    query = logql.parse(r'{app="a\"b"} |= "x" or "y\n"')
    assert query.matchers[0].value == 'a"b'
    assert query.line_filters[0].values == ("x", "y\n")


def test_json_and_label_filters():
    query = logql.parse('{app="api"} | json | status >= 500 and method="POST" | duration > 1.5s, user=~"ana.*"')
    assert query.parsers == ["json"]
    assert query.label_filters == [
        LabelFilter("status", ">=", 500.0),
        LabelFilter("method", "=", "POST"),
        LabelFilter("duration", ">", 1.5),
        LabelFilter("user", "=~", "ana.*"),
    ]
    assert query.needs_python


def test_logfmt_and_double_equals():
    query = logql.parse('{} | logfmt | level == "error"')
    assert query.parsers == ["logfmt"]
    assert query.label_filters == [LabelFilter("level", "=", "error")]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('rate({app="x"}[5m])', "métricas"),
        ('sum(count_over_time({app="x"}[1m]))', "métricas"),
        ('app="x"', "selector"),
        ('{app="x"', "«,» o «}»"),
        ("{app=x}", "comillas"),
        ('{app~"x"}', "Sintaxis"),
        ('{app=~"("}', "regular inválida"),
        ('{app="x"} |~ "[a-"', "regular inválida"),
        ('{app="x"} | line_format "{{.msg}}"', "no está soportada"),
        ('{app="x"} | pattern "<ip> <_>"', "no está soportada"),
        ('{app="x"} | json foo="bar"', "parámetros"),
        ('{app="x"} | a="1" or b="2"', "«or»"),
        ('{app="x"} |= ', "texto entre comillas"),
        ('{app="x"} foo', "Se esperaba un filtro"),
        ('{app="x"} | status > "abc" | x', "Operador inválido"),
    ],
)
def test_bad_queries(text, message):
    with pytest.raises(LogQLError) as exc:
        logql.parse(text)
    assert message in str(exc.value)


def test_too_long():
    with pytest.raises(LogQLError):
        logql.parse("{" + 'a="b",' * 1000 + "}")


def test_match_value_semantics():
    assert logql.match_value("=", None, "")
    assert logql.match_value("!=", None, "x")
    assert logql.match_value("=~", "prod", "qa|prod")
    assert not logql.match_value("=~", "production", "qa|prod")  # anchored
    assert logql.match_value("!~", "dev", "qa|prod")


def test_match_filter_numbers_and_strings():
    assert logql.match_filter(LabelFilter("status", ">=", 500.0), "503")
    assert not logql.match_filter(LabelFilter("status", ">=", 500.0), "abc")
    assert logql.match_filter(LabelFilter("status", "!=", 500.0), "abc")
    assert logql.match_filter(LabelFilter("ok", "=", "true"), True)
    assert logql.match_filter(LabelFilter("user", "=~", "an.*"), "ana")


def test_slow_regex_is_rejected():
    evil = "(a|aa)+$"
    with pytest.raises(LogQLError):
        logql.regex_search(evil, "a" * 32 + "!", full=False)


def test_parsers():
    assert logql.parse_logfmt('level=info msg="hola mundo" took=12ms') == {
        "level": "info",
        "msg": "hola mundo",
        "took": "12ms",
    }
    assert logql.flatten_json({"a": {"b": 1, "c-d": "x"}, "l": [1, 2]}) == {"a_b": 1, "a_c_d": "x", "l": "[1, 2]"}
