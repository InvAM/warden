"""Source maps: parser unit tests on real esbuild/terser output and end-to-end JavaScript symbolication."""

import base64
import json

import pytest

from issues.models import Event, Issue
from orgs.services import create_project
from symbols import cache
from symbols.models import ArtifactBundle, ReleaseFile
from symbols.processing import display_filename, url_candidates
from symbols.services import create_artifact_bundle, save_release_file
from symbols.sourcemaps import (
    SourceMap,
    SourceMapError,
    decode_data_url,
    decode_mappings,
    find_source_mapping_url,
    resolve_url,
)

from .conftest import make_envelope
from .releases_support import SOURCEMAPS, esbuild_bundle_files, js_event, make_bundle, sha1, stacks

DIST = SOURCEMAPS / "dist"
STACKS = stacks()
DEBUG_ID = STACKS["debugId"]


def load(relative: str) -> SourceMap:
    return SourceMap.from_bytes((DIST / relative).read_bytes())


def minified_lines(relative: str) -> list[str]:
    return (DIST / relative).read_text(encoding="utf-8").splitlines()


def resolve(sm: SourceMap, lines: list[str], frame: dict):
    loc = sm.lookup(frame["lineno"], frame["colno"])
    name = sm.original_function_name(frame["lineno"], frame["colno"], frame["function"], lines)
    return name, loc.source.rsplit("/", 1)[-1], loc.line


# --- parser -----------------------------------------------------------------------------------


def test_decode_mappings_vlq():
    # "AAAA" = [0,0,0,0]; "SAAS" = [9,0,0,9]; ";" starts a new generated line; "IAAK,E" two segments.
    cols, data = decode_mappings("AAAA,SAAS;IAAK,E")
    assert list(cols[0]) == [0, 9] and list(data[0]) == [0, 0, 0, -1, 0, 0, 9, -1]
    assert list(cols[1]) == [4, 6]
    assert list(data[1][:4]) == [0, 0, 14, -1]  # source column accumulates across lines
    assert list(data[1][4:]) == [-1, -1, -1, -1]  # 1-field segment: no source
    with pytest.raises(SourceMapError):
        decode_mappings("AA!A")


def test_negative_and_multi_digit_vlq():
    cols, data = decode_mappings("gCAAD")  # 32, 0, 0, -1
    assert cols[0][0] == 32 and data[0][2] == -1


@pytest.mark.parametrize(
    ("stack", "minified", "source_map"),
    [
        ("esbuild_run", "esbuild/app.min.js", "esbuild/app.min.js.map"),
        ("index_run", "index/combined.min.js", "index/combined.min.js.map"),
        ("debugid_run", "debugid/app.min.js", "debugid/app.min.js.map"),
    ],
)
def test_esbuild_frames_resolve_to_original_functions(stack, minified, source_map):
    sm = load(source_map)
    lines = minified_lines(minified)
    frames = STACKS["stacks"][stack]["frames"]
    resolved = [resolve(sm, lines, f) for f in frames]
    assert resolved == [("run", "index.js", 9), ("handleClick", "index.js", 4), ("renderButton", "button.js", 5)]


def test_vendor_frame_maps_into_node_modules():
    sm = load("esbuild/app.min.js.map")
    frame = STACKS["stacks"]["esbuild_vendor"]["frames"][-1]
    loc = sm.lookup(frame["lineno"], frame["colno"])
    assert "node_modules/tiny-format" in loc.source and loc.line == 3
    lines = sm.source_lines(loc.source_id)
    assert lines[loc.line - 1].strip() == 'throw new Error("name is required");'


def test_terser_map_with_names_and_shadowed_identifiers():
    sm = load("terser/standalone.min.js.map")
    lines = minified_lines("terser/standalone.min.js")
    frames = STACKS["stacks"]["terser_checkout"]["frames"]
    assert [resolve(sm, lines, f) for f in frames] == [
        ("checkout", "standalone.js", 17),
        ("computeTotal", "standalone.js", 5),
        ("priceOf", "standalone.js", 12),
    ]


def test_index_map_second_section():
    sm = load("index/combined.min.js.map")
    lines = minified_lines("index/combined.min.js")
    frames = STACKS["stacks"]["index_checkout"]["frames"]
    assert resolve(sm, lines, frames[-1]) == ("priceOf", "standalone.js", 12)
    assert frames[-1]["lineno"] == 2  # the terser section starts on line 2


def test_inline_source_map_data_url():
    code = (DIST / "inline/app.inline.min.js").read_text(encoding="utf-8")
    url = find_source_mapping_url(code)
    assert url.startswith("data:application/json;base64,")
    sm = SourceMap.from_bytes(decode_data_url(url))
    frame = STACKS["stacks"]["inline_run"]["frames"][-1]
    assert resolve(sm, code.splitlines(), frame) == ("renderButton", "button.js", 5)


