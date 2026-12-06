"""No-network checks of authenticated demo transport and shared synthetic data."""

import importlib.util
import itertools
import json
import sys
import threading
import time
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
    approvals: list | None = None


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
    assert {
        "origin_country", "baro_altitude", "geo_altitude", "on_ground", "velocity", "vertical_rate",
        "squawk", "spi", "position_source", "category",
    } <= frame["observations"][0].keys()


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


def parse_sse(text):
    events, name, lines = [], None, []
    for line in text.split("\n") + [""]:
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            lines.append(line[5:].strip())
        elif not line and name is not None:
            events.append((name, json.loads("\n".join(lines))))
            name, lines = None, []
    return events


def streaming_answer(seen=None):
    def answer(settings, question, **kwargs):
        if seen is not None:
            seen.append(kwargs)
        emit = kwargs["on_event"]
        emit("tool_call", {"name": "flights"})
        emit(
            "tool_result",
            {"snapshot_id": 9007199254740993, "error": "x https://u:pw@read.example/a"},
        )
        emit("text", {"turn": 1, "text": "Five "})
        emit("text", {"turn": 1, "text": "aircraft."})
        return Result()

    return answer


def admission_lock(app):
    endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/demo/ask/stream")
    cells = dict(zip(endpoint.__code__.co_freevars, endpoint.__closure__, strict=True))
    return cells["admission"].cell_contents


def stream_app(backend, answer, clock=None):
    kwargs = {"clock": clock} if clock else {}
    return space.create_demo_app(backend, answer=answer, **kwargs)


def test_stream_event_order_headers_and_done_matches_ask(backend):
    original = backend.settings
    backend.settings = original.model_copy(update={"agent_api_url": "https://read.example/api"})
    seen, now = [], [0.0]
    try:
        with TestClient(stream_app(backend, streaming_answer(seen), lambda: now[0])) as client:
            ask = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
            now[0] += 11
            response = client.post("/demo/ask/stream", headers=AUTH, json={"question": "count"})
    finally:
        backend.settings = original
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    events = parse_sse(response.text)
    assert [name for name, _ in events] == [
        "tool_call",
        "tool_result",
        "text",
        "text",
        "done",
    ]
    assert events[1][1]["snapshot_id"] == "9007199254740993"
    assert events[1][1]["error"] == "x [read API]/a"
    assert events[2][1] == {"turn": 1, "text": "Five "}
    assert events[-1][1] == ask.json()
    assert "stream_text" not in seen[0] and seen[1]["stream_text"] is True
    assert "pw" not in response.text and "read.example" not in response.text


def test_stream_real_agent_run_matches_ask(backend):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage
    from langchain_core.messages.tool import tool_call

    from rtdp.agent.llm import ScriptedChatModel
    from rtdp.agent.runtime import answer_question

    def real(settings, question, **kw):
        script = [
            AIMessage(
                content="Checking. ", tool_calls=[tool_call(name="flights", args={}, id="c1")]
            ),
            AIMessage(content="Five aircraft are in the data."),
        ]
        return answer_question(settings, question, llm=ScriptedChatModel(script), **kw)

    now = [0.0]
    with TestClient(stream_app(backend, real, lambda: now[0])) as client:
        ask = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
        now[0] += 11
        response = client.post("/demo/ask/stream", headers=AUTH, json={"question": "count"})
    events = parse_sse(response.text)
    kinds = [name for name, _ in events]
    first_tool = kinds.index("tool_call")
    assert kinds[:first_tool] and set(kinds[:first_tool]) == {"text"}
    assert kinds[first_tool : first_tool + 2] == ["tool_call", "tool_result"]
    assert set(kinds[first_tool + 2 : -1]) == {"text"} and kinds[first_tool + 2 : -1]
    assert kinds[-1] == "done" and kinds.count("done") == 1
    final = [d["text"] for n, d in events if n == "text" and d["turn"] == 2]
    assert "".join(final) == "Five aircraft are in the data."
    assert events[-1][1] == ask.json()
    provenance = events[-1][1]["provenance"]
    assert provenance
    assert all(p["snapshot_id"] is None or isinstance(p["snapshot_id"], str) for p in provenance)


