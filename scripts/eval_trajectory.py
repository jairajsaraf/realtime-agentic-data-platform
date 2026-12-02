"""Ordered tool-trajectory check for stored eval transcripts (stdlib only; offline).

UNSCORED: this is not part of the preregistered scoring in ``agent_eval_scoring.py`` and is never
called by ``score_report``, so it cannot change any recorded or future verdict. Using it to gate a
run needs a new dated addendum to the preregistration first.
"""

from __future__ import annotations


def trajectory_matches(attempt: dict, expected: list[str]) -> bool:
    """Strict: the tools the attempt called, in order, are exactly ``expected``.

    Reads ``attempt["tool_calls"]`` (every call the model made, as stored by ``run_case``), so an
    extra, missing, or reordered call fails even when the final answer is right.
    """
    return [call.get("name") for call in attempt.get("tool_calls") or []] == list(expected)