def test_helpers():
    assert find_source_mapping_url("x()\n//# sourceMappingURL=app.js.map\n") == "app.js.map"
    assert find_source_mapping_url("x()\n//@ sourceMappingURL=old.map") == "old.map"
    assert find_source_mapping_url("x()") is None
    assert decode_data_url("data:application/json,%7B%7D") == b"{}"
    assert decode_data_url("data:application/json;base64," + base64.b64encode(b"{}").decode()) == b"{}"
    assert decode_data_url("https://x") is None
    assert resolve_url("~/static/js/app.js", "app.js.map") == "~/static/js/app.js.map"
    assert resolve_url("~/static/js/app.js.map", "../../src/a.ts") == "~/src/a.ts"
    assert resolve_url("https://cdn.x/a/b.js", "b.js.map") == "https://cdn.x/a/b.js.map"
    assert resolve_url("~/a.js", "webpack://app/./src/x.js") == "webpack://app/./src/x.js"
    assert url_candidates("https://example.com/static/app.js?v=3#x") == [
        "https://example.com/static/app.js?v=3",
        "https://example.com/static/app.js",
        "~/static/app.js",
    ]
    assert url_candidates("app:///main.bundle.js") == ["app:///main.bundle.js", "~/main.bundle.js"]
    assert url_candidates("/srv/app/dist/index.js")[-1] == "~/srv/app/dist/index.js"
    assert display_filename("webpack://my-app/./src/App.tsx") == "./src/App.tsx"
    assert display_filename("webpack:///src/App.tsx") == "src/App.tsx"
    assert display_filename("~/src/App.tsx") == "src/App.tsx"
    assert display_filename("https://x.com/src/App.tsx") == "src/App.tsx"


def test_utf16_columns():
    # "ñ" and "😀" (2 UTF-16 units): column 6 of the second statement is after the emoji.
    source = 'var a="😀";throw e'
    sm = SourceMap.from_json(
        {"version": 3, "sources": ["s.js"], "names": ["boom"], "mappings": "AAAA,WAACA", "sourcesContent": ["x"]}
    )
    from symbols.sourcemaps import _utf16_to_index

    assert _utf16_to_index(source, 11) == 10
    assert sm.lookup(1, 12).column == 2


def test_invalid_maps_raise():
    with pytest.raises(SourceMapError):
        SourceMap.from_bytes(b"not json")
    with pytest.raises(SourceMapError):
        SourceMap.from_json({"version": 3, "sources": []})
    with pytest.raises(SourceMapError):
        SourceMap.from_json({"version": 3, "sections": [{"offset": {"line": 0, "column": 0}, "url": "x.map"}]})


# --- end to end -------------------------------------------------------------------------------


@pytest.fixture
def web(org):
    return create_project(org, "Web", "javascript")


def _post(ingest, project, event):
    key = project.keys.first().public_key
    response = ingest(make_envelope([event]), key=key, project_id=project.pk)
    assert response.status_code == 200, response.content
    return Event.objects.get(project=project, event_id=event["event_id"])


def _frames(event):
    return event.data["exception"]["values"][0]["stacktrace"]["frames"]


@pytest.mark.usefixtures("warden_files")
def test_debug_id_event_is_resolved_and_raw_frames_kept(org, web, ingest):
    bundle = make_bundle(esbuild_bundle_files(DEBUG_ID))
    create_artifact_bundle(org, sha1(bundle), bundle, [web])
    stack = STACKS["stacks"]["debugid_run"]
    event = _post(ingest, web, js_event(stack, debug_id=DEBUG_ID))
    frames = _frames(event)
    assert [f["function"] for f in frames] == ["run", "handleClick", "renderButton"]
    top = frames[-1]
    assert top["filename"] == "src/ui/button.js" and top["lineno"] == 5 and top["colno"] == 11
    assert top["context_line"].strip() == 'throw new TypeError("Usuario no definido");'
    assert top["pre_context"][-1].strip() == "if (!user) {"
    assert top["post_context"][0].strip() == "}"
    assert top["in_app"] is True
    assert top["data"] == {"symbolicated": True, "sourcemap": "~/assets/app.min.js.map", "resolved_with": "debug-id"}
    raw = event.data["exception"]["values"][0]["raw_stacktrace"]["frames"]
    assert raw[-1]["function"] == "a" and raw[-1]["abs_path"] == "http://localhost:5173/assets/app.min.js"
    assert event.title == "TypeError: Usuario no definido"
    assert event.issue.culprit == "src/ui/button.js in renderButton"
    assert "processing_errors" not in event.data


@pytest.mark.usefixtures("warden_files")
def test_grouping_uses_resolved_frames(org, web, ingest):
    """Two different builds (different minified names/columns) of the same error land in one issue."""
    bundle = make_bundle(esbuild_bundle_files(DEBUG_ID))
    create_artifact_bundle(org, sha1(bundle), bundle, [web])
    plain = make_bundle(esbuild_bundle_files(), sysb=False)
    create_artifact_bundle(org, sha1(plain), plain, [web], "web@1")
    a = _post(ingest, web, js_event(STACKS["stacks"]["debugid_run"], debug_id=DEBUG_ID))
    b = _post(ingest, web, js_event(STACKS["stacks"]["esbuild_run"], release="web@1"))
    assert _frames(b)[-1]["function"] == "renderButton"
    assert a.issue_id == b.issue_id
    assert Issue.objects.filter(project=web).count() == 1


