import hashlib
import importlib.util
import io
import json
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts/deploy-release.py"
spec = importlib.util.spec_from_file_location("deploy_release", SCRIPT)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

SHA = "a" * 40
WHEEL = "yukimiru_client-0.3.3-py3-none-any.whl"
MANIFEST = "pi-requirements.txt"
WHEEL_HASH = hashlib.sha256(b"wheel").hexdigest()
MANIFEST_HASH = hashlib.sha256(b"manifest").hexdigest()
REQUEST = (SHA, WHEEL_HASH, MANIFEST_HASH)
COMMAND = "deploy " + " ".join(REQUEST)
CONNECTION = "100.73.1.4 12345 100.90.1.1 22"


@pytest.mark.parametrize(("uid", "real_uid"), [(0, 0), (1000, 1001)])
def test_require_non_root_deploy_user(monkeypatch, uid, real_uid):
    user = SimpleNamespace(pw_uid=uid)
    monkeypatch.setattr(installer.os, "getuid", lambda: real_uid)
    monkeypatch.setattr(installer.pwd, "getpwuid", lambda _: user)
    with pytest.raises(ValueError, match="Run as a non-root user"):
        installer.main()


@pytest.mark.parametrize(
    "command",
    [
        "bash",
        COMMAND + "\n",
        COMMAND + ";id",
        COMMAND.replace(SHA, SHA.upper()),
        COMMAND[:-1],
    ],
)
def test_only_exact_deploy_command(command, monkeypatch):
    monkeypatch.setattr(
        installer, "command_json", lambda *_: pytest.fail("unexpected lookup")
    )
    with pytest.raises(ValueError, match="Invalid deployment"):
        installer.authorize(command, CONNECTION)


def test_require_tagged_tailscale_peer(monkeypatch):
    node = {}

    def whois(*args):
        assert args == ("/usr/bin/tailscale", "whois", "--json", "100.73.1.4")
        return {"Node": node}

    monkeypatch.setattr(installer, "command_json", whois)
    for connection in ("", "192.168.1.1 123 100.90.1.1 22", "::1 123 ::1 22"):
        with pytest.raises(ValueError):
            installer.authorize(COMMAND, connection)
    for tags in (None, [], ["tag:yukimiru-deploy-other"], "tag:yukimiru-deploy"):
        node["Tags"] = tags
        with pytest.raises(ValueError, match="deployment tag"):
            installer.authorize(COMMAND, CONNECTION)
    node["Tags"] = ["tag:yukimiru-deploy"]
    assert installer.authorize(COMMAND, CONNECTION) == REQUEST


@pytest.fixture
def github(monkeypatch):
    tag = f"offline-{SHA[:12]}"
    release = {"tag_name": tag, "assets": [{"name": WHEEL}, {"name": MANIFEST}]}
    head = {"sha": SHA}
    url = f"https://github.com/{installer.REPO}/releases/download/{tag}"
    responses = {
        f"{installer.API}/git/ref/heads/main": {"object": head},
        f"{installer.API}/releases/tags/{tag}": release,
        f"{url}/{WHEEL}": b"wheel",
        f"{url}/{MANIFEST}": b"manifest",
    }

    def open_url(request, timeout):
        value = responses[request.full_url]
        return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())

    monkeypatch.setattr(installer, "urlopen", open_url)
    return head, release


@pytest.mark.parametrize(
    "names", [[WHEEL], [WHEEL, MANIFEST, WHEEL], ["../" + WHEEL, MANIFEST]]
)
def test_release_asset_selection(github, names):
    _, release = github
    release["assets"] = [{"name": name} for name in names]
    with pytest.raises(ValueError, match="Unexpected GitHub release"):
        installer.download(*REQUEST)


def test_size_and_both_digests(github, monkeypatch):
    for hashes in [(WHEEL_HASH, "0" * 64), ("0" * 64, MANIFEST_HASH)]:
        with pytest.raises(ValueError, match="tested artifacts"):
            installer.download(SHA, *hashes)
    monkeypatch.setattr(installer, "MIB", 1)
    with pytest.raises(ValueError, match="size limit"):
        installer.download(*REQUEST)


@pytest.fixture
def release_dir(tmp_path):
    releases = tmp_path / ".local/share/yukimiru-client/releases"
    return releases / f"{WHEEL_HASH[:16]}-{MANIFEST_HASH[:16]}"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    active = tmp_path / ".local/bin/yukimiru"
    active.parent.mkdir(parents=True)
    old = tmp_path / "previous"
    old.write_text("working")
    active.symlink_to(old)
    commands = []
    monkeypatch.setattr(installer, "run", lambda *args: commands.append(args))
    return active, old, commands


def test_switch_after_checks_and_leave_current_release_intact(
    github, installed, tmp_path, monkeypatch, release_dir
):
    active, old, commands = installed
    cli = release_dir / "venv/bin/yukimiru"

    def pins(*args):
        assert args == (cli, "pins", "--json")
        assert active.readlink() == expected
        return {"uart": {"pins": {"tx": {"bcm": 14}}}}

    expected = old
    monkeypatch.setattr(installer, "command_json", pins)
    installer.deploy(tmp_path, *REQUEST)
    assert active.readlink() == cli
    assert (release_dir / WHEEL).read_bytes() == b"wheel"
    assert (release_dir / MANIFEST).read_bytes() == b"manifest"
    assert commands[1][-3:] == ("--require-hashes", "-r", release_dir / MANIFEST)
    assert commands[2][-3:] == ("--no-deps", "--no-index", release_dir / WHEEL)
    assert commands[3][-2:] == ("pip", "check")
    assert "lgpio" in commands[4][-1]
    expected = cli
    previous = active.lstat()
    commands.clear()
    installer.deploy(tmp_path, *REQUEST)
    assert active.lstat() == previous
    assert len(commands) == 2


