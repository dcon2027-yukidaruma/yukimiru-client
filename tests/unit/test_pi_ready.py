"""No hardware, system manager, or network access. Only temporary synthetic data."""

import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from yukimiru import cli, upload

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/pi_ready.py"
spec = importlib.util.spec_from_file_location("pi_ready", SCRIPT)
pi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pi)

SITE = "demo-hidden-site"
read_carrier = pi.carrier


class TestPiReady(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(UTC)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.queue = self.root / "mock.sqlite"
        self.probes = self.root / "probes"
        self.probes.mkdir()
        self.probe = self.probes / ("28-" + "a" * 12)
        self.probe.mkdir()
        command = "/synthetic/bin/yukimiru upload" + "".join(
            " --sensor " + s for s in pi.SENSORS
        )
        self.timer = dict(
            LoadState="loaded",
            ActiveState="active",
            NeedDaemonReload="no",
            UnitFileState="enabled",
        )
        self.service = dict(
            LoadState="loaded",
            ActiveState="inactive",
            Type="oneshot",
            NeedDaemonReload="no",
            Result="success",
            ExecMainStatus="0",
            ExecMainExitTimestampMonotonic="40000000",
            ExecStart="{ path=... ; argv[]=" + command + " ; ignore_errors=no ; }",
            User="demo-collector",
            DropInPaths="/units/90-sensors.conf /units/extra.conf",
        )
        self.enterContext(patch.multiple(pi, QUEUE=self.queue, PROBES=self.probes))
        self.enterContext(
            patch.object(pi, "unit", side_effect=lambda kind, keys: getattr(self, kind))
        )
        self.enterContext(patch.object(pi.subprocess, "run", side_effect=AssertionError))
        self.sync = self.enterContext(patch.object(pi, "text_command", return_value="yes"))
        self.elapsed = self.enterContext(patch.object(pi, "uptime", return_value=600))
        self.free = self.enterContext(patch.object(pi, "disk", return_value=(1000, True)))
        self.link = self.enterContext(patch.object(pi, "carrier", return_value=True))
        self.get = self.enterContext(patch.object(pi, "HTTPSConnection"))
        self.connection = self.get.return_value
        self.response = self.connection.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.values = {
            "ads1115": {
                "status": "ok",
                "values": {
                    k: {"counts": 42, "volts": 0.00525}
                    for k in ("bend_1", "bend_2", "rpr_220")
                },
            },
            "ds18b20": {"status": "ok", "values": {"temperature_c": 3.25}},
            "am2302": {
                "status": "ok",
                "values": {"temperature_c": 9, "humidity_percent": 33},
            },
            "hx711_5kg": {"status": "ok", "values": {"counts": -77}},
            "hx711_10kg": {"status": "ok", "values": {"counts": 1234567}},
        }
        self.seed(115)
        self.current = self.seed(38)
        self.api()

    def sql(self, statement, values=()):
        with closing(sqlite3.connect(self.queue)) as db, db:
            db.execute(statement, values)

    def seed(self, age, device=SITE, source="measured", sent=1):
        # Build the real collector schema and use its UTC and payload normalization.
        record = upload.normalize_record(
            device, source, {"readings": self.values}, self.now - timedelta(seconds=age)
        )
        with closing(upload.open_spool(self.queue)) as db, db:
            key = upload.enqueue(db, record)
            db.execute("UPDATE pending SET uploaded=? WHERE id=?", (sent, key))
        return record

    def api(self, **changes):
        obj = dict(
            server_time=self.now.isoformat(),
            device_id=SITE,
            source="measured",
            stale=False,
            latest=self.current,
        )
        obj.update(changes)
        self.response.read.return_value = json.dumps(obj).encode()

    def run_check(self, code, *, check_api=True, **opts):
        out = pi.inspect(**opts, check_api=check_api)
        self.assertEqual(pi.summarize(out), code, out)
        for forbidden in (
            SITE,
            "private-error",
            "1234567",
            "demo-collector",
            self.probe.name,
        ):
            self.assertNotIn(forbidden, json.dumps(out))
        return out

    def test_read_only_healthy(self):
        self.seed(9, source="simulation")
        initial = self.queue.read_bytes()
        self.run_check(0)
        self.assertEqual(self.queue.read_bytes(), initial)
        self.assertFalse(list(self.root.glob("mock.sqlite-*")))
        self.get.assert_called_once_with(pi.API, timeout=8)
        args, kw = self.connection.request.call_args
        self.assertEqual(args[0], "GET")
        self.assertTrue(args[1].endswith("&source=measured&history=0"))
        self.assertEqual(kw, {"headers": {"Cache-Control": "no-cache"}})

    def test_known_probe_loss_preserves_other_results(self):
        self.probe.rmdir()
        self.values["ds18b20"] = {
            "status": "disconnected",
            "error": "private-error",
            "values": {},
        }
        self.current = self.seed(6)
        del self.current["readings"]["ds18b20"]["values"]
        self.api()
        out = self.run_check(1)
        self.assertIn("未検出", out["DS18B20"]["detail"])
        for key in ("ADS1115", "受信照合", "収集タイマー"):
            self.assertEqual(out[key]["state"], pi.OK)

    def test_previous_boot_and_indoor_data_are_excluded(self):
        self.elapsed.return_value = 12
        self.run_check(2)
        self.get.assert_not_called()
        self.elapsed.return_value = 300
        self.run_check(2, since=self.now)
        self.run_check(2, since=self.now - timedelta(seconds=45))
        self.run_check(0, since=self.now - timedelta(seconds=120))

    def test_systemd_wait_and_failures(self):
        self.service["ActiveState"] = "activating"
        self.run_check(2)
        self.service["ActiveState"] = "failed"
        self.run_check(1)
        self.service["ActiveState"] = "inactive"
        self.timer["UnitFileState"] = "disabled"
        self.run_check(1)
        self.timer["UnitFileState"] = "enabled"
        self.service["ExecStart"] = self.service["ExecStart"].replace("ds18b20", "uart")
        self.run_check(1)

    def test_direct_systemd_selection_with_multiple_probes(self):
        # Match the native Ansible command too, without assuming a local override.
        del self.service["DropInPaths"]
        (self.probes / ("28-" + "b" * 12)).mkdir()
        self.run_check(1)
        argv = ["upload"]
        for sensor in ("ads1115", "ds18b20", "hx711_10kg", "hx711_5kg", "am2302"):
            argv.extend(["--sensor", sensor])
        argv.extend(["--ds-id", self.probe.name])
        args = cli.parser().parse_args(argv)
        self.assertEqual(set(args.sensor), set(pi.SENSORS))
        self.assertEqual(args.ds_id, self.probe.name)
        self.service["ExecStart"] = "{ argv[]=/bin/yukimiru " + " ".join(argv) + " ; }"
        self.run_check(0)
        self.probe.rmdir()
        self.run_check(1)

    def test_reject_extra_sensor_and_simulation(self):
        original = self.service["ExecStart"]
        for option in (
            "--sensor uart",
            "--sensor hc_sr04",
            "--simulation-file demo",
            "--flush-only",
        ):
            with self.subTest(option=option):
                self.service["ExecStart"] = original.replace(
                    " ; ignore", f" {option} ; ignore"
                )
                result = self.run_check(1)
                self.assertEqual(result["収集設定"]["state"], pi.WARN)

    def test_nonstandard_database_stays_untouched(self):
        with closing(sqlite3.connect(self.queue)) as db:
            db.execute("PRAGMA journal_mode=WAL")
        initial = self.queue.read_bytes()
        self.run_check(2)
        self.assertEqual(self.queue.read_bytes(), initial)
        self.assertFalse(list(self.root.glob("mock.sqlite-*")))
        self.get.assert_not_called()

    def test_missing_or_damaged_database(self):
        self.queue.rename(self.queue.with_suffix(".offline"))
        self.run_check(2)
        self.assertFalse(self.queue.exists())
        self.queue.write_bytes(b"short")
        self.run_check(2)
        self.assertEqual(self.queue.read_bytes(), b"short")
        self.get.assert_not_called()

    def test_unknown_unit_status_does_not_hide_other_checks(self):
        del self.service["ExecMainExitTimestampMonotonic"]
        self.assertEqual(self.run_check(2)["収集サービス"]["state"], pi.UNKNOWN)
        self.service["ExecMainExitTimestampMonotonic"] = "0"
        self.run_check(2)
        self.service["ExecMainExitTimestampMonotonic"] = "30000000"
        del self.service["ExecStart"]
        report = self.run_check(2)
        self.assertEqual(report["収集設定"]["state"], pi.UNKNOWN)
        self.assertEqual(report["収集サービス"]["state"], pi.OK)
        self.assertEqual(report["受信照合"]["state"], pi.OK)

    def test_read_failure_and_unknown_results(self):
        self.free.side_effect = PermissionError("private-error")
        self.link.side_effect = FileNotFoundError()
        self.elapsed.side_effect = ValueError()
        self.sync.return_value = "unknown"
        self.probe.rmdir()
        self.probes.rmdir()
        report = self.run_check(2)
        for name in ("1-Wire", "保存先", "回線", "実測", "時刻同期", "受信照合"):
            self.assertEqual(report[name]["state"], pi.UNKNOWN)

    def test_wireless_or_wired_link(self):
        net = self.root / "net"
        port = net / "synthetic"
        port.mkdir(parents=True)
        (net / "lo").mkdir()
        (port / "operstate").write_text("up")
        (port / "carrier").write_text("1")
        with patch.object(pi, "Path", return_value=net):
            self.assertTrue(read_carrier())
            (port / "carrier").write_text("0")
            self.assertFalse(read_carrier())

    def test_ambiguous_site_does_not_contact_api(self):
        self.seed(4, device="other-site")
        self.run_check(2)
        self.get.assert_not_called()
        self.run_check(0, device=SITE)

    def test_pending_and_rejected(self):
        self.seed(150, sent=0)
        self.run_check(1)
        self.sql("UPDATE pending SET rejected_reason='private-error' WHERE uploaded=0")
        self.assertIn("拒否1件", self.run_check(1)["キュー"]["detail"])

    def test_bad_sample(self):
        self.sql("UPDATE pending SET payload='private-error'")
        self.run_check(2)

    def test_sensor_and_value_shape(self):
        self.values["hx711_5kg"]["values"]["counts"] = True
        self.values["ads1115"]["values"]["bend_1"]["volts"] = 12
        self.values["uart"] = {"status": "disconnected"}
        self.current = self.seed(5)
        self.api()
        out = self.run_check(1)
        for key in ("実測", "HX711 5 kg", "ADS1115"):
            self.assertEqual(out[key]["state"], pi.WARN)

    def test_clock_storage_and_carrier(self):
        self.link.return_value = False
        self.free.return_value = (3, False)
        self.sync.return_value = "no"
        out = self.run_check(1)
        for key in ("時刻同期", "保存先", "回線"):
            self.assertEqual(out[key]["state"], pi.WARN)

    def test_only_old_or_future_data(self):
        self.elapsed.return_value = 5000
        self.sql("DELETE FROM pending")
        self.current = self.seed(601)
        self.api()
        self.run_check(1)
        self.current = self.seed(-20)
        self.api()
        self.run_check(1)

    def test_offline_and_unavailable(self):
        self.run_check(0, check_api=False)
        self.get.assert_not_called()
        self.response.status = 503
        self.run_check(2)
        self.get.side_effect = TimeoutError("private-error")
        self.run_check(2)

    def test_wrong_site_stale_different_sample_and_clock_skew(self):
        self.api(device_id="other-site")
        self.run_check(2)
        self.api(stale=True)
        self.run_check(1)
        self.api(server_time=(self.now - timedelta(minutes=5)).isoformat())
        self.run_check(1)
        self.current["readings"]["ds18b20"]["values"]["temperature_c"] = 12
        self.api()
        self.run_check(1)

    def test_json_cli(self):
        with (
            patch.object(sys, "argv", ["pi_ready.py", "--json"]),
            redirect_stdout(io.StringIO()) as captured,
        ):
            self.assertEqual(pi.main(), 0)
        self.assertEqual(json.loads(captured.getvalue())["exit"], 0)
        self.assertNotIn(SITE, captured.getvalue())
        self.get.assert_not_called()

    def test_only_complete_check_api_option_enables_dashboard(self):
        with (
            patch.object(sys, "argv", ["pi_ready.py", "--check"]),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            pi.main()
        self.get.assert_not_called()
        with (
            patch.object(
                sys,
                "argv",
                [
                    "pi_ready.py",
                    "--check-api",
                    "--device",
                    SITE,
                    "--since",
                    (self.now - timedelta(seconds=120)).isoformat(),
                ],
            ),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(pi.main(), 0)
        self.get.assert_called_once_with(pi.API, timeout=8)
        self.assertNotIn(SITE, output.getvalue())


if __name__ == "__main__":
    unittest.main()
