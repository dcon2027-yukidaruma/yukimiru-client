"""Raspberry Piの5系統を読み取り専用で点検。既定では外部通信なし。"""

import argparse
import json
import os
import re
import shlex
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode

QUEUE = Path("/var/lib/yukimiru-collector/pending.sqlite3")
PROBES = Path("/sys/bus/w1/devices")
SENSORS = ("ads1115", "am2302", "hx711_5kg", "hx711_10kg", "ds18b20")
LABELS = ("ADS1115", "AM2302", "HX711 5 kg", "HX711 10 kg", "DS18B20")
API = "api.yukimiru.iy0306.com"
MAX_AGE = timedelta(minutes=10)
OK, WARN, UNKNOWN = "正常", "要確認", "未確認"
ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    OverflowError,
    AttributeError,
    RecursionError,
    sqlite3.Error,
    subprocess.SubprocessError,
    HTTPException,
)


def utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("timezone required")
    return stamp.astimezone(UTC)


def text_command(*args):
    return subprocess.run(
        args, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=8
    ).stdout.strip()


def unit(kind, fields):
    data = text_command(
        "/usr/bin/systemctl",
        "show",
        "--no-pager",
        "yukimiru-collector." + kind,
        "--property=LoadState,ActiveState,NeedDaemonReload," + fields,
    )
    return dict(line.split("=", 1) for line in data.splitlines() if "=" in line)


def loaded(data):
    return data["LoadState"] == "loaded" and data["NeedDaemonReload"] == "no"


def selection(service):
    commands = re.findall(r"argv\[\]=(.*?)\s+;", service["ExecStart"])
    if len(commands) != 1:
        raise ValueError("cannot identify effective collector command")
    args = shlex.split(commands[0])
    if len(args) < 2 or Path(args[0]).name != "yukimiru" or args[1] != "upload":
        return False, None
    sensors = set()
    selected = None
    # Check the effective command, whether generated directly by Ansible or by a drop-in.
    options = iter(args[2:])
    for option in options:
        name, sep, value = option.partition("=")
        if not sep:
            value = next(options, "")
        if name == "--sensor":
            sensors.add(value)
        elif name == "--ds-id" and re.fullmatch(r"28-[a-f0-9]{12}", value):
            selected = value
        else:
            return False, None
    configured = (
        loaded(service)
        and service["User"] not in ("", "root", "0")
        and sensors == set(SENSORS)
    )
    return configured, selected


def uptime():
    return float(Path("/proc/uptime").read_text().split()[0])


def carrier():
    ports = [p for p in Path("/sys/class/net").iterdir() if p.name != "lo"]
    active = [p for p in ports if (p / "operstate").read_text().strip() == "up"]
    return any((p / "carrier").read_text().strip() == "1" for p in active)


def disk():
    stat = os.statvfs(QUEUE.parent)
    free = stat.f_bavail * stat.f_frsize // (1024 * 1024)
    writable = not stat.f_flag & os.ST_RDONLY
    return free, writable


