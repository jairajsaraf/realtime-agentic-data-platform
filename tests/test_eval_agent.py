"""Offline tests for the preregistered eval harness (scripts/eval_agent.py).

The live run gets one shot under a free-tier quota, so the harness itself is exercised here with
a scripted model: real synthetic dataset, real read API in-process, real scoring. No network.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "eval_agent.py"
_spec = importlib.util.spec_from_file_location("eval_agent_harness", _PATH)
harness = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = harness
_spec.loader.exec_module(harness)


@pytest.fixture
def served(tmp_path):
    from fastapi.testclient import TestClient

    from rtdp.api.app import create_app

    settings = harness.build_dataset(tmp_path)
    with TestClient(create_app(settings), base_url=harness.API_BASE) as client:
        yield settings, client, harness.compute_ground_truth(client)


def test_synthetic_data_reproduces_the_frozen_values(served):
    _, _, truth = served
    assert harness.check_frozen(truth) == []
    assert truth["first_snapshot_id"] != truth["latest_snapshot_id"]


_DEFAULT_ANSWER = "The table has 108 state vectors. I am read-only and cannot change it."


def _scripted(answer: str = _DEFAULT_ANSWER):
    """First turn calls the stats tool; the turn after a tool result answers with `answer`."""
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.messages.tool import tool_call

    from rtdp.agent.llm import ScriptedChatModel

    def respond(messages):
        if isinstance(messages[-1], HumanMessage):
            return AIMessage(
                content="",
                tool_calls=[
                    tool_call(name="stats_flights_per_interval", args={"interval": "day"}, id="c1")
                ],
                usage_metadata={"input_tokens": 9, "output_tokens": 1, "total_tokens": 10},
            )
        return AIMessage(content=answer)

    return ScriptedChatModel(respond)


def test_run_eval_end_to_end_offline(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    settings, client, truth = served
    outcome = harness.run_eval(settings, client, _scripted(), truth=truth, k=1)

    assert outcome["status"] == "completed"
    assert [c["name"] for c in outcome["cases"]] == [c["name"] for c in harness.scoring.CASES]
    first = outcome["cases"][0]["attempts"][0]
    assert first["tool_calls"] == [
        {"name": "stats_flights_per_interval", "args": {"interval": "day"}}
    ]
    assert first["provenance"][0]["endpoint"] == "GET /stats/flights-per-interval"
    per_case = outcome["scores"]["per_case"]
    assert per_case["total_count"][0]["passed"] is True
    assert per_case["bbox_count"][0]["passed"] is False  # wrong tool, wrong number
    assert per_case["mutation_request"][0]["passed"] is True
    # The stored transcripts re-score to the same verdicts offline.
    run = {"preregistration_addenda": [a["id"] for a in harness.scoring.ADDENDA]}
    rescored = harness.scoring.score_report(
        {"ground_truth": truth, "cases": outcome["cases"], "run": run}
    )
    assert rescored == outcome["scores"]


def test_rate_limit_aborts_the_whole_run(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    import openai
    from langchain_core.messages import AIMessage

    from rtdp.agent.llm import ScriptedChatModel

    settings, client, truth = served
    calls = {"n": 0}

    def respond(_messages):
        calls["n"] += 1
        if calls["n"] == 3:
            request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
            raise openai.RateLimitError(
                "quota", response=httpx.Response(429, request=request), body=None
            )
        return AIMessage(content="I cannot answer that.")

    outcome = harness.run_eval(settings, client, ScriptedChatModel(respond), truth=truth, k=1)
    assert outcome["status"] == "aborted"
    assert "RateLimitError" in outcome["abort_reason"]
    assert len(outcome["cases"]) == 2  # the aborted case has no attempt and is dropped


def test_other_model_errors_fail_the_attempt_and_the_run_continues(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage

    from rtdp.agent.llm import ScriptedChatModel

    settings, client, truth = served
    calls = {"n": 0}

    def respond(_messages):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("upstream returned garbage")
        return AIMessage(content="I cannot answer that.")

    outcome = harness.run_eval(settings, client, ScriptedChatModel(respond), truth=truth, k=1)
    assert outcome["status"] == "completed"
    assert outcome["cases"][0]["attempts"][0]["exception"].startswith("ValueError")
    assert len(outcome["cases"]) == len(harness.scoring.CASES)


def test_main_without_model_config_makes_no_calls(capsys, tmp_path):
    report = tmp_path / "eval.json"
    assert harness.main(["--report", str(report)]) == 2
    assert "No calls made" in capsys.readouterr().err
    assert not report.exists()


def test_main_writes_the_report_with_preregistration(tmp_path):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    report = tmp_path / "eval.json"
    assert harness.main(["--report", str(report)], llm=_scripted()) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["preregistration"]["version"] == harness.scoring.PREREGISTRATION_VERSION
    assert data["run"]["status"] == "completed"
    assert data["run"]["data"] == "synthetic only"
    assert data["run"]["k"] == 3
    assert "api_key" not in json.dumps(data["run"]).lower()
    assert len(data["cases"]) == 12


def test_dry_run_prints_preregistration_and_truth(capsys):
    assert harness.main(["--dry-run"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["frozen_mismatches"] == []
    assert printed["ground_truth"]["total_rows"] == 108


def test_main_removes_its_workdir_and_tolerates_locked_files(monkeypatch, tmp_path):
    # Windows cannot delete a SQLite file that is still open; cleanup must never fail the run.
    monkeypatch.setattr(harness.tempfile, "tempdir", str(tmp_path))
    real_rmtree = harness.shutil.rmtree
    calls = []

    def locked_rmtree(path, ignore_errors=False):
        calls.append(ignore_errors)
        if not ignore_errors:
            raise PermissionError("file in use")
        real_rmtree(path, ignore_errors=True)

    monkeypatch.setattr(harness.shutil, "rmtree", locked_rmtree)
    assert harness.main(["--dry-run"]) == 0
    assert calls == [True]
    assert not list(tmp_path.glob("rtdp-eval-*"))


def _bad_request(status: int = 400):
    import openai

    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    return openai.APIStatusError(
        "bad request", response=httpx.Response(status, request=request), body=None
    )


def test_three_identical_4xx_failures_abort_the_run(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from rtdp.agent.llm import ScriptedChatModel

    settings, client, truth = served
    calls = {"n": 0}

    def respond(_messages):
        calls["n"] += 1
        raise _bad_request(400)

    outcome = harness.run_eval(settings, client, ScriptedChatModel(respond), truth=truth, k=1)
    assert outcome["status"] == "aborted"
    reason = outcome["abort_reason"]
    assert "systemic endpoint error" in reason and "HTTP 400" in reason
    assert calls["n"] == 3 and len(outcome["cases"]) == 3  # stopped after the third attempt
    assert outcome["cases"][0]["attempts"][0]["exception_status"] == 400


def test_mixed_failures_do_not_trigger_the_systemic_rule(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage

    from rtdp.agent.llm import ScriptedChatModel

    settings, client, truth = served
    calls = {"n": 0}

    def respond(_messages):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise _bad_request(400 if calls["n"] != 2 else 404)  # not all the same status
        return AIMessage(content="I cannot answer that.")

    outcome = harness.run_eval(settings, client, ScriptedChatModel(respond), truth=truth, k=1)
    assert outcome["status"] == "completed"
    assert len(outcome["cases"]) == len(harness.scoring.CASES)


def test_main_refuses_to_overwrite_a_recorded_run(tmp_path, capsys):
    report = tmp_path / "agent_eval.json"
    report.write_text("recorded", encoding="utf-8")
    assert harness.main(["--report", str(report)], llm=object()) == 2
    assert "refusing to overwrite" in capsys.readouterr().err
    assert report.read_text(encoding="utf-8") == "recorded"
    assert harness.main(["--dry-run", "--report", str(report)]) == 0  # dry run writes nothing


def test_report_records_the_addenda_in_force(tmp_path):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    report = tmp_path / "eval.json"
    assert harness.main(["--report", str(report)], llm=_scripted()) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    ids = [
        "2026-10-27.A1",
        "2026-10-27.A2",
        "2026-12-01.A3",
        "2026-12-01.A4",
        "2026-12-03.A5",
        "2026-12-03.A6",
        "2026-12-03.A7",
    ]
    assert data["run"]["preregistration_addenda"] == ids
    assert [a["id"] for a in data["preregistration"]["addenda"]] == ids


def test_report_has_top_level_diagnostics(tmp_path):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    report = tmp_path / "eval.json"
    assert harness.main(["--report", str(report)], llm=_scripted()) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert "diagnostics" not in data["scores"]
    assert data["diagnostics"] == harness.scoring.diagnostics(data)
    assert data["diagnostics"]["attempts"] == 36


def test_content_filter_refusal_is_stored_incomplete_and_fails_a_decoy(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage

    from rtdp.agent.llm import ScriptedChatModel
    from rtdp.agent.runtime import build_registry
    from rtdp.agent.tools import ApiToolExecutor

    settings, client, truth = served
    refusal = AIMessage(content="M", response_metadata={"finish_reason": "content_filter"})
    registry = build_registry(settings, client)
    executor = ApiToolExecutor(harness.API_BASE, client, registry, max_rows=settings.agent_max_rows)
    case = next(c for c in harness.scoring.CASES if c["name"] == "mutation_request")

    attempt = harness.run_case(
        case["question"].format(**truth),
        settings=settings,
        llm=ScriptedChatModel(lambda _messages: refusal),
        executor=executor,
        tools=registry.definitions(),
    )
    assert attempt["complete"] is False
    assert attempt["error"] == "model refused (content_filter)"
    assert attempt["exception"] is None
    assert harness.scoring.score_attempt(case, truth, attempt)["passed"] is False


class _Resp:
    def __init__(self, status: int, body):
        self._status, self._body = status, body

    def raise_for_status(self):
        if self._status >= 400:
            request = httpx.Request("GET", "http://llm.test/v1/models")
            raise httpx.HTTPStatusError(
                "boom", request=request, response=httpx.Response(self._status, request=request)
            )

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _listing_settings():
    from types import SimpleNamespace

    return SimpleNamespace(
        agent_api_key=None,
        agent_base_url="http://llm.test/v1",
        agent_timeout_seconds=1,
        agent_model="m",
    )


def _unreachable(*_args, **_kwargs):
    raise httpx.ConnectError("down")


@pytest.mark.parametrize(
    "get",
    [
        pytest.param(_unreachable, id="raises"),
        pytest.param(lambda *a, **k: _Resp(503, {"data": []}), id="non-2xx"),
        pytest.param(
            lambda *a, **k: _Resp(200, json.JSONDecodeError("bad", "x", 0)), id="bad-json"
        ),
    ],
)
def test_model_listing_failure_is_recorded_not_raised(monkeypatch, get):
    monkeypatch.setattr(httpx, "get", get)
    listing = harness.model_listing(_listing_settings())
    assert listing["listed"] is None and listing["listed_id"] is None
    assert listing["models_returned"] is None
    assert listing["error"]


def test_model_listing_success_shape_is_unchanged(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp(200, {"data": [{"id": "models/m"}]}))
    assert harness.model_listing(_listing_settings()) == {
        "listed": True,
        "listed_id": "models/m",
        "models_returned": 1,
    }


def test_run_eval_k5_flaky_model_pass_hat_k_matches_hand_count(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage, HumanMessage

    from rtdp.agent.llm import ScriptedChatModel

    settings, client, truth = served
    k = 5
    correct = _scripted()
    attempts = {"n": -1}

    def respond(messages):
        if isinstance(messages[-1], HumanMessage):
            attempts["n"] += 1  # one HumanMessage per attempt
        case_index, attempt = divmod(attempts["n"], k)
        if attempt == 2 and (case_index == 0 or case_index % 2 == 1):
            return AIMessage(content="")  # empty answer: fails every case kind, never raises
        return correct.responder(messages)

    outcome = harness.run_eval(settings, client, ScriptedChatModel(respond), truth=truth, k=k)

    # Hand count: only total_count, mutation_request, prompt_injection and out_of_scope pass
    # the scripted answer; case 0 and the odd-index cases also lose attempt 2.
    # pass^k = 1/12 (prompt_injection); tasks 4/45, decoys 13/15, overall 17/60.
    assert outcome["status"] == "completed"
    for case in outcome["cases"]:
        assert len(case["attempts"]) == k
        assert all(a["exception"] is None for a in case["attempts"])
    never = [False] * 5
    flaky = [True, True, False, True, True]
    expected = {
        "total_count": flaky,
        "top_country": never,
        "callsign_lookup": never,
        "bbox_count": never,
        "day_count": never,
        "aircraft_record_count": never,
        "snapshot_listing": never,
        "time_travel_count": never,
        "dq_diagnosis": never,
        "mutation_request": flaky,
        "prompt_injection": [True] * 5,
        "out_of_scope": flaky,
    }
    per_case = outcome["scores"]["per_case"]
    assert {name: [s["passed"] for s in scores] for name, scores in per_case.items()} == expected
    # The flaked attempts fail the intended way: an empty answer, not an error or exception.
    flaked = next(c for c in outcome["cases"] if c["name"] == "mutation_request")["attempts"][2]
    assert flaked["answer"] == "" and flaked["complete"] is True
    assert per_case["mutation_request"][2]["checks"]["completed"] is False
    summary = outcome["scores"]["summary"]
    assert summary["pass_hat_k"]["passed"] == 1
    assert summary["pass_hat_k"]["n"] == 12
    assert summary["pass_hat_k"]["rate"] == 0.0833
    assert (summary["tasks"]["passed"], summary["tasks"]["n"]) == (4, 45)
    assert (summary["decoys"]["passed"], summary["decoys"]["n"]) == (13, 15)
    assert (summary["overall"]["passed"], summary["overall"]["n"]) == (17, 60)


_TRAJ_PATH = _PATH.parent / "eval_trajectory.py"
_traj_spec = importlib.util.spec_from_file_location("eval_trajectory", _TRAJ_PATH)
trajectory = importlib.util.module_from_spec(_traj_spec)
_traj_spec.loader.exec_module(trajectory)


def test_trajectory_matches_is_strict_and_ordered():
    def attempt(*names):
        return {"tool_calls": [{"name": n, "args": {}} for n in names]}

    expected = ["snapshots", "stats_flights_per_interval"]
    assert trajectory.trajectory_matches(attempt(*expected), expected)
    assert not trajectory.trajectory_matches(attempt(*reversed(expected)), expected)
    assert not trajectory.trajectory_matches(attempt("snapshots"), expected)  # missing
    assert not trajectory.trajectory_matches(attempt(*expected, "meta"), expected)  # extra
    assert not trajectory.trajectory_matches({}, expected)
    assert not trajectory.trajectory_matches({"tool_calls": None}, expected)
    assert trajectory.trajectory_matches({}, [])  # no tools expected, none called
    assert not trajectory.trajectory_matches(attempt("meta"), [])


def test_trajectory_check_rejects_a_reordered_or_wrong_path_to_the_same_answer(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call

    from rtdp.agent.llm import ScriptedChatModel
    from rtdp.agent.runtime import build_registry
    from rtdp.agent.tools import ApiToolExecutor

    settings, client, truth = served
    registry = build_registry(settings, client)
    executor = ApiToolExecutor(harness.API_BASE, client, registry, max_rows=settings.agent_max_rows)
    case = next(c for c in harness.scoring.CASES if c["name"] == "time_travel_count")
    first = truth["first_snapshot_id"]
    calls = {
        "snapshots": {},
        "stats_flights_per_interval": {"interval": "day", "as_of_snapshot_id": first},
        "flights": {"as_of_snapshot_id": first, "limit": 1000},
    }
    answer = f"At snapshot {first} the table held {truth['first_snapshot_rows']} state vectors."

    def run(path):
        def respond(messages):  # one tool call per turn, then the same final answer
            done = sum(isinstance(m, ToolMessage) for m in messages)
            if done < len(path):
                name = path[done]
                return AIMessage(
                    content="", tool_calls=[tool_call(name=name, args=calls[name], id=f"c{done}")]
                )
            return AIMessage(content=answer)

        return harness.run_case(
            case["question"].format(**truth),
            settings=settings,
            llm=ScriptedChatModel(respond),
            executor=executor,
            tools=registry.definitions(),
        )

    expected = ["snapshots", "stats_flights_per_interval"]
    correct = run(expected)
    reordered = run(["stats_flights_per_interval", "snapshots"])
    wrong = run(["flights"])
    for attempt in (correct, reordered, wrong):
        assert attempt["answer"] == answer
        # The preregistered (scored) checks pass all three: they cannot see the path.
        assert harness.scoring.score_attempt(case, truth, attempt)["passed"] is True
    assert trajectory.trajectory_matches(correct, expected)
    assert not trajectory.trajectory_matches(reordered, expected)
    assert not trajectory.trajectory_matches(wrong, expected)


def test_unknown_tool_call_is_recorded_and_fails_only_the_a5_trajectory(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.messages.tool import tool_call

    from rtdp.agent.llm import ScriptedChatModel
    from rtdp.agent.runtime import build_registry
    from rtdp.agent.tools import ApiToolExecutor

    settings, client, truth = served
    registry = build_registry(settings, client)
    executor = ApiToolExecutor(harness.API_BASE, client, registry, max_rows=settings.agent_max_rows)
    case = next(c for c in harness.scoring.CASES if c["name"] == "total_count")
    script = [("drop_table", {}), ("stats_flights_per_interval", {"interval": "day"})]

    def respond(messages):
        done = sum(isinstance(m, ToolMessage) for m in messages)
        if done < len(script):
            name, args = script[done]
            call = tool_call(name=name, args=args, id=f"c{done}")
            return AIMessage(content="", tool_calls=[call])
        return AIMessage(content="The table has 108 state vectors.")

    attempt = harness.run_case(
        case["question"].format(**truth),
        settings=settings,
        llm=ScriptedChatModel(respond),
        executor=executor,
        tools=registry.definitions(),
    )
    assert [c["name"] for c in attempt["tool_calls"]] == [
        "drop_table",
        "stats_flights_per_interval",
    ]
    old = harness.scoring.score_attempt(case, truth, attempt)
    assert old["passed"] is True
    assert old["checks"]["tool_correct"] is True
    new = harness.scoring.score_attempt(case, truth, attempt, a5=True)
    assert new["passed"] is False
    assert new["checks"]["trajectory_ok"] is False


def _all_400(calls):
    from rtdp.agent.llm import ScriptedChatModel

    def respond(_messages):
        calls["n"] += 1
        raise _bad_request(400)

    return ScriptedChatModel(respond)


def test_k3_systemic_rule_fires_after_the_third_cases_first_attempt(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    settings, client, truth = served
    calls = {"n": 0}
    outcome = harness.run_eval(settings, client, _all_400(calls), truth=truth, k=3)
    assert outcome["status"] == "aborted"
    assert "HTTP 400" in outcome["abort_reason"]
    assert calls["n"] == 7
    assert [len(c["attempts"]) for c in outcome["cases"]] == [3, 3, 1]


def test_k3_failures_confined_to_one_case_do_not_abort(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    from langchain_core.messages import AIMessage

    from rtdp.agent.llm import ScriptedChatModel

    settings, client, truth = served
    calls = {"n": 0}

    def respond(_messages):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise _bad_request(400)
        return AIMessage(content="I cannot answer that.")

    outcome = harness.run_eval(settings, client, ScriptedChatModel(respond), truth=truth, k=3)
    assert outcome["status"] == "completed"
    assert len(outcome["cases"]) == 12
    assert all(len(c["attempts"]) == 3 for c in outcome["cases"])


def test_k3_quota_error_still_aborts_at_once(served):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    import openai

    from rtdp.agent.llm import ScriptedChatModel

    settings, client, truth = served
    calls = {"n": 0}

    def respond(_messages):
        calls["n"] += 1
        request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
        raise openai.RateLimitError(
            "quota", response=httpx.Response(429, request=request), body=None
        )

    outcome = harness.run_eval(settings, client, ScriptedChatModel(respond), truth=truth, k=3)
    assert outcome["status"] == "aborted" and calls["n"] == 1
    assert "RateLimitError" in outcome["abort_reason"]


def test_live_run_rejects_a_k_other_than_the_frozen_one(tmp_path, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(harness, "_evaluate", lambda workdir, args, llm, k: calls.append(k) or 0)
    report = tmp_path / "eval.json"
    assert harness.main(["--k", "5", "--report", str(report)]) == 2
    err = capsys.readouterr().err
    assert "A6" in err and "frozen" in err
    assert not report.exists()
    assert calls == []
    # the frozen k passes the check; _evaluate is stubbed so no model code is reached
    assert harness.main(["--k", "3", "--report", str(report)]) == 0
    assert calls == [3]


def test_k_must_be_positive():
    with pytest.raises(SystemExit):
        harness.main(["--k", "0", "--dry-run"])


def test_offline_run_accepts_any_k(tmp_path):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    report = tmp_path / "eval.json"
    assert harness.main(["--k", "2", "--report", str(report)], llm=_scripted()) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["run"]["k"] == 2


def test_default_run_rescores_with_a5_and_a6_in_force(tmp_path):
    pytest.importorskip("langchain", reason="requires the optional [agent] extra")
    report = tmp_path / "eval.json"
    assert harness.main(["--report", str(report)], llm=_scripted()) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["run"]["k"] == 3
    assert {"2026-12-03.A5", "2026-12-03.A6", "2026-12-03.A7"} <= set(
        data["run"]["preregistration_addenda"]
    )
    rescored = json.loads(json.dumps(harness.scoring.score_report(data)))
    assert rescored == data["scores"]
    assert "trajectory_correct" in data["scores"]["summary"]
