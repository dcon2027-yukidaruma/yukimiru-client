import io
import json
from contextlib import closing
from datetime import UTC, datetime

import pytest

from yukimiru import cli, upload
from yukimiru.sensors import SensorError

NOW = datetime(2026, 12, 21, 6, tzinfo=UTC)
READING = {"status": "ok", "values": {"temperature_c": -55}}
DOCUMENT = {"readings": {"ds18b20": READING}}


def test_normalize_preserves_calibration_and_error():
    result = upload.normalize_record(
        "roof-01",
        "simulation",
        {
            "recorded_at": "2026-12-21T09:00:00+09:00",
            "readings": {
                "hx711_5kg": {"status": "ok", "values": {"counts": -8388608}},
                "am2302": {"status": "disconnected", "error": "missing"},
            },
        },
        NOW,
    )
    assert result == {
        "device_id": "roof-01",
        "source": "simulation",
        "observed_at": "2026-12-21T00:00:00.000000Z",
        "readings": {
            "hx711_5kg": {"status": "ok", "values": {"counts": -8388608}},
            "am2302": {"status": "disconnected", "values": {}, "error": "missing"},
        },
    }


@pytest.mark.parametrize(
    "document",
    [
        None,
        {"readings": []},
        {"readings": {}},
        {"readings": {"unknown": READING}},
        {"readings": {"am2302": None}},
        {"readings": {"ds18b20": {"status": ["ok"]}}},
        {"readings": {"ds18b20": {"status": "normal"}}},
        {"readings": {"ds18b20": {"status": "ok"}}},
        {"readings": {"ds18b20": {"status": "ok", "values": [1]}}},
        {"readings": {"am2302": {"status": "read_error", "error": 0}}},
        {**DOCUMENT, "recorded_at": 0},
        {**DOCUMENT, "recorded_at": "2026-12-21"},
        {**DOCUMENT, "recorded_at": "1999-12-31T23:59:59Z"},
        {**DOCUMENT, "recorded_at": "2026-12-21T06:05:00.000001Z"},
    ],
)
def test_invalid_records(document):
    with pytest.raises(ValueError):
        upload.normalize_record("roof-01", "simulation", document, NOW)


@pytest.mark.parametrize("timestamp", ["2000-01-01T00:00:00Z", "2026-12-21T06:05:00Z"])
def test_timestamp_limits(timestamp):
    assert upload.normalize_record(
        "roof-01", "simulation", {**DOCUMENT, "recorded_at": timestamp}, NOW
    )["observed_at"].startswith(timestamp[:-1])


@pytest.mark.parametrize(
    "url",
    [
        None,
        "ftp://host/api/v1/readings",
        "https:///api/v1/readings",
        "https://user:pass@host/api/v1/readings",
        "https://host/api/v1/readings?x=1",
        "https://host/api/v1/readings#fragment",
        "https://host/readings",
        "https://host:65536/api/v1/readings",
    ],
)
def test_invalid_endpoint(url):
    with pytest.raises(ValueError):
        upload.endpoint(url)


def test_spool_preserves_idempotency_and_conflicts(tmp_path):
    db_path = tmp_path / "state/spool.db"
    record = upload.normalize_record("roof-01", "simulation", DOCUMENT, NOW)
    with closing(upload.open_spool(db_path)) as db:
        upload.enqueue(db, record)
        upload.enqueue(db, record)
        assert db.execute("SELECT COUNT(*) FROM pending").fetchone() == (1,)
        with pytest.raises(ValueError, match="conflicting"):
            upload.enqueue(db, {**record, "readings": {"am2302": {"status": "read_error"}}})
    with closing(upload.open_spool(db_path)) as db:
        assert json.loads(db.execute("SELECT payload FROM pending").fetchone()[0]) == record
    assert db_path.stat().st_mode & 0o777 == 0o600


def large_replay(minute):
    return upload.normalize_record(
        "roof-01",
        "simulation",
        {
            "recorded_at": f"2026-12-20T00:{minute:02d}:00Z",
            "readings": {"ds18b20": {"status": "ok", "values": {"sample": "x" * 150_000}}},
        },
        NOW,
    )


@pytest.mark.parametrize("already_sent", [0, 2, 4])
def test_flush_reports_unsent_evictions_when_limit_is_lowered(
    tmp_path, monkeypatch, capsys, already_sent
):
    path = tmp_path / "spool.db"
    sent = []

    def send(parts, payload, token):
        sent.append(json.loads(payload)["observed_at"])
        return 200

    monkeypatch.setattr(upload, "send", send)
    with closing(upload.open_spool(path, max_storage_mib=2)) as db:
        for minute in range(8):
            upload.enqueue(db, large_replay(minute))
            if minute + 1 == already_sent:
                assert upload.flush(db, None, "") == 0
    assert upload.MIB < path.stat().st_size <= 2 * upload.MIB
    sent.clear()
    capsys.readouterr()
    command = [
        "upload",
        "--api-url",
        "https://example.test/api/v1/readings",
        "--flush-only",
        "--spool",
        str(path),
        "--max-storage-mib",
        "1",
    ]
    lost = 4 - already_sent
    assert cli.main(command) == int(lost > 0)
    output = capsys.readouterr()
    assert f"removed 4 oldest stored records ({lost} not uploaded)" in output.err
    assert f"evicted unsent: {lost}" in output.out
    assert sent == [large_replay(minute)["observed_at"] for minute in range(4, 8)]
    assert path.stat().st_size <= upload.MIB
    assert cli.main(command) == 0
    assert len(sent) == 4


