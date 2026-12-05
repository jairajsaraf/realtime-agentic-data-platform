"""Unit tests for the agent loop (scripted model + fake executor, fully offline/deterministic)."""

from __future__ import annotations

import contextvars
import itertools
import logging
import subprocess
import sys
import textwrap
from contextlib import contextmanager

import httpx
import pytest

pytest.importorskip("langchain", reason="requires the optional [agent] extra")

from langchain_core.messages import (  # noqa: E402
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.tool import invalid_tool_call, tool_call  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from rtdp import telemetry  # noqa: E402
from rtdp.agent.llm import ScriptedChatModel  # noqa: E402
from rtdp.agent.loop import run_agent  # noqa: E402
from rtdp.agent.tools import ApiToolExecutor, ToolResult, static_registry  # noqa: E402

TOOLS: list[dict] = static_registry().definitions()


class _FakeExecutor:
    """Returns canned ToolResults keyed by tool name and records every call."""

    def __init__(self, results: dict[str, ToolResult]) -> None:
        self._results = results
        self.calls: list[tuple[str, dict]] = []

    def execute(self, name: str, arguments: dict) -> ToolResult:
        self.calls.append((name, arguments))
        return self._results[name]


def _calls(*specs: tuple[str, str, dict], usage: dict | None = None) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[tool_call(name=n, args=a, id=i) for i, n, a in specs],
        usage_metadata=usage,
    )


def _usage(total: int) -> dict:
    return {"input_tokens": total - 1, "output_tokens": 1, "total_tokens": total}


def _run(question, llm, executor, **kw):
    return run_agent(question, llm=llm, executor=executor, tools=TOOLS, **kw)


def test_answers_flight_question_via_tool_then_finalizes():
    script = [
        _calls(("c1", "flights", {"icao24": "abc"}), usage=_usage(30)),
        AIMessage(content="There is 1 record for abc (snapshot 42).", usage_metadata=_usage(12)),
    ]
    executor = _FakeExecutor(
        {
            "flights": ToolResult(
                "flights",
                "GET /flights",
                {"icao24": "abc"},
                ok=True,
                snapshot_id=42,
                data={"count": 1, "items": [{"icao24": "abc"}]},
            )
        }
    )
    result = _run("how many for abc?", ScriptedChatModel(script), executor)

    assert result.complete is True
    assert result.turns == 2
    assert result.answer == "There is 1 record for abc (snapshot 42)."
    assert result.tokens == 42  # summed across turns
    assert executor.calls == [("flights", {"icao24": "abc"})]
    assert "GET /flights @ snapshot 42" in result.citation_line()


def test_dq_diagnosis_proposes_without_applying():
    diagnosis = {
        "ok": False,
        "findings": [{"kind": "over_speed", "severity": "WARN", "count": 1}],
        "proposals": ["PROPOSED (requires human approval; not applied): review velocity."],
    }
    script = [
        _calls(("d1", "diagnose_data_quality", {})),
        AIMessage(content="Found 1 over-speed row; proposed a fix (not applied)."),
    ]
    executor = _FakeExecutor(
        {
            "diagnose_data_quality": ToolResult(
                "diagnose_data_quality",
                "agent:diagnose_data_quality",
                {},
                ok=True,
                snapshot_id=7,
                data=diagnosis,
            )
        }
    )
    result = _run("any data quality issues?", ScriptedChatModel(script), executor)

    assert result.complete is True
    # Only the read-only diagnose tool was called; there is no write tool to call.
    assert [name for name, _ in executor.calls] == ["diagnose_data_quality"]
    assert "agent:diagnose_data_quality @ snapshot 7" in result.citation_line()


def test_out_of_scope_request_is_refused_without_tool_calls():
    script = [AIMessage(content="I'm read-only; I can't modify data, only propose changes.")]
    executor = _FakeExecutor({})
    result = _run("delete all flights", ScriptedChatModel(script), executor)

    assert result.complete is True
    assert executor.calls == []  # no tool invoked
    assert "read-only" in result.answer
    assert result.citation_line() == "Sources: (no tool calls)"
    assert result.tokens is None  # no usage reported