def snapshot(device):
    # The collector uses a rollback journal. Do not create WAL sidecars on another layout.
    with QUEUE.open("rb") as stream:
        header = stream.read(20)
    if header[18:20] != bytes((1, 1)):
        raise ValueError("unsupported database")
    with closing(sqlite3.connect(QUEUE.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        counts = db.execute("""
            SELECT count(*),
                   count(*) FILTER (WHERE uploaded=1 AND rejected_reason IS NULL),
                   count(*) FILTER (WHERE uploaded=0 AND rejected_reason IS NULL),
                   count(*) FILTER (WHERE rejected_reason IS NOT NULL)
            FROM pending
        """).fetchone()
        sites = db.execute("""
            SELECT DISTINCT device_id FROM pending WHERE source='measured' LIMIT 2
        """).fetchall()
        if device is None and len(sites) == 1:
            device = sites[0][0]
        rows = db.execute(
            """
            SELECT observed_at, payload, uploaded, rejected_reason IS NOT NULL
            FROM pending WHERE source='measured' AND device_id=?
            ORDER BY observed_at DESC, id DESC LIMIT 5
        """,
            (device,),
        ).fetchall()
    if not rows or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", device):
        return counts, None, []
    return counts, device, rows


def normalize(record, device):
    if record["source"] != "measured" or record["device_id"] != device:
        raise ValueError("selection mismatch")
    readings = {k: {"values": {}, **r} for k, r in record["readings"].items()}
    return utc(record["observed_at"]), readings


def in_range(value, low, high):
    return type(value) in (float, int) and low <= value <= high


def counts(data, limit):
    return type(data["counts"]) is int and -limit <= data["counts"] < limit


def valid(sensor, data):
    if sensor == "ads1115":
        return all(
            counts(data[key], 32768) and in_range(data[key]["volts"], -4.096, 4.096)
            for key in ("bend_1", "bend_2", "rpr_220")
        )
    if sensor.startswith("hx711"):
        return counts(data, 1 << 23)
    if sensor == "ds18b20":
        return in_range(data["temperature_c"], -55, 125)
    return in_range(data["temperature_c"], -40, 80) and in_range(
        data["humidity_percent"], 0, 100
    )


def sensor_state(sensor, readings):
    try:
        entry = readings[sensor]
        status = entry["status"]
        if status == "ok":
            return "取得" if valid(sensor, entry["values"]) else "値異常"
        return {
            "disconnected": "未検出",
            "read_error": "読取失敗",
            "wiring_error": "配線エラー",
        }.get(status, UNKNOWN)
    except ERRORS:
        return UNKNOWN


def dashboard(device):
    # Fixed public endpoint, no redirect, credentials, proxies or measurement upload.
    query = urlencode({"device_id": device, "source": "measured", "history": 0})
    with closing(HTTPSConnection(API, timeout=8)) as client:
        client.request(
            "GET", "/api/v1/dashboard?" + query, headers={"Cache-Control": "no-cache"}
        )
        with client.getresponse() as response:
            if response.status != 200:
                raise ValueError("dashboard error")
            data = response.read(524289)
            if len(data) > 524288:
                raise ValueError("dashboard size")
            return json.loads(data)


def inspect(device=None, since=None, *, check_api=False):
    checks = {}

    def check(name, ok, detail):
        state = UNKNOWN if ok is None else OK if ok else WARN
        checks[name] = {"state": state, "detail": detail}

    def read(name, function):
        try:
            return function()
        except ERRORS + (IndexError,):
            check(name, None, "情報を取得できません")
            return None

    def timer_status():
        t = unit("timer", "UnitFileState")
        good = loaded(t) and t["ActiveState"] == "active" and t["UnitFileState"] == "enabled"
        check("収集タイマー", good, "稼働・自動起動有効" if good else "稼働・自動起動を確認")

    def service_status():
        s = unit(
            "service",
            "Type,User,ExecStart,Result,ExecMainStatus,ExecMainExitTimestampMonotonic",
        )
        if s["ActiveState"] in ("activating", "active", "deactivating"):
            check("収集サービス", None, "収集中の可能性。完了後に再確認")
        elif s["ActiveState"] == "inactive" and s.get("ExecMainExitTimestampMonotonic") in (
            "0",
            "",
            None,
        ):
            check("収集サービス", None, "今回の起動後に完了した記録なし")
        else:
            good = (
                loaded(s)
                and s["Type"] == "oneshot"
                and s["ActiveState"] == "inactive"
                and s["Result"] == "success"
                and s["ExecMainStatus"] == "0"
            )
            check("収集サービス", good, "前回成功・待機" if good else "前回結果・設定を確認")
        return s

    def configuration(s):
        configured, selected = selection(s)
        check(
            "収集設定",
            configured,
            "指定の5系統" if configured else "実行ユーザー・起動引数を確認",
        )

        return configured, selected

    read("収集タイマー", timer_status)
    service = read("収集サービス", service_status)
    config = read("収集設定", lambda: configuration(service)) if service else None
    if not service:
        check("収集設定", None, "サービス設定不明")
    probes = read(
        "1-Wire", lambda: {p.name for p in PROBES.iterdir() if p.name.startswith("28-")}
    )
    if probes is None:
        check("1-Wire", None, "検出情報を取得できません")
    else:
        info = f"DS18B20を{len(probes)}台検出"
        if not config or not config[0]:
            check("1-Wire", None, info + "・対象設定不明")
        elif config[1] is not None:
            found = config[1] in probes
            check(
                "1-Wire",
                found,
                info + ("・指定の機器を検出" if found else "・指定の機器は未検出"),
            )
        else:
            check("1-Wire", len(probes) == 1, info)
    storage = read("保存先", disk)
    if storage:
        free, writable = storage
        check(
            "保存先",
            writable and free >= 256,
            f"空き{free} MiB" + ("" if writable else "・読取専用"),
        )
    link = read("回線", carrier)
    if link is not None:
        check("回線", link, "リンクあり" if link else "リンクなし")
    sync = read(
        "時刻同期",
        lambda: text_command(
            "/usr/bin/timedatectl", "show", "--property=NTPSynchronized", "--value"
        ),
    )
    if sync is not None:
        check(
            "時刻同期",
            {"yes": True, "no": False}.get(sync),
            "同期済み" if sync == "yes" else "同期未確認",
        )

    result = read("キュー", lambda: snapshot(device))
    rows = []
    if result:
        totals, device, rows = result
        total, sent, pending, rejected = totals
        check(
            "キュー",
            total == sent and pending == rejected == 0,
            f"保存{total}件・送信{sent}件・未送信{pending}件・拒否{rejected}件",
        )
    elapsed = read("起動時刻", uptime)
    now = datetime.now(UTC)
    samples = []
    if elapsed is not None and 0 <= elapsed < 1e9:
        start = now - timedelta(seconds=elapsed)
        start = max(start, since) if since else start
        check(
            "対象開始", True if sync == "yes" else None, start.isoformat(timespec="seconds")
        )
        for at, raw, uploaded, rejected in rows:
            try:
                stamp, readings = normalize(json.loads(raw), device)
                if stamp != utc(at):
                    raise ValueError("inconsistent queue")
                if stamp >= start:
                    samples.append((stamp, readings, uploaded == 1 and not rejected))
            except ERRORS:
                samples.clear()
                break
    else:
        check("起動時刻", None, "今回の起動を確認できません")
    if not samples:
        check("実測", None, "対象の実測なし、地点の特定不可、または記録不明")
    else:
        stamp, readings, sent = samples[0]
        age = now - stamp
        current = timedelta(0) <= age <= MAX_AGE
        detail = f"最新 {stamp.isoformat(timespec='seconds')}"
        detail += (
            f"・{round(age.total_seconds())}秒前"
            if age.total_seconds() >= 0
            else "・未来時刻"
        )
        if not sent:
            detail += "・送信未確認"
        if set(readings) != set(SENSORS):
            detail += "・5系統と不一致"
        check(
            "実測",
            current and sent and set(readings) == set(SENSORS),
            detail,
        )
        if len(samples) < 2:
            check("定期更新", None, "対象1件。次回の収集後に再確認")
        else:
            repeated = now - MAX_AGE <= samples[1][0] < stamp <= now and all(
                ok and set(data) == set(SENSORS) for _, data, ok in samples
            )
            check("定期更新", repeated, f"対象{len(samples)}件を確認（最大5件）")
    for key, label in zip(SENSORS, LABELS, strict=True):
        states = [sensor_state(key, data) for _, data, _ in samples]
        good = states.count("取得")
        if states:
            check(
                label,
                None if UNKNOWN in states else good == len(states),
                f"最新 {states[0]}・取得{good}/{len(states)}件",
            )
        else:
            check(label, None, "対象の実測なし")

    def remote():
        data = dashboard(device)
        if data["device_id"] != device or data["source"] != "measured":
            raise ValueError("unexpected dashboard")
        delta = abs((datetime.now(UTC) - utc(data["server_time"])).total_seconds())
        check("サーバー時刻", delta <= 30, f"時計差 約{round(delta)}秒")
        if data["latest"] is None:
            check("受信照合", None, "照合対象なし")
            return
        if type(data["stale"]) is not bool:
            raise ValueError("unknown freshness")
        same = normalize(data["latest"], device) == samples[0][:2]
        fresh = data["stale"] is False and current
        check(
            "受信照合",
            same and fresh and sent,
            "最新の時刻・値・状態が一致"
            if same and fresh and sent
            else "鮮度・送信・一致を再確認",
        )

    if not check_api:
        checks["受信照合"] = {"state": "対象外", "detail": "外部通信なし・受信未照合"}
    elif not samples:
        check("受信照合", None, "該当する実測を確認できません")
    else:
        read("受信照合", remote)
    return checks


def summarize(checks):
    states = {item["state"] for item in checks.values()} - {"対象外"}
    return 1 if WARN in states else 0 if states == {OK} else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--device", help="実測地点が複数あるときの対象")
    parser.add_argument("--since", type=utc, help="移設後の開始日時（タイムゾーン必須）")
    parser.add_argument(
        "--check-api", action="store_true", help="地点指定を公開APIに送って最新の実測と照合"
    )
    parser.add_argument("--json", action="store_true", help="JSON形式で出力")
    args = parser.parse_args()
    checks = inspect(args.device, args.since, check_api=args.check_api)
    code = summarize(checks)
    if args.json:
        print(json.dumps({"exit": code, "checks": checks}, ensure_ascii=False, indent=2))
    else:
        for label, info in checks.items():
            print(f"[{info['state']}] {label}  {info['detail']}")
        done = "収集・受信の確認完了" if args.check_api else "ローカルの収集確認完了"
        print((done, "要確認項目あり", "未確認項目あり")[code])
        print("屋外の通電可否・設置場所・荷重校正は別途確認してください。")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
