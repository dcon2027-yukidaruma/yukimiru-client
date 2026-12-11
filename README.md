# ユキミル センサー CLI

Raspberry Pi 4 上で実センサーを読み取り、結果を標準出力に表示します。開発用の Web 作業台とシミュレーション CLI は [rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator) に移行しました。

## 実機で使う

Raspberry Pi OS 64ビット版と Python 3.13 を用意し、I2C と 1-Wire を有効にします。UART はハードウェアを有効にし、ログインシェルを無効にして再起動します。CLI は `i2c`、`gpio`、`dialout` の権限を持つ一般ユーザーで実行します。

```bash
git clone https://github.com/dcon2027-yukidaruma/yukimiru-client.git
cd yukimiru-client
uv sync --locked --no-dev --extra pi
uv run --no-sync yukimiru pins
uv run --no-sync yukimiru read --sensor ds18b20 --json
uv run --no-sync yukimiru read --sensor uart
```

配線と読み取りの詳細は [センサー仕様](docs/spec.md) を参照してください。設置先をオフラインにする場合は、同じ OS と Python を使う準備機で、リリースの wheel と `pi` 依存関係の wheel をそろえます。設置先で `pip install --no-index --find-links wheelhouse 'yukimiru-client[pi]'` を使って導入できます。

## 検証と配布

```bash
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run pytest tests/unit --cov
uv build --wheel --no-sources
```

GitHub Actions はユニットテスト、行・分岐カバレッジ、ビルド、wheel のコマンド起動確認を実行します。全チェックを通過した `main` の wheel と SHA-256 は GitHub Releases に配布されます。

## CI での Raspberry Pi 4 検証

GitHub Actions は対象コミットから作った wheel を [rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator) の Raspberry Pi OS ゲストで実行します。SEN0598 の通常値、応答タイムアウト、下限値を確認し、全件をゲストの microSD へ保存して読み戻します。このジョブはビルド済み wheel の公開条件に含まれます。
