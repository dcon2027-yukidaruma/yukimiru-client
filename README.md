# ユキミル センサー CLI

Raspberry Pi 4上で実センサーを読み取り、結果を標準出力またはWeb APIへ送信します。開発用のWeb作業台とシミュレーションCLIには[rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator)を使います。

## 実機で使う

64ビット版 Raspberry Pi OS と Python 3.13 を用意します。DS18B20 を使う場合は 1-Wire、ADS1115 を使う場合は I2C を有効にします。SEN0598 を使う場合は UART ハードウェアを有効にし、シリアルのログインシェルを無効にして再起動します。CLI は対象デバイスにアクセスできる一般ユーザーで実行します。Raspberry Pi OS の既定のグループは GPIO が `gpio`、I2C が `i2c`、UART が `dialout` です。

### Ansibleでセットアップ・更新

管理端末に Python 3.13 と uv を用意します。Raspberry Pi OS Lite（64-bit、Trixie）をインストールしてSSH接続できる状態にしてから、管理端末で実行します。

```bash
uv sync --locked --group ops
uv build --wheel --no-sources
uv export --locked --no-dev --extra pi --no-emit-project --output-file dist/pi-requirements.txt
cp ansible/inventory.example.yml ansible/inventory.local.yml
# inventory.local.yml の ansible_host と ansible_user を対象機に合わせる
uv run --locked --group ops ansible-playbook -i ansible/inventory.local.yml ansible/setup.yml --ask-pass --ask-become-pass
```

SSH鍵で接続する場合は `--ask-pass` を省略できます。SSHホスト鍵を事前に確認してください。接続先・ユーザー名はローカルのインベントリで指定し、パスワードは実行時に入力します。

Ansibleは公式APTの64-bitカーネル、必要なシステムパッケージ、I2C・1-Wire・UART（ログインシェル無効）、ユーザーのデバイス権限を管理します。設定やカーネルの変更によって再起動が必要な場合は再起動し、SSHの再接続を待ちます。同じwheelと依存関係ファイルで再実行すると同じ仮想環境を利用します。新しい環境の依存関係およびドライバーの検証後に `~/.local/bin/yukimiru` を切り替えます。

OSの全パッケージ更新も実施する場合は末尾に `-e yukimiru_upgrade_system=true` を付けます。設定管理は公式Raspberry Pi OSのAPTリポジトリを利用します。ネットワーク接続設定はOSの初期セットアップで行ってください。

公開済みのリリースを配備する場合は、同じリリースのwheelと `pi-requirements.txt` をディレクトリに格納し、`-e yukimiru_artifacts=/absolute/path/to/artifacts` を指定します。`dist/`（既定）または指定先には対象wheelを1つだけ置いてください。

配備後、実機の一般ユーザーで `~/.local/bin/yukimiru pins` とセンサーの `read` コマンドを実行できます。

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

## Web APIへの定期送信

`yukimiru upload`は、`read --json`と同じセンサードライバーとデコード処理で計測します。取得結果をSQLiteに保存し、1件ずつWeb APIへ送信します。センサーの一部でエラーが発生した場合も、取得できたデータとエラーをまとめて送信します。ロードセルの値は未校正のカウント値、距離はセンサーからの測定距離として記録します。

### 手動で計測して送信する

実機上でAPIのURLと機器IDを指定します。送信用Bearerトークンが設定されている場合は、環境変数`YUKIMIRU_INGEST_TOKEN`に設定してください。

```bash
yukimiru upload \
  --api-url https://api.yukimiru.iy0306.com/api/v1/readings \
  --device-id roof-01
```

送信URLと機器IDは、環境変数`YUKIMIRU_API_URL`と`YUKIMIRU_DEVICE_ID`でも設定できます。`--sensor`や`--ds-id`など、`read`と同じオプションで計測対象を指定できます。

### systemdタイマーで自動計測する

