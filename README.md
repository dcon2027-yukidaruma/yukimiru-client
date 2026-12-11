# ユキミル センサー CLI

Raspberry Pi 4 に接続するセンサーをローカルで読み取り、開発機では同じピン割り当てと読み取り処理を使って配線・応答を再現します。実行にはネットワーク接続が不要です。

## 開発機で試す

Python 3.13 と [uv](https://docs.astral.sh/uv/getting-started/installation/) を用意します。開発用依存関係の取得は初回のセットアップ時に行います。

```bash
gh repo clone dcon2027-yukidaruma/yukimiru-client
cd yukimiru-client
uv sync --locked
uv run yukimiru pins
uv run yukimiru simulate
uv run yukimiru simulate --preset miswired --json
```

プリセットは `normal`（正常）、`disconnected`（未接続）、`miswired`（UART のピン逆接続）、`bad-data`（CRC 不一致・応答なし）です。`--sensor` で対象を絞り込めます。終了コードは正常が 0、読み取りや配線異常が 1、設定や引数のエラーが 2 です。

配線や応答値を自由に変えるには、雛形を出力して編集します。たとえば `uart.pins` で `tx: 15` と `rx: 14` を指定すると、逆接続を再現できます。

```bash
uv run yukimiru example > scenario.json
uv run yukimiru simulate --scenario scenario.json --json
```

## Raspberry Pi 4 で読む

Raspberry Pi OS 64ビット版と Python 3.13 を使用します。`raspi-config` で I2C と 1-Wire を有効にし、シリアルハードウェアを有効、シリアルログインを無効にして再起動します。CLI は一般ユーザーで実行し、必要に応じて `i2c`、`gpio`、`dialout` グループを設定します。[Raspberry Pi のインターフェース設定](https://www.raspberrypi.com/documentation/computers/configuration.html#hardware-communication)

```bash
uv sync --locked --no-dev --extra pi
uv run --no-sync yukimiru pins
uv run --no-sync yukimiru read --sensor ds18b20 --json
uv run --no-sync yukimiru read --sensor hx711_10kg --sensor hx711_5kg
```

配線前に [ピンの仕様](docs/spec.md#ピン割り当て) を確認してください。ADS1115 のアドレスと入力、DS18B20 の個体 ID、UART のポートとボーレートは `yukimiru read --help` に従って指定できます。

ネットワークに接続できない設置先へ持ち込む場合は、同じ Raspberry Pi OS 64ビット版・Python 3.13 の準備機で依存関係を wheel に集め、リリースの wheel と一緒にコピーします。以下の例では先にリリースの wheel をカレントディレクトリへ置きます。

```bash
# 準備機
python3.13 -m pip wheel --wheel-dir wheelhouse "./yukimiru_client-0.2.0-py3-none-any.whl[pi]"

# 設置先
python3.13 -m venv .venv
.venv/bin/pip install --no-index --find-links wheelhouse "yukimiru-client[pi]==0.2.0"
.venv/bin/yukimiru read --sensor ds18b20
```

## 検証と配布

```bash
uv run ruff format --check .
uv run ruff check .
uv run pytest tests/unit --cov --cov-report=term-missing
uv build --wheel --no-sources
uv run pytest tests/e2e
```

Actions は Pull Request と `main` の push で整形、lint、テスト、カバレッジ、wheel ビルドを実行します。行と分岐にはそれぞれ 80% の最低基準を適用します。E2E はビルドした wheel を新しい仮想環境にインストールし、CLI プロセスの IP ソケットと DNS を禁止した状態で [GPIO のテストケース](docs/spec.md#e2e-で確認するケース) を実行します。各ケースの結果は Actions ログと `gpio-e2e-results` の JUnit XML で確認できます。

全チェックを通過した `main` では、テスト済みの wheel と SHA-256 を GitHub Releases に自動配布します。
