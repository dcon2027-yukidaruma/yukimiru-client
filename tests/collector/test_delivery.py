"""Exercise the SQLite queue, actual HTTP requests and the CLI boundary."""

import io
import json
import os
import sqlite3
import subprocess
import sys
from collections import deque
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from yukimiru import cli

READING = {"status": "ok", "values": {"distance_cm": 2.0, "echo_ns": 116619}}
DOCUMENT = {"readings": {"hc_sr04": READING}}
CAPTURE = {"recorded_at": "2026-12-20T09:30:00+09:00", **DOCUMENT}


@pytest.fixture
def api():
    requests = []
    statuses = deque()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), payload))
            status = statuses.popleft() if statuses else 201
            if status is None:
                self.close_connection = True
                return
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/api/v1/readings", requests, statuses
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def client(api, tmp_path, monkeypatch, request):
    url, _, _ = api
    spool = tmp_path / "state/pending.sqlite3"
    monkeypatch.setenv("YUKIMIRU_API_URL", url)
    monkeypatch.setenv("YUKIMIRU_SPOOL", str(spool))
    monkeypatch.setenv("YUKIMIRU_DEVICE_ID", "roof-01")
    monkeypatch.setenv("YUKIMIRU_INGEST_TOKEN", "test-token")

    def invoke(*args, document=None):
        stdin = json.dumps(document) if document is not None else None
        if request.config.getoption("--collector-mode") == "e2e":
            result = subprocess.run(
                [sys.executable, "-m", "yukimiru", "upload", *args],
                input=stdin,
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
            return result.returncode
        if stdin is not None:
            monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        return cli.main(["upload", *args])

    def queued():
        with closing(sqlite3.connect(spool)) as db:
            return db.execute(
                "SELECT payload, rejected_reason FROM pending ORDER BY id"
            ).fetchall()

    return invoke, queued


def test_recording_upload_replay_file_and_idempotency(api, client, tmp_path):
    _, requests, statuses = api
    invoke, queued = client
    file = tmp_path / "recording.json"
    file.write_text(json.dumps(CAPTURE), encoding="utf-8")
    statuses.extend((201, 200))
    assert invoke("--simulation-file", str(file)) == 0
    assert invoke("--simulation-file", str(file)) == 0
    assert requests[0] == requests[1]
    assert requests[0] == (
        "/api/v1/readings",
        "Bearer test-token",
        {
            "device_id": "roof-01",
            "source": "simulation",
            "observed_at": "2026-12-20T00:30:00.000000Z",
            "readings": DOCUMENT["readings"],
        },
    )
    assert queued() == []


@pytest.mark.parametrize("failure", [429, 503, None])
def test_retry_after_network_or_service_failure(api, client, failure):
    _, requests, statuses = api
    invoke, queued = client
    statuses.append(failure)
    assert invoke("--simulation-file", "-", document=DOCUMENT) == 1
    [(payload, rejected)] = queued()
    assert json.loads(payload) == requests[0][2]
    assert rejected is None
    assert invoke("--flush-only") == 0
    assert requests[0] == requests[1]
    assert queued() == []


def test_permanent_rejection_does_not_block_new_records(api, client, monkeypatch):
    _, requests, statuses = api
    invoke, queued = client
    statuses.append(409)
    assert invoke("--simulation-file", "-", document=CAPTURE) == 1
    monkeypatch.delenv("YUKIMIRU_INGEST_TOKEN")
    assert (
        invoke(
            "--simulation-file",
            "-",
            document={
                "readings": {
                    "uart": {"status": "disconnected", "error": "absent"},
                    "ds18b20": {"status": "read_error", "error": "CRC"},
                }
            },
        )
        == 1
    )
    assert requests[1][1] is None
    assert requests[1][2]["readings"]["uart"] == {
        "status": "disconnected",
        "values": {},
        "error": "absent",
    }
    assert len(requests) == 2
    assert queued()[0][1] == "HTTP 409"


def test_conflicting_payload_stays_queued(api, client):
    _, requests, statuses = api
    invoke, queued = client
    statuses.append(503)
    assert invoke("--simulation-file", "-", document=CAPTURE) == 1
    before = queued()
    assert (
        invoke(
            "--simulation-file",
            "-",
            document={
                **CAPTURE,
                "readings": {"hc_sr04": {"status": "read_error", "error": "timeout"}},
            },
        )
        == 2
    )
    assert queued() == before
    assert len(requests) == 1


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"readings": []},
        {"readings": {}},
        {"readings": {"unknown": READING}},
        {"readings": {"hc_sr04": []}},
        {"readings": {"hc_sr04": {"status": "invalid"}}},
        {"readings": {"hc_sr04": {"status": "ok"}}},
        {"readings": {"hc_sr04": {"status": "ok", "values": []}}},
        {"readings": {"hc_sr04": {"status": "read_error", "error": []}}},
        {**DOCUMENT, "recorded_at": 123},
        {**DOCUMENT, "recorded_at": "2026-12-21T12:00:00"},
        {**DOCUMENT, "recorded_at": "1999-01-01T00:00:00Z"},
        {**DOCUMENT, "recorded_at": "2100-01-01T00:00:00Z"},
    ],
)
def test_invalid_replay_is_not_queued(api, client, document):
    _, requests, _ = api
    invoke, queued = client
    assert invoke("--simulation-file", "-", document=document) == 2
    assert requests == []
    assert queued() == []


@pytest.mark.parametrize(
    "url",
    [
        "ftp://host/api/v1/readings",
        "https:///api/v1/readings",
        "https://user@host/api/v1/readings",
        "https://host/api/v1/readings?x=1",
        "https://host/api/v1/readings#fragment",
        "https://host/other",
    ],
)
def test_invalid_endpoint_stops_before_collection(api, client, url):
    _, requests, _ = api
    invoke, _ = client
    assert invoke("--api-url", url, "--simulation-file", "-", document=DOCUMENT) == 2
    assert requests == []


def test_invalid_device_id_and_missing_file(api, client):
    _, requests, _ = api
    invoke, _ = client
    assert invoke("--device-id", "a" * 65, "--simulation-file", "-", document=DOCUMENT) == 2
    assert invoke("--simulation-file", "missing.json") == 2
    assert requests == []


@pytest.mark.parametrize("preset", ["normal", "disconnected", "miswired", "bad-data"])
def test_actual_emulator_cli(api, client, request, preset):
    if request.config.getoption("--collector-mode") != "e2e":
        pytest.skip("the emulator CLI is exercised in the E2E suite")
    _, requests, _ = api
    invoke, _ = client
    executable = os.environ.get(
        "RPI_EMULATOR_CLI",
        str(Path(__file__).resolve().parents[3] / "rpi-emulator/.venv/bin/rpi-emulator"),
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("COVERAGE_")}
    result = subprocess.run(
        [executable, "simulate", "--preset", preset, "--json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=15,
    )
    assert result.returncode in (0, 1), result.stderr
    document = json.loads(result.stdout)
    assert invoke("--simulation-file", "-", document=document) == 0
    received = requests[0][2]
    assert received["source"] == "simulation"
    for name, reading in document["readings"].items():
        assert received["readings"][name] == {"values": {}, **reading}
