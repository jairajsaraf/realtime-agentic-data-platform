"""Offline checks for the VPS deploy kit (deploy/vps) and its `deploy-vps` CI job."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
VPS = REPO / "deploy" / "vps"
CI = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash"),
    reason="needs bash on a POSIX shell",
)


@needs_bash
@pytest.mark.parametrize("script", ["bootstrap.sh", "host_update.sh"])
def test_scripts_parse(script):
    subprocess.run(["bash", "-n", str(VPS / script)], check=True)


@needs_bash
@pytest.mark.parametrize("arg", [[], ["main"], ["abc123"], ["A" * 40], ["a" * 41]])
def test_host_update_rejects_bad_sha(arg):
    out = subprocess.run(
        ["bash", str(VPS / "host_update.sh"), *arg], capture_output=True, text=True
    )
    assert out.returncode != 0
    assert "40-hex" in out.stderr


def test_deploy_vps_job_matches_deploy_space_gates():
    job = CI.split("  deploy-vps:")[1]
    space = CI.split("  deploy-space:")[1].split("\n  deploy-vps:")[0]
    needs = next(line for line in space.splitlines() if line.strip().startswith("needs:"))
    assert needs in job
    assert "environment: production" in job
    # Environment variables are invisible to a job-level `if`; the host check lives in the step.
    gate = next(line for line in job.splitlines() if line.strip().startswith("if:"))
    assert "VPS_HOST" not in gate
    assert 'if [ -z "$VPS_HOST" ]' in job
    assert "refs/heads/main" in job