@pytest.mark.usefixtures("warden_files")
def test_release_url_lookup_and_node_modules_not_in_app(org, web, ingest):
    files = esbuild_bundle_files()
    for url, spec in files.items():
        save_release_file(
            org, "web@2", "", url, spec["data"], {"Sourcemap": "app.min.js.map"} if "map" not in url else {}
        )
    event = _post(ingest, web, js_event(STACKS["stacks"]["esbuild_vendor"], release="web@2"))
    frames = _frames(event)
    assert frames[-1]["function"] == "formatUser" and frames[-1]["in_app"] is False
    assert "node_modules/tiny-format" in frames[-1]["abs_path"]
    assert frames[-2]["in_app"] is True and frames[-2]["function"] == "renderButton"
    # Culprit / grouping use the in-app frames.
    assert event.issue.culprit == "src/ui/button.js in renderButton"
    assert frames[-1]["data"]["resolved_with"] == "release"


@pytest.mark.usefixtures("warden_files")
def test_dist_must_match(org, web, ingest):
    bundle = make_bundle(esbuild_bundle_files(), sysb=False)
    create_artifact_bundle(org, sha1(bundle), bundle, [web], "web@3", "android")
    unmatched = _post(ingest, web, js_event(STACKS["stacks"]["esbuild_run"], release="web@3"))
    assert _frames(unmatched)[-1]["function"] == "a"
    assert unmatched.data["processing_errors"] == [
        {"type": "js_no_source", "url": "http://localhost:5173/assets/app.min.js"}
    ]
    matched = _post(ingest, web, js_event(STACKS["stacks"]["esbuild_run"], release="web@3", dist="android"))
    assert _frames(matched)[-1]["function"] == "renderButton"


@pytest.mark.usefixtures("warden_files")
def test_inline_map_inside_uploaded_minified_file(org, web, ingest):
    code = (DIST / "inline/app.inline.min.js").read_bytes()
    save_release_file(org, "web@4", "", "~/assets/app.inline.min.js", code)
    event = _post(ingest, web, js_event(STACKS["stacks"]["inline_run"], release="web@4"))
    assert [f["function"] for f in _frames(event)] == ["run", "handleClick", "renderButton"]
    assert _frames(event)[-1]["data"]["sourcemap"] == "inline"


@pytest.mark.usefixtures("warden_files")
def test_missing_and_invalid_maps_are_reported_not_fatal(org, web, ingest):
    code = (DIST / "esbuild/app.min.js").read_bytes()
    save_release_file(org, "web@5", "", "~/assets/app.min.js", code)
    event = _post(ingest, web, js_event(STACKS["stacks"]["esbuild_run"], release="web@5"))
    assert event.data["processing_errors"][0]["type"] == "js_missing_source_map"
    assert _frames(event)[-1]["function"] == "a"
    save_release_file(org, "web@5", "", "~/assets/app.min.js.map", b"{broken")
    cache.clear_all()
    event = _post(ingest, web, js_event(STACKS["stacks"]["esbuild_run"], release="web@5"))
    assert event.data["processing_errors"][0]["type"] == "js_invalid_source_map"


@pytest.mark.usefixtures("warden_files")
def test_bundle_of_other_project_is_not_used(org, web, project, ingest):
    bundle = make_bundle(esbuild_bundle_files(DEBUG_ID))
    create_artifact_bundle(org, sha1(bundle), bundle, [project])  # "backend", not "web"
    event = _post(ingest, web, js_event(STACKS["stacks"]["debugid_run"], debug_id=DEBUG_ID))
    assert _frames(event)[-1]["function"] == "a"


@pytest.mark.usefixtures("warden_files")
def test_parsed_maps_are_cached(org, web, ingest):
    bundle = make_bundle(esbuild_bundle_files(DEBUG_ID))
    create_artifact_bundle(org, sha1(bundle), bundle, [web])
    for _ in range(3):
        _post(ingest, web, js_event(STACKS["stacks"]["debugid_run"], debug_id=DEBUG_ID))
    assert cache.SOURCE_MAPS.misses == 1 and cache.SOURCE_MAPS.hits >= 2


@pytest.mark.usefixtures("warden_files")
def test_non_js_events_are_untouched(send_event, project):
    from .conftest import exception_event

    event_id = send_event(exception_event())
    event = Event.objects.get(event_id=event_id)
    assert "raw_stacktrace" not in event.data["exception"]["values"][0]
    assert ArtifactBundle.objects.count() == 0 and ReleaseFile.objects.count() == 0


def test_large_map_parses_quickly():
    """~200k segments decode in well under the time budget of an ingest request."""
    import time

    segments = ",".join(["CAAC"] * 2000)
    data = {"version": 3, "sources": ["a.js"], "names": [], "mappings": ";".join([segments] * 100)}
    started = time.perf_counter()
    sm = SourceMap.from_bytes(json.dumps(data))
    elapsed = time.perf_counter() - started
    assert sm.token_count == 200_000
    assert sm.lookup(100, 3000) is not None
    assert elapsed < 5
