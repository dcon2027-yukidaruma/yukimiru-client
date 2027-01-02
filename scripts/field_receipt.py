"""Check the five-sensor field configuration through public, read-only endpoints."""

import argparse
import json
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlencode

HOST = "api.yukimiru.iy0306.com"
CHANNELS = {"ads1115", "ds18b20", "am2302", "hx711_5kg", "hx711_10kg"}
AGE = timedelta(minutes=10)
LIMIT = 8 << 20


def timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("timezone required")
    return stamp.astimezone(UTC)


def check_origin(obj, device):
    if obj["device_id"] != device or obj["source"] != "measured":
        raise ValueError("wrong device or source")


def fetch(path, device, **params):
    query = urlencode({"device_id": device, "source": "measured", **params})
    conn = HTTPSConnection(HOST, timeout=12)
    try:
        conn.request("GET", f"/api/v1/{path}?{query}", headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("HTTP status")
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("response too large")
        return json.loads(data)
    finally:
        conn.close()


def report(device, dashboard, recommendation, now, since):
    """Use observation times. Never count retries or observations before the cutoff."""
    for obj in (dashboard, recommendation, dashboard["latest"]):
        check_origin(obj, device)
    latest = timestamp(dashboard["latest"]["observed_at"])
    start = max(since, now - AGE)
    if latest > now:
        raise ValueError("future observation")
    rows = {}
    for item in [*dashboard["history"], dashboard["latest"]]:
        check_origin(item, device)
        stamp = timestamp(item["observed_at"])
        if stamp > latest:
            raise ValueError("latest record is inconsistent")
        if stamp <= start:
            continue
        data = item["readings"]
        if stamp in rows and rows[stamp] != data:
            raise ValueError("conflicting timestamps")
        rows[stamp] = data
    stamps = sorted(rows)[-2:]
    missing = sorted(
        k for k in CHANNELS if any(rows[s].get(k, {}).get("status") != "ok" for s in stamps)
    )
    match = all(set(rows[s]) == CHANNELS for s in stamps)
    ref = recommendation.get("latest") or {}
    held = (
        recommendation.get("status") == "unavailable"
        and recommendation["candidate"] is None
        and ref["snow_mass_kg"] is None
        and ref["distance_cm"] is None
        and timestamp(ref["observed_at"]) == latest
    )
    current = dashboard["stale"] is False and len(stamps) == 2
    return {
        "checked_utc": now.isoformat(timespec="seconds"),
        "since_utc": since.isoformat(),
        "observations_utc": [s.isoformat() for s in stamps],
        "two_recent": current,
        "five_only": bool(stamps) and match,
        "missing_or_failed": missing,
        "recommendation_held": held,
        "received": current and match and not missing and held,
    }


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--device", required=True, help="機器ID")
    args.add_argument("--since", type=timestamp, help="観測時刻の下限（タイムゾーン必須）")
    args.add_argument(
        "--wait",
        type=int,
        choices=range(0, 31),
        metavar="0..30",
        default=0,
        help="確認を続ける最大分数の目安",
    )
    opt = args.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", opt.device):
        args.error("機器IDを確認してください")
    now = datetime.now(UTC)
    start = opt.since or (now if opt.wait else now - AGE)
    if start > now:
        args.error("開始時刻が未来です")
    deadline = time.monotonic() + 60 * opt.wait
    while True:
        try:
            dash = fetch("dashboard", opt.device)
            reco = fetch("snow-removal/recommendation", opt.device, threshold_kg="1.35")
            result = report(opt.device, dash, reco, datetime.now(UTC), start)
            count = len(result["observations_utc"])
            print(f"対象の観測 {count}/2 件", file=sys.stderr, flush=True)
            code = 0 if result["received"] else 1
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OSError,
            HTTPException,
            OverflowError,
            RecursionError,
        ) as exc:
            result = {"received": False, "error": type(exc).__name__}
            code = 2
        left = deadline - time.monotonic()
        if code == 0 or left <= 0:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return code
        time.sleep(min(30, left))


if __name__ == "__main__":
    raise SystemExit(main())
