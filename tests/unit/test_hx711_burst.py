import json
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from yukimiru import cli, upload
from yukimiru.hx711 import Burst, signed_count
from yukimiru.sensors import collect, decode
from yukimiru.upload import normalize_record


@pytest.mark.parametrize(
    ("word", "count"),
    [(0, 0), (0x7FFFFF, 8388607), (0x800000, -8388608), (0xFFFFFF, -1)],
)
def test_signed_count_and_legacy_single_word(word, count):
    assert signed_count(word) == count
    assert decode("hx711_5kg", word) == {"counts": count}


@pytest.mark.parametrize("sensor", ["hx711_10kg", "hx711_5kg"])
def test_sign_conversion_precedes_median_and_preserves_acquisition_order(sensor):
    reading = decode(sensor, Burst((0xFFFFFB, 3, 0, 0xFFFFFF, 4)))
    assert reading["counts"] == 0
    assert type(reading["counts"]) is int
    burst = reading["burst"]
    assert [burst[f"s{i}"] for i in range(1, 6)] == [-5, 3, 0, -1, 4]
    assert burst["range"] == 9
    assert burst["first_delta"] == -6.5
    assert burst["retries"] == 0
    assert burst["warning"] == 0


@pytest.mark.parametrize(("spread", "warning"), [(4999, 0), (5000, 1)])
def test_warn_at_spread_limit_without_losing_stable_median(spread, warning):
    reading = decode("hx711_10kg", Burst((spread, 2, 1, 0, 2)))
    assert reading["counts"] == 2
    assert reading["burst"]["range"] == spread
    assert reading["burst"]["warning"] == warning


@pytest.mark.parametrize(
    ("words", "median"),
    [
        ((14000, 100, 17000, 5099, 500), 5099),
        ((17000, 100, 500, 21999, 18000), 17000),
        ((0x800000, 0x800001, 0x800002, 0x800003, 0x800004), -8388606),
        ((0x7FFFFF, 0x7FFFFE, 0x7FFFFD, 0x7FFFFC, 0x7FFFFB), 8388605),
    ],
)
def test_accept_stable_triple_and_flag_outliers_or_a_single_rail(words, median):
    reading = decode("hx711_5kg", Burst(words))
    assert reading["counts"] == median
    assert reading["burst"]["warning"] == 1


@pytest.mark.parametrize(
    "words",
    [
        (),
        (1, 2, 3, 4),
        (1, 2, 3, 4, 5, 6),
        (1, 2, 3, 4, -1),
        (1, 2, 0x1000000, 4, 5),
        (True, 2, 3, 4, 5),
        (1, 2, 3, 4.0, 5),
        (1, 2, None, 4, 5),
        (0, 2500, 5000, 7500, 10000),
        (0x7FFFFF, 0x7FFFFE, 0x7FFFFD, 0, 1),
        (0x800000, 0x800001, 0x800002, 0, 1),
        (0x800000,) * 5,
        (0x7FFFFF,) * 5,
    ],
)
def test_reject_incomplete_invalid_or_unstable_burst(words):
    with pytest.raises(ValueError):
        decode("hx711_10kg", Burst(words))


def test_unstable_channel_does_not_block_other_readings_or_upload():
    class Reader:
        def read(self, name):
            return {
                "hx711_10kg": Burst((100, 101, 20000, 20001, 45000)),
                "hx711_5kg": Burst((17000, 0xFFFFFE, 0xFFFFFF, 0xFFFFFE, 0), retries=2),
                "ds18b20": "crc YES\nt=-750",
            }[name]

    keys = ["hx711_10kg", "hx711_5kg", "ds18b20"]
    readings = collect(Reader(), keys)
    now = datetime(2027, 1, 1, 6, tzinfo=UTC)
    record = normalize_record("roof-01", "measured", {"readings": readings}, now)
    sent = json.loads(json.dumps(record, allow_nan=False))["readings"]
    assert set(sent) == set(keys)
    assert sent["hx711_10kg"]["status"] == "read_error"
    assert sent["hx711_10kg"]["error"]
    assert not sent["hx711_10kg"]["values"]
    assert sent["ds18b20"]["values"] == {"temperature_c": -0.75}
    load = sent["hx711_5kg"]
    assert load["status"] == "ok"
    assert "error" not in load
    assert load["values"]["counts"] == -1
    burst = load["values"]["burst"]
    assert burst["retries"] == 2
    assert burst["warning"] == 1
    assert burst["first_delta"] == 17001.5
    assert burst["range"] == 17002
    assert all(type(v) in (int, float) for v in burst.values())


