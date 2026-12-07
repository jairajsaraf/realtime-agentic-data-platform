"""Agent loop on LangChain ``create_agent``: question -> read-only tool calls -> grounded answer.

Pure orchestration. The loop depends only on an injected LangChain chat model and an executor
exposing ``execute(name, arguments) -> ToolResult``, so tests drive it with a scripted model and a
fake/mock executor — no network. Provenance (endpoint + snapshot id per tool call) is collected
from the ``ToolResult`` artifacts attached to the tool messages, never from model text, so an
answer's citations are guaranteed regardless of what the model writes.

Two independent budgets bound the loop, enforced by LangChain's built-in limit middleware:
``max_turns`` caps model round-trips (``ModelCallLimitMiddleware``), and ``max_tool_calls`` caps
total tool executions per question (``ToolCallLimitMiddleware``) — so even a single model response
that emits many tool calls cannot exceed the configured tool-call budget. :class:`_LoopGuard` adds
what the built-ins do not: it stops the run as soon as the tool budget has blocked a call (instead
of granting the model another turn), counts turns and tokens, degrades malformed tool-call JSON to
``{}`` for the executor's own validation, and routes unknown tool names to the executor so the
attempt is recorded like any other tool result. ``stream_text=True`` opts in to streaming the
model's text to ``on_event`` as it is generated.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING, Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    HumanInTheLoopMiddleware,
    ModelCallLimitMiddleware,
    ModelResponse,
    ToolCallLimitMiddleware,
    hook_config,
)
from langchain.agents.middleware.tool_call_limit import ToolCallLimitState
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.tool import tool_call as make_tool_call
from langchain_core.tools import StructuredTool
from langgraph.types import Command
from langsmith import tracing_context

from ..telemetry import model_call_span, record_model_reply
from .prompts import SYSTEM_PROMPT
from .tools import ToolResult

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

_TOOL_BUDGET_ANSWER = "Stopped: reached the per-question tool-call budget."
_TURN_BUDGET_ANSWER = "Stopped: reached the tool-call budget before producing a final answer."
_REFUSAL_ANSWER = "Stopped: the model declined to answer."
_TOOL_RESULT_FIELDS = {f.name for f in fields(ToolResult)}
_ALL_TOOLS_KEY = "__all__"  # ToolCallLimitMiddleware's count key when no tool_name filter is set


@dataclass
class Provenance:
    endpoint: str
    snapshot_id: int | None


@dataclass
class AgentResult:
    answer: str
    provenance: list[Provenance] = field(default_factory=list)
    turns: int = 0
    complete: bool = True
    error: str | None = None
    tokens: int | None = None  # summed total_tokens across turns when the endpoint reports usage
    approvals: list[dict] | None = None  # pending gated-tool approvals; the run is paused

    def citation_line(self) -> str:
        """A deterministic 'Sources: ...' line built from the tool results, not the model text."""
        if not self.provenance:
            return "Sources: (no tool calls)"
        parts: list[str] = []
        seen: set[tuple[str, int | None]] = set()
        for prov in self.provenance:
            key = (prov.endpoint, prov.snapshot_id)
            if key in seen:
                continue
            seen.add(key)
            snap = f" @ snapshot {prov.snapshot_id}" if prov.snapshot_id is not None else ""
            parts.append(f"{prov.endpoint}{snap}")
        return "Sources: " + "; ".join(parts)


def _as_tool(definition: dict, executor) -> StructuredTool:
    """An OpenAI-style tool definition -> a LangChain tool that runs through ``executor``.

    The JSON-schema ``parameters`` are handed to the model as-is; LangChain does not validate
    dict schemas, so the executor still validates and coerces arguments exactly as before. The
    :class:`ToolResult` rides along as the message artifact (``content_and_artifact``).
    """
    fn = definition["function"]
    name = fn["name"]

    def call(**arguments: Any) -> tuple[str, ToolResult]:
        result = executor.execute(name, arguments)
        return result.to_content(), result

    return StructuredTool(
        name=name,
        description=fn.get("description") or name,
        args_schema=fn.get("parameters") or {"type": "object", "properties": {}},
        func=call,
        response_format="content_and_artifact",
    )


def _as_gated_tool(definition: dict, run: Callable[[], ToolResult]) -> StructuredTool:
    """A gated tool: runs ``run()`` (model arguments ignored) once a person approves the call."""
    fn = definition["function"]

    def call(**_: Any) -> tuple[str, ToolResult]:
        result = run()
        return result.to_content(), result

    return StructuredTool(
        name=fn["name"],
        description=fn.get("description") or fn["name"],
        args_schema=fn.get("parameters") or {"type": "object", "properties": {}},
        func=call,
        response_format="content_and_artifact",
    )


def _degrade_invalid_tool_calls(message: AIMessage) -> AIMessage:
    """Turn calls whose JSON arguments failed to parse into calls with ``{}`` arguments.

    LangChain records malformed arguments as ``invalid_tool_calls`` and would end the run on
    them; the executor's own validation (missing required params, type errors) answers instead.

    Ordering: LangChain parses well-formed and malformed calls into separate lists and keeps no
    record of how they interleaved on the wire, so degraded calls run after the well-formed calls
    of the same response. Under a tool budget that runs out within that response, the
    well-formed calls are the ones that run (the pre-LangChain loop kept wire order).
    """
    if not message.invalid_tool_calls:
        return message
    degraded = [
        make_tool_call(name=bad.get("name") or "", args={}, id=bad.get("id") or "")
        for bad in message.invalid_tool_calls
    ]
    return message.model_copy(
        update={"tool_calls": [*message.tool_calls, *degraded], "invalid_tool_calls": []}
    )


class _LoopGuard(AgentMiddleware):
    """Per-run accounting + the behaviours the built-in limit middleware does not provide."""

    state_schema = ToolCallLimitState  # read the run's tool-call count kept by the limiter

    def __init__(
        self,
        executor,
        max_tool_calls: int | None,
        on_event: Callable[[str, object], None] | None,
    ) -> None:
        super().__init__()
        self._executor = executor
        self._max_tool_calls = max_tool_calls
        self._on_event = on_event
        self.turns = 0
        self.tokens: int | None = None
        self.last_reply: AIMessage | None = None
        self.tool_budget_hit = False

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime) -> dict[str, Any] | None:
        # The limiter counts every attempted call, blocked ones included: a count above the
        # budget means a call was refused, so stop now rather than give the model another turn.
        if self._max_tool_calls is None:
            return None
        attempted = (state.get("run_tool_call_count") or {}).get(_ALL_TOOLS_KEY, 0)
        if attempted > self._max_tool_calls:
            self.tool_budget_hit = True
            return {"jump_to": "end"}
        return None

    def wrap_model_call(self, request, handler):
        # One trace span per model call (no-op unless telemetry is on). This middleware is the
        # outermost, so the span covers the whole call and the count of spans equals `turns`.
        with model_call_span(getattr(request.model, "model_name", None)) as call_span:
            try:
                response = handler(request)
            except Exception as exc:
                call_span.set_attribute("error.type", type(exc).__qualname__)
                raise
            result = []
            for message in response.result:
                if isinstance(message, AIMessage):
                    message = _degrade_invalid_tool_calls(message)
                    usage = message.usage_metadata
                    if usage and isinstance(usage.get("total_tokens"), int):
                        self.tokens = (self.tokens or 0) + usage["total_tokens"]
                    record_model_reply(call_span, usage, message.response_metadata)
                    self.last_reply = message
                result.append(message)
        self.turns += 1
        return ModelResponse(result=result, structured_response=response.structured_response)

    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        if self._on_event is not None:
            self._on_event("tool_call", call)
        if request.tool is None:
            # Unknown tool name: the executor answers (and records `unknown:<name>`), so the
            # attempt carries provenance like any other tool result.
            result = self._executor.execute(call["name"], call.get("args") or {})
            message = ToolMessage(
                content=result.to_content(),
                artifact=result,
                tool_call_id=call["id"],
                name=call["name"],
            )
        else:
            message = handler(request)
        if self._on_event is not None:
            self._on_event("tool_result", getattr(message, "artifact", None))
        return message


class _TextTap(BaseCallbackHandler):
    """The tap methods make langchain's ``_should_stream`` pick the model's streaming path;
    ``raise_error`` lets an ``on_event`` exception (e.g. a closed client) stop the run."""

    run_inline = True
    raise_error = True

    def __init__(self, guard: _LoopGuard, on_event: Callable[[str, object], None]) -> None:
        self._guard = guard
        self._on_event = on_event

    def tap_output_iter(self, run_id, output):
        return output

    def tap_output_aiter(self, run_id, output):
        return output

    def on_llm_new_token(self, token, *, chunk=None, **kwargs):
        if chunk is not None:
            text = chunk.message.text
        else:
            text = token if isinstance(token, str) else ""
        if text:
            self._on_event("text", {"turn": self._guard.turns + 1, "text": text})


def _is_refusal(message: AIMessage) -> bool:
    """Chat Completions finish_reason, or the Responses API form (langchain-openai base.py):
    incomplete_details.reason in response_metadata, or a "refusal" content block."""
    meta = message.response_metadata
    if meta.get("finish_reason") == "content_filter":
        return True
    if (meta.get("incomplete_details") or {}).get("reason") == "content_filter":
        return True
    return isinstance(message.content, list) and any(
        isinstance(b, dict) and b.get("type") == "refusal" for b in message.content
    )


def _reply_text(message: AIMessage) -> str:
    return message.content if isinstance(message.content, str) else message.text


class _HistoryWindow(AgentMiddleware):
    """Show the model only the last N earlier questions as question + final answer.

    Earlier tool calls and results never reach the model; state and provenance are untouched.
    """

    def __init__(self, questions: int) -> None:
        super().__init__()
        self._questions = questions

    def wrap_model_call(self, request, handler):
        messages = request.messages
        starts = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
        if not starts:
            return handler(request)
        kept = []
        for a, b in zip(starts, starts[1:], strict=False):
            answers = [
                m
                for m in messages[a:b]
                if isinstance(m, AIMessage) and not m.tool_calls and _reply_text(m)
            ]
            if answers:
                kept.append([messages[a], answers[-1]])
        kept = kept[max(0, len(kept) - self._questions) :] if self._questions else []
        flat = [m for group in kept for m in group]
        return handler(request.override(messages=[*flat, *messages[starts[-1] :]]))


def run_agent(
    question: str,
    *,
    llm: BaseChatModel,
    executor,
    tools: list[dict],
    max_turns: int = 6,
    max_tool_calls: int | None = None,
    system_prompt: str = SYSTEM_PROMPT,
    on_event: Callable[[str, object], None] | None = None,
    stream_text: bool = False,
    checkpointer=None,
    thread_id: str | None = None,
    history_questions: int | None = None,
    gated_tools: list[tuple[dict, Callable[[], ToolResult]]] | None = None,
    resume: dict[str, dict] | None = None,
    trace_context=None,
) -> AgentResult:
    """Run the tool-calling agent until the model gives a final answer or a budget is spent.

    ``max_turns`` caps model round-trips; ``max_tool_calls`` (when set) caps total tool
    executions across the whole question, enforced per individual call so a single multi-call
    response cannot overshoot it. Tool calls run one at a time, in the order the model gave them.

    ``stream_text`` streams the model's text to ``on_event`` as ``("text", {"turn", "text"})``;
    text of a turn that ended in tool calls is preamble. On a complete run the chunks of turn
    ``result.turns`` concatenate to ``result.answer``; budget stops and refusals return their
    fixed answer (already-streamed text is a draft, not the answer).

    An optional ``checkpointer`` plus ``thread_id`` give multi-question memory: later questions on
    the same thread see earlier messages. Budgets, turns, tokens and provenance stay per question.
    ``history_questions`` (when set) limits what the model sees to that many earlier questions,
    each as its question and final answer only; stored state is unchanged.

    ``gated_tools`` (definition + no-arg callable; needs a checkpointer) are tools a person must
    approve. When the model calls one the run pauses: the result is incomplete and ``approvals``
    lists the pending interrupts. A later call on the same thread with ``resume`` (interrupt id
    -> ``{"type": "approve" | "reject"}``) continues it; ``question`` is then ignored and the
    turn and tool-call budgets are what the paused part of the question left over.
    """
    if checkpointer is not None and thread_id is None:
        raise ValueError("thread_id is required when a checkpointer is given")
    if stream_text and on_event is None:
        raise ValueError("on_event is required when stream_text is set")
    if (gated_tools or resume is not None) and checkpointer is None:
        raise ValueError("a checkpointer is required for gated_tools and resume")
    if resume is not None:
        saved = checkpointer.get_tuple({"configurable": {"thread_id": thread_id}})
        messages = saved.checkpoint["channel_values"].get("messages", []) if saved else []
        start = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=0)
        asked = [m for m in messages[start:] if isinstance(m, AIMessage)]
        max_turns = max(1, max_turns - len(asked))
        if max_tool_calls is not None:
            max_tool_calls = max(0, max_tool_calls - sum(len(m.tool_calls) for m in asked))
    guard = _LoopGuard(executor, max_tool_calls, on_event)
    middleware: list[AgentMiddleware] = [
        guard,  # first, so a spent tool budget is reported ahead of a spent turn budget
        ModelCallLimitMiddleware(run_limit=max_turns, exit_behavior="end"),
    ]
    if history_questions is not None:
        middleware.insert(1, _HistoryWindow(history_questions))
    if max_tool_calls is not None:
        middleware.append(
            ToolCallLimitMiddleware(run_limit=max_tool_calls, exit_behavior="continue")
        )
    all_tools = [_as_tool(definition, executor) for definition in tools]
    if gated_tools:
        all_tools += [_as_gated_tool(definition, run) for definition, run in gated_tools]
        middleware.append(
            HumanInTheLoopMiddleware(
                interrupt_on={
                    d["function"]["name"]: {"allowed_decisions": ["approve", "reject"]}
                    for d, _ in gated_tools
                },
                interrupt_mode="per_call",
            )
        )
    agent = create_agent(
        llm,
        all_tools,
        system_prompt=system_prompt,
        middleware=middleware,
        checkpointer=checkpointer,
    )
    config = {
        "max_concurrency": 1,  # sequential tool execution, as before
        # A ceiling on graph steps only; the budgets above are what stop the loop.
        "recursion_limit": (max_turns + 1) * (2 * len(middleware) + 3) + 1,
    }
    if stream_text:
        config["callbacks"] = [_TextTap(guard, on_event)]
    if checkpointer is not None:
        config["configurable"] = {"thread_id": thread_id}
    # Never ship prompts or tool data to LangSmith, whatever LANGSMITH_* says in the environment,
    # unless the caller passes an explicit context (runtime.py, only when a key is configured).
    with trace_context if trace_context is not None else tracing_context(enabled=False):
        if resume is not None:
            pending = {i.id for i in agent.get_state(config).interrupts}
            if pending != set(resume):
                raise ValueError("resume ids do not match the pending interrupts")
            state = agent.invoke(Command(resume=resume), config=config)
            prior = None
        else:
            prior = (
                len(agent.get_state(config).values.get("messages", []))
                if checkpointer is not None
                else 0
            )
            state = agent.invoke({"messages": [HumanMessage(question)]}, config=config)

    messages = state["messages"]
    if prior is None:  # a resumed run's provenance covers the whole question
        prior = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=0)
    provenance = []
    for message in messages[prior:]:
        if isinstance(message, ToolMessage):
            art = message.artifact
            if isinstance(art, dict):  # a checkpoint reload turns the dataclass into a dict
                art = ToolResult(**art) if art.keys() == _TOOL_RESULT_FIELDS else None
            if isinstance(art, ToolResult):
                provenance.append(Provenance(art.endpoint, art.snapshot_id))
    if state.get("__interrupt__"):
        return AgentResult(
            answer="Waiting for approval.",
            provenance=provenance,
            turns=guard.turns,
            complete=False,
            error=None,
            tokens=guard.tokens,
            approvals=[
                {
                    "id": i.id,
                    "name": i.value["name"],
                    "args": i.value["args"],
                    "tool_call_id": i.value["tool_call_id"],
                }
                for i in state["__interrupt__"]
            ],
        )
    if guard.tool_budget_hit:
        return AgentResult(
            answer=_TOOL_BUDGET_ANSWER,
            provenance=provenance,
            turns=guard.turns,
            complete=False,
            error="max_tool_calls exhausted",
            tokens=guard.tokens,
        )
    reply = guard.last_reply
    # OpenAI-compatible endpoints report a safety refusal as finish_reason "content_filter"; the
    # text is then a cut-off fragment, not an answer.
    if reply is not None and _is_refusal(reply):
        return AgentResult(
            answer=_REFUSAL_ANSWER,
            provenance=provenance,
            turns=guard.turns,
            complete=False,
            error="model refused (content_filter)",
            tokens=guard.tokens,
        )
    if reply is not None and not reply.tool_calls:
        return AgentResult(
            answer=_reply_text(reply),
            provenance=provenance,
            turns=guard.turns,
            complete=True,
            tokens=guard.tokens,
        )
    return AgentResult(
        answer=_TURN_BUDGET_ANSWER,
        provenance=provenance,
        turns=guard.turns,
        complete=False,
        error="max_turns exhausted",
        tokens=guard.tokens,
    )
