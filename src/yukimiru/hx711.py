"""HX711 measurements. Keep wire order and aggregate only signed counts."""

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from statistics import median

SAMPLE_COUNT = 5
HX711_SENSOR_IDS = ("hx711_10kg", "hx711_5kg")
MIN_COUNT = -(1 << 23)
MAX_COUNT = (1 << 23) - 1


def warning_limit(sensor: str, kind: str) -> int:
    """Counts only. Zero disables this diagnostic, never acquisition."""
    # Preserve the historical 10 kg investigation marker. No 5 kg cutoff
    # has been established. Neither channel has a calibrated mass limit.
    default = 5000 if sensor == "hx711_10kg" else 0
    name = f"YUKIMIRU_{sensor.upper()}_{kind}_LIMIT"
    raw = os.getenv(name)
    if raw is None:
        return default
    if (
        raw.isascii()
        and raw.isdecimal()
        and len(raw) <= 8
        and int(raw) <= MAX_COUNT - MIN_COUNT
    ):
        return int(raw)
    logging.warning("Invalid %s, using %d counts", name, default)
    return default


def signed_count(word: int) -> int:
    if type(word) is not int or not 0 <= word <= 0xFFFFFF:
        raise ValueError("HX711 requires an unsigned 24-bit word")
    return word - 0x1000000 if word & 0x800000 else word


@dataclass(frozen=True)
class Burst:
    words: tuple[int, ...]
    retries: int = 0

    def values(self, sensor: str) -> dict:
        if len(self.words) != SAMPLE_COUNT:
            raise ValueError("HX711 requires five complete conversions")
        samples = [signed_count(w) for w in self.words]
        spread = max(samples) - min(samples)
        limit = warning_limit(sensor, "RANGE")
        saturated = sum(v in (MIN_COUNT, MAX_COUNT) for v in samples)
        return {
            "counts": median(samples),
            "burst": {
                **{f"s{i}": v for i, v in enumerate(samples, 1)},
                "range": spread,
                "range_limit": limit,
                "saturated": saturated,
                "first_delta": samples[0] - median(samples[1:]),
                "retries": self.retries,
                "warning": int(saturated > 0 or 0 < limit <= spread),
            },
        }


def burst_values(readings, name):
    if not isinstance(readings, dict):
        return None
    entry = readings.get(name)
    if not isinstance(entry, dict) or entry.get("status") != "ok":
        return None
    values = entry.get("values")
    if not isinstance(values, dict) or not isinstance(values.get("burst"), dict):
        return None
    count = values.get("counts")
    if type(count) is int and MIN_COUNT <= count <= MAX_COUNT:
        return values
    return None


def annotate_steps(current, previous):
    """Evaluate adjacent measurements without consulting storage or changing counts."""
    if not previous or current["source"] != "measured":
        return
    if (
        previous.get("source") != "measured"
        or previous.get("device_id") != current["device_id"]
    ):
        return
    try:
        elapsed = (
            datetime.fromisoformat(current["observed_at"])
            - datetime.fromisoformat(previous.get("observed_at"))
        ).total_seconds()
    except (TypeError, ValueError):
        return
    if not 0 < elapsed <= 120:
        return
    for name in HX711_SENSOR_IDS:
        before = burst_values(previous.get("readings"), name)
        after = burst_values(current["readings"], name)
        if before is None or after is None:
            continue
        step = after["counts"] - before["counts"]
        limit = warning_limit(name, "STEP")
        after["burst"].update(
            step=step,
            step_seconds=elapsed,
            step_limit=limit,
            step_warning=int(0 < limit <= abs(step)),
        )
