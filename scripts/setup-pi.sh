#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

uv sync --locked --no-dev --extra pi --python 3.13
uv run --no-sync python - <<'PY'
import adafruit_dht
import board
import gpiod
import lgpio
import serial
from adafruit_ads1x15.ads1115 import ADS1115

print("Raspberry Pi sensor drivers are ready.")
PY
