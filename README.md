# ユキミル センサー CLI

Raspberry Pi 4 上で実センサーを読み取り、結果を標準出力に表示します。開発用の Web 作業台とシミュレーション CLI は [rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator) に移行しました。

## 実機で使う

64ビット版 Raspberry Pi OS と Python 3.13 を用意します。DS18B20 を使う場合は 1-Wire、ADS1115 を使う場合は I2C を有効にします。SEN0598 を使う場合は UART ハードウェアを有効にし、シリアルのログインシェルを無効にして再起動します。CLI は対象デバイスにアクセスできる一般ユーザーで実行します。Raspberry Pi OS の既定のグループは GPIO が `gpio`、I2C が `i2c`、UART が `dialout` です。

### ソースからセットアップ

`git` と [uv](https://docs.astral.sh/uv/getting-started/installation/) を用意して実行します。

```bash
git clone https://github.com/dcon2027-yukidaruma/yukimiru-client.git
cd yukimiru-client
sh scripts/setup-pi.sh
uv run --no-sync yukimiru pins
uv run --no-sync yukimiru read --sensor ds18b20 --sensor hc_sr04 --sensor am2302 --json
```

`pyproject.toml` の `pi` に実機用の依存関係を定義し、`uv.lock` でバージョンを固定しています。セットアップスクリプトは `pi` を含む環境を同期し、AM2302 用の `adafruit_dht` などを同じ Python 環境から読み込めることを確認します。実機を使うときはセットアップスクリプトを実行してから `uv run --no-sync` で起動します。配線は [センサー仕様](docs/spec.md) を参照してください。

### リリースのwheelからセットアップ

[GitHub Releases](https://github.com/dcon2027-yukidaruma/yukimiru-client/releases) の同じリリースから `pi-requirements.txt` と `yukimiru_client-*.whl` を同じディレクトリに取得します。Python の仮想環境を作成し、ロック済みの依存関係を入れてから CLI をインストールします。

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r pi-requirements.txt
.venv/bin/python -m pip install --no-deps ./yukimiru_client-*.whl
.venv/bin/python -m pip check
.venv/bin/yukimiru read --sensor ds18b20 --sensor hc_sr04 --sensor am2302 --json
```

仮想環境を作成できない場合は Raspberry Pi OS の `python3-venv` を導入します。オフラインで設置する場合は、同じ OS と Python を使う準備機で `pip download --require-hashes -r pi-requirements.txt -d wheelhouse` を実行して依存パッケージを準備します。設置先では依存関係のインストールに `--no-index --find-links wheelhouse` を追加します。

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