def measured(count):
    values = decode("hx711_5kg", Burst((count & 0xFFFFFF,) * 5))
    return {"hx711_5kg": {"status": "ok", "values": values}}


@pytest.mark.parametrize(("seconds", "delta"), [(60, -5000), (120, 4999), (121, 8000)])
def test_step_only_across_adjacent_measured_bursts(tmp_path, seconds, delta):
    now = datetime(2027, 1, 1, tzinfo=UTC)
    current = normalize_record("roof-01", "measured", {"readings": measured(delta)}, now)
    with closing(upload.open_spool(tmp_path / "queue")) as db:
        upload.compare_hx711(db, current)
        for device, source, age in [
            ("roof-01", "measured", seconds),
            ("other", "measured", 30),
            ("roof-01", "simulation", 10),
        ]:
            doc = {"readings": measured(0 if age == seconds else 10000)}
            old = normalize_record(device, source, doc, now - timedelta(seconds=age))
            upload.enqueue(db, old)
        upload.compare_hx711(db, current)
    values = current["readings"]["hx711_5kg"]["values"]
    assert values["counts"] == delta
    burst = values["burst"]
    assert burst["warning"] == 0
    if seconds == 121:
        assert "step" not in burst
    else:
        assert burst["step"] == delta
        assert burst["step_seconds"] == seconds
        assert burst["step_warning"] == int(abs(delta) >= 5000)


@pytest.mark.parametrize(
    "old",
    [
        {"status": "ok", "values": {"counts": 1}},
        {"status": "read_error", "values": {}},
        None,
    ],
)
def test_never_bridge_failed_or_legacy_reading(tmp_path, old):
    now = datetime(2027, 1, 1, tzinfo=UTC)
    current = normalize_record("roof-01", "measured", {"readings": measured(5000)}, now)
    with closing(upload.open_spool(tmp_path / "queue")) as db:
        for age, reading in [(90, measured(0)), (45, {"hx711_5kg": old})]:
            payload = json.dumps({"readings": reading}) if old is not None else "invalid"
            db.execute(
                "INSERT INTO pending(device_id,source,observed_at,payload) VALUES(?,?,?,?)",
                ("roof-01", "measured", (now - timedelta(seconds=age)).isoformat(), payload),
            )
        upload.compare_hx711(db, current)
    assert "step" not in current["readings"]["hx711_5kg"]["values"]["burst"]


def test_bursts_survive_spooling_and_resend_without_recomputing(tmp_path, monkeypatch):
    monkeypatch.setenv("YUKIMIRU_SPOOL", str(tmp_path / "queue"))
    monkeypatch.setenv("YUKIMIRU_API_URL", "https://example.test/api/v1/readings")
    monkeypatch.setenv("YUKIMIRU_DEVICE_ID", "roof-01")
    states = iter((measured(-2000), measured(4500)))
    monkeypatch.setattr(cli, "read_hardware", lambda args: next(states))
    sent = []

    def send(parts, payload, token):
        sent.append(payload)
        return 503 if len(sent) <= 2 else 201

    monkeypatch.setattr(upload, "send", send)
    assert cli.main(["upload"]) == 1
    assert cli.main(["upload"]) == 1
    assert cli.main(["upload", "--flush-only"]) == 0
    assert sent[0:2] == sent[2:]
    values = json.loads(sent[1])["readings"]["hx711_5kg"]["values"]
    assert values["counts"] == 4500
    assert values["burst"]["step"] == 6500
    assert values["burst"]["step_warning"] == 1
