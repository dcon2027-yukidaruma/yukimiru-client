import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci-cd.yml"


@pytest.mark.parametrize("smoke_status", [0, 17])
def test_pi4_smoke_preserves_status_and_summary(tmp_path, smoke_status):
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    steps = jobs["pi4"]["steps"]
    smoke = next(step for step in steps if "pi4_smoke" in step.get("run", ""))
    cleanup = next(step for step in steps if step.get("run") == "docker compose down")
    assert steps.index(cleanup) > steps.index(smoke)
    assert cleanup["if"] == "always()"
    assert not smoke.get("continue-on-error")
    assert not jobs["pi4"].get("continue-on-error")
    assert "pi4" in jobs["deliver"]["needs"]

    emulator = tmp_path / smoke["working-directory"]
    emulator.mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist/candidate.whl").write_text("smoke output\n")
    summary = tmp_path / "summary"
    summary.write_text("previous\n")
    docker = tmp_path / "docker"
    docker.write_text(f"#!/bin/sh\ncat\nexit {smoke_status}\n")
    docker.chmod(0o755)

    # Actions adds pipefail for an explicit Bash shell on Linux.
    flags = ["-eo", "pipefail"] if smoke.get("shell") == "bash" else ["-e"]
    result = subprocess.run(
        ["/bin/bash", *flags, "-c", smoke["run"]],
        cwd=emulator,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "GITHUB_STEP_SUMMARY": str(summary)},
    )
    assert result.returncode == smoke_status
    assert summary.read_text() == "previous\nsmoke output\n"