def test_stream_real_agent_run_calls_search_docs(backend, monkeypatch):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage
    from langchain_core.messages.tool import tool_call

    import rtdp.agent.runtime as runtime
    from rtdp.agent import docs
    from rtdp.agent.llm import ScriptedChatModel

    names = []
    original = runtime.build_registry

    def recording(*a, **kw):
        reg = original(*a, **kw)
        names.extend(reg.names())
        return reg

    monkeypatch.setattr(runtime, "build_registry", recording)

    def real(settings, question, **kw):
        script = [
            AIMessage(
                content="",
                tool_calls=[tool_call(name="search_docs", args={"query": "rollback"}, id="d1")],
            ),
            AIMessage(content="See the runbook."),
        ]
        return runtime.answer_question(settings, question, llm=ScriptedChatModel(script), **kw)

    with TestClient(stream_app(backend, real)) as client:
        response = client.post("/demo/ask/stream", headers=AUTH, json={"question": "rollback"})
    events = parse_sse(response.text)
    kinds = [name for name, _ in events]
    assert "search_docs" in names
    i = kinds.index("tool_call")
    assert events[i][1]["name"] == "search_docs"
    result = events[i + 1][1]
    assert kinds[i + 1] == "tool_result" and result["ok"] is True
    allowed = {rel for rel, _ in docs.allowed_paths(docs.default_root())}
    hits = result["data"]["untrusted_documents"]["documents"]
    assert hits and all(h["path"] in allowed for h in hits)
    assert any(p["endpoint"] == "agent:search_docs" for p in events[-1][1]["provenance"])


def test_stream_route_absent_without_fastapi_sse(backend, monkeypatch):
    monkeypatch.setitem(sys.modules, "fastapi.sse", None)
    app = space.create_demo_app(backend, answer=lambda *a, **kw: Result())
    with TestClient(app) as client:
        stream = client.post("/demo/ask/stream", headers=AUTH, json={"question": "count"})
        ask = client.post("/demo/ask", headers=AUTH, json={"question": "count"})
    assert (stream.status_code, ask.status_code) == (404, 200)


def test_stream_pre_run_failures_match_ask(backend):
    now = [0.0]
    app = stream_app(backend, lambda *a, **kw: Result(), lambda: now[0])
    with TestClient(app) as client:
        for path in ("/demo/ask", "/demo/ask/stream"):
            assert client.post(path, json={"question": "q"}).status_code == 401
            wrong = {"Authorization": "Bearer wrong"}
            assert client.post(path, headers=wrong, json={"question": "q"}).status_code == 401
            assert client.post(path, headers=AUTH, content=b"x" * 17000).status_code == 413
            for question in (" ", "x" * 2001):
                assert (
                    client.post(path, headers=AUTH, json={"question": question}).status_code == 422
                )
        blank = [
            client.post(p, headers=AUTH, json={"question": " "}).json()
            for p in ("/demo/ask", "/demo/ask/stream")
        ]
        assert blank[0] == blank[1]
        # cooldown: the first run set last_started at t=0
        assert (
            client.post("/demo/ask/stream", headers=AUTH, json={"question": "a"}).status_code == 200
        )
        replies = [
            client.post(p, headers=AUTH, json={"question": "b"})
            for p in ("/demo/ask", "/demo/ask/stream")
        ]
        assert [r.status_code for r in replies] == [429, 429]
        assert replies[0].json() == replies[1].json()
        assert replies[0].json()["detail"]["code"] == "cooldown"


class _SlowRelease:
    """An admission lock whose release lags, so a stream that ends before freeing it is caught."""

    def __init__(self):
        self._lock = threading.Lock()

    def acquire(self, blocking=True):
        return self._lock.acquire(blocking)

    def release(self):
        time.sleep(0.3)
        self._lock.release()

    def locked(self):
        return self._lock.locked()


def test_stream_frees_admission_before_the_stream_ends(backend):
    now = [0.0]
    app = stream_app(backend, lambda *a, **kw: Result(), lambda: now[0])
    endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/demo/ask/stream")
    cells = dict(zip(endpoint.__code__.co_freevars, endpoint.__closure__, strict=True))
    cells["admission"].cell_contents = _SlowRelease()  # the cell every route shares
    with TestClient(app) as client:
        statuses = []
        for _ in range(2):
            statuses.append(
                client.post("/demo/ask/stream", headers=AUTH, json={"question": "q"}).status_code
            )
            now[0] += 11
    assert statuses == [200, 200]


