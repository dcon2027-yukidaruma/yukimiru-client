"""Exercise the SQLite queue, actual HTTP requests and the CLI boundary."""

import io
import json
import os
import sqlite3
import subprocess
import sys
from collections import deque
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from yukimiru import cli, upload
from yukimiru.hx711 import Burst, annotate_steps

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
                "SELECT payload, rejected_reason FROM pending WHERE uploaded=0 ORDER BY id"
            ).fetchall()

    return invoke, queued


def test_burst_history_and_retries_keep_the_same_measurement(api, client):
    _, requests, statuses = api
    invoke, queued = client
    base = datetime(2026, 1, 1, tzinfo=UTC)
    with closing(upload.open_spool(Path(os.environ["YUKIMIRU_SPOOL"]))) as db:
        for seconds, word in [(0, 0xFFFFFF), (70, 5000), (250, 10000)]:
            reading = {"status": "ok", "values": Burst((word,) * 5).values("hx711_10kg")}
            doc = {"readings": {"hx711_10kg": reading}}
            now = base + timedelta(seconds=seconds)
            record = upload.normalize_record("roof-01", "measured", doc, now)
            annotate_steps(record, upload.previous_record(db, record))
            upload.enqueue(db, record)
    statuses.extend([201, 503])
    assert invoke("--flush-only") == 1
    assert len(queued()) == 2
    assert invoke("--flush-only") == 0
    assert not queued()
    assert requests[1] == requests[2]
    values = [r[2]["readings"]["hx711_10kg"]["values"] for r in requests]
    assert [v["counts"] for v in values] == [-1, 5000, 5000, 10000]
    assert values[1]["burst"]["step"] == 5001
    assert values[1]["burst"]["step_warning"] == 1
    assert values[1]["burst"]["warning"] == 0
    assert "step" not in values[-1]["burst"]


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
    with closing(sqlite3.connect(tmp_path / "state/pending.sqlite3")) as db:
        [(payload, uploaded)] = db.execute("SELECT payload, uploaded FROM pending").fetchall()
        assert json.loads(payload) == requests[0][2]
        assert uploaded == 1
    assert invoke("--flush-only") == 0
    assert len(requests) == 2


def large_capture(minute, size=150_000):
    return {
        "recorded_at": f"2026-12-20T00:{minute:02d}:00Z",
        "readings": {"hc_sr04": {"status": "ok", "values": {"sample": "x" * size}}},
    }


def history_rows(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT observed_at, uploaded FROM pending ORDER BY observed_at, id"
        ).fetchall()


@pytest.mark.parametrize("outage", ["none", "replay", "all"])
def test_storage_rotation_keeps_newest_records(api, client, tmp_path, monkeypatch, outage):
    _, requests, statuses = api
    invoke, queued = client
    monkeypatch.setenv("YUKIMIRU_MAX_STORAGE_MIB", "1")
    spool = tmp_path / "state/pending.sqlite3"
    # Late replay is older than all the other observations.
    minutes = [*range(1, 10), 0]
    for minute in minutes:
        offline = outage == "all" or (outage == "replay" and minute == 0)
        if offline:
            statuses.append(503)
        assert invoke("--simulation-file", "-", document=large_capture(minute)) == int(
            offline
        )
        assert spool.stat().st_size <= 1024 * 1024
    rows = history_rows(spool)
    assert 1 < len(rows) < 10
    assert [row[0] for row in rows] == [
        f"2026-12-20T00:{minute:02d}:00.000000Z" for minute in range(10 - len(rows), 10)
    ]
    assert all(row[1] == int(outage != "all") for row in rows)
    if outage == "all":
        assert len(queued()) == len(rows)
        assert len(requests) == 10
        requests.clear()
        assert invoke("--flush-only") == 0
        assert [payload["observed_at"] for _, _, payload in requests] == [
            timestamp for timestamp, _ in rows
        ]
        assert queued() == []
        assert history_rows(spool) == [(timestamp, 1) for timestamp, _ in rows]
    else:
        assert queued() == []
        assert [payload["observed_at"] for _, _, payload in requests] == [
            f"2026-12-20T00:{minute:02d}:00.000000Z" for minute in minutes
        ]


def test_lower_storage_limit_compacts_existing_history(api, client, tmp_path, monkeypatch):
    invoke, _ = client
    spool = tmp_path / "state/pending.sqlite3"
    monkeypatch.setenv("YUKIMIRU_MAX_STORAGE_MIB", "2")
    for minute in range(8):
        assert invoke("--simulation-file", "-", document=large_capture(minute, 180_000)) == 0
    assert spool.stat().st_size > 1024 * 1024
    monkeypatch.setenv("YUKIMIRU_MAX_STORAGE_MIB", "1")
    assert invoke("--flush-only") == 0
    rows = history_rows(spool)
    assert 1 < len(rows) < 8
    assert rows[-1] == ("2026-12-20T00:07:00.000000Z", 1)
    assert spool.stat().st_size <= 1024 * 1024


def test_migrate_existing_spool_preserves_unuploaded_and_rejected_records(
    api, client, tmp_path
):
    _, requests, _ = api
    invoke, queued = client
    spool = tmp_path / "state/pending.sqlite3"
    spool.parent.mkdir()
    with closing(sqlite3.connect(spool)) as db, db:
        db.execute("""
            CREATE TABLE pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL,
                source TEXT NOT NULL, observed_at TEXT NOT NULL, payload TEXT NOT NULL,
                rejected_reason TEXT, UNIQUE(device_id, source, observed_at)
            )
            """)
        for minute, rejection in [(1, None), (2, "HTTP 409")]:
            timestamp = f"2026-12-20T00:{minute:02d}:00.000000Z"
            payload = {
                "device_id": "roof-01",
                "source": "simulation",
                "observed_at": timestamp,
                "readings": DOCUMENT["readings"],
            }
            db.execute(
                "INSERT INTO pending(device_id,source,observed_at,payload,rejected_reason) "
                "VALUES (?, ?, ?, ?, ?)",
                ("roof-01", "simulation", timestamp, json.dumps(payload), rejection),
            )
    assert invoke("--flush-only") == 1
    assert len(requests) == 1
    assert queued()[0][1] == "HTTP 409"
    assert history_rows(spool) == [
        ("2026-12-20T00:01:00.000000Z", 1),
        ("2026-12-20T00:02:00.000000Z", 0),
    ]


def test_storage_rejects_oversized_record_and_invalid_limit(api, client, tmp_path):
    _, requests, _ = api
    invoke, _ = client
    spool = tmp_path / "state/pending.sqlite3"
    assert invoke("--simulation-file", "-", document=CAPTURE) == 0
    before = history_rows(spool)
    assert invoke("--simulation-file", "-", document=large_capture(1, 270_000)) == 2
    assert invoke("--max-storage-mib", "0", "--flush-only") == 2
    assert history_rows(spool) == before
    assert len(requests) == 1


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
