"""Offline tests for deploy/hf-space/app.py (default install: gradio is NOT needed)."""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import SecretStr

_APP = Path(__file__).resolve().parents[1] / "deploy" / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app", _APP)
space = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = space
_spec.loader.exec_module(space)


@pytest.fixture(scope="module")
def backend(tmp_path_factory):
    instance = space.Backend(tmp_path_factory.mktemp("space"))
    yield instance
    instance.close()


def _total(result: dict) -> int:
    return sum(bucket["count"] for bucket in result["response"]["buckets"])


# ------------------------------------------------------------------ ZeroGPU startup stub
def test_startup_stub_is_inert_without_the_spaces_package():
    pytest.importorskip("fastapi")
    if "spaces" in sys.modules and sys.modules["spaces"] is not None:
        pytest.skip("the real `spaces` package is installed here")
    assert space._startup_check_stub() is None  # decorator fell back to a pass-through
    assert space._gpu(lambda: 1)() == 1
    assert space._gpu(duration=1)(lambda: 2)() == 2


# ------------------------------------------------------------------ backend over the real routes
def test_health_and_livez(backend):
    health = backend.call("/health")
    assert health["status"] == 200 and health["response"]["status"] == "ok"
    assert health["endpoint"] == "GET /health"
    assert backend.call("/livez")["status"] == 200


def test_two_snapshots_and_counts(backend):
    snapshots = backend.call("/snapshots")["response"]
    assert len(snapshots) == len(space.BATCH_SIZES) == 2
    latest = backend.call("/stats/flights-per-interval", interval="day")
    assert latest["endpoint"] == "GET /stats/flights-per-interval?interval=day"
    assert _total(latest) == sum(b["rows_written"] for b in backend.ingest_summary)


def test_time_travel_reads_the_first_snapshot(backend):
    first = backend.snapshot_choices()[1]
    older = backend.call(
        "/stats/flights-per-interval", interval="day", as_of_snapshot_id=int(first)
    )
    assert _total(older) == backend.ingest_summary[0]["rows_written"]
    assert f"as_of_snapshot_id={first}" in older["endpoint"]


def test_group_by_country_and_flights(backend):
    grouped = backend.call("/stats/flights-per-interval", interval="day", group_by="origin_country")
    assert {b["group"] for b in grouped["response"]["buckets"]}  # at least one country
    rows = backend.call("/flights", limit=3)
    assert rows["status"] == 200 and rows["response"]["count"] == 3


def test_none_params_are_dropped_and_errors_are_reported_not_raised(backend):
    assert backend.call("/flights", limit=1, offset=None)["endpoint"] == "GET /flights?limit=1"
    missing = backend.call("/snapshots/does-not-exist")
    assert missing["status"] == 404
    bad = backend.call("/flights", as_of_snapshot_id=1)  # unknown snapshot id
    assert bad["status"] == 404


def test_dq_summary_comes_from_the_ingest_and_says_so(backend):
    summary = backend.dq_summary()
    assert "not an API endpoint" in summary["endpoint"]
    batches = summary["response"]["batches"]
    assert [b["rows_in_batch"] for b in batches] == list(space.BATCH_SIZES)
    assert all(
        b["dq_failure_cases"] == 0 and b["rows_written"] == b["rows_in_batch"] for b in batches
    )


def test_concurrent_calls_are_safe(backend):
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda _: backend.call("/health")["status"], range(24)))
    assert statuses == [200] * 24


def test_snapshot_choice_parsing():
    assert space._as_snapshot_id(None) is None
    assert space._as_snapshot_id(space.LATEST) is None
    assert space._as_snapshot_id("123") == 123


def test_close_removes_the_workdir(tmp_path):
    instance = space.Backend(tmp_path / "w")
    instance.close()
    assert not (tmp_path / "w").exists()
    instance.close()  # a second close is a no-op


# ------------------------------------------------------------------ live mode: background ingest
def test_live_mode_thread_appends_rows_the_api_serves(tmp_path):
    from fastapi.testclient import TestClient

    from rtdp.config import Settings
    from rtdp.sources.base import RawBatch

    now = int(time.time())
    records = [
        {**row, "time_position": now, "last_contact": now} for row in space.fixture_records()[:5]
    ]

    class StubSource:  # stands in for OpenSkyLiveSource; no network
        name = "opensky_live"

        def __init__(self):
            self.calls = 0

        def fetch(self):
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("first poll fails; the thread must keep going")
            if self.calls > 2:
                time.sleep(0.05)
                return RawBatch([], self.name)  # empty polls write no snapshot
            return RawBatch(records, self.name)

    settings = Settings(
        _env_file=None,
        demo_data_mode="opensky",
        demo_service_token="test-only-demo-token",
        stream_interval_seconds=0,  # backoff after the failed poll is 0 * 2 = 0 s
    )
    instance = space.Backend(tmp_path / "live", settings=settings, source=StubSource())
    try:
        deadline = time.monotonic() + 30
        while not instance.rows_ingested and time.monotonic() < deadline:
            time.sleep(0.05)
        assert instance.rows_ingested >= 5
        flights = instance.call("/flights", limit=5)
        assert flights["status"] == 200 and flights["response"]["count"] == 5
        auth = {"Authorization": "Bearer test-only-demo-token"}
        with TestClient(space.create_demo_app(instance)) as client:
            status = client.get("/demo/status", headers=auth).json()
            frame = client.get("/demo/map", headers=auth).json()
        assert status["mode"] == "opensky" and status["source"] == "opensky_live"
        assert status["rows_ingested"] >= 5
        assert frame["observations"]
        assert {row["source_name"] for row in frame["observations"]} == {"opensky_live"}
    finally:
        instance.close()
    assert not instance._ingest_thread.is_alive()
    assert not (tmp_path / "live").exists()