@pytest.mark.parametrize("failure", ["stale", "drivers", "pins", "superseded"])
def test_keep_previous_release_on_failure(github, installed, tmp_path, monkeypatch, failure):
    head, _ = github
    active, old, commands = installed
    if failure == "stale":
        head["sha"] = "b" * 40

    def run(*args):
        commands.append(args)
        if failure == "drivers" and "-c" in args:
            raise subprocess.CalledProcessError(1, args)

    def pins(*args):
        if failure == "superseded":
            head["sha"] = "b" * 40
        return {"uart": {"pins": {"tx": {"bcm": 0 if failure == "pins" else 14}}}}

    monkeypatch.setattr(installer, "run", run)
    monkeypatch.setattr(installer, "command_json", pins)
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        installer.deploy(tmp_path, *REQUEST)
    if failure == "stale":
        assert not commands
    assert active.readlink() == old
    assert active.read_text() == "working"


def activate_with_ansible(tmp_path, run_playbook, release, active):
    tasks = SCRIPT.parents[1] / "ansible/tasks/activate-release.yml"
    playbook = tmp_path / "activate.yml"
    playbook.write_text(
        "- hosts: localhost\n"
        "  gather_facts: false\n"
        "  tasks:\n"
        f"    - ansible.builtin.import_tasks: {tasks}\n"
    )
    return run_playbook(
        playbook,
        variables={"yukimiru_release_dir": str(release), "yukimiru_bin": str(active.parent)},
    )


def pins_json(tx):
    return json.dumps({"uart": {"pins": {"tx": {"bcm": tx}}}})


@pytest.mark.parametrize("method", ["ansible", "ssh"])
@pytest.mark.parametrize(
    ("status", "output", "error"),
    [
        pytest.param(None, pins_json(14), PermissionError, id="not-executable"),
        pytest.param(1, pins_json(14), subprocess.CalledProcessError, id="cli-error"),
        pytest.param(0, "{", json.JSONDecodeError, id="invalid-json"),
        pytest.param(0, "{}", KeyError, id="missing-uart"),
        pytest.param(0, pins_json(15), ValueError, id="wrong-tx"),
        pytest.param(0, pins_json("14"), ValueError, id="string-tx"),
        pytest.param(0, pins_json(14), None, id="valid"),
    ],
)
def test_validate_candidate_before_switching(
    method, status, output, error, github, installed, tmp_path, release_dir, run_playbook
):
    active, old, _ = installed
    cli = release_dir / "venv/bin/yukimiru"
    cli.parent.mkdir(parents=True)
    observed = tmp_path / "active-during-check"
    cli.write_text(
        "#!/bin/sh\n"
        'set -eu\n[ "$*" = "pins --json" ]\n'
        f"readlink {shlex.quote(str(active))} > {shlex.quote(str(observed))}\n"
        f"printf '%s\\n' {shlex.quote(output)}\n"
        f"exit {status or 0}\n"
    )
    cli.chmod(0o644 if status is None else 0o755)

    if method == "ansible":
        result = activate_with_ansible(tmp_path, run_playbook, release_dir, active)
        assert observed.exists() == (status is not None), result.stdout
        assert (result.returncode == 0) == (error is None), result.stdout
    elif error is None:
        installer.deploy(tmp_path, *REQUEST)
    else:
        with pytest.raises(error):
            installer.deploy(tmp_path, *REQUEST)

    if status is not None:
        assert observed.read_text().strip() == str(old)
    assert active.readlink() == (cli if error is None else old)
    assert old.read_text() == "working"


@pytest.mark.parametrize(
    "case", ["running", "failed", "pr", "stale", "skipped", "duplicate", "bad", "ok"]
)
def test_poll_requires_successful_push_step(case, github, installed, tmp_path, monkeypatch):
    active, old, commands = installed
    run = dict(
        id=7,
        status="completed",
        conclusion="success",
        event="push",
        head_sha=SHA,
        head_branch="main",
    )
    step = dict(name=f"Pi SHA256 {WHEEL_HASH} {MANIFEST_HASH}", conclusion="success")
    job = dict(name="Wheel release", conclusion="success", head_sha=SHA, steps=[step])
    if case == "running":
        run["status"] = "in_progress"
    if case == "failed":
        run["conclusion"] = "failure"
    if case == "pr":
        run["event"] = "pull_request"
    if case == "stale":
        job["head_sha"] = "b" * 40
    if case == "skipped":
        step["conclusion"] = "skipped"
    if case == "duplicate":
        job["steps"].append(step)
    if case == "bad":
        step["name"] = f"Pi SHA256 {'0' * 64} {MANIFEST_HASH}"
    fetch = installer.fetch
    calls = []

    def api(url, *args):
        calls.append(url)
        if "/workflows/ci-cd.yml/runs?" in url:
            return json.dumps({"workflow_runs": [run]})
        if "/runs/7/jobs?" in url:
            return json.dumps({"jobs": [job]})
        return fetch(url, *args)

    monkeypatch.setattr(installer, "fetch", api)
    if case == "ok":
        monkeypatch.setattr(installer, "command_json", lambda *_: json.loads(pins_json(14)))
        installer.poll(tmp_path)
        assert active.readlink() != old
        active.resolve().parent.mkdir(parents=True, exist_ok=True)
        active.resolve().touch()
        calls.clear()
        installer.poll(tmp_path)
        assert calls == [f"{installer.API}/git/ref/heads/main"]
        return
    if case == "running":
        installer.poll(tmp_path)
    else:
        with pytest.raises(ValueError):
            installer.poll(tmp_path)
    assert active.readlink() == old
    assert not commands
    assert not (tmp_path / ".local/share/yukimiru-client/pulled").exists()
