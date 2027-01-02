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

from .hx711 import STEP_LIMIT
from .sensors import HX711_SENSOR_IDS, SENSORS

STATUSES = {"ok", "disconnected", "read_error", "wiring_error"}
REJECTED = {400, 409, 413, 415, 422}
DEFAULT_SPOOL = Path.home() / ".local/state/yukimiru-client/pending.sqlite3"
DEFAULT_STORAGE_MIB = 128
MIB = 1024 * 1024
MAX_RECORD_BYTES = 256 * 1024


def add_arguments(parser):
    parser.add_argument("--api-url", default=os.environ.get("YUKIMIRU_API_URL"))
    parser.add_argument(
        "--device-id", default=os.environ.get("YUKIMIRU_DEVICE_ID", "roof-01")
    )
    parser.add_argument(
        "--spool", type=Path, default=os.environ.get("YUKIMIRU_SPOOL", DEFAULT_SPOOL)
    )
    parser.add_argument(
        "--max-storage-mib",
        type=int,
        default=os.environ.get("YUKIMIRU_MAX_STORAGE_MIB", DEFAULT_STORAGE_MIB),
        help="maximum local SQLite storage in MiB; oldest readings are evicted",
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


def used_pages(db):
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    return pages - free


def storage_target_pages(limit_pages, page_size):
    # Leave room for one maximum-sized reading and B-tree/index changes,
    # so even an out-of-order replay can be inserted before rotating history.
    return limit_pages - (MAX_RECORD_BYTES + page_size - 1) // page_size - 8


def evict_oldest(db, target_pages):
    removed = unsent = 0
    while used_pages(db) > target_pages:
        oldest = db.execute(
            "SELECT id, uploaded FROM pending ORDER BY observed_at, id LIMIT 1"
        ).fetchone()
        if oldest is None:
            raise ValueError("local storage limit is too small for the database")
        db.execute("DELETE FROM pending WHERE id=?", (oldest[0],))
        removed += 1
        unsent += not oldest[1]
    return removed, unsent


def rotate_history(db):
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    limit_pages = db.execute("PRAGMA max_page_count").fetchone()[0]
    return evict_oldest(db, storage_target_pages(limit_pages, page_size))


def report_eviction(removed, unsent):
    if removed:
        print(
            f"yukimiru: storage limit reached, removed {removed} oldest stored records "
            f"({unsent} not uploaded)",
            file=sys.stderr,
        )


def open_spool(path, max_storage_mib=DEFAULT_STORAGE_MIB):
    if not 1 <= max_storage_mib <= 4096:
        raise ValueError("--max-storage-mib must be between 1 and 4096")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    db = sqlite3.connect(path, timeout=30)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS pending (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    rejected_reason TEXT,
                    uploaded INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (device_id, source, observed_at)
                )
                """)
            # Databases created by the previous collector contain only unsent
            # and rejected records. Keep both when adding the uploaded flag.
            columns = db.execute("PRAGMA table_info(pending)").fetchall()
            if not any(column[1] == "uploaded" for column in columns):
                db.execute(
                    "ALTER TABLE pending ADD COLUMN uploaded INTEGER NOT NULL DEFAULT 0"
                )
            db.execute(
                "CREATE INDEX IF NOT EXISTS pending_observed_at ON pending(observed_at, id)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS pending_unsent ON pending(id) WHERE uploaded=0"
            )
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        limit_pages = max_storage_mib * MIB // page_size
        if db.execute("PRAGMA page_count").fetchone()[0] > limit_pages:
            # Only a reduced limit requires immediate rotation and compaction.
            # Otherwise flush-only can still retry an interrupted replay.
            with db:
                db.execute("BEGIN IMMEDIATE")
                target_pages = storage_target_pages(limit_pages, page_size)
                removed, unsent = evict_oldest(db, target_pages)
            report_eviction(removed, unsent)
            db.execute("VACUUM")
        actual_limit = db.execute(f"PRAGMA max_page_count={limit_pages}").fetchone()[0]
        if actual_limit != limit_pages:
            raise ValueError("could not enforce local storage limit")
    except (OSError, ValueError, sqlite3.Error):
        db.close()
        raise
    return db


def compare_hx711(db, record):
    """Flag a step between consecutive good bursts without adjusting either value."""
    sensors = record["readings"]
    if record["source"] != "measured" or not any(
        "burst" in sensors.get(k, {}).get("values", {}) for k in HX711_SENSOR_IDS
    ):
        return
    row = db.execute(
        "SELECT observed_at, payload FROM pending "
        "WHERE device_id=? AND source='measured' AND observed_at < ? "
        "ORDER BY observed_at DESC LIMIT 1",
        (record["device_id"], record["observed_at"]),
    ).fetchone()
    if not row:
        return
    try:
        elapsed = datetime.fromisoformat(record["observed_at"]) - datetime.fromisoformat(
            row[0]
        )
        if not 0 < elapsed.total_seconds() <= 120:
            return
        previous = json.loads(row[1])["readings"]
    except (KeyError, TypeError, ValueError):
        # Old or damaged diagnostics must not prevent storing a new measurement.
        return
    if not isinstance(previous, dict):
        return
    for name in HX711_SENSOR_IDS:
        before = previous.get(name, {})
        current = sensors.get(name, {})
        if not isinstance(before, dict) or before.get("status") != "ok":
            continue
        if current.get("status") != "ok":
            continue
        prev = before.get("values", {})
        values = current["values"]
        if (
            not isinstance(prev, dict)
            or "burst" not in values
            or "burst" not in prev
            or type(prev.get("counts")) is not int
        ):
            continue
        step = values["counts"] - prev["counts"]
        values["burst"].update(
            step=step,
            step_seconds=elapsed.total_seconds(),
            step_warning=int(abs(step) >= STEP_LIMIT),
        )


def enqueue(db, record):
    key = (record["device_id"], record["source"], record["observed_at"])
    payload = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False)
    payload_size = len(payload.encode("utf-8"))
    if payload_size > MAX_RECORD_BYTES:
        raise ValueError("reading exceeds the API payload limit")
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT id, payload FROM pending "
            "WHERE device_id=? AND source=? AND observed_at=?",
            key,
        ).fetchone()
        if existing is not None:
            if existing[1] != payload:
                raise ValueError(
                    "conflicting reading with the same device, source and timestamp"
                )
            # Preserve explicit replay of an identical previously delivered
            # record without adding a duplicate local history entry.
            db.execute("UPDATE pending SET uploaded=0 WHERE id=?", (existing[0],))
            return existing[0]
        # Reclaim the reserve if several records are queued without flushing.
        # The new reading can use it until its first delivery attempt, even
        # when replaying an observation older than the entire stored history.
        removed, unsent = rotate_history(db)
        inserted = db.execute(
            "INSERT INTO pending(device_id, source, observed_at, payload) "
            "VALUES (?, ?, ?, ?)",
            (*key, payload),
        )
    report_eviction(removed, unsent)
    return inserted.lastrowid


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


def flush(db, parts, token, *, priority_id=None):
    # Look up this run's reading separately to avoid sorting the entire backlog.
    eligible = "SELECT id, payload FROM pending WHERE uploaded=0 AND rejected_reason IS NULL"
    pending = db.execute(f"{eligible} AND id=?", (priority_id,)).fetchall()
    pending.extend(
        db.execute(
            f"{eligible} AND id IS NOT ? ORDER BY id LIMIT ?",
            (priority_id, 50 - len(pending)),
        )
    )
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
                db.execute("UPDATE pending SET uploaded=1 WHERE id=?", (key,))
        else:
            print(f"yukimiru: upload failed (HTTP {status})", file=sys.stderr)
            break
    with db:
        db.execute("BEGIN IMMEDIATE")
        removed, unsent = rotate_history(db)
    report_eviction(removed, unsent)
    pending, rejected = db.execute(
        "SELECT COUNT(*) - COUNT(rejected_reason), COUNT(rejected_reason) "
        "FROM pending WHERE uploaded=0"
    ).fetchone()
    stored = db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
    print(f"Pending: {pending}; rejected: {rejected}; stored: {stored}")
    return int(bool(pending or rejected or unsent))


def run(args, read_hardware):
    try:
        parts = endpoint(args.api_url)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", args.device_id):
            raise ValueError("device ID must be 1–64 ASCII letters, digits, dots, _ or -")
        with closing(open_spool(args.spool, args.max_storage_mib)) as db:
            priority_id = None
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
                    compare_hx711(db, record)
                priority_id = enqueue(db, record)
            return flush(
                db, parts, os.environ.get("YUKIMIRU_INGEST_TOKEN"), priority_id=priority_id
            )
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"yukimiru: {error}", file=sys.stderr)
        return 2
