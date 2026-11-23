"""Shared helpers of the profiling tests (fixtures are imported by the `test_profiling_*` modules)."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "profiling"


@pytest.fixture
def profile_storage(settings, tmp_path):
    """Profile blobs go to a temporary directory; the default quota is unlimited."""
    settings.WARDEN_PROFILE_STORAGE_DIR = str(tmp_path / "profiles")
    settings.WARDEN_PROFILE_QUOTA_PER_HOUR = 0
    return tmp_path / "profiles"


def load_fixture(name: str) -> dict:
    """A captured envelope item: `{"type", "headers", "payload"}`."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def profile_item(payload: dict, item_type: str = "profile", **headers) -> tuple[dict, bytes]:
    """An `extra_items` entry for `conftest.make_envelope`."""
    return {"type": item_type, "content_type": "application/json", **headers}, json.dumps(payload).encode()


def fresh(item: dict, *, now=None, **changes) -> dict:
    """The fixture's payload moved to `now` (ingestion drops profiles older than the retention)."""
    payload = copy.deepcopy(item["payload"])
    now = now or datetime.now(UTC)
    if payload.get("version") == "2":
        samples = payload["profile"]["samples"]
        shift = now.timestamp() - 5 - min(s["timestamp"] for s in samples)
        for sample in samples:
            sample["timestamp"] += shift
    else:
        payload["timestamp"] = now.isoformat()
    payload.update(changes)
    return payload