@pytest.mark.parametrize("replay_status", [200, 503, 422, None])
def test_storage_quota_reuses_pages_and_keeps_latest(
    tmp_path, monkeypatch, capsys, replay_status
):
    path = tmp_path / "spool.db"
    sent = []
    minutes = [*range(1, 10), 0]
    expected = [f"2026-12-20T00:{minute:02d}:00.000000Z" for minute in minutes]

    def send(parts, payload, token):
        sent.append(json.loads(payload)["observed_at"])
        if sent[-1] != expected[-1]:
            return 200
        if replay_status is None:
            raise OSError("offline")
        return replay_status

    monkeypatch.setattr(upload, "send", send)
    endpoint = upload.endpoint("https://example.test/api/v1/readings")
    with closing(upload.open_spool(path, max_storage_mib=1)) as db:
        for minute in minutes:
            upload.enqueue(db, large_replay(minute))
            assert path.stat().st_size <= 1024 * 1024
            failed_replay = minute == 0 and replay_status != 200
            assert upload.flush(db, endpoint, "") == int(failed_replay)
            assert path.stat().st_size <= 1024 * 1024
        assert sent == expected
        if replay_status != 200:
            error = capsys.readouterr().err
            assert "storage limit" in error
            assert "1 not uploaded" in error
        rows = db.execute(
            "SELECT observed_at, uploaded FROM pending ORDER BY observed_at"
        ).fetchall()
        assert 1 < len(rows) < 10
        assert rows[-1] == ("2026-12-20T00:09:00.000000Z", 1)
        assert all(row[1] == 1 for row in rows)
    with closing(upload.open_spool(path, max_storage_mib=1)) as db:
        previous_count = len(sent)
        assert upload.flush(db, endpoint, "") == 0
        assert len(sent) == previous_count
        assert db.execute("SELECT COUNT(*) FROM pending").fetchone() == (len(rows),)


def test_storage_reserve_survives_reopen_before_flush(tmp_path, monkeypatch):
    path = tmp_path / "spool.db"
    sent = []

    def send(parts, payload, token):
        sent.append(json.loads(payload)["observed_at"])
        return 200

    monkeypatch.setattr(upload, "send", send)
    record = large_replay(0)
    with closing(upload.open_spool(path, max_storage_mib=1)) as db:
        for minute in range(1, 10):
            upload.enqueue(db, large_replay(minute))
            assert path.stat().st_size <= upload.MIB
        # Enqueuing the batch already evicted unsent rows. Report that loss once.
        assert upload.flush(db, None, "") == 1
        assert upload.flush(db, None, "") == 0
        sent.clear()
        upload.enqueue(db, record)
    with closing(upload.open_spool(path, max_storage_mib=1)) as db:
        assert upload.flush(db, None, "") == 0
        assert sent == [record["observed_at"]]
        assert path.stat().st_size <= upload.MIB


def test_upload_measured_uses_existing_decoder(tmp_path, monkeypatch):
    class Hardware:
        def __init__(self, **options):
            assert options["baud"] == 115200

        def read(self, name):
            if name == "hx711_10kg":
                return 0x7FFFFF
            raise SensorError("disconnected", "missing")

    sent = []
    monkeypatch.setattr(cli, "PiReader", Hardware)
    monkeypatch.setattr(
        upload, "send", lambda parts, payload, token: sent.append(payload) or 201
    )
    monkeypatch.setenv("YUKIMIRU_API_URL", "https://example.test/api/v1/readings")
    monkeypatch.setenv("YUKIMIRU_SPOOL", str(tmp_path / "spool.db"))
    assert cli.main(["upload", "--sensor", "hx711_10kg", "--sensor", "am2302"]) == 0
    record = json.loads(sent[0])
    assert record["source"] == "measured"
    assert record["readings"] == {
        "hx711_10kg": {"status": "ok", "values": {"counts": 8388607}},
        "am2302": {"status": "disconnected", "values": {}, "error": "missing"},
    }


def test_simulation_stdin(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(DOCUMENT)))
    assert upload.read_simulation("-") == DOCUMENT


def test_https_token_and_no_redirect(monkeypatch):
    calls = []

    class Response:
        status = 301

    class Connection:
        def __init__(self, hostname, **kwargs):
            calls.append((hostname, kwargs))

        def request(self, *args, **kwargs):
            calls.append((args, kwargs))

        def getresponse(self):
            return Response()

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(upload.http.client, "HTTPSConnection", Connection)
    parts = upload.endpoint("https://example.test/api/v1/readings")
    assert upload.send(parts, "{}", "device-secret") == 301
    assert calls[0] == ("example.test", {"port": None, "timeout": 10})
    assert calls[1][1]["headers"]["Authorization"] == "Bearer device-secret"
    assert calls[2] == "closed"
