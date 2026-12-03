"""Runtime callback wiring is optional and remains entirely offline."""

import pytest

pytest.importorskip("langchain", reason="requires the optional [agent] extra")

from rtdp.agent import runtime  # noqa: E402
from rtdp.config import Settings  # noqa: E402


def test_answer_question_passes_callback_without_owning_injected_client(monkeypatch):
    captured = {}
    expected = object()
    client = object()

    def callback(*args):
        pass

    monkeypatch.setattr(runtime, "build_registry", lambda *args: runtime.static_registry())
    monkeypatch.setattr(
        runtime, "run_agent", lambda *args, **kwargs: captured.update(kwargs) or expected
    )
    result = runtime.answer_question(
        Settings(_env_file=None),
        "Question",
        client=client,
        llm=object(),
        on_event=callback,
        stream_text=True,
    )
    assert result is expected
    assert captured["on_event"] is callback
    assert captured["stream_text"] is True
    assert captured["max_turns"] == 6
    assert captured["max_tool_calls"] == 12
