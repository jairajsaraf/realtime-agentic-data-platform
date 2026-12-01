"""No-network checks of authenticated demo transport and shared synthetic data."""

import importlib.util
import json
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from rtdp.config import Settings

_SPEC = importlib.util.spec_from_file_location(
    "demo_api_space", Path(__file__).resolve().parents[1] / "deploy/hf-space/app.py"
)
space = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = space
_SPEC.loader.exec_module(space)


@pytest.fixture(scope="module")
def backend(tmp_path_factory):
    settings = Settings(_env_file=None, demo_service_token="test-only-demo-token")
    instance = space.Backend(tmp_path_factory.mktemp("demo-api"), settings=settings)
    yield instance
    instance.close()


@dataclass
class Result:
    answer: str = "Five aircraft."
    complete: bool = True
    turns: int = 2
    tokens: int | None = None
    error: str | None = None
    provenance: list = field(default_factory=lambda: [{"snapshot_id": 9007199254740993}])


AUTH = {"Authorization": "Bearer test-only-demo-token"}


@pytest.fixture
def client(backend):
    backend.settings = backend.settings.model_copy(
        update={"demo_service_token": SecretStr("test-only-demo-token")}
    )
    with TestClient(space.create_demo_app(backend, answer=lambda *a, **kw: Result())) as client:
        yield client


def test_fixture_has_five_coherent_tracks_and_two_batches(backend):
    rows = space.fixture_records()
    assert len(rows) == 155
    assert len({row["icao24"] for row in rows}) == 5
    for aircraft in {row["icao24"] for row in rows}:
        points = [row for row in rows if row["icao24"] == aircraft]
        assert len(points) == 31
        assert all(
            b["time_position"] - a["time_position"] == 30
            for a, b in zip(points, points[1:], strict=False)
        )
    assert [batch["rows_written"] for batch in backend.ingest_summary] == [75, 80]