def test_stream_quota_busy_and_unconfigured_match_ask(backend):
    now = [0.0]
    app = stream_app(backend, lambda *a, **kw: Result(), lambda: now[0])
    with TestClient(app) as client:
        post = lambda p: client.post(p, headers=AUTH, json={"question": "q"})  # noqa: E731
        lock = admission_lock(app)
        with lock:
            busy = [post("/demo/ask"), post("/demo/ask/stream")]
        assert [r.status_code for r in busy] == [429, 429]
        assert busy[0].json() == busy[1].json() and busy[0].json()["detail"]["code"] == "busy"
        for _ in range(60):
            assert post("/demo/ask/stream").status_code == 200
            now[0] += 11
        quota = [post("/demo/ask"), post("/demo/ask/stream")]
        assert [r.status_code for r in quota] == [429, 429]
        assert quota[0].json() == quota[1].json() and quota[0].json()["detail"]["code"] == "quota"
    with TestClient(space.create_demo_app(backend)) as client:
        with patch.object(backend.settings, "agent_model", None):
            replies = [
                client.post(p, headers=AUTH, json={"question": "q"})
                for p in ("/demo/ask", "/demo/ask/stream")
            ]
    assert [r.status_code for r in replies] == [503, 503]
    assert replies[0].json() == replies[1].json()
    assert replies[0].json()["detail"]["code"] == "unconfigured"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (RuntimeError("private provider body"), "provider_error"),
        (TimeoutError("private"), "timeout"),
    ],
)
def test_stream_error_terminal_and_admission_released(backend, error, code):
    now = [0.0]

    def answer(settings, question, **kwargs):
        kwargs["on_event"]("text", {"turn": 1, "text": "partial"})
        raise error

    with TestClient(stream_app(backend, answer, lambda: now[0])) as client:
        ask = client.post("/demo/ask", headers=AUTH, json={"question": "q"})
        now[0] += 11
        response = client.post("/demo/ask/stream", headers=AUTH, json={"question": "q"})
        events = parse_sse(response.text)
        assert [name for name, _ in events] == ["text", "error"]
        assert events[-1][1] == {"detail": ask.json()["detail"]}
        assert events[-1][1]["detail"]["code"] == code
        assert "private" not in response.text
        now[0] += 11
        assert client.post("/demo/ask", headers=AUTH, json={"question": "q"}).status_code != 429
        assert client.get("/demo/status", headers=AUTH).json()["busy"] is False


def test_stream_admission_released_after_normal_run(backend):
    now = [0.0]
    with TestClient(stream_app(backend, streaming_answer(), lambda: now[0])) as client:
        assert (
            client.post("/demo/ask/stream", headers=AUTH, json={"question": "q"}).status_code == 200
        )
        now[0] += 11
        assert (
            client.post("/demo/ask/stream", headers=AUTH, json={"question": "q"}).status_code == 200
        )


