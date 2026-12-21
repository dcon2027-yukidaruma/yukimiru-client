import json
import os
import subprocess
import sys

import pytest


@pytest.fixture
def run_playbook(tmp_path):
    def run(playbook, *args, variables, inventory="localhost,"):
        pytest.importorskip("ansible", reason="Run with uv run --group ops pytest")
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "ansible.cli.playbook",
                "-i",
                inventory,
                "--limit",
                "localhost",
                "--connection",
                "local",
                "--extra-vars",
                json.dumps({**variables, "ansible_python_interpreter": sys.executable}),
                *args,
                playbook,
            ],
            cwd=tmp_path,
            env={
                **os.environ,
                "ANSIBLE_HOME": str(tmp_path / ".ansible"),
                "ANSIBLE_REMOTE_TEMP": str(tmp_path / "remote"),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )

    return run


def pytest_addoption(parser):
    parser.addoption(
        "--collector-mode",
        choices=("integration", "e2e"),
        default="integration",
        help="exercise the collector in-process or through the CLI",
    )