def test_all_demo_routes_fail_closed(client):
    for path in ("status", "map"):
        assert client.get(f"/demo/{path}").status_code == 401
    assert client.post("/demo/ask", json={"question": "hello"}).status_code == 401
    assert client.get("/demo/status", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_status_and_map_share_actual_api_fixture(client, backend):
    assert client.get("/demo/status", headers=AUTH).json()["mode"] == "synthetic"
    frame = client.get("/demo/map", headers=AUTH).json()
    assert frame["partial"] is False
    assert len(frame["observations"]) == 155
    assert isinstance(frame["snapshot_id"], str)
    assert frame["window"] == {"start": space.WINDOW_START, "end": space.WINDOW_END}
    assert {row["source_name"] for row in frame["observations"]} == {"opensky_synthetic_demo"}
    assert frame["snapshot_id"] == str(backend.call("/meta")["response"]["current_snapshot_id"])


def test_map_reuses_shared_frame(client, backend):
    with patch.object(backend, "call", wraps=backend.call) as call:
        first = client.get("/demo/map", headers=AUTH)
        second = client.get("/demo/map", headers=AUTH)
    assert first.json() == second.json()
    assert call.call_count == 2  # one metadata read and one complete observations page


def get_map_while_locked(client, lock):
    """GET /demo/map while a concurrent refresh holds ``lock``; a blocking wait fails in 5 s."""
    responses = []
    with lock:
        worker = threading.Thread(
            target=lambda: responses.append(client.get("/demo/map", headers=AUTH)), daemon=True
        )
        worker.start()
        worker.join(5)
        assert not worker.is_alive(), "map request blocked on the refresh lock"
    return responses[0]


def test_warm_cache_is_served_while_a_refresh_holds_the_lock(backend):
    app = space.create_demo_app(backend)
    endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/demo/map")
    cells = dict(zip(endpoint.__code__.co_freevars, endpoint.__closure__, strict=True))
    with TestClient(app) as client:
        assert client.get("/demo/map", headers=AUTH).status_code == 200
        assert get_map_while_locked(client, cells["cache_lock"].cell_contents).status_code == 200


def test_ask_preserves_exact_ids_and_enforces_admission(backend):
    seen = []

    def answer(settings, question, **kwargs):
        seen.append((settings, question))
        kwargs["on_event"]("tool_result", {"snapshot_id": 9007199254740993})
        return Result()

    with TestClient(space.create_demo_app(backend, answer=answer)) as client:
        response = client.post("/demo/ask", headers=AUTH, json={"question": "  count  "})
        assert response.status_code == 200
        data = response.json()
        assert data["provenance"][0]["snapshot_id"] == "9007199254740993"
        assert data["tool_events"][0]["data"]["snapshot_id"] == "9007199254740993"
        assert seen[0][1] == "count"
        settings = seen[0][0]
        assert (settings.agent_max_turns, settings.agent_max_tool_calls) == (4, 8)
        assert settings.agent_timeout_seconds == 30
        assert settings.agent_max_rows == 100
        assert client.post("/demo/ask", headers=AUTH, json={"question": "again"}).status_code == 429
        assert len(seen) == 1


@pytest.mark.parametrize(("configured", "expected"), [(10, 10), (50, 10)])
def test_configured_max_turns_is_honored_up_to_cap(backend, configured, expected):
    seen = []
    original = backend.settings
    backend.settings = original.model_copy(update={"agent_max_turns": configured})
    try:
        app = space.create_demo_app(backend, answer=lambda s, q, **kw: seen.append(s) or Result())
        with TestClient(app) as client:
            assert client.post("/demo/ask", headers=AUTH, json={"question": "q"}).status_code == 200
    finally:
        backend.settings = original
    assert seen[0].agent_max_turns == expected


def test_question_boundary_and_sanitized_error(backend):
    def answer(*args, **kwargs):
        raise TimeoutError("private-provider-response-secret")

    with TestClient(space.create_demo_app(backend, answer=answer)) as client:
        assert client.post("/demo/ask", headers=AUTH, json={"question": " "}).status_code == 422
        assert (
            client.post("/demo/ask", headers=AUTH, json={"question": "x" * 2001}).status_code == 422
        )
        response = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
        assert response.status_code == 504
        assert "private-provider" not in response.text


def test_missing_token_disables_demo(backend):
    original = backend.settings
    try:
        backend.settings = original.model_copy(update={"demo_service_token": None})
        with TestClient(space.create_demo_app(backend)) as client:
            assert client.get("/demo/status", headers=AUTH).status_code == 503
    finally:
        backend.settings = original


@pytest.mark.parametrize("failure", [503, RuntimeError("private read failure")])
def test_status_reports_read_api_unavailable(client, backend, failure):
    kwargs = (
        {"side_effect": failure}
        if isinstance(failure, Exception)
        else {"return_value": {"status": failure}}
    )
    with patch.object(backend, "call", **kwargs) as call:
        response = client.get("/demo/status", headers=AUTH)
    call.assert_called_once_with("/health")
    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert isinstance(response.json()["model_configured"], bool)
    assert response.json()["detail"]["code"] == "unavailable"
    assert "private" not in response.text


@pytest.mark.parametrize(
    "total,partial,offsets", [(7, False, [0, 2, 4, 6, 7]), (11, True, [0, 2, 4, 6, 8])]
)
def test_remote_clamped_pages_never_skip_rows_or_claim_false_completeness(total, partial, offsets):
    settings = Settings(
        _env_file=None, demo_service_token="test-only-demo-token", demo_data_mode="opensky"
    )
    calls = []
    rows = [{"icao24": f"f{i:05d}", "source_name": "opensky_live"} for i in range(total)]

    def call(path, **params):
        if path == "/meta":
            return {"status": 200, "response": {"current_snapshot_id": 9007199254740993}}
        assert path == "/flights"
        assert params["as_of_snapshot_id"] == 9007199254740993
        assert params["limit"] > 2
        calls.append(params["offset"])
        return {
            "status": 200,
            "response": {
                "snapshot_id": 9007199254740993,
                "items": rows[params["offset"] : params["offset"] + 2],
            },
        }

    remote = SimpleNamespace(settings=settings, call=call)
    with TestClient(space.create_demo_app(remote)) as client:
        response = client.get("/demo/map", headers=AUTH)
    assert response.status_code == 200
    frame = response.json()
    assert calls == offsets
    assert frame["partial"] is partial
    assert [row["icao24"] for row in frame["observations"]] == [row["icao24"] for row in rows[:10]]


def test_optional_sdk_timeout_returns_sanitized_timeout(backend):
    import httpx

    openai = pytest.importorskip("openai")

    def answer(*args, **kwargs):
        raise openai.APITimeoutError(
            request=httpx.Request("POST", "https://example.invalid/private")
        )

    with TestClient(space.create_demo_app(backend, answer=answer)) as client:
        response = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
    assert response.status_code == 504
    assert response.json()["detail"]["code"] == "timeout"
    assert "private" not in response.text


def test_wrapped_transport_timeout_is_recognized():
    import httpx

    cause = httpx.ReadTimeout("private")
    wrapper = RuntimeError("provider wrapper")
    wrapper.__cause__ = cause
    assert space.is_model_timeout(wrapper)
    assert not space.is_model_timeout(RuntimeError("ordinary provider failure"))


def test_auth_precedes_body_parsing(client):
    assert client.post("/demo/ask", content=b"{}").status_code == 401
    assert client.post("/demo/ask", content=b"x" * 17000, headers=AUTH).status_code == 413


def test_refresh_failure_is_cached(backend):
    with patch.object(backend, "call", side_effect=RuntimeError("private-host")) as call:
        with TestClient(space.create_demo_app(backend)) as client:
            assert client.get("/demo/map", headers=AUTH).status_code == 503
            assert client.get("/demo/map", headers=AUTH).status_code == 503
            assert call.call_count == 1


def test_hourly_budget_survives_origin_independent_requests(backend):
    now = [0.0]
    with TestClient(
        space.create_demo_app(backend, answer=lambda *a, **kw: Result(), clock=lambda: now[0])
    ) as client:
        for _ in range(60):
            assert (
                client.post("/demo/ask", headers=AUTH, json={"question": "count"}).status_code
                == 200
            )
            now[0] += 11
        response = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
        assert response.status_code == 429
        assert response.json()["detail"]["code"] == "quota"
        now[0] = 4000
        assert client.post("/demo/ask", headers=AUTH, json={"question": "count"}).status_code == 200


def test_expired_frame_is_served_while_a_refresh_holds_the_lock(backend):
    now = [1000.0]
    app = space.create_demo_app(backend, clock=lambda: now[0])
    endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/demo/map")
    lock = dict(zip(endpoint.__code__.co_freevars, endpoint.__closure__, strict=True))["cache_lock"]
    with TestClient(app) as client:
        cold = get_map_while_locked(client, lock.cell_contents)
        assert (cold.status_code, cold.json()["detail"]["code"]) == (503, "refresh_busy")
        frame = client.get("/demo/map", headers=AUTH).json()
        now[0] += 31
        stale = get_map_while_locked(client, lock.cell_contents)
        assert stale.status_code == 200
        assert stale.json() == frame


def test_expired_frame_is_served_during_the_refresh_failure_window(backend):
    now = [1000.0]
    with TestClient(space.create_demo_app(backend, clock=lambda: now[0])) as client:
        frame = client.get("/demo/map", headers=AUTH).json()
        now[0] += 31
        with patch.object(backend, "call", side_effect=RuntimeError("private-host")) as call:
            assert client.get("/demo/map", headers=AUTH).status_code == 503
            held = client.get("/demo/map", headers=AUTH)
        assert (held.status_code, held.json()) == (200, frame)
        assert call.call_count == 1


def test_errors_are_kept_while_read_api_origin_and_url_userinfo_are_redacted(backend):
    original = backend.settings
    backend.settings = original.model_copy(
        update={"agent_api_url": "https://reader:private-pass@read.example/api"}
    )

    def answer(*args, **kwargs):
        kwargs["on_event"]("tool_result", {"error": "HTTP 422: invalid bbox"})
        kwargs["on_event"](
            "tool_result",
            {
                "error": "request failed: ConnectError https://reader:private-pass@read.example/api/flights"
            },
        )
        return Result(
            answer="See https://read.example/health and https://u:private-pass@other.example/x",
            complete=False,
            error="max_turns exhausted",
        )

    try:
        with TestClient(space.create_demo_app(backend, answer=answer)) as client:
            response = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
    finally:
        backend.settings = original
    data = response.json()
    assert data["error"] == "max_turns exhausted"
    assert data["tool_events"][0]["data"]["error"] == "HTTP 422: invalid bbox"
    assert (
        data["tool_events"][1]["data"]["error"]
        == "request failed: ConnectError [read API]/api/flights"
    )
    assert data["answer"] == "See [read API]/health and https://other.example/x"
    assert "private-pass" not in response.text and "read.example" not in response.text


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ValueError({"message": "provider error body"}), "provider_error"),
        (json.JSONDecodeError("Expecting value", "<html>", 0), "provider_error"),
        (ImportError("langchain_openai"), "internal_error"),
    ],
)
def test_provider_side_value_errors_are_not_internal(backend, error, code):
    def answer(*args, **kwargs):
        raise error

    with TestClient(space.create_demo_app(backend, answer=answer)) as client:
        response = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
    assert (response.status_code, response.json()["detail"]["code"]) == (502, code)