管理端末で[Ansibleによるセットアップ](#ansibleでセットアップ更新)と同じwheelをビルドして、ローカルのインベントリを編集します。

```yaml
yukimiru_upload_enabled: true
yukimiru_api_url: https://api.yukimiru.iy0306.com/api/v1/readings
yukimiru_device_id: roof-01
yukimiru_upload_interval_seconds: 60
```

これらの変数をインベントリの対象ホストに設定します。間隔は計測・送信処理の完了から次の起動までの秒数です。既存の実機にSSH管理ユーザーと別の実行ユーザーがある場合は、`yukimiru_install_user`に実行ユーザーを設定します。OSとセンサードライバーのセットアップが済んでいれば、`yukimiru_configure_os: false`でOS設定と再起動を省略できます。別の実行ユーザーに切り替える場合はAnsibleのSSHパイプライン（`ANSIBLE_PIPELINING=true`）を使えます。

送信用トークンは管理端末のAnsible Vaultに保存し、`yukimiru_ingest_token`として実行時に読み込みます。トークンをリポジトリにコミットしないでください。

```bash
uv run --locked --group ops ansible-vault create /path/to/collector-vault.yml
# yukimiru_ingest_token を設定
ANSIBLE_PIPELINING=true uv run --locked --group ops ansible-playbook \
  -i ansible/inventory.local.yml ansible/setup.yml \
  --extra-vars @/path/to/collector-vault.yml --ask-vault-pass
```

配備後は実機でタイマーのステータスと通信結果を確認できます。

```bash
systemctl status yukimiru-collector.timer
sudo journalctl -u yukimiru-collector.service -n 30 --no-pager
```

停止するときはインベントリの`yukimiru_upload_enabled`を`false`にしてAnsibleを再実行します。一時停止するには、`sudo systemctl stop yukimiru-collector.timer yukimiru-collector.service`を実行します。

### 開発環境でrpi-emulatorのデータを送る

[Webバックエンド](https://github.com/dcon2027-yukidaruma/yukimiru-web-sv)を起動し、`rpi-emulator`と`yukimiru-client`の両方を同じ親ディレクトリにチェックアウトします。それぞれで`uv sync --locked`を実行してから、クライアントのルートで次を実行します。

```bash
mkdir -p .demo
../rpi-emulator/.venv/bin/rpi-emulator simulate --preset normal --json > .demo/readings.json
uv run --locked yukimiru upload \
  --api-url http://127.0.0.1:8080/api/v1/readings \
  --device-id roof-01 \
  --simulation-file .demo/readings.json \
  --spool .demo/outbox.sqlite3
```

`--simulation-file`を使うと、データ種別は常に`simulation`（シミュレーション）になります。エミュレーターの`--preset disconnected`、`miswired`、`bad-data`ではセンサーエラーを再現できます。この場合もJSONが出力され、エミュレーターの終了コードは1になります。エミュレーターの`capture`で保存されたJSONを指定すれば、記録時刻を維持して履歴を再送できます。ファイル指定に`-`を使うと標準入力から読み込みます。

### 再送とエラー

計測時刻はUTCで保存し、機器ID・データ種別・計測時刻をAPI側の重複排除キーとして使います。送信済みのレコードはAPIから成功応答（2xx）を受け取った後にSQLiteから削除します。通信断・認証設定の不備・一時的なサーバーエラーなどでは未送信レコードが残り、次回の計測時に再送します。実測値は`measured`、エミュレーターのデータは`simulation`として保存します。

キューは1回の起動で最大50件を古い順に処理します。手動で再送だけを実行する場合は、同じ送信設定とSQLiteファイルを指定して`yukimiru upload --flush-only`を実行します。送信先ごとに別のキューを使ってください。

- 既定のキューは`~/.local/state/yukimiru-client/pending.sqlite3`です。`--spool`または`YUKIMIRU_SPOOL`で変更できます。
- systemdでのキューは`/var/lib/yukimiru-collector/pending.sqlite3`です。
- HTTP 400・409・413・415・422の応答は`rejected_reason`に記録され、自動再送の対象から外れます。データはSQLiteに残ります。原因を調べ、再送が適切な場合は運用者が対象レコードの`rejected_reason`を`NULL`に戻して再送します。
- 終了コードは、すべて送信済みの場合に0、未送信・拒否レコードが残る場合に1、入力・設定・ローカル保存エラーの場合に2です。

送信設定やネットワークを見直す際は、キューを維持してください。

## 検証と配布

```bash
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run pytest tests/unit --cov
uv run pytest tests/collector --collector-mode=integration --cov=yukimiru.upload
uv run pytest tests/collector --collector-mode=e2e --cov=yukimiru.upload
uv build --wheel --no-sources
```

単体テストはクライアント全体、結合テストとE2Eテストはコレクター（`yukimiru.upload`）の行・分岐カバレッジをそれぞれ80%以上にします。結合テストはローカルHTTPサーバーとSQLiteを実際に使い、E2EテストはCLIの別プロセスを起動して、rpi-emulatorの正常・全欠測・誤配線・異常応答を確認します。隣接するディレクトリにエミュレーターをセットアップするか、環境変数`RPI_EMULATOR_CLI`で実行ファイルを指定してください。実機のセンサー検証は下記のPi 4ゲストテストと実機計測で行います。

GitHub Actions はユニットテスト、行・分岐カバレッジ、ビルド、wheel のコマンド起動確認を実行します。全チェックを通過した `main` の wheel と SHA-256 は GitHub Releases に配布されます。

## CI での Raspberry Pi 4 検証

GitHub Actions は対象コミットから作った wheel を [rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator) の Raspberry Pi OS ゲストで実行します。SEN0598 の通常値、応答タイムアウト、下限値を確認し、全件をゲストの microSD へ保存して読み戻します。このジョブはビルド済み wheel の公開条件に含まれます。
