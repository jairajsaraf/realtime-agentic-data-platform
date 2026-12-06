"""Docs index pipeline: fetch >> build >> eval >> promote (Stage F). Manual trigger only.

Each task shells out to the repo CLI, so this file needs only Airflow. Secrets (RTDP_*) come from
the worker environment, never from here. promote has the default trigger rule, so it runs only
when eval succeeded; a failed eval leaves it upstream_failed.

Paths come from the environment, with defaults for the Compose layout:
  RTDP_AIRFLOW_REPO_DIR  repo checkout (read-only is fine)   default /opt/rtdp
  RTDP_AIRFLOW_BIN_DIR   dir of `rtdp` and `python`, trailing slash; default empty (PATH)
  RTDP_AIRFLOW_OUT_DIR   where the eval JSON is written      default /tmp/rtdp-docs-index
"""

import os
import shlex

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

REPO = shlex.quote(os.environ.get("RTDP_AIRFLOW_REPO_DIR", "/opt/rtdp"))
BIN = os.environ.get("RTDP_AIRFLOW_BIN_DIR", "")
OUT = shlex.quote(os.environ.get("RTDP_AIRFLOW_OUT_DIR", "/tmp/rtdp-docs-index"))
RTDP = f"{shlex.quote(BIN + 'rtdp')} docs-index"
EVAL_JSON = f"{OUT}/retrieval_eval.json"

with DAG(dag_id="docs_index", schedule=None, catchup=False, tags=["rtdp", "rag"]) as dag:
    fetch = BashOperator(task_id="fetch", bash_command=f"cd {REPO} && {RTDP} fetch")
    build = BashOperator(task_id="build", bash_command=f"cd {REPO} && {RTDP} build")
    eval_ = BashOperator(
        task_id="eval",
        bash_command=(
            f"mkdir -p {OUT} && cd {REPO} && "
            f"{shlex.quote(BIN + 'python')} scripts/retrieval_eval.py --no-upload --out {EVAL_JSON}"
        ),
    )
    promote = BashOperator(
        task_id="promote", bash_command=f"cd {REPO} && {RTDP} promote --eval {EVAL_JSON}"
    )
    fetch >> build >> eval_ >> promote