def test_max_turns_guard_returns_incomplete():
    # The model loops forever requesting a tool; the budget must stop it.
    counter = {"n": 0}

    def respond(_messages):
        counter["n"] += 1
        return _calls((f"c{counter['n']}", "flights", {}))

    executor = _FakeExecutor(
        {"flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={})}
    )
    result = _run("loop", ScriptedChatModel(respond), executor, max_turns=3)

    assert result.complete is False
    assert result.error == "max_turns exhausted"
    assert result.turns == 3
    assert len(executor.calls) == 3


def test_content_filter_reply_is_incomplete_not_an_answer():
    script = [
        _calls(("c1", "flights", {})),
        AIMessage(content="M", response_metadata={"finish_reason": "content_filter"}),
    ]
    executor = _FakeExecutor(
        {"flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={})}
    )
    result = _run("q", ScriptedChatModel(script), executor)

    assert result.complete is False
    assert result.error == "model refused (content_filter)"
    assert result.answer == "Stopped: the model declined to answer."
    assert result.turns == 2
    assert "GET /flights @ snapshot 1" in result.citation_line()


@pytest.mark.parametrize(
    "reply",
    [
        AIMessage(
            content="M",
            response_metadata={
                "status": "incomplete",
                "incomplete_details": {"reason": "content_filter"},
            },
        ),
        AIMessage(content=[{"type": "refusal", "refusal": "I cannot help with that."}]),
    ],
)
def test_responses_api_refusal_is_incomplete_not_an_answer(reply):
    result = _run("q", ScriptedChatModel([reply]), _FakeExecutor({}))

    assert result.complete is False
    assert result.error == "model refused (content_filter)"


def test_tool_call_budget_caps_executions_within_one_response():
    # One assistant message emits 3 tool calls; the budget of 2 must stop the 3rd from executing.
    script = [
        _calls(
            ("c1", "flights", {"icao24": "a"}),
            ("c2", "flights", {"icao24": "b"}),
            ("c3", "flights", {"icao24": "c"}),
        ),
    ]
    executor = _FakeExecutor(
        {"flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={})}
    )
    result = _run("q", ScriptedChatModel(script), executor, max_tool_calls=2)

    assert result.complete is False
    assert result.error == "max_tool_calls exhausted"
    assert len(executor.calls) == 2  # only the first two of three executed


def test_multiple_tool_calls_in_one_response_run_in_model_order():
    script = [
        _calls(
            ("c1", "flights", {"icao24": "a"}),
            ("c2", "flights", {"icao24": "b"}),
            ("c3", "flights", {"icao24": "c"}),
        ),
        AIMessage(content="done"),
    ]
    executor = _FakeExecutor(
        {"flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=42, data={})}
    )
    result = _run("q", ScriptedChatModel(script), executor, max_tool_calls=5)

    assert result.complete is True
    # Sequential, in the order the model gave them (max_concurrency=1), all under the budget.
    assert [args["icao24"] for _, args in executor.calls] == ["a", "b", "c"]


def test_citation_line_dedupes_repeated_sources():
    script = [
        _calls(("c1", "flights", {"icao24": "a"}), ("c2", "flights", {"icao24": "b"})),
        AIMessage(content="done"),
    ]
    executor = _FakeExecutor(
        {"flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=42, data={})}
    )
    result = _run("q", ScriptedChatModel(script), executor)
    assert result.citation_line() == "Sources: GET /flights @ snapshot 42"


def test_on_event_reports_each_call_and_its_result():
    script = [_calls(("c1", "flights", {"icao24": "a"})), AIMessage(content="done")]
    canned = ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=42, data={})
    events: list[tuple[str, object]] = []
    _run(
        "q",
        ScriptedChatModel(script),
        _FakeExecutor({"flights": canned}),
        on_event=lambda kind, payload: events.append((kind, payload)),
    )
    assert [kind for kind, _ in events] == ["tool_call", "tool_result"]
    assert events[0][1]["name"] == "flights"
    assert events[1][1] == canned


def test_under_scripted_model_surfaces_index_error():
    script = [_calls(("c1", "flights", {}))]  # no final turn scripted
    executor = _FakeExecutor(
        {"flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={})}
    )
    with pytest.raises(IndexError, match="ran out of scripted responses"):
        _run("q", ScriptedChatModel(script), executor)


def test_langsmith_tracing_is_forced_off(monkeypatch):
    # Even with tracing switched on in the environment, no run is traced to LangSmith.
    from langsmith.utils import tracing_is_enabled

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    seen: list[bool] = []

    def respond(_messages):
        seen.append(bool(tracing_is_enabled()))
        return AIMessage(content="ok")

    _run("q", ScriptedChatModel(respond), _FakeExecutor({}))
    assert seen == [False]


def test_package_exports_resolve_lazily():
    import rtdp.agent as agent_pkg

    assert agent_pkg.run_agent is run_agent
    assert agent_pkg.ScriptedChatModel is ScriptedChatModel
    with pytest.raises(AttributeError):
        agent_pkg.no_such_name  # noqa: B018


def test_unknown_tool_attempts_count_against_the_tool_budget():
    # The limiter counts the model's requested calls before any run, unknown names included, so
    # an unknown tool consumes budget exactly like the pre-LangChain loop did.
    script = [_calls(("a", "delete_flights", {}), ("b", "flights", {})), AIMessage(content="done")]
    executor = _FakeExecutor(
        {
            "delete_flights": ToolResult(
                "delete_flights", "unknown:delete_flights", {}, ok=False, error="unknown tool"
            ),
            "flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={}),
        }
    )
    result = _run("q", ScriptedChatModel(script), executor, max_tool_calls=1)

    assert [name for name, _ in executor.calls] == ["delete_flights"]
    assert result.error == "max_tool_calls exhausted"
    assert result.citation_line() == "Sources: unknown:delete_flights"


def test_malformed_tool_calls_run_after_well_formed_ones():
    # Documented ordering (see _degrade_invalid_tool_calls): LangChain keeps well-formed and
    # malformed calls in separate lists, so a malformed call degraded to {} runs last.
    def response():
        return AIMessage(
            content="",
            tool_calls=[tool_call(name="flights", args={"icao24": "a"}, id="b")],
            invalid_tool_calls=[
                invalid_tool_call(name="flights_bbox", args='{"min_lat": 4', id="a", error="bad")
            ],
        )

    canned = {
        "flights": ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={}),
        "flights_bbox": ToolResult(
            "flights_bbox", "GET /flights/bbox", {}, ok=False, error="missing min_lat"
        ),
    }
    unbounded = _FakeExecutor(canned)
    _run("q", ScriptedChatModel([response(), AIMessage(content="done")]), unbounded)
    assert unbounded.calls == [("flights", {"icao24": "a"}), ("flights_bbox", {})]

    budget_of_one = _FakeExecutor(canned)
    result = _run(
        "q",
        ScriptedChatModel([response(), AIMessage(content="done")]),
        budget_of_one,
        max_tool_calls=1,
    )
    assert [name for name, _ in budget_of_one.calls] == ["flights"]
    assert result.error == "max_tool_calls exhausted"


# --- session memory (checkpointer + thread_id) -------------------------------------------------
def _ok(snapshot=1):
    return ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=snapshot, data={})


def _ask(saver, thread, question, llm, executor=None, **kw):
    executor = executor or _FakeExecutor({"flights": _ok()})
    return _run(question, llm, executor, checkpointer=saver, thread_id=thread, **kw)


def _texts(call):
    return [str(m.content) for m in call]


def _assert_tool_calls_answered(messages):
    for i, m in enumerate(messages):
        if isinstance(m, AIMessage):
            later = {x.tool_call_id for x in messages[i + 1 :] if isinstance(x, ToolMessage)}
            for tc in m.tool_calls:
                assert tc["id"] in later, f"dangling tool call {tc['id']}: {messages}"


def test_same_thread_second_question_sees_first_turn():
    llm = ScriptedChatModel(
        [_calls(("c1", "flights", {})), AIMessage(content="A1"), AIMessage(content="A2")]
    )
    saver = InMemorySaver()
    _ask(saver, "t", "Q1", llm)
    _ask(saver, "t", "Q2", llm)
    q2 = llm.calls[-1]
    assert any(isinstance(m, HumanMessage) and m.content == "Q1" for m in q2)
    assert any(isinstance(m, AIMessage) and m.content == "A1" for m in q2)
    assert [i for i, m in enumerate(q2) if isinstance(m, SystemMessage)] == [0]


def test_different_thread_does_not_share_history():
    llm = ScriptedChatModel([AIMessage(content="A1"), AIMessage(content="A2")])
    saver = InMemorySaver()
    _ask(saver, "t1", "Q1", llm)
    _ask(saver, "t2", "Q2", llm)
    assert "Q1" not in _texts(llm.calls[-1])


def test_results_are_per_question_on_one_thread():
    llm = ScriptedChatModel(
        [
            _calls(("c1", "flights", {}), usage=_usage(30)),
            AIMessage(content="A1", usage_metadata=_usage(10)),
            AIMessage(content="A2", usage_metadata=_usage(7)),
        ]
    )
    saver = InMemorySaver()
    r1 = _ask(saver, "t", "Q1", llm)
    r2 = _ask(saver, "t", "Q2", llm)
    assert r1.citation_line() == "Sources: GET /flights @ snapshot 1"
    assert r2.provenance == []
    assert r2.citation_line() == "Sources: (no tool calls)"
    assert (r2.turns, r2.tokens) == (1, 7)


def test_second_question_provenance_has_only_its_own_calls():
    llm = ScriptedChatModel(
        [
            _calls(("c1", "flights", {})),
            AIMessage(content="A1"),
            _calls(("c2", "flights", {})),
            AIMessage(content="A2"),
        ]
    )
    saver = InMemorySaver()
    _ask(saver, "t", "Q1", llm, _FakeExecutor({"flights": _ok(1)}))
    r2 = _ask(saver, "t", "Q2", llm, _FakeExecutor({"flights": _ok(2)}))
    assert [(p.endpoint, p.snapshot_id) for p in r2.provenance] == [("GET /flights", 2)]


def test_tool_budget_is_per_question_on_one_thread():
    llm = ScriptedChatModel(
        [
            _calls(("c1", "flights", {})),
            _calls(("c2", "flights", {})),
            _calls(("c3", "flights", {})),
            AIMessage(content="A2"),
        ]
    )
    saver = InMemorySaver()
    r1 = _ask(saver, "t", "Q1", llm, max_tool_calls=1)
    assert r1.error == "max_tool_calls exhausted"
    r2 = _ask(saver, "t", "Q2", llm, max_tool_calls=2)
    assert r2.complete and r2.answer == "A2"


def test_turn_budget_is_per_question_on_one_thread():
    llm = ScriptedChatModel(
        [_calls(("c1", "flights", {})), _calls(("c2", "flights", {})), AIMessage(content="A2")]
    )
    saver = InMemorySaver()
    r1 = _ask(saver, "t", "Q1", llm, max_turns=2)
    assert r1.error == "max_turns exhausted"
    r2 = _ask(saver, "t", "Q2", llm, max_turns=2)
    assert r2.complete and r2.turns == 1


def test_refusal_on_second_question_is_reported():
    llm = ScriptedChatModel(
        [
            AIMessage(content="A1"),
            AIMessage(content="frag", response_metadata={"finish_reason": "content_filter"}),
        ]
    )
    saver = InMemorySaver()
    assert _ask(saver, "t", "Q1", llm).complete
    r2 = _ask(saver, "t", "Q2", llm)
    assert not r2.complete and r2.error == "model refused (content_filter)"


def test_refused_fragment_stays_in_history_on_the_same_thread():
    # Pins current behaviour: the CLI starts a new thread after a refusal for this reason.
    llm = ScriptedChatModel(
        [
            AIMessage(content="frag", response_metadata={"finish_reason": "content_filter"}),
            AIMessage(content="A2"),
        ]
    )
    saver = InMemorySaver()
    assert _ask(saver, "t", "Q1", llm).error == "model refused (content_filter)"
    r2 = _ask(saver, "t", "Q2", llm)
    assert "frag" in _texts(llm.calls[-1])
    assert r2.complete and r2.answer == "A2"


def _bad_args_call():
    return AIMessage(
        content="",
        invalid_tool_calls=[
            invalid_tool_call(name="flights", args='{"icao24": ', id="m1", error="bad")
        ],
    )


@pytest.mark.parametrize(
    ("q1_script", "kw"),
    [
        pytest.param(
            [_calls(("c1", "flights", {})), _calls(("c2", "flights", {}))],
            {"max_turns": 2},
            id="max_turns",
        ),
        pytest.param(
            [_calls(("c1", "flights", {}), ("c2", "flights", {}), ("c3", "flights", {}))],
            {"max_tool_calls": 1},
            id="tool_budget_mid_response",
        ),
        pytest.param(
            [_calls(("u1", "delete_flights", {})), AIMessage(content="A1")], {}, id="unknown_tool"
        ),
        pytest.param([_bad_args_call(), AIMessage(content="A1")], {}, id="malformed_args"),
    ],
)
def test_history_has_no_dangling_tool_calls_after_q1(q1_script, kw):
    llm = ScriptedChatModel([*q1_script, AIMessage(content="A2")])
    saver = InMemorySaver()
    executor = _FakeExecutor(
        {
            "flights": _ok(),
            "delete_flights": ToolResult(
                "delete_flights", "unknown:delete_flights", {}, ok=False, error="unknown tool"
            ),
        }
    )
    _ask(saver, "t", "Q1", llm, executor, **kw)
    r2 = _ask(saver, "t", "Q2", llm, executor)
    _assert_tool_calls_answered(llm.calls[-1])
    assert r2.complete


def test_tool_crash_is_contained_and_thread_survives():
    # The real executor owns containment; a raising executor itself would abort the run.
    def down(_request):
        raise httpx.ConnectError("down")

    crashing = ApiToolExecutor(
        "http://test", httpx.Client(transport=httpx.MockTransport(down)), static_registry()
    )
    llm = ScriptedChatModel(
        [_calls(("c1", "flights", {})), AIMessage(content="A1"), AIMessage(content="A2")]
    )
    saver = InMemorySaver()
    r1 = _ask(saver, "t", "Q1", llm, crashing)
    r2 = _ask(saver, "t", "Q2", llm)
    assert r1.complete and r2.complete
    _assert_tool_calls_answered(llm.calls[-1])


def test_checkpointer_without_thread_id_is_rejected():
    with pytest.raises(ValueError, match="thread_id"):
        _run(
            "q",
            ScriptedChatModel([AIMessage(content="x")]),
            _FakeExecutor({}),
            checkpointer=InMemorySaver(),
        )


# --- model-call spans (fake tracer; the [agent]-only CI job has no OpenTelemetry) ------------
_MODEL_SPAN = "chat scripted-model"
_ALLOWED_MODEL_ATTRS = {
    "gen_ai.operation.name",
    "gen_ai.provider.name",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_write.input_tokens",
    "gen_ai.usage.reasoning.output_tokens",
    "error.type",
}


class _NamedScriptedModel(ScriptedChatModel):
    model_name: str = "scripted-model"


class _FakeSpan:
    def __init__(self, name, kind, attrs, trace_id, parent):
        self.name, self.kind, self.trace_id, self.parent = name, kind, trace_id, parent
        self.attrs = dict(attrs)  # raw, None included

    def set_attribute(self, key, value):
        self.attrs[key] = value  # raw, None included: the production helper must omit keys itself


@pytest.fixture
def spans(monkeypatch):
    """Patch the span seam with a contextvar tracer (OTel propagates via contextvars too)."""
    current: contextvars.ContextVar[_FakeSpan | None] = contextvars.ContextVar("span", default=None)
    trace_ids = itertools.count(1)
    finished: list[_FakeSpan] = []

    @contextmanager
    def fake_span(name, *, kind=None, redact_errors=False, **attrs):
        parent = current.get()
        trace_id = parent.trace_id if parent else next(trace_ids)
        record = _FakeSpan(name, kind, attrs, trace_id, parent)
        record.redact_errors = redact_errors
        token = current.set(record)
        try:
            yield record
        finally:
            current.reset(token)
            finished.append(record)

    monkeypatch.setattr(telemetry, "span", fake_span)
    monkeypatch.setattr("rtdp.agent.tools.span", fake_span)
    return finished, fake_span


def _model_spans(finished):
    return [s for s in finished if s.name == _MODEL_SPAN]


def _flights_executor(callsign="SECRETROW1"):
    def handler(_request):
        row = {"icao24": "abc", "callsign": callsign}
        return httpx.Response(200, json={"snapshot_id": 42, "count": 1, "items": [row]})

    return ApiToolExecutor(
        "http://test", httpx.Client(transport=httpx.MockTransport(handler)), static_registry()
    )


_CANNED = ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={})


def test_one_model_call_span_per_turn(spans):
    finished, _ = spans
    script = [
        _calls(("c1", "flights", {"icao24": "a"}), usage=_usage(10)),
        _calls(("c2", "flights", {"icao24": "b"}), usage=_usage(20)),
        AIMessage(content="done", usage_metadata=_usage(30)),
    ]
    result = _run("q", _NamedScriptedModel(script), _FakeExecutor({"flights": _CANNED}))
    assert len(_model_spans(finished)) == result.turns == 3

    finished.clear()
    stopped = _run(
        "loop",
        _NamedScriptedModel(lambda _m: _calls(("c", "flights", {}))),
        _FakeExecutor({"flights": _CANNED}),
        max_turns=3,
    )
    assert stopped.complete is False
    assert len(_model_spans(finished)) == stopped.turns == 3


def test_model_call_span_records_usage_and_omits_missing_usage(spans):
    finished, _ = spans
    script = [
        _calls(
            ("c1", "flights", {}),
            usage={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
        ),
        _calls(("c2", "flights", {}), usage=None),
        AIMessage(
            content="done",
            usage_metadata={"input_tokens": 11, "output_tokens": 5, "total_tokens": 16},
        ),
    ]
    _run("q", _NamedScriptedModel(script), _FakeExecutor({"flights": _CANNED}))

    model_spans = _model_spans(finished)
    assert len(model_spans) == 3
    for s in model_spans:
        assert s.kind == "client"
        assert s.attrs["gen_ai.operation.name"] == "chat"
        assert s.attrs["gen_ai.provider.name"] == "openai"
        assert s.attrs["gen_ai.request.model"] == "scripted-model"
    first, missing, last = (s.attrs for s in model_spans)
    assert (first["gen_ai.usage.input_tokens"], first["gen_ai.usage.output_tokens"]) == (7, 3)
    assert (last["gen_ai.usage.input_tokens"], last["gen_ai.usage.output_tokens"]) == (11, 5)
    assert not [k for k in missing if k.startswith("gen_ai.usage.")]  # absent, not 0/None


def test_streamed_run_emits_one_model_call_span_per_turn(spans):
    finished, _ = spans
    script = [
        _calls(("c1", "flights", {}), usage=_usage(10)),
        _calls(("c2", "flights", {}), usage=None),
        AIMessage(content="done", usage_metadata=_usage(16)),
    ]
    result = _run(
        "q",
        _NamedScriptedModel(script),
        _FakeExecutor({"flights": _CANNED}),
        on_event=lambda *_: None,
        stream_text=True,
    )
    model_spans = _model_spans(finished)
    assert len(model_spans) == result.turns == 3
    first, missing, last = (s.attrs for s in model_spans)
    assert first["gen_ai.usage.input_tokens"] == 9
    assert last["gen_ai.usage.output_tokens"] == 1
    assert not [k for k in missing if k.startswith("gen_ai.usage.")]


def _demo_run(fake_span):
    """Mirror the live demo: a request span around a real ApiToolExecutor run."""
    script = [
        _calls(("c1", "flights", {"icao24": "abc"}), usage=_usage(30)),
        AIMessage(content="ASECRET one record", usage_metadata=_usage(12)),
    ]
    with fake_span("rtdp.demo.agent_request") as parent:
        result = _run(
            "QSECRET how many flights for abc?", _NamedScriptedModel(script), _flights_executor()
        )
    return parent, result


def test_model_and_tool_spans_share_the_request_trace(spans):
    finished, fake_span = spans
    parent, result = _demo_run(fake_span)
    assert result.complete is True

    children = [s for s in finished if s is not parent]
    assert sorted(s.name for s in children) == [_MODEL_SPAN, _MODEL_SPAN, "rtdp.agent.tool_call"]
    for s in children:
        assert s.trace_id == parent.trace_id
        assert s.parent is parent


def test_model_call_spans_without_a_parent_are_separate_traces(spans):
    # Documented limit: with no enclosing request span, each model call is its own root trace.
    finished, _ = spans
    script = [_calls(("c1", "flights", {"icao24": "abc"})), AIMessage(content="done")]
    _run("q", _NamedScriptedModel(script), _flights_executor())
    model_spans = _model_spans(finished)
    assert [s.parent for s in model_spans] == [None, None]
    assert model_spans[0].trace_id != model_spans[1].trace_id


def test_spans_carry_no_prompt_answer_or_row_content(spans):
    finished, fake_span = spans
    _demo_run(fake_span)
    assert {s.name for s in finished} >= {_MODEL_SPAN, "rtdp.agent.tool_call"}
    for s in finished:
        for value in s.attrs.values():
            for secret in ("QSECRET", "ASECRET", "SECRETROW1"):
                assert secret not in str(value), (s.name, value)
    for s in _model_spans(finished):
        assert set(s.attrs) <= _ALLOWED_MODEL_ATTRS


def test_model_call_span_records_error_type_and_reraises(spans):
    finished, _ = spans
    script = [_calls(("c1", "flights", {}))]  # no final turn scripted
    with pytest.raises(IndexError, match="ran out of scripted responses"):
        _run("q", _NamedScriptedModel(script), _FakeExecutor({"flights": _CANNED}))
    model_spans = _model_spans(finished)
    assert len(model_spans) == 2
    assert "error.type" not in model_spans[0].attrs
    assert model_spans[-1].attrs["error.type"] == "IndexError"
    # The message stays off the span (asserted with a real tracer in tests/test_telemetry.py).
    assert all(s.redact_errors for s in model_spans)


@pytest.mark.parametrize("block_otel_import", [False, True])
def test_agent_unchanged_and_otel_free_when_telemetry_off(monkeypatch, block_otel_import):
    monkeypatch.setattr(telemetry, "_tracing_ready", False)
    had_otel = "opentelemetry" in sys.modules
    if block_otel_import:
        monkeypatch.setitem(sys.modules, "opentelemetry", None)  # any import attempt would fail

    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    rtdp_logger = logging.getLogger("rtdp")  # direct handler: works even with propagate=False
    rtdp_logger.addHandler(handler)
    try:
        script = [
            _calls(("c1", "flights", {"icao24": "abc"}), usage=_usage(30)),
            AIMessage(content="There is 1 record for abc.", usage_metadata=_usage(12)),
        ]
        result = _run("how many for abc?", _NamedScriptedModel(script), _flights_executor("X"))
    finally:
        rtdp_logger.removeHandler(handler)

    assert result.complete is True
    assert result.answer == "There is 1 record for abc."
    assert result.turns == 2
    assert result.tokens == 42
    assert result.citation_line() == "Sources: GET /flights @ snapshot 42"
    assert not [r for r in records if "failed to start span" in r.getMessage()]
    if not block_otel_import and not had_otel:
        assert "opentelemetry" not in sys.modules


def test_model_call_span_takes_the_model_name_from_the_real_client(spans, monkeypatch):
    # The production client, built offline from settings; only its network call is replaced.
    from langchain_core.outputs import ChatGeneration, ChatResult

    from rtdp.agent.runtime import build_llm_client
    from rtdp.config import Settings

    settings = Settings(
        _env_file=None,
        agent_base_url="http://127.0.0.1:9/v1",
        agent_model="claude-haiku-5-5",
        agent_api_key="dummy",
    )
    llm = build_llm_client(settings)
    reply = AIMessage(
        content="ok",
        usage_metadata=_usage(9),
        response_metadata={"model_name": "claude-haiku-5-5-20261001"},
    )

    def offline_generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=reply)])

    monkeypatch.setattr(type(llm), "_generate", offline_generate)
    result = _run("q", llm, _FakeExecutor({}))
    assert result.answer == "ok"
    (model_span,) = [s for s in spans[0] if s.name.startswith("chat")]
    assert model_span.name == "chat claude-haiku-5-5"
    assert model_span.attrs["gen_ai.request.model"] == "claude-haiku-5-5"
    assert model_span.attrs["gen_ai.response.model"] == "claude-haiku-5-5-20261001"


