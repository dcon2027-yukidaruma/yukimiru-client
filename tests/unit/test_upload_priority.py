import io
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta

from yukimiru import cli, upload

START = datetime(2026, 1, 1, tzinfo=UTC)


def readings(value):
    return {"hx711_5kg": {"status": "ok", "values": {"counts": value}}}


def prepare_queue(tmp_path, monkeypatch, count, source="measured"):
    path = tmp_path / "spool.db"
    monkeypatch.setenv("YUKIMIRU_API_URL", "https://example.test/api/v1/readings")
    monkeypatch.setenv("YUKIMIRU_DEVICE_ID", "roof-01")
    monkeypatch.setenv("YUKIMIRU_SPOOL", str(path))
    # Reverse observation times so retries must follow insertion order.
    with closing(upload.open_spool(path)) as db:
        for i in range(count):
            at = START - timedelta(minutes=i)
            record = upload.normalize_record("roof-01", source, {"readings": readings(i)}, at)
            upload.enqueue(db, record)


def capture_sends(monkeypatch, first_status=200):
    sent = []

    def send(parts, payload, token):
        sent.append(json.loads(payload)["readings"]["hx711_5kg"]["values"]["counts"])
        return first_status if len(sent) == 1 else 200

    monkeypatch.setattr(upload, "send", send)
    return sent


def test_each_measurement_goes_first_while_history_drains(tmp_path, monkeypatch):
    prepare_queue(tmp_path, monkeypatch, 100)
    samples = iter([100, 101, 102])
    monkeypatch.setattr(cli, "read_hardware", lambda args: readings(next(samples)))
    sent = capture_sends(monkeypatch)

    assert cli.main(["upload"]) == 1
    assert sent == [100, *range(49)]
    assert cli.main(["upload"]) == 1
    assert sent[50:] == [101, *range(49, 98)]
    assert cli.main(["upload"]) == 0
    assert sent[100:] == [102, 98, 99]
    assert cli.main(["upload", "--flush-only"]) == 0
    assert sorted(sent) == list(range(103))


def test_failed_measurement_keeps_its_fifo_position_for_flush_only(tmp_path, monkeypatch):
    prepare_queue(tmp_path, monkeypatch, 51)
    monkeypatch.setattr(cli, "read_hardware", lambda args: readings(51))
    sent = capture_sends(monkeypatch, first_status=503)

    assert cli.main(["upload"]) == 1
    assert sent == [51]
    assert cli.main(["upload", "--flush-only"]) == 1
    assert sent[1:] == list(range(50))
    assert cli.main(["upload", "--flush-only"]) == 0
    assert sent[51:] == [50, 51]


def test_explicit_replay_prioritizes_existing_row_and_rejection_does_not_block_history(
    tmp_path, monkeypatch
):
    prepare_queue(tmp_path, monkeypatch, 3, source="simulation")
    replay = {
        "recorded_at": (START - timedelta(minutes=1)).isoformat(),
        "readings": readings(1),
    }
    sent = capture_sends(monkeypatch, first_status=409)

    for _ in range(2):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(replay)))
        assert cli.main(["upload", "--simulation-file", "-"]) == 1
        assert sent == [1, 0, 2]
