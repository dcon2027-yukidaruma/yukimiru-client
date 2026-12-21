"""OpenSSH forced command for deploying the tested public release on the Pi."""

import fcntl
import hashlib
import ipaddress
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

REPO = "dcon2027-yukidaruma/yukimiru-client"
API = f"https://api.github.com/repos/{REPO}"
MIB = 1024 * 1024


def command_json(*args):
    return json.loads(subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=30))


def authorize(command, connection):
    match = re.fullmatch(r"deploy ([0-9a-f]{40}) ([0-9a-f]{64}) ([0-9a-f]{64})", command)
    if not match:
        raise ValueError("Invalid deployment request")
    fields = connection.split()
    if len(fields) != 4:
        raise ValueError("Missing SSH connection information")
    source = ipaddress.IPv4Address(fields[0])
    if source not in ipaddress.IPv4Network("100.64.0.0/10"):
        raise ValueError("Expected a Tailscale IPv4 peer")
    peer = command_json("/usr/bin/tailscale", "whois", "--json", str(source))
    tags = peer["Node"].get("Tags")
    if not isinstance(tags, list) or "tag:yukimiru-deploy" not in tags:
        raise ValueError("Missing Tailscale deployment tag")
    return match.groups()


def fetch(url, limit=MIB):
    request = Request(url, headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=60) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("GitHub response exceeds size limit")
    return data


def check_main(sha):
    ref = json.loads(fetch(f"{API}/git/ref/heads/main"))
    if ref["object"]["sha"] != sha:
        raise ValueError("Commit is no longer the tip of main")


def download(sha, wheel_hash, requirements_hash):
    tag = f"offline-{sha[:12]}"
    release = json.loads(fetch(f"{API}/releases/tags/{tag}"))
    names = [asset["name"] for asset in release["assets"]]
    wheels = [name for name in names if name.endswith(".whl")]
    if (
        release["tag_name"] != tag
        or names.count("pi-requirements.txt") != 1
        or len(wheels) != 1
        or not re.fullmatch(
            r"yukimiru_client-[0-9][a-zA-Z0-9.]{0,80}-py3-none-any\.whl", wheels[0]
        )
    ):
        raise ValueError("Unexpected GitHub release or assets")
    url = f"https://github.com/{REPO}/releases/download/{tag}"
    wheel = fetch(f"{url}/{wheels[0]}", 8 * MIB)
    requirements = fetch(f"{url}/pi-requirements.txt", 2 * MIB)
    if (
        hashlib.sha256(wheel).hexdigest() != wheel_hash
        or hashlib.sha256(requirements).hexdigest() != requirements_hash
    ):
        raise ValueError("Release assets do not match the tested artifacts")
    return wheels[0], wheel, requirements


def run(*args):
    subprocess.run(args, stdin=subprocess.DEVNULL, check=True, timeout=900)


def deploy(home, sha, wheel_hash, requirements_hash):
    root = home / ".local/share/yukimiru-client"
    root.mkdir(parents=True, exist_ok=True)
    active = home / ".local/bin/yukimiru"
    release = root / "releases" / f"{wheel_hash[:16]}-{requirements_hash[:16]}"
    venv = release / "venv"
    python = venv / "bin/python"
    cli = venv / "bin/yukimiru"
    with (root / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        check_main(sha)
        name, wheel, requirements = download(sha, wheel_hash, requirements_hash)
        wheel_path = release / name
        manifest = release / "pi-requirements.txt"
        if active.exists() and not active.is_symlink():
            raise ValueError("Refusing to replace a regular file")
        current = active.resolve() == cli.resolve()
        if current:
            if wheel_path.read_bytes() != wheel or manifest.read_bytes() != requirements:
                raise ValueError("Active release differs from the tested artifacts")
        else:
            release.mkdir(parents=True, exist_ok=True)
            wheel_path.write_bytes(wheel)
            manifest.write_bytes(requirements)
            # Venv entry points embed absolute paths. Build at the final inactive path.
            run(sys.executable, "-I", "-m", "venv", "--clear", venv)
            pip = (python, "-I", "-m", "pip", "install")
            run(*pip, "--require-hashes", "-r", manifest)
            run(*pip, "--no-deps", "--no-index", wheel_path)
        run(python, "-I", "-m", "pip", "check")
        run(
            python,
            "-I",
            "-c",
            "import adafruit_dht, board, gpiod, lgpio, serial; "
            "from adafruit_ads1x15.ads1115 import ADS1115",
        )
        if command_json(cli, "pins", "--json")["uart"]["pins"]["tx"]["bcm"] != 14:
            raise ValueError("Unexpected UART pin assignment")
        check_main(sha)
        if not current:
            active.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=active.parent) as stage:
                link = Path(stage) / "yukimiru"
                link.symlink_to(cli)
                link.replace(active)
        print(f"Verified and active: {sha}")


def poll(home):
    """Install only the digests recorded by the successful main push workflow."""
    sha = json.loads(fetch(f"{API}/git/ref/heads/main"))["object"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid main SHA")
    active = home / ".local/bin/yukimiru"
    stamp = home / ".local/share/yukimiru-client/pulled"
    if stamp.is_file() and active.is_symlink() and active.is_file():
        if stamp.read_text() == f"{sha} {active.readlink()}":
            print(f"Already active: {sha}")
            return
    url = f"{API}/actions/workflows/ci-cd.yml/runs"
    runs = json.loads(fetch(f"{url}?event=push&branch=main&head_sha={sha}&per_page=1"))
    if not runs["workflow_runs"] or runs["workflow_runs"][0]["status"] != "completed":
        print(f"Waiting for CI: {sha}")
        return
    run = runs["workflow_runs"][0]
    if (
        run["head_sha"] != sha
        or run["head_branch"] != "main"
        or run["event"] != "push"
        or run["conclusion"] != "success"
    ):
        raise ValueError("No successful push run for main")
    jobs = json.loads(fetch(f"{API}/actions/runs/{int(run['id'])}/jobs?per_page=100"))
    approvals = [
        match.groups()
        for job in jobs["jobs"]
        if job["head_sha"] == sha
        and job["name"] == "Wheel release"
        and job["conclusion"] == "success"
        for step in job["steps"]
        if step["conclusion"] == "success"
        and (match := re.fullmatch(r"Pi SHA256 ([a-f0-9]{64}) ([a-f0-9]{64})", step["name"]))
    ]
    if len(approvals) != 1:
        raise ValueError("Expected one successful Pi SHA256 step")
    deploy(home, sha, *approvals[0])
    stamp.write_text(f"{sha} {active.readlink()}")


def main():
    user = pwd.getpwuid(os.geteuid())
    if user.pw_uid == 0 or os.getuid() != user.pw_uid or sys.version_info[:2] != (3, 13):
        raise ValueError("Run as a non-root user with Python 3.13")
    command = os.getenv("SSH_ORIGINAL_COMMAND", "")
    connection = os.getenv("SSH_CONNECTION", "")
    os.environ.clear()
    os.umask(0o077)
    os.environ.update(HOME=user.pw_dir, PATH="/usr/bin:/bin", PIP_CONFIG_FILE=os.devnull)
    # lgpio creates its notification pipes in the working directory.
    os.chdir(user.pw_dir)
    if sys.argv[1:] == ["--poll"] and not command and not connection:
        poll(Path(user.pw_dir))
    else:
        deploy(Path(user.pw_dir), *authorize(command, connection))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Deployment failed: {error}")