def test_stream_unexpected_worker_exception_ends_with_error_event(backend, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("private detail")

    # run_question calls urlsplit before its own try, so this reaches the worker's handler
    monkeypatch.setattr(space, "urlsplit", boom)
    with TestClient(stream_app(backend, lambda *a, **kw: Result())) as client:
        response = client.post("/demo/ask/stream", headers=AUTH, json={"question": "q"})
        assert client.get("/demo/status", headers=AUTH).json()["busy"] is False
    assert response.status_code == 200
    assert parse_sse(response.text) == [
        (
            "error",
            {"detail": {"code": "internal_error", "message": "The model request failed."}},
        )
    ]
    assert "private detail" not in response.text


def test_stream_sends_keepalive_comment_while_idle(backend, monkeypatch):
    import time

    monkeypatch.setattr(space, "STREAM_KEEPALIVE_SECONDS", 0.05)

    def answer(settings, question, **kwargs):
        time.sleep(0.3)
        kwargs["on_event"]("text", {"turn": 1, "text": "hi"})
        return Result()

    with TestClient(stream_app(backend, answer)) as client:
        response = client.post("/demo/ask/stream", headers=AUTH, json={"question": "q"})
    assert response.text.index(": ping") < response.text.index("event: text")


def test_stream_client_disconnect_stops_the_run_and_frees_admission(backend):
    import asyncio
    import time

    release = threading.Event()
    outcome = []

    def answer(settings, question, **kwargs):
        kwargs["on_event"]("text", {"turn": 1, "text": "first"})
        release.wait(5)
        try:
            kwargs["on_event"]("text", {"turn": 1, "text": "second"})
        except BaseException as exc:
            outcome.append(type(exc).__name__)
            raise
        outcome.append("not stopped")
        return Result()

    app = stream_app(backend, answer)

    async def drive():
        payload = json.dumps({"question": "q"}).encode()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/demo/ask/stream",
            "raw_path": b"/demo/ask/stream",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"authorization", AUTH["Authorization"].encode()),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("testserver", 80),
        }
        sent_body, served = asyncio.Event(), [False]

        async def receive():
            if not served[0]:
                served[0] = True
                return {"type": "http.request", "body": payload, "more_body": False}
            await sent_body.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            body = message.get("body", b"")
            if message["type"] == "http.response.body" and b"event: text" in body:
                sent_body.set()

        await asyncio.wait_for(app(scope, receive, send), 10)

    asyncio.run(drive())
    release.set()
    deadline = time.monotonic() + 5
    while not outcome and time.monotonic() < deadline:
        time.sleep(0.01)
    assert outcome == ["_ClientGone"]
    with TestClient(app) as client:
        while (
            client.get("/demo/status", headers=AUTH).json()["busy"] and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert client.get("/demo/status", headers=AUTH).json()["busy"] is False


# --- opt-in conversation sessions ---------------------------------------------------------------
SESSION = {**AUTH, "X-Demo-Session": "new"}
ID_SHAPE = r"[A-Za-z0-9_-]{43,}"


class FakeSaver:
    def get_tuple(self, config):
        return None


def session_app(backend, answer, now=None, *, real=False):
    app = space.create_demo_app(
        backend, answer=answer, clock=(lambda: now[0]) if now else time.monotonic
    )
    if not real:
        app.state.sessions._new_saver = FakeSaver
    return app


def ask_with(client, now, session="new", path="/demo/ask", token=AUTH):
    now[0] += 11
    headers = {**token, "X-Demo-Session": session}
    return client.post(path, headers=headers, json={"question": "q"})


@pytest.mark.parametrize("path", ["/demo/ask", "/demo/ask/stream"])
def test_no_session_header_means_stateless_run(backend, path):
    seen = []
    with TestClient(session_app(backend, streaming_answer(seen))) as client:
        response = client.post(path, headers=AUTH, json={"question": "q"})
    assert response.status_code == 200 and space.SESSION_HEADER not in response.headers
    assert not {"checkpointer", "thread_id", "history_questions"} & seen[0].keys()


def test_session_header_opens_and_resumes_a_conversation(backend):
    import re

    seen, now = [], [0.0]
    answer = lambda settings, question, **kw: seen.append(kw) or Result()  # noqa: E731
    with TestClient(session_app(backend, answer, now)) as client:
        first = ask_with(client, now)
        sid = first.headers["x-demo-session"]
        assert re.fullmatch(ID_SHAPE, sid)
        assert ask_with(client, now, sid).headers["x-demo-session"] == sid
        others = {
            ask_with(client, now, s).headers["x-demo-session"]
            for s in ("0" * 43, "bad id!", "a" * 200)
        }
    assert sid not in others and len(others) == 3
    assert seen[0]["thread_id"] == "demo" and seen[0]["history_questions"] == 4
    assert seen[1]["checkpointer"] is seen[0]["checkpointer"]
    assert seen[2]["checkpointer"] is not seen[0]["checkpointer"]


def test_session_expires_after_ttl(backend):
    now = [0.0]
    with TestClient(session_app(backend, lambda *a, **kw: Result(), now)) as client:
        sid = ask_with(client, now).headers["x-demo-session"]
        now[0] += space.SESSION_TTL_SECONDS
        assert ask_with(client, now, sid).headers["x-demo-session"] != sid


def test_least_recently_used_session_is_evicted(backend, monkeypatch):
    monkeypatch.setattr(space, "MAX_SESSIONS", 2)
    now = [0.0]
    with TestClient(session_app(backend, lambda *a, **kw: Result(), now)) as client:
        a = ask_with(client, now).headers["x-demo-session"]
        b = ask_with(client, now).headers["x-demo-session"]
        assert ask_with(client, now, a).headers["x-demo-session"] == a  # b is now the oldest
        c = ask_with(client, now).headers["x-demo-session"]
        assert ask_with(client, now, a).headers["x-demo-session"] == a
        assert ask_with(client, now, b).headers["x-demo-session"] not in (a, b, c)


def test_question_limit_returns_409_without_consuming_quota_or_cooldown(backend, monkeypatch):
    monkeypatch.setattr(space, "MAX_SESSION_QUESTIONS", 2)
    now = [0.0]
    app = session_app(backend, lambda *a, **kw: Result(), now)
    with TestClient(app) as client:
        sid = ask_with(client, now).headers["x-demo-session"]
        assert ask_with(client, now, sid).status_code == 200
        full = ask_with(client, now, sid)
        assert (full.status_code, full.json()["detail"]["code"]) == (409, "conversation_full")
        assert client.post("/demo/ask", headers=AUTH, json={"question": "q"}).status_code == 200
    assert app.state.sessions._sessions[sid].questions == 2


def test_concurrent_session_run_is_rejected_busy_before_touching_the_session(backend):
    entered, release, now = threading.Event(), threading.Event(), [0.0]

    def answer(settings, question, **kw):
        entered.set()
        release.wait(5)
        return Result()

    app = session_app(backend, answer, now)
    with TestClient(app) as client:
        worker = threading.Thread(
            target=lambda: client.post("/demo/ask/stream", headers=SESSION, json={"question": "q"})
        )
        worker.start()
        assert entered.wait(5)
        (sid,) = app.state.sessions._sessions
        busy = ask_with(client, now, sid)
        assert (busy.status_code, busy.json()["detail"]["code"]) == (429, "busy")
        assert app.state.sessions._sessions[sid].questions == 1
        release.set()
        worker.join(5)
        assert not admission_lock(app).locked()


def test_stream_carries_session_header(backend):
    with TestClient(session_app(backend, streaming_answer())) as client:
        response = client.post("/demo/ask/stream", headers=SESSION, json={"question": "q"})
    assert len(response.headers[space.SESSION_HEADER]) >= 43
    assert parse_sse(response.text)[-1][0] == "done"


def test_failed_and_refused_runs_reset_history_but_keep_the_session(backend):
    now = [0.0]
    outcomes = iter([RuntimeError("boom"), Result(error="model refused (content_filter)")])

    used = []

    def answer(settings, question, **kw):
        used.append(kw["checkpointer"])
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    app = session_app(backend, answer, now)
    with TestClient(app) as client:
        failed = ask_with(client, now)
        sid = failed.headers["x-demo-session"]
        (session,) = app.state.sessions._sessions.values()
        assert failed.status_code == 502 and session.saver is not used[0]
        refused = ask_with(client, now, sid)
        assert refused.headers["x-demo-session"] == sid
        assert session.saver is not used[1] and used[1] is not used[0]


def test_client_gone_resets_the_session(backend):
    session = space.Session("s", FakeSaver, 0.0)
    before = session.saver

    def answer(settings, question, **kw):
        raise space._ClientGone

    app = session_app(backend, answer)
    with pytest.raises(space._ClientGone):
        run_question = next(
            c.cell_contents
            for r in app.routes
            if getattr(r, "path", "") == "/demo/ask"
            for n, c in zip(r.endpoint.__code__.co_freevars, r.endpoint.__closure__, strict=True)
            if n == "run_question"
        )
        run_question(backend.settings, "q", session=session)
    assert session.saver is not before


def real_session_app(backend, now, fail_on=None):
    pytest.importorskip("langgraph")
    pytest.importorskip("langchain")
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.messages.tool import tool_call

    from rtdp.agent.llm import ScriptedChatModel
    from rtdp.agent.runtime import answer_question

    counter = itertools.count()

    def respond(messages):
        question = [m.content for m in messages if isinstance(m, HumanMessage)][-1]
        if isinstance(messages[-1], ToolMessage):
            if question == fail_on:
                raise RuntimeError("model down")
            return AIMessage(content=f"answer to {question}")
        return AIMessage(
            content="", tool_calls=[tool_call(name="flights", args={}, id=f"c{next(counter)}")]
        )

    llm = ScriptedChatModel(respond)
    answer = lambda settings, question, **kw: answer_question(  # noqa: E731
        settings, question, llm=llm, **kw
    )
    return session_app(backend, answer, now, real=True), llm


def test_real_agent_sessions_compact_window_and_isolate(backend):
    now = [0.0]
    app, llm = real_session_app(backend, now)
    from langchain_core.messages import HumanMessage, ToolMessage

    with TestClient(app) as client:
        sid = ask_with(client, now, "new", token=AUTH).headers["x-demo-session"]
        session = app.state.sessions._sessions[sid]
        for number in (2, 3):
            body = {"question": f"question {number}"}
            now[0] += 11
            response = client.post("/demo/ask", headers={**AUTH, "X-Demo-Session": sid}, json=body)
            assert response.status_code == 200 and response.json()["complete"] is True
            assert len(list(session.saver.list(None))) == 1
        third_first_call = llm.calls[-2]
        humans = [m.content for m in third_first_call if isinstance(m, HumanMessage)]
        assert humans == ["q", "question 2", "question 3"]
        assert not [m for m in third_first_call if isinstance(m, ToolMessage)]
        other = ask_with(client, now, "new")
        assert other.headers["x-demo-session"] != sid
        assert [m.content for m in llm.calls[-2] if isinstance(m, HumanMessage)] == ["q"]


def test_aborted_run_does_not_poison_the_next_question(backend):
    now = [0.0]
    app, llm = real_session_app(backend, now, fail_on="boom")
    from langchain_core.messages import AIMessage, ToolMessage

    with TestClient(app) as client:
        headers = {**AUTH, "X-Demo-Session": "new"}
        now[0] += 11
        failed = client.post("/demo/ask", headers=headers, json={"question": "boom"})
        assert failed.status_code == 502
        headers["X-Demo-Session"] = failed.headers["x-demo-session"]
        now[0] += 11
        ok = client.post("/demo/ask", headers=headers, json={"question": "next"})
    assert ok.status_code == 200 and ok.json()["complete"] is True
    assert len(ok.json()["provenance"]) == 1
    for call in llm.calls[2:]:
        for i, m in enumerate(call):
            if isinstance(m, AIMessage) and m.tool_calls:
                later = {x.tool_call_id for x in call[i + 1 :] if isinstance(x, ToolMessage)}
                assert {tc["id"] for tc in m.tool_calls} <= later


def test_stream_follow_up_on_a_session_sees_the_earlier_question(backend):
    now = [0.0]
    app, llm = real_session_app(backend, now)
    from langchain_core.messages import HumanMessage

    with TestClient(app) as client:
        first = client.post(
            "/demo/ask", headers={**AUTH, "X-Demo-Session": "new"}, json={"question": "first q"}
        )
        sid = first.headers["x-demo-session"]
        now[0] += 11
        stream = client.post(
            "/demo/ask/stream",
            headers={**AUTH, "X-Demo-Session": sid},
            json={"question": "follow up"},
        )
    assert stream.headers["x-demo-session"] == sid
    assert parse_sse(stream.text)[-1][0] == "done"
    humans = [m.content for m in llm.calls[-2] if isinstance(m, HumanMessage)]
    assert humans == ["first q", "follow up"]


# --- approval gate: propose -> decide -> resume ------------------------------------------------


def gated_app(backend, now):
    pytest.importorskip("langgraph")
    pytest.importorskip("langchain")
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.messages.tool import tool_call

    from rtdp.agent.llm import ScriptedChatModel
    from rtdp.agent.runtime import answer_question

    state = {"fail_after_tool": False}
    counter = itertools.count()

    def respond(messages):
        question = [m.content for m in messages if isinstance(m, HumanMessage)][-1]
        if isinstance(messages[-1], ToolMessage):
            if state["fail_after_tool"]:
                raise RuntimeError("model down")
            return AIMessage(content=f"done: {messages[-1].status}")
        if "refresh" in question:
            call = tool_call(name="refresh_map", args={}, id=f"r{next(counter)}")
            return AIMessage(content="", tool_calls=[call])
        return AIMessage(content=f"answer to {question}")

    llm = ScriptedChatModel(respond)
    seen = []

    def answer(settings, question, **kw):
        seen.append(kw)
        return answer_question(settings, question, llm=llm, **kw)

    app = session_app(backend, answer, now, real=True)
    return app, llm, state, seen


def post_q(client, now, sid, question="refresh the map", path="/demo/ask"):
    now[0] += 11
    return client.post(path, headers={**AUTH, "X-Demo-Session": sid}, json={"question": question})


def decide(client, sid, proposal_id, decision="approve", headers=True):
    sent = {**AUTH, "X-Demo-Session": sid} if headers else AUTH
    return client.post(
        "/demo/ask/decision", headers=sent, json={"proposal_id": proposal_id, "decision": decision}
    )


def closure_cell(app, path, name):
    endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", "") == path)
    cells = dict(zip(endpoint.__code__.co_freevars, endpoint.__closure__, strict=True))
    return cells[name].cell_contents


def meta_reads(call):
    return sum(1 for c in call.call_args_list if c.args[:1] == ("/meta",))


def propose(client, now, sid="new", app=None):
    """Ask for a refresh; returns (session id, proposal)."""
    paused = post_q(client, now, sid)
    assert paused.status_code == 200
    body = paused.json()
    assert body["complete"] is False and body["proposal"]
    return paused.headers["x-demo-session"], body["proposal"]


def test_no_session_means_no_gated_tools(backend):
    for path in ("/demo/ask", "/demo/ask/stream"):
        seen = []
        with TestClient(session_app(backend, streaming_answer(seen))) as client:
            assert client.post(path, headers=AUTH, json={"question": "q"}).status_code == 200
        assert "gated_tools" not in seen[0] and "resume" not in seen[0]


def test_session_run_proposes_and_blocks_further_questions(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    quota = closure_cell(app, "/demo/ask/decision", "recent_runs")
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        assert set(proposal) == {"id", "action", "description"}
        assert proposal["action"] == "refresh_map"
        session = app.state.sessions._sessions[sid]
        count, used = session.questions, len(quota)
        blocked = post_q(client, now, sid, "next question")
        detail = blocked.json()["detail"]
        assert blocked.status_code == 409 and detail["code"] == "decision_pending"
        assert detail["proposal"] == proposal
        assert session.questions == count and len(quota) == used
        raw = post_q(client, now, "new").text
    assert "approvals" not in raw


def test_approve_rebuilds_the_map_once_and_replay_is_rejected(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        with patch.object(backend, "call", wraps=backend.call) as call:
            done = decide(client, sid, proposal["id"])
            assert meta_reads(call) == 1
            replay = decide(client, sid, proposal["id"])
            assert meta_reads(call) == 1
        body = done.json()
        assert done.status_code == 200 and done.headers["x-demo-session"] == sid
        assert body["complete"] is True and body["proposal"] is None
        assert "approvals" not in body and "demo:refresh_map" in str(body["provenance"])
        assert replay.status_code == 409 and replay.json()["detail"]["code"] == "proposal_decided"
        assert app.state.sessions._sessions[sid].pending is None
        cached = closure_cell(app, "/demo/map", "cached")
        assert cached[0] is not None and cached[1] == now[0]
        assert post_q(client, now, sid, "plain").status_code == 200


def test_concurrent_double_decision_rebuilds_once(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
    codes, barrier = [], threading.Barrier(2)

    def attempt():
        with TestClient(app) as other:
            barrier.wait()
            codes.append(decide(other, sid, proposal["id"]).status_code)

    with patch.object(backend, "call", wraps=backend.call) as call:
        threads = [threading.Thread(target=attempt) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert meta_reads(call) == 1
    assert sorted(codes)[0] == 200 and sorted(codes)[1] in (409, 429)


def test_reject_rebuilds_nothing_and_still_completes(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        with patch.object(backend, "call", wraps=backend.call) as call:
            done = decide(client, sid, proposal["id"], "reject")
            replay = decide(client, sid, proposal["id"], "reject")
            assert meta_reads(call) == 0
    assert done.status_code == 200 and done.json()["complete"] is True
    assert done.json()["answer"] == "done: error"
    assert replay.status_code == 409


def test_unknown_or_foreign_proposals_are_404_and_bad_bodies_422(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        other = post_q(client, now, "new", "plain").headers["x-demo-session"]
        for case in (
            decide(client, sid, "unknown-id"),
            decide(client, other, proposal["id"]),
            decide(client, sid, proposal["id"], headers=False),
            decide(client, "no-such-session", proposal["id"]),
        ):
            assert case.status_code == 404
            assert case.json()["detail"]["code"] == "proposal_not_found"
        assert decide(client, sid, "bad id!").status_code == 422
        assert decide(client, sid, proposal["id"], "maybe").status_code == 422
        assert decide(client, sid, proposal["id"]).status_code == 200  # still decidable


def test_proposal_expires_after_five_minutes(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        now[0] += space.PROPOSAL_TTL_SECONDS
        late = decide(client, sid, proposal["id"])
        assert late.status_code == 410 and late.json()["detail"]["code"] == "proposal_expired"
        assert decide(client, sid, proposal["id"]).status_code == 410
        assert post_q(client, now, sid, "plain").status_code == 200


def test_new_question_after_the_proposal_expired_starts_clean(backend):
    now = [0.0]
    app, llm, _, _ = gated_app(backend, now)
    from langchain_core.messages import HumanMessage

    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        now[0] += space.PROPOSAL_TTL_SECONDS
        fresh = post_q(client, now, sid, "plain")
        assert fresh.status_code == 200 and fresh.json()["proposal"] is None
        assert [m.content for m in llm.calls[-1] if isinstance(m, HumanMessage)] == ["plain"]
        late = decide(client, sid, proposal["id"])
        assert late.status_code == 410


def test_idle_session_expiry_makes_the_proposal_unknown(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        now[0] += space.SESSION_TTL_SECONDS
        assert decide(client, sid, proposal["id"]).status_code == 404


def test_busy_decision_keeps_the_proposal_and_counts_once_in_the_quota(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    admission = closure_cell(app, "/demo/ask/decision", "admission")
    quota = closure_cell(app, "/demo/ask/decision", "recent_runs")
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        used = len(quota)
        with admission:
            busy = decide(client, sid, proposal["id"])
        assert busy.status_code == 429 and busy.json()["detail"]["code"] == "busy"
        assert len(quota) == used
        assert decide(client, sid, proposal["id"]).status_code == 200
        assert len(quota) == used + 1


def test_a_proposal_on_the_last_question_can_still_be_decided(backend, monkeypatch):
    monkeypatch.setattr(space, "MAX_SESSION_QUESTIONS", 2)
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid = post_q(client, now, "new", "plain").headers["x-demo-session"]
        _, proposal = propose(client, now, sid)
        assert decide(client, sid, proposal["id"]).status_code == 200
        full = post_q(client, now, sid, "plain")
    assert full.status_code == 409 and full.json()["detail"]["code"] == "conversation_full"


def test_pause_keeps_the_checkpoint_and_the_resumed_run_is_compacted(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        session = app.state.sessions._sessions[sid]
        paused = session.saver.get_tuple(
            {"configurable": {"thread_id": session.thread_id, "checkpoint_ns": ""}}
        )
        assert paused.pending_writes  # the interrupt, kept for the resume
        assert decide(client, sid, proposal["id"]).status_code == 200
        assert len(list(session.saver.list(None))) == 1


def test_stream_emits_the_proposal_before_done_and_json_decides_it(backend):
    now = [0.0]
    app, _, _, _ = gated_app(backend, now)
    with TestClient(app) as client:
        streamed = post_q(client, now, "new", path="/demo/ask/stream")
        sid = streamed.headers["x-demo-session"]
        events = parse_sse(streamed.text)
        names = [name for name, _ in events]
        assert names[-2:] == ["proposal", "done"]
        proposal = events[-2][1]
        assert events[-1][1]["proposal"] == proposal and "approvals" not in events[-1][1]
        assert decide(client, sid, proposal["id"]).json()["complete"] is True


def test_failed_resume_is_a_502_that_resets_history_and_spends_the_proposal(backend):
    now = [0.0]
    app, _, state, _ = gated_app(backend, now)
    with TestClient(app) as client:
        sid, proposal = propose(client, now)
        session = app.state.sessions._sessions[sid]
        old_saver = session.saver
        state["fail_after_tool"] = True
        failed = decide(client, sid, proposal["id"])
        assert failed.status_code == 502 and failed.headers["x-demo-session"] == sid
        assert session.saver is not old_saver and session.pending is None
        assert decide(client, sid, proposal["id"]).status_code == 409
        state["fail_after_tool"] = False
        assert post_q(client, now, sid, "plain").status_code == 200  # not decision_pending
