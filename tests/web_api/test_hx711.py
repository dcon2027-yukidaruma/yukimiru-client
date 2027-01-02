"""Exercise the real yukimiru-web-sv executable with disposable local S3 storage."""

import json
import os
import socket
import subprocess
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path

import pytest

from yukimiru import upload
from yukimiru.hx711 import Burst, annotate_steps
from yukimiru.sensors import collect

BINARY = os.environ.get("YUKIMIRU_TEST_API_BINARY")
pytestmark = pytest.mark.skipif(not BINARY, reason="set YUKIMIRU_TEST_API_BINARY")
BUCKET = "test-hx711"
HOST = "127.0.0.1"


@pytest.fixture
def storage(monkeypatch):
    # Test-only dependencies. No AWS configuration, shared buckets, or production API.
    import boto3
    from moto.server import ThreadedMotoServer

    monkeypatch.setenv("NO_PROXY", HOST)
    monkeypatch.setenv("no_proxy", HOST)
    server = ThreadedMotoServer(ip_address=HOST, port=0, verbose=False)
    server.start()
    try:
        endpoint = f"http://{HOST}:{server.get_host_and_port()[1]}"
        with closing(
            boto3.client(
                "s3",
                endpoint_url=endpoint,
                region_name="us-east-1",
                aws_access_key_id="test",
                aws_secret_access_key="test",
            )
        ) as s3:
            s3.create_bucket(Bucket=BUCKET)
            yield endpoint, s3
    finally:
        server.stop()


@contextmanager
def web_api(endpoint, tmp_path):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    # Deliberately pass no inherited service settings or credentials.
    environment = {
        "LISTEN_ADDR": f"{HOST}:{port}",
        "READINGS_BACKEND": "r2",
        "R2_ENDPOINT": endpoint,
        "R2_BUCKET": BUCKET,
        "R2_ACCESS_KEY_ID": "test",
        "R2_SECRET_ACCESS_KEY": "test",
        "INGEST_TOKEN": "local-test-only",
    }
    with subprocess.Popen(
        [str(Path(BINARY).resolve())], cwd=tmp_path, env=environment
    ) as api:
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and api.poll() is None:
                try:
                    with closing(HTTPConnection(HOST, port, timeout=2)) as conn:
                        conn.request("GET", "/healthz")
                        if conn.getresponse().status == 200:
                            break
                except OSError:
                    pass
                time.sleep(0.05)
            else:
                pytest.fail("yukimiru-web-sv failed to become ready")
            yield port
        finally:
            if api.poll() is None:
                api.terminate()
                try:
                    api.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    api.kill()


def test_burst_round_trip_after_server_restart(tmp_path, storage, monkeypatch):
    endpoint, s3 = storage
    monkeypatch.setenv("YUKIMIRU_HX711_10KG_RANGE_LIMIT", "5000")
    monkeypatch.setenv("YUKIMIRU_HX711_10KG_STEP_LIMIT", "6000")
    monkeypatch.setenv("YUKIMIRU_HX711_5KG_RANGE_LIMIT", "400")
    monkeypatch.setenv("YUKIMIRU_HX711_5KG_STEP_LIMIT", "0")

    class Hardware:
        ten = (0,) * 5

        def read(self, name):
            if name == "hx711_10kg":
                return Burst(self.ten, retries=1)
            return Burst((0xFFFFFF, 0x7FFFFF, 0, 1, 2))

    reader = Hardware()
    now = datetime.now(UTC) - timedelta(minutes=2)
    expected = []
    with closing(upload.open_spool(tmp_path / "queue")) as db:
        for i in range(2):
            if i:
                reader.ten = (0xFFFFFF, 3000, 9000, 15000, 30000)
            doc = {"readings": collect(reader, ["hx711_10kg", "hx711_5kg"])}
            record = upload.normalize_record(
                "test-hx711", "measured", doc, now + timedelta(seconds=i * 60)
            )
            annotate_steps(record, upload.previous_record(db, record))
            upload.enqueue(db, record)
            expected.append(record["readings"])
        with web_api(endpoint, tmp_path) as port:
            parts = upload.endpoint(f"http://{HOST}:{port}/api/v1/readings")
            assert upload.flush(db, parts, "local-test-only") == 0
            assert upload.send(parts, json.dumps(record), "local-test-only") == 200

    # Verify persisted objects independently and force reads through a fresh API process.
    objects = s3.list_objects_v2(Bucket=BUCKET)["Contents"]
    assert len(objects) == 2
    stored = []
    for item in objects:
        with closing(s3.get_object(Bucket=BUCKET, Key=item["Key"])["Body"]) as body:
            stored.append(json.load(body))
    assert [
        row["readings"] for row in sorted(stored, key=lambda s: s["observed_at"])
    ] == expected
    with (
        web_api(endpoint, tmp_path) as port,
        closing(HTTPConnection(HOST, port, timeout=10)) as conn,
    ):
        conn.request("GET", "/api/v1/dashboard?device_id=test-hx711&source=measured")
        response = conn.getresponse()
        assert response.status == 200
        dashboard = json.load(response)
    assert [row["readings"] for row in dashboard["history"]] == expected
    assert dashboard["latest"]["readings"] == expected[-1]
    assert dashboard["sensor_states"]["hx711_10kg"] == "uncalibrated"
    ten = expected[-1]["hx711_10kg"]
    assert ten["status"] == "ok" and ten["values"]["counts"] == 9000
    burst = ten["values"]["burst"]
    assert burst["warning"] == burst["step_warning"] == 1
    assert burst["s1"] == -1 and burst["s5"] == 30000 and burst["step"] == 9000
    assert expected[-1]["hx711_5kg"]["values"]["burst"]["saturated"] == 1
