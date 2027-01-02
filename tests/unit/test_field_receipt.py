import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "field_receipt", Path(__file__).parents[2] / "scripts" / "field_receipt.py"
)
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
DEVICE = "sample"
ORIGIN = dict(device_id=DEVICE, source="measured")


def reading(seconds):
    return {
        **ORIGIN,
        "observed_at": (NOW - timedelta(seconds=seconds)).isoformat(),
        "readings": {k: {"status": "ok"} for k in api.CHANNELS},
    }


@pytest.fixture
def inputs():
    latest = reading(5)
    dash = {**ORIGIN, "latest": latest, "history": [reading(100), reading(5)], "stale": False}
    rec = {
        **ORIGIN,
        "latest": {
            "observed_at": latest["observed_at"],
            "distance_cm": None,
            "snow_mass_kg": None,
        },
        "candidate": None,
        "status": "unavailable",
    }
    return dash, rec


def check(pair, seconds=180):
    return api.report(DEVICE, *pair, NOW, NOW - timedelta(seconds=seconds))["received"]


def test_two_updates(inputs):
    assert check(inputs)
    assert not check(inputs, 100)
    assert not check(inputs, 5)
    inputs[0]["history"] = [reading(5), reading(5)]
    assert not check(inputs)


def test_gap(inputs):
    inputs[0]["history"] = [reading(610)]
    assert not check(inputs, 1000)


@pytest.mark.parametrize("key", sorted(api.CHANNELS))
def test_one_failed(inputs, key):
    inputs[0]["history"][0]["readings"][key]["status"] = "disconnected"
    assert not check(inputs)


def test_other_sensor(inputs):
    inputs[0]["history"][0]["readings"]["extra"] = {"status": "ok"}
    assert not check(inputs)


def test_recommendation(inputs):
    inputs[1]["candidate"] = {}
    assert not check(inputs)
    inputs[1]["candidate"] = None
    inputs[1]["latest"]["distance_cm"] = 0
    assert not check(inputs)
    inputs[1]["latest"] = dict(
        distance_cm=None, snow_mass_kg=None, observed_at=reading(100)["observed_at"]
    )
    assert not check(inputs)


def test_stale(inputs):
    inputs[0]["stale"] = True
    assert not check(inputs)


@pytest.mark.parametrize("name,value", [("device_id", "other"), ("source", "simulation")])
def test_origin(inputs, name, value):
    inputs[0]["history"][0][name] = value
    with pytest.raises(ValueError):
        check(inputs)


def test_clock(inputs):
    with pytest.raises(ValueError):
        api.timestamp("2026-12-30T02:00:00")
    inputs[0]["latest"] = reading(-10)
    with pytest.raises(ValueError):
        check(inputs)


def test_conflict(inputs):
    inputs[0]["latest"]["readings"] = {}
    with pytest.raises(ValueError):
        check(inputs)
