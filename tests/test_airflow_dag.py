"""The docs_index DAG: import, task order, and dag.test() with stub commands.

Needs Airflow (installed alone in the CI `airflow-dag` job, never in pyproject/uv.lock); POSIX
only, since the tasks run bash. Airflow reads AIRFLOW_HOME, the dags folder and the database at
import time, so the CI job sets them at job level (dags folder = orchestration/airflow/dags,
migrated database) before Python starts; the fixture only sets the RTDP_AIRFLOW_* paths, which
the DAG file reads when `dag.test()` parses the bundle.
"""

import importlib.util
import stat
import sys
from pathlib import Path

import pytest

pytest.importorskip("airflow")
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Airflow tasks need POSIX bash")

DAG_FILE = Path(__file__).resolve().parents[1] / "orchestration/airflow/dags/docs_index.py"


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def env(tmp_path, monkeypatch):
    bin_dir, repo, out = tmp_path / "bin", tmp_path / "repo", tmp_path / "out"
    for d in (bin_dir, repo / "scripts"):
        d.mkdir(parents=True)
    log = tmp_path / "calls.log"
    _stub(bin_dir / "rtdp", f'echo "rtdp $*" >> {log}\n')
    # stand-in for the python that runs scripts/retrieval_eval.py
    _stub(bin_dir / "python", f'echo "python $*" >> {log}\n[ -z "$STUB_EVAL_FAIL" ]\n')
    (repo / "scripts/retrieval_eval.py").write_text("")
    monkeypatch.setenv("RTDP_AIRFLOW_BIN_DIR", f"{bin_dir}/")
    monkeypatch.setenv("RTDP_AIRFLOW_REPO_DIR", str(repo))
    monkeypatch.setenv("RTDP_AIRFLOW_OUT_DIR", str(out))
    spec = importlib.util.spec_from_file_location("docs_index_dag", DAG_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.dag, log, out


def test_tasks_and_order(env):
    dag, _, _ = env
    assert dag.schedule is None
    assert set(dag.task_ids) == {"fetch", "build", "eval", "promote"}
    down = {t: sorted(dag.get_task(t).downstream_task_ids) for t in dag.task_ids}
    assert down == {"fetch": ["build"], "build": ["eval"], "eval": ["promote"], "promote": []}


def _states(dr):
    return {ti.task_id: str(ti.state) for ti in dr.get_task_instances()}


def test_success_runs_promote(env):
    dag, log, out = env
    states = _states(dag.test())
    assert set(states.values()) == {"success"}
    lines = log.read_text().splitlines()
    heads = ["rtdp docs-index fetch", "rtdp docs-index build", "python scripts/retrieval_eval.py"]
    assert [ln[: len(h)] for ln, h in zip(lines, heads, strict=False)] == heads
    assert lines[3].startswith("rtdp docs-index promote")
    assert lines[-1].endswith(f"--eval {out}/retrieval_eval.json")
    assert "--no-upload" in lines[2]


def test_failing_eval_skips_promote(env, monkeypatch):
    dag, log, _ = env
    monkeypatch.setenv("STUB_EVAL_FAIL", "1")
    states = _states(dag.test())
    assert states["eval"] == "failed" and states["promote"] in {"upstream_failed", "skipped"}
    lines = log.read_text().splitlines()
    assert len(lines) == 3 and not any(ln.startswith("rtdp docs-index promote") for ln in lines)
