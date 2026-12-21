"""Persist sensor readings locally before sending them to the Web API."""

import http.client
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .sensors import SENSORS

STATUSES = {"ok", "disconnected", "read_error", "wiring_error"}
REJECTED = {400, 409, 413, 415, 422}
DEFAULT_SPOOL = Path.home() / ".local/state/yukimiru-client/pending.sqlite3"


def add_arguments(parser):
    parser.add_argument("--api-url", default=os.environ.get("YUKIMIRU_API_URL"))
    parser.add_argument(
        "--device-id", default=os.environ.get("YUKIMIRU_DEVICE_ID", "roof-01")
    )
    parser.add_argument(
        "--spool", type=Path, default=os.environ.get("YUKIMIRU_SPOOL", DEFAULT_SPOOL)
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--simulation-file", help="replay emulator JSON; use - for stdin")
    source.add_argument("--flush-only", action="store_true", help="retry pending records")


def normalize_record(device_id, source, document, now):
    if not isinstance(document, dict) or not isinstance(document.get("readings"), dict):
        raise ValueError("expected a JSON object containing readings")
    raw_time = document.get("recorded_at", now.isoformat())
    if not isinstance(raw_time, str):
        raise ValueError("recorded_at must be an ISO 8601 timestamp")
    observed_at = datetime.fromisoformat(raw_time)
    if observed_at.tzinfo is None:
        raise ValueError("recorded_at must include its time zone")
    observed_at = observed_at.astimezone(UTC)
    if not datetime(2000, 1, 1, tzinfo=UTC) <= observed_at <= now + timedelta(minutes=5):
        raise ValueError("recorded_at is outside the supported time range")

    readings = {}
    for sensor, result in document["readings"].items():
        if sensor not in SENSORS or not isinstance(result, dict):
            raise ValueError(f"invalid sensor reading: {sensor}")
        status = result.get("status")
        if not isinstance(status, str) or status not in STATUSES:
            raise ValueError(f"invalid sensor status: {sensor}")
        values = result.get("values", {})
        if not isinstance(values, dict) or (status == "ok" and not values):
            raise ValueError(f"invalid sensor values: {sensor}")
        reading = {"status": status, "values": values}
        if "error" in result:
            if not isinstance(result["error"], str):
                raise ValueError(f"invalid sensor error: {sensor}")
            reading["error"] = result["error"]
        readings[sensor] = reading
    if not readings:
        raise ValueError("readings must contain at least one sensor")
    return {
        "device_id": device_id,
        "source": source,
        "observed_at": observed_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "readings": readings,
    }


def read_simulation(file):
    if file == "-":
        return json.load(sys.stdin)
    with Path(file).open(encoding="utf-8") as stream:
        return json.load(stream)


def open_spool(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    db = sqlite3.connect(path)
    db.execute("""
        CREATE TABLE IF NOT EXISTS pending (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            payload TEXT NOT NULL,
            rejected_reason TEXT,
            UNIQUE (device_id, source, observed_at)
        )
        """)
    return db


def enqueue(db, record):
    key = (record["device_id"], record["source"], record["observed_at"])
    payload = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False)
    with db:
        db.execute(
            "INSERT OR IGNORE INTO pending(device_id, source, observed_at, payload) "
            "VALUES (?, ?, ?, ?)",
            (*key, payload),
        )
        existing = db.execute(
            "SELECT payload FROM pending WHERE device_id=? AND source=? AND observed_at=?",
            key,
        ).fetchone()
        if existing[0] != payload:
            raise ValueError("conflicting reading with the same device, source and timestamp")


def endpoint(url):
    parts = urlsplit(url or "")
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.path != "/api/v1/readings"
    ):
        raise ValueError("--api-url must be an HTTP(S) URL ending in /api/v1/readings")
    # Access port now so malformed port values fail before data collection.
    _ = parts.port
    return parts


def send(parts, payload, token):
    factory = (
        http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    )
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with closing(factory(parts.hostname, port=parts.port, timeout=10)) as connection:
        connection.request("POST", parts.path, body=payload.encode("utf-8"), headers=headers)
        return connection.getresponse().status


def flush(db, parts, token):
    pending = db.execute(
        "SELECT id, payload FROM pending WHERE rejected_reason IS NULL ORDER BY id LIMIT 50"
    ).fetchall()
    for key, payload in pending:
        try:
            status = send(parts, payload, token)
        except (OSError, http.client.HTTPException) as error:
            print(f"yukimiru: upload unavailable ({error})", file=sys.stderr)
            break
        if status in REJECTED:
            with db:
                db.execute(
                    "UPDATE pending SET rejected_reason=? WHERE id=?",
                    (f"HTTP {status}", key),
                )
            print(f"yukimiru: record {key} rejected (HTTP {status})", file=sys.stderr)
        elif 200 <= status < 300:
            with db:
                db.execute("DELETE FROM pending WHERE id=?", (key,))
        else:
            print(f"yukimiru: upload failed (HTTP {status})", file=sys.stderr)
            break
    pending, rejected = db.execute(
        "SELECT COUNT(*) - COUNT(rejected_reason), COUNT(rejected_reason) FROM pending"
    ).fetchone()
    print(f"Pending: {pending}; rejected: {rejected}")
    return int(bool(pending or rejected))


def run(args, read_hardware):
    try:
        parts = endpoint(args.api_url)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", args.device_id):
            raise ValueError("device ID must be 1–64 ASCII letters, digits, dots, _ or -")
        with closing(open_spool(args.spool)) as db:
            if not args.flush_only:
                now = datetime.now(UTC)
                if args.simulation_file is not None:
                    record = normalize_record(
                        args.device_id,
                        "simulation",
                        read_simulation(args.simulation_file),
                        now,
                    )
                else:
                    record = normalize_record(
                        args.device_id, "measured", {"readings": read_hardware(args)}, now
                    )
                enqueue(db, record)
            return flush(db, parts, os.environ.get("YUKIMIRU_INGEST_TOKEN"))
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"yukimiru: {error}", file=sys.stderr)
        return 2
