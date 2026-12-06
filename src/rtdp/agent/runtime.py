"""Wiring/factories for the Stage D agent (kept apart from the pure loop/tool logic).

Builds the httpx client, the tool registry (from the live OpenAPI schema, falling back to the
static registry), the API tool executor, and the LLM client — all from
:class:`rtdp.config.Settings`. Configuration flows only through ``Settings``; there are no ad-hoc
environment reads here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING

from ..config import Settings
from . import docs
from .loop import AgentResult, run_agent
from .tools import (
    ApiToolExecutor,
    ToolRegistry,
    ToolResult,
    build_registry_from_openapi,
    load_openapi,
    static_registry,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

# Sent when no key is configured (e.g. a local endpoint without auth). Passing it explicitly stops
# the OpenAI client from falling back to OPENAI_API_KEY in the environment, which would otherwise
# forward that key to whatever endpoint RTDP_AGENT_BASE_URL points at.
_NO_API_KEY = "not-configured"


def build_http_client(settings: Settings):
    """An ``httpx.Client`` for calling the read API (timeout from settings)."""
    import httpx

    return httpx.Client(timeout=settings.agent_timeout_seconds)


def build_registry(settings: Settings, client, *, include_docs: bool = True) -> ToolRegistry:
    """Derive tools from the live OpenAPI schema (static fallback); docs search needs the docs."""
    include_docs = include_docs and docs.available()
    try:
        spec = load_openapi(settings.agent_api_base_url, client)
        return build_registry_from_openapi(spec, include_docs=include_docs)
    except Exception:
        return static_registry(include_docs=include_docs)


def build_llm_client(settings: Settings) -> BaseChatModel:
    """Construct the OpenAI-compatible chat model, or raise a clear error if unconfigured."""
    if not settings.agent_base_url or not settings.agent_model:
        raise RuntimeError(
            "No agent model configured. Set RTDP_AGENT_BASE_URL and RTDP_AGENT_MODEL "
            "(and RTDP_AGENT_API_KEY if the endpoint needs one). See the RUNBOOK Stage D section."
        )
    from .llm import ProviderExtrasChatOpenAI

    return ProviderExtrasChatOpenAI(
        model=settings.agent_model,
        base_url=settings.agent_base_url,
        api_key=settings.agent_api_key or _NO_API_KEY,
        temperature=settings.agent_temperature,
        extra_body=settings.agent_extra_body,  # None: left out of the request entirely
        timeout=settings.agent_timeout_seconds,
        max_retries=0,  # no silent retries: a quota or transport error surfaces immediately
    )


# EU-region accounts need https://eu.api.smith.langchain.com; change this constant.
# Fixed so no LANGSMITH_ENDPOINT / LANGCHAIN_ENDPOINT env var can redirect the key.
LANGSMITH_API_URL = "https://api.smith.langchain.com"


@lru_cache(maxsize=2)
def _langsmith_client(api_key: str):
    from langsmith import Client

    return Client(api_key=api_key, api_url=LANGSMITH_API_URL)


def _tracing(settings: Settings):
    """LangSmith tracing context when the key is set; else None (run_agent then forces it off)."""
    key = settings.langsmith_api_key
    if key is None or not key.get_secret_value():
        return None
    try:
        from langsmith.run_helpers import tracing_context

        return tracing_context(
            enabled=True,
            client=_langsmith_client(key.get_secret_value()),
            tags=["rtdp-agent"],
        )
    except Exception as exc:  # tracing must never fail a request; type name only, never the key
        logger.warning("LangSmith tracing disabled: %s", type(exc).__name__)
        return None


def answer_question(
    settings: Settings,
    question: str,
    *,
    llm: BaseChatModel | None = None,
    client=None,
    on_event: Callable[[str, object], None] | None = None,
    stream_text: bool = False,
    checkpointer=None,
    thread_id: str | None = None,
    history_questions: int | None = None,
    gated_tools: list[tuple[dict, Callable[[], ToolResult]]] | None = None,
    resume: dict[str, dict] | None = None,
) -> AgentResult:
    """Answer one question end-to-end. Injectable ``llm``/``client`` keep this offline-testable."""
    own_client = client is None
    client = client if client is not None else build_http_client(settings)
    try:
        registry = build_registry(settings, client)
        executor = ApiToolExecutor(
            settings.agent_api_base_url,
            client,
            registry,
            max_rows=settings.agent_max_rows,
            default_limit=settings.api_default_limit,
            max_limit=settings.api_max_limit,
            docs_settings=settings,
        )
        llm = llm if llm is not None else build_llm_client(settings)
        return run_agent(
            question,
            llm=llm,
            executor=executor,
            tools=registry.definitions(),
            max_turns=settings.agent_max_turns,
            max_tool_calls=settings.agent_max_tool_calls,
            on_event=on_event,
            stream_text=stream_text,
            checkpointer=checkpointer,
            thread_id=thread_id,
            history_questions=history_questions,
            gated_tools=gated_tools,
            resume=resume,
            trace_context=_tracing(settings),
        )
    finally:
        if own_client:
            client.close()