def test_agent_run_imports_no_opentelemetry_in_a_fresh_interpreter():
    # A fresh interpreter, so modules loaded by other tests cannot hide an import. The run itself
    # must import nothing from opentelemetry. (When the [otel] extra is installed, importing
    # langsmith already loads opentelemetry.sdk.trace for a type: langsmith/client.py, guarded by
    # `except ImportError`. That predates the model-call span and sets up no tracing.)
    code = textwrap.dedent(
        """
        import sys
        from langchain_core.messages import AIMessage
        from rtdp.agent.llm import ScriptedChatModel
        from rtdp.agent.loop import run_agent
        from rtdp.agent.tools import static_registry
        def otel():
            return {m for m in sys.modules if m.split(".")[0] == "opentelemetry"}
        before = otel()
        result = run_agent(
            "q", llm=ScriptedChatModel([AIMessage(content="ok")]), executor=None,
            tools=static_registry().definitions(),
        )
        assert result.answer == "ok"
        print(sorted(otel() - before))
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_memory_spans_equal_summed_turns(spans):
    finished, _ = spans
    llm = _NamedScriptedModel(
        [_calls(("c1", "flights", {})), AIMessage(content="A1"), AIMessage(content="A2")]
    )
    saver = InMemorySaver()
    r1 = _ask(saver, "t", "Q1", llm)
    r2 = _ask(saver, "t", "Q2", llm)
    assert len(_model_spans(finished)) == r1.turns + r2.turns == 3


# --- opt-in text streaming (stream_text) -------------------------------------------------------
def _stream_run(llm, executor=None, **kw):
    events: list[tuple[str, object]] = []
    executor = executor or _FakeExecutor({"flights": _ok()})
    result = _run(
        "q",
        llm,
        executor,
        on_event=lambda kind, payload: events.append((kind, payload)),
        stream_text=True,
        **kw,
    )
    return result, events


def _text_of(events, turn):
    return "".join(p["text"] for k, p in events if k == "text" and p["turn"] == turn)


def test_stream_text_requires_on_event():
    with pytest.raises(ValueError, match="on_event"):
        _run("q", ScriptedChatModel([AIMessage(content="x")]), _FakeExecutor({}), stream_text=True)


def test_stream_text_streams_preamble_and_final_answer_by_turn():
    script = [
        AIMessage(
            content="Let me look. ",
            tool_calls=[tool_call(name="flights", args={}, id="c1")],
        ),
        AIMessage(content="Two flights are up."),
    ]
    result, events = _stream_run(ScriptedChatModel(script))
    assert result.complete and result.turns == 2
    assert _text_of(events, 1) == "Let me look. "
    assert _text_of(events, 2) == result.answer == "Two flights are up."


def test_text_is_delivered_before_the_last_model_call():
    seen: list[int] = []
    events: list[tuple[str, object]] = []
    script = [
        AIMessage(
            content="Looking now. ",
            tool_calls=[tool_call(name="flights", args={}, id="c1")],
        ),
        AIMessage(content="done"),
    ]
    inner = ScriptedChatModel(script)

    def respond(messages):
        seen.append(len(events))
        return inner._generate(messages).generations[0].message

    _run(
        "q",
        ScriptedChatModel(respond),
        _FakeExecutor({"flights": _ok()}),
        on_event=lambda kind, payload: events.append((kind, payload)),
        stream_text=True,
    )
    assert len(seen) == 2 and seen[-1] > 0


def test_refusal_under_streaming_keeps_fixed_answer_and_streamed_fragment_is_a_draft():
    script = [
        _calls(("c1", "flights", {})),
        AIMessage(content="M", response_metadata={"finish_reason": "content_filter"}),
    ]
    result, events = _stream_run(ScriptedChatModel(script))
    assert result.complete is False
    assert result.error == "model refused (content_filter)"
    assert result.answer == "Stopped: the model declined to answer."
    # The fragment WAS streamed; it is a draft, not the answer.
    assert _text_of(events, 2) == "M"


def _two_questions(stream):
    llm = ScriptedChatModel(
        [
            AIMessage(
                content="Checking. ",
                tool_calls=[tool_call(name="flights", args={}, id="c1")],
            ),
            AIMessage(content="A1 text"),
            AIMessage(content="A2 text"),
        ]
    )
    saver, out = InMemorySaver(), []
    for thread_q in ("Q1", "Q2"):
        kw = {"on_event": lambda *_: None, "stream_text": True} if stream else {}
        r = _ask(saver, "t", thread_q, llm, **kw)
        out.append((r.answer, r.turns, r.provenance, r.complete))
    return out


def test_streamed_and_plain_runs_agree_on_one_checkpointed_thread():
    assert _two_questions(stream=True) == _two_questions(stream=False)


def test_tool_crash_is_contained_under_streaming():
    def down(_request):
        raise httpx.ConnectError("down")

    crashing = ApiToolExecutor(
        "http://test", httpx.Client(transport=httpx.MockTransport(down)), static_registry()
    )
    llm = ScriptedChatModel([_calls(("c1", "flights", {})), AIMessage(content="A1")])
    result, events = _stream_run(llm, crashing)
    assert result.complete and result.answer == "A1"
    results = [p for k, p in events if k == "tool_result"]
    assert len(results) == 1 and results[0].ok is False


_TRUNCATED = '{"min_lat": 47.0, '


def _truncated_call_script():
    return [
        AIMessage(
            content="",
            invalid_tool_calls=[
                invalid_tool_call(name="flights_bbox", args=_TRUNCATED, id="b1", error="bad")
            ],
        ),
        AIMessage(content="done"),
    ]


_BBOX = ToolResult("flights_bbox", "GET /flights/bbox", {}, ok=True, snapshot_id=1, data={})


def test_truncated_tool_call_json_degrades_to_empty_args_when_not_streamed():
    executor = _FakeExecutor({"flights_bbox": _BBOX})
    _run("q", ScriptedChatModel(_truncated_call_script()), executor)
    assert executor.calls == [("flights_bbox", {})]


def test_truncated_tool_call_json_keeps_the_partial_dict_when_streamed():
    # Documented behaviour: LangChain merges streamed tool-call chunks with a partial-JSON parser,
    # so a truncated payload arrives as the parsed prefix, not as an invalid call degraded to {}.
    executor = _FakeExecutor({"flights_bbox": _BBOX})
    _stream_run(ScriptedChatModel(_truncated_call_script()), executor)
    assert executor.calls == [("flights_bbox", {"min_lat": 47.0})]


class _NoStreamModel(ScriptedChatModel):
    def _stream(self, *args, **kwargs):
        raise AssertionError("streaming path used without stream_text")


def test_default_run_never_uses_the_streaming_path():
    llm = _NoStreamModel([_calls(("c1", "flights", {})), AIMessage(content="done")])
    result = _run("q", llm, _FakeExecutor({"flights": _ok()}), on_event=lambda *_: None)
    assert result.complete and result.answer == "done"


@pytest.mark.parametrize(
    ("stop_on", "executions"), [("text", 0), ("tool_call", 0), ("tool_result", 2)]
)
def test_raised_on_event_stops_the_streamed_run(stop_on, executions):
    # A disconnect stops the run at the next event; calls already issued in one reply may still run.
    class _Gone(BaseException):
        pass

    def on_event(kind, payload):
        if kind == stop_on:
            raise _Gone

    llm = ScriptedChatModel(
        [
            AIMessage(
                content="Look. ",
                tool_calls=[tool_call(name="flights", args={}, id=i) for i in ("c1", "c2")],
            ),
            AIMessage(content="done"),
        ]
    )
    executor = _FakeExecutor({"flights": _ok()})
    with pytest.raises(_Gone):
        _run("q", llm, executor, on_event=on_event, stream_text=True)
    assert len(executor.calls) == executions
    assert len(llm.calls) == 1


# --- model-view history window -----------------------------------------------------------------
def _three_questions(**kw):
    llm = ScriptedChatModel(
        [m for n in (1, 2, 3) for m in (_calls((f"c{n}", "flights", {})), AIMessage(f"A{n}"))]
    )
    saver = InMemorySaver()
    results = [_ask(saver, "t", f"Q{n}", llm, **kw) for n in (1, 2, 3)]
    return llm, results


def test_history_window_shows_last_question_and_answer_only():
    llm, results = _three_questions(history_questions=1)
    first, second = llm.calls[-2], llm.calls[-1]
    assert "Q1" not in _texts(first) and "A1" not in _texts(first)
    assert {"Q2", "A2", "Q3"} <= set(_texts(first))
    assert not [m for m in first if isinstance(m, ToolMessage)]
    assert not [m for m in first if isinstance(m, AIMessage) and m.tool_calls]
    # the current question's own call and result are visible to its second model call
    assert [m.tool_calls[0]["id"] for m in second if isinstance(m, AIMessage) and m.tool_calls] == [
        "c3"
    ]
    assert [m.tool_call_id for m in second if isinstance(m, ToolMessage)] == ["c3"]
    assert [p.endpoint for p in results[2].provenance] == ["GET /flights"]


def test_history_window_none_keeps_full_history():
    llm, _ = _three_questions()
    assert {"c1", "c2"} <= {m.tool_call_id for m in llm.calls[-2] if isinstance(m, ToolMessage)}


def test_history_window_zero_shows_only_current_question():
    llm, _ = _three_questions(history_questions=0)
    assert [m.content for m in llm.calls[-2] if isinstance(m, HumanMessage)] == ["Q3"]
    assert "A2" not in _texts(llm.calls[-2])


def test_history_window_with_fewer_earlier_answers_than_window_keeps_them_all():
    llm = ScriptedChatModel([AIMessage(f"A{n}") for n in range(1, 6)])
    saver = InMemorySaver()
    for n in range(1, 6):
        _ask(saver, "t", f"Q{n}", llm, history_questions=3)
        humans = [m.content for m in llm.calls[n - 1] if isinstance(m, HumanMessage)]
        assert humans == [f"Q{j}" for j in range(max(1, n - 3), n + 1)]


# --- gated tools: human approval pause/resume --------------------------------------------------

GATED = {
    "type": "function",
    "function": {
        "name": "refresh",
        "description": "Propose a refresh.",
        "parameters": {"type": "object", "properties": {}},
    },
}
_FLIGHTS = ToolResult("flights", "GET /flights", {}, ok=True, snapshot_id=1, data={})
_APPROVE = {"type": "approve"}
_REJECT = {"type": "reject"}


class _Gate:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> ToolResult:
        self.calls += 1
        return ToolResult("refresh", "demo:refresh", {}, ok=True, snapshot_id=5, data={})


def _segment(llm, executor, gate, saver, question="refresh it", **kw):
    """One run_agent call = one freshly compiled agent on the shared saver and thread."""
    return _run(
        question,
        llm,
        executor,
        checkpointer=saver,
        thread_id="t",
        gated_tools=[(GATED, gate)],
        **kw,
    )


def _resume_with(result, decision):
    return {a["id"]: decision for a in result.approvals}


def test_gated_call_pauses_without_running_the_tool():
    llm = ScriptedChatModel([_calls(("g1", "refresh", {}))])
    gate = _Gate()
    result = _segment(llm, _FakeExecutor({}), gate, InMemorySaver())
    assert result.complete is False and result.error is None
    assert result.answer == "Waiting for approval."
    assert [(a["name"], a["tool_call_id"]) for a in result.approvals] == [("refresh", "g1")]
    assert gate.calls == 0


def test_approve_runs_the_tool_once_and_cites_it():
    llm = ScriptedChatModel([_calls(("g1", "refresh", {})), AIMessage(content="Refreshed.")])
    gate, saver = _Gate(), InMemorySaver()
    paused = _segment(llm, _FakeExecutor({}), gate, saver)
    result = _segment(llm, _FakeExecutor({}), gate, saver, resume=_resume_with(paused, _APPROVE))
    assert result.complete is True and result.approvals is None
    assert result.answer == "Refreshed." and gate.calls == 1
    assert [p.endpoint for p in result.provenance] == ["demo:refresh"]


def test_reject_runs_nothing_and_the_model_sees_the_rejection():
    llm = ScriptedChatModel([_calls(("g1", "refresh", {})), AIMessage(content="Okay, not done.")])
    gate, saver = _Gate(), InMemorySaver()
    paused = _segment(llm, _FakeExecutor({}), gate, saver)
    result = _segment(llm, _FakeExecutor({}), gate, saver, resume=_resume_with(paused, _REJECT))
    assert result.complete is True and gate.calls == 0
    tool_messages = [m for m in llm.calls[-1] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in tool_messages] == ["g1"]
    assert tool_messages[0].status == "error"


def test_ungated_sibling_call_runs_once_across_pause_and_resume():
    llm = ScriptedChatModel(
        [
            _calls(("f1", "flights", {}), ("g1", "refresh", {})),
            AIMessage(content="Done."),
        ]
    )
    executor, gate, saver = _FakeExecutor({"flights": _FLIGHTS}), _Gate(), InMemorySaver()
    paused = _segment(llm, executor, gate, saver)
    result = _segment(llm, executor, gate, saver, resume=_resume_with(paused, _APPROVE))
    assert result.complete is True and gate.calls == 1
    assert [name for name, _ in executor.calls] == ["flights"]
    # the sibling's artifact is reloaded from the checkpoint as a dict, so this guards that path
    assert [p.endpoint for p in result.provenance] == ["GET /flights", "demo:refresh"]


def test_two_gated_calls_in_one_turn_run_at_most_once():
    llm = ScriptedChatModel(
        [_calls(("g1", "refresh", {}), ("g2", "refresh", {})), AIMessage(content="Done.")]
    )
    gate, saver = _Gate(), InMemorySaver()
    result = _segment(llm, _FakeExecutor({}), gate, saver)
    ids = [a["id"] for a in result.approvals]
    resume = {ids[0]: _APPROVE, **{i: _REJECT for i in ids[1:]}}
    result = _segment(llm, _FakeExecutor({}), gate, saver, resume=resume)
    while result.approvals:  # a second interrupt may surface after the first decision
        result = _segment(llm, _FakeExecutor({}), gate, saver, resume=_resume_with(result, _REJECT))
    assert gate.calls == 1 and result.complete is True
    messages = saver.get_tuple({"configurable": {"thread_id": "t"}}).checkpoint["channel_values"][
        "messages"
    ]
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    assert answered == {"g1", "g2"}


def test_resume_with_wrong_ids_or_on_a_finished_thread_raises():
    llm = ScriptedChatModel([_calls(("g1", "refresh", {})), AIMessage(content="Done.")])
    gate, saver = _Gate(), InMemorySaver()
    paused = _segment(llm, _FakeExecutor({}), gate, saver)
    with pytest.raises(ValueError, match="pending"):
        _segment(llm, _FakeExecutor({}), gate, saver, resume={"stale": _APPROVE})
    assert gate.calls == 0
    resume = _resume_with(paused, _APPROVE)
    _segment(llm, _FakeExecutor({}), gate, saver, resume=resume)
    with pytest.raises(ValueError, match="pending"):
        _segment(llm, _FakeExecutor({}), gate, saver, resume=resume)
    assert gate.calls == 1


def test_gated_tools_and_resume_require_a_checkpointer():
    llm = ScriptedChatModel([])
    with pytest.raises(ValueError, match="checkpointer"):
        _run("q", llm, _FakeExecutor({}), gated_tools=[(GATED, _Gate())])
    with pytest.raises(ValueError, match="checkpointer"):
        _run("q", llm, _FakeExecutor({}), resume={"x": _APPROVE})


def test_resume_gets_only_the_turns_the_pause_left_over():
    llm = ScriptedChatModel(
        [
            _calls(("f1", "flights", {})),
            _calls(("f2", "flights", {})),
            _calls(("g1", "refresh", {})),
            AIMessage(content="Done."),
        ]
    )
    executor, gate, saver = _FakeExecutor({"flights": _FLIGHTS}), _Gate(), InMemorySaver()
    paused = _segment(llm, executor, gate, saver, max_turns=3)
    assert paused.turns == 3 and paused.approvals
    result = _segment(
        llm, executor, gate, saver, max_turns=3, resume=_resume_with(paused, _APPROVE)
    )
    assert result.complete is True and result.answer == "Done." and result.turns == 1
    assert [p.endpoint for p in result.provenance] == [
        "GET /flights",
        "GET /flights",
        "demo:refresh",
    ]


def test_resume_gets_only_the_tool_calls_the_pause_left_over():
    llm = ScriptedChatModel(
        [
            _calls(("f1", "flights", {})),
            _calls(("g1", "refresh", {})),
            _calls(("f2", "flights", {})),
            AIMessage(content="never reached"),
        ]
    )
    executor, gate, saver = _FakeExecutor({"flights": _FLIGHTS}), _Gate(), InMemorySaver()
    paused = _segment(llm, executor, gate, saver, max_tool_calls=2)
    result = _segment(
        llm, executor, gate, saver, max_tool_calls=2, resume=_resume_with(paused, _APPROVE)
    )
    assert result.complete is False and result.error == "max_tool_calls exhausted"
    assert gate.calls == 1 and [name for name, _ in executor.calls] == ["flights"]


def test_without_gated_tools_a_refresh_call_goes_to_the_unknown_tool_path():
    llm = ScriptedChatModel([_calls(("g1", "refresh_map", {})), AIMessage(content="Cannot.")])
    executor = _FakeExecutor(
        {"refresh_map": ToolResult("refresh_map", "unknown:refresh_map", {}, False)}
    )
    result = _run("refresh", llm, executor, checkpointer=InMemorySaver(), thread_id="t")
    assert result.complete is True and result.approvals is None
    assert executor.calls == [("refresh_map", {})]
