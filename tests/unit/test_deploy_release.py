import hashlib
import importlib.util
import io
import json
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
    github, installed, tmp_path, monkeypatch
):
    active, old, commands = installed
    release = tmp_path / ".local/share/yukimiru-client/releases"
    release /= f"{WHEEL_HASH[:16]}-{MANIFEST_HASH[:16]}"
    cli = release / "venv/bin/yukimiru"

    def pins(*args):
        assert args == (cli, "pins", "--json")
        assert active.readlink() == expected
        return {"uart": {"pins": {"tx": {"bcm": 14}}}}

    expected = old
    monkeypatch.setattr(installer, "command_json", pins)
    installer.deploy(tmp_path, *REQUEST)
    assert active.readlink() == cli
    assert (release / WHEEL).read_bytes() == b"wheel"
    assert (release / MANIFEST).read_bytes() == b"manifest"
    assert commands[1][-3:] == ("--require-hashes", "-r", release / MANIFEST)
    assert commands[2][-3:] == ("--no-deps", "--no-index", release / WHEEL)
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