def test_live_mode_expires_old_snapshots_and_keeps_serving(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from rtdp.config import Settings
    from rtdp.sources.base import RawBatch

    now = int(time.time())
    records = [
        {**row, "time_position": now, "last_contact": now} for row in space.fixture_records()[:5]
    ]
    appends = 8

    class StubSource:  # no network: 8 non-empty polls, then empty ones
        name = "opensky_live"
        calls = 0

        def fetch(self):
            self.calls += 1
            if self.calls > appends:
                time.sleep(0.05)
                return RawBatch([], self.name)
            return RawBatch(records, self.name)

    monkeypatch.setattr(space, "EXPIRE_EVERY_BATCHES", 3)
    settings = Settings(
        _env_file=None,
        demo_data_mode="opensky",
        demo_service_token="test-only-demo-token",
        stream_interval_seconds=0,
        expire_retain_last=2,
    )
    source = StubSource()
    instance = space.Backend(tmp_path / "live", settings=settings, source=source)
    try:
        deadline = time.monotonic() + 60
        while source.calls <= appends + 1 and time.monotonic() < deadline:
            time.sleep(0.05)  # the 10th fetch starts only after the 8th append's expiry ran
        assert instance.rows_ingested == appends * len(records)
        snapshots = instance.call("/snapshots")["response"]
        # expired after appends 3 and 6 (down to 2 each time), then 2 more appends
        assert len(snapshots) == 4 <= settings.expire_retain_last + space.EXPIRE_EVERY_BATCHES
        day = instance.call("/stats/flights-per-interval", interval="day")
        assert _total(day) == instance.rows_ingested  # data files survive metadata expiry
        assert instance.call("/flights", limit=5)["response"]["count"] == 5
        auth = {"Authorization": "Bearer test-only-demo-token"}
        with TestClient(space.create_demo_app(instance)) as client:
            frame = client.get("/demo/map", headers=auth).json()
        assert frame["observations"]
    finally:
        instance.close()


# ------------------------------------------------------------------ boundary: API only
_ALLOWED_RTDP = {
    "rtdp.api.app",
    "rtdp.config",
    "rtdp.ingest",
    "rtdp.maintenance",  # live-mode snapshot expiry (writer side, like rtdp.stream)
    "rtdp.query",  # only load_bronze_table, the handle expiry runs on; reads stay on the API
    "rtdp.sources.base",
    "rtdp.sources.opensky",
    "rtdp.stream",
    "rtdp.telemetry",
    "rtdp.agent.runtime",
}
_FORBIDDEN_TOP = {"duckdb", "pyiceberg", "boto3", "pandas", "pandera", "pyarrow"}


def test_ui_reaches_data_only_through_the_api():
    """The Space may build the warehouse and the app, but it must not query the lakehouse itself."""
    imported: set[str] = set()
    for node in ast.walk(ast.parse(_APP.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            imported.add(node.module or "")
    for module in imported:
        top = module.partition(".")[0]
        assert top not in _FORBIDDEN_TOP, module
        if top == "rtdp":
            assert module in _ALLOWED_RTDP, f"{module} is not an allowed import for the Space"


def test_space_config_front_matter():
    text = (_APP.parent / "README.md").read_text(encoding="utf-8")
    head = text.split("---")[1]
    config = dict(line.split(": ", 1) for line in head.strip().splitlines())
    assert config["sdk"] == "gradio" and config["app_file"] == "app.py"
    assert config["sdk_version"].strip('"') == "6.30.0"
    assert config["python_version"].strip('"') == "3.12.12"
    assert "synthetic data only by default" in text.lower()
    assert config["short_description"].endswith("synthetic by default")
    assert "RTDP_DEMO_DATA_MODE=opensky" in text


def _locked_version(package: str) -> str:
    lock = (Path(__file__).resolve().parents[1] / "uv.lock").read_text(encoding="utf-8")
    match = re.search(rf'name = "{re.escape(package)}"\nversion = "([^"]+)"', lock)
    assert match, f"{package} not found in uv.lock"
    return match[1]


def test_requirements_pin_pyiceberg_to_the_lock_and_keep_the_commit_placeholder():
    lines = [
        ln
        for ln in (_APP.parent / "requirements.txt").read_text().splitlines()
        if ln and not ln.startswith("#")
    ]
    assert lines == [
        f"pyiceberg=={_locked_version('pyiceberg')}",
        "rtdp[agent,otel,rag] @ git+https://github.com/jairajsaraf/realtime-agentic-data-platform"
        "@__RTDP_COMMIT_SHA__",
    ]


# ------------------------------------------------------------------ UI (only with gradio)
def test_ui_builds_and_exposes_named_endpoints(backend):
    pytest.importorskip("gradio")
    demo = space.build_ui(backend)
    names = {fn.api_name for fn in demo.fns.values() if fn.api_name}
    assert {"health", "livez", "snapshots", "dq", "counts", "flights"} <= names


def test_launch_serves_demo_routes_and_ui_on_one_gradio_server(backend, monkeypatch):
    pytest.importorskip("gradio")
    monkeypatch.setenv("GRADIO_SSR_MODE", "true")  # as on Spaces
    import socket
    import urllib.error
    import urllib.request

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    backend.settings.demo_service_token = SecretStr("t")
    ui = space.launch(backend, host="127.0.0.1", port=port, prevent_thread_lock=True)

    def get(path, token=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    try:
        assert ui.ssr_mode is False
        assert get("/demo/status") == 401
        assert get("/demo/status", "t") == 200
        assert get("/") == 200
    finally:
        ui.close()
