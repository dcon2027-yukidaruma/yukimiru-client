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
