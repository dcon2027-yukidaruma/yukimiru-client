"""HX711 measurements. Keep wire order and aggregate only signed counts."""

from dataclasses import dataclass
from statistics import median

SAMPLE_COUNT = 5
# Diagnostic threshold in ADC counts, not calibrated load or a safety limit.
SPREAD_LIMIT = 5_000
STEP_LIMIT = 5_000
MIN_COUNT = -(1 << 23)
MAX_COUNT = (1 << 23) - 1


def signed_count(word: int) -> int:
    if type(word) is not int or not 0 <= word <= 0xFFFFFF:
        raise ValueError("HX711 requires an unsigned 24-bit word")
    return word - 0x1000000 if word & 0x800000 else word


@dataclass(frozen=True)
class Burst:
    words: tuple[int, ...]
    retries: int = 0

    def values(self) -> dict:
        if len(self.words) != SAMPLE_COUNT:
            raise ValueError("HX711 requires five complete conversions")
        samples = [signed_count(w) for w in self.words]
        # The two saturated endpoints cannot establish agreement. An isolated
        # spike is tolerated only when three other readings form a cluster.
        usable = sorted(v for v in samples if MIN_COUNT < v < MAX_COUNT)
        tightest = min(
            (usable[i + 2] - usable[i] for i in range(len(usable) - 2)),
            default=SPREAD_LIMIT,
        )
        if tightest >= SPREAD_LIMIT:
            raise ValueError(
                f"HX711 unstable or saturated: samples={samples}, retries={self.retries}"
            )
        spread = max(samples) - min(samples)
        return {
            "counts": median(samples),
            "burst": {
                **{f"s{i}": v for i, v in enumerate(samples, 1)},
                "range": spread,
                "first_delta": samples[0] - median(samples[1:]),
                "retries": self.retries,
                "warning": int(spread >= SPREAD_LIMIT or len(usable) != SAMPLE_COUNT),
            },
        }
