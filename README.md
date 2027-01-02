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

Ansibleは公式APTの64-bitカーネル、必要なシステムパッケージ、I2C・1-Wire・UART（ログインシェル無効）、ユーザーのデバイス権限を管理します。設定やカーネルの変更によって再起動が必要な場合は再起動し、SSHの再接続を待ちます。同じwheelと依存関係ファイルで再実行すると同じ仮想環境を利用します。

新しい環境で依存関係とドライバーを検証し、候補のCLIで`pins --json`を実行します。UARTのTXがGPIO14であることを確認してから`~/.local/bin/yukimiru`を切り替えます。検証に失敗した場合、定期計測は従来のCLIを使い続けます。

定期計測を有効にすると、AM2302用のIIOドライバーをsystemdの前提サービスで管理します。GPIO17の`dht11`オーバーレイは起動時に適用し、すでに同じ構成のIIOデバイスが存在する場合はそのデバイスを利用します。設定の変更に再起動は不要です。

IIO対応のwheelをインストール済みのcollectorには、管理端末からドライバー設定だけを適用できます。

```bash
uv run --locked --group ops ansible-playbook -i /path/to/inventory.yml ansible/am2302-iio.yml
```

このplaybookはcollectorの処理完了を待って設定を切り替えます。実行前に稼働していたタイマーは処理後に再開します。`collector.env`の内容は変更しません。IIOの初期化に失敗したときは`sudo journalctl -u yukimiru-am2302-iio.service`で確認できます。他のセンサーはその状態でも記録を続けます。

管理対象のオーバーレイを解除する場合は、インベントリの`yukimiru_am2302_iio_enabled`を`false`にして同じplaybookを実行します。このサービスが追加したオーバーレイだけを解除します。外部で設定したオーバーレイはそのまま利用されます。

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
yukimiru_max_storage_mib: 128
```

これらの変数をインベントリの対象ホストに設定します。間隔は計測・送信処理の完了から次の起動までの秒数です。既存の実機にSSH管理ユーザーと別の実行ユーザーがある場合は、`yukimiru_install_user`に実行ユーザーを設定します。OSとセンサードライバーのセットアップが済んでいれば、`yukimiru_configure_os: false`でOS設定と再起動を省略できます。別の実行ユーザーに切り替える場合はAnsibleのSSHパイプライン（`ANSIBLE_PIPELINING=true`）を使えます。

本番APIへの定期送信にはBearerトークンが必要です。トークンが空の場合や形式が正しくない場合は、端末の設定やタイマーを変更する前にAnsibleが停止します。トークンは管理端末のAnsible Vaultに保存し、`yukimiru_ingest_token`として実行時に読み込みます。トークンをリポジトリにコミットしないでください。

```bash
uv run --locked --group ops ansible-vault create /path/to/collector-vault.yml
# yukimiru_ingest_token を設定
ANSIBLE_PIPELINING=true uv run --locked --group ops ansible-playbook \
  -i ansible/inventory.local.yml ansible/setup.yml \
  --extra-vars @/path/to/collector-vault.yml --ask-vault-pass
```

認証不要の開発用APIへ送信する場合に限り、インベントリで送信先と次のオプションを指定し、トークンを空のままにできます。本番APIではこのオプションを有効にしてもトークンが必要です。

```yaml
yukimiru_api_url: https://dev.example.org/api/v1/readings
yukimiru_allow_unauthenticated_upload: true
```

配備後は実機でタイマーのステータスと通信結果を確認できます。

```bash
systemctl status yukimiru-collector.timer
sudo journalctl -u yukimiru-collector.service -n 30 --no-pager
```

停止するときはインベントリの`yukimiru_upload_enabled`を`false`にしてAnsibleを再実行します。一時停止するには、`sudo systemctl stop yukimiru-collector.timer yukimiru-collector.service`を実行します。

### 定期計測に使うDS18B20を選ぶ

DS18B20が1台なら自動で選択されます。複数台を接続する場合は、実機で`ls -d /sys/bus/w1/devices/28-*`を実行します。計測したい1台のディレクトリ名（`28-`に続けて小文字の16進数12桁）をインベントリの対象ホストに設定し、Ansibleを再実行します。

```yaml
yukimiru_ds_id: "28-00000abcdef0"
```

複数台でIDを省略すると`read_error`、指定したセンサーが未接続の場合は`disconnected`を記録します。自動選択に戻すには、`yukimiru_ds_id`を省略するか空文字列にします。

### HX711の連続測定と読み値の確認

実機では5 kg用と10 kg用を個別に測ります。各系統で最初に1回リセットし、同じGPIOを開いたまま5回の変換結果を取得します。24ビットの各値を符号付き整数に直してから中央値を求め、従来と同じ `values.counts` に記録します。kg換算やゼロ補正は行いません。

手元で確認するときは、定期収集と競合しない時間に `yukimiru read --json --sensor hx711_10kg --sensor hx711_5kg` を実行します。このコマンドは送信しません。

| `values.burst` の項目 | 意味 |
|---|---|
| `s1` 〜 `s5` | 取得順の5個の生値。単位はカウント |
| `range` | 最大値と最小値の差 |
| `first_delta` | 初回値から残り4回の中央値を引いた値 |
| `retries` | 5回の取得中に読み直した合計回数 |
| `saturated` | 24ビットの上限または下限に達した回数 |
| `range_limit`、`warning` | 5回の幅の警告値と判定結果。幅が設定値以上、または飽和値を含むときに1 |
| `step`、`step_seconds` | 前回の中央値からの差と経過秒数 |
| `step_limit`、`step_warning` | 前回差の警告値と判定結果。差の絶対値が設定値以上のときに1 |

25パルス目でデータ線がHighに戻らない場合やクロックの上限を超えた場合は、リセットしてその値を最大3回読み直します。5回の取得が完了した場合は、ばらつきや飽和の有無にかかわらず`status: ok`で生値と中央値を記録します。飽和した値から実際の荷重は判断できません。通信失敗などで5回分がそろわない場合は、その系統だけを`read_error`として途中の読み値をエラーの詳細に残します。失敗を0や前回値で埋めません。

#### 警告値を調整する

警告は調査用です。読み取りの成否や荷重の安全性を示しません。警告を検出しても測定値は変更しません。5回の値が近くても、時間をかけて変化するずれや実際の荷重変化は残ります。

| 系統 | 5回の幅 | 前回差 | 既定値（カウント） |
|---|---|---|---:|
| 10 kg用 | `YUKIMIRU_HX711_10KG_RANGE_LIMIT` | `YUKIMIRU_HX711_10KG_STEP_LIMIT` | 5,000 |
| 5 kg用 | `YUKIMIRU_HX711_5KG_RANGE_LIMIT` | `YUKIMIRU_HX711_5KG_STEP_LIMIT` | 0 |

10 kg用の5,000は過去の屋外調査で急変を抽出した暫定の目印です。5回の幅に対する有効性も未検証です。5 kg用には同じ基準を適用する根拠がないため、既定では数値による警告を無効にします。各環境変数には0〜16,777,215の整数を指定します。0は該当する警告を無効にします。飽和の警告は常に有効です。設定が不正な場合はログに警告を出し、既定値で計測を続けます。

前回との差は、同じ機器の直前の実測が120秒以内で、両方とも該当系統で連続測定が成功した場合だけ記録します。単独の `read`、初回、旧版からの切替直後、欠測や長い中断の直後は比較しません。通信断中は診断値も既存のSQLite送信キューに記録し、再送時に計算し直しません。保存容量の上限は従来どおりで、1件あたりのデータが増えると保持できる件数が減ります。

シミュレーションの単発データは従来どおり受け付けます。1件を5回分に複製しません。

#### Web APIとの結合テスト

[Web APIの仕様](https://github.com/dcon2027-yukidaruma/yukimiru-web-sv/blob/main/docs/api.md)に沿って、クライアントから実際のAPIに送信し、保存されたJSONを確認します。APIを再起動して、履歴と最新値に5個の生値、中央値、警告が残ることを検証します。再送による重複も確認します。

GoのバージョンはWeb APIの`go.mod`に合わせます。隣のディレクトリに`yukimiru-web-sv`がある場合は、クライアントのルートで次のコマンドを実行します。

```sh
test_dir=$(mktemp -d)
(cd ../yukimiru-web-sv && go build -o "$test_dir/yukimiru-api" ./cmd/yukimiru-api)
YUKIMIRU_TEST_API_BINARY="$test_dir/yukimiru-api" uv run --locked --with 'moto[server]==5.2.7' pytest tests/web_api
```

テストはローカルのAPIプロセスと、Motoによる一時的なS3互換ストレージを使用します。センサーの入力はテスト用です。本番のURLや認証情報は不要です。`YUKIMIRU_TEST_API_BINARY`を指定しない場合、このテストはスキップします。

### AM2302（温湿度センサー）の取得失敗

Raspberry Pi OS Trixieでは、LinuxのIIO DHT11/DHT22ドライバーを利用できます。IIOドライバーはGPIOのエッジ時刻をカーネル内で取得します。GPIO17に紐づくIIOデバイスから温湿度を連続して読み取り、ミリ単位の整数を℃と%に変換します。

取得方式は環境変数`YUKIMIRU_AM2302_DRIVER`で指定します。既定の`auto`では、GPIO17に対応するIIOデバイスがあればIIOドライバーを使用し、デバイスがなければAdafruit DHTライブラリで取得します。`iio`はIIOドライバーを明示的に選択します。デバイス未登録時やIIOの読み取り失敗時にも同じGPIOを別ドライバーで取得せず、エラーを記録します。`bitbang`は従来のAdafruit DHTライブラリを選択します。ただしIIOがGPIO17を使用中の場合は、取得が競合するため選択しないでください。

いずれの取得方式でも、一時的な通信エラーの際は2.2秒空けて最大5回まで取得を試みます。再試行のための待ち時間は最大8.8秒です。5回とも失敗した場合は、その計測を`read_error`として保存します。各試行のエラーは`journalctl -u yukimiru-collector.service`から確認できます。

失敗が続く場合はDATA（GPIO17）の配線、電源と共通GND、使用センサーモジュールで必要なプルアップ抵抗の有無を確認してください。OSのスケジューリングや信号品質が影響することもあります。DHTの再計測には2秒以上の間隔が必要です。[Adafruit DHTライブラリのドキュメント](https://docs.circuitpython.org/projects/dht/en/latest/)も参照してください。

2026年12月21日に行った同一信号の取得方式比較と、IIOドライバーの実機検証については、[AM2302の計測失敗の調査](docs/am2302-diagnostics.md)を参照してください。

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

計測時刻はUTCで保存し、機器ID・データ種別・計測時刻をAPI側の重複排除キーとして使います。APIから成功応答（2xx）を受け取った後も、計測結果をSQLiteに保持し、`uploaded`を1に更新します。通信断・認証設定の不備・一時的なサーバーエラーなどでは未送信レコードが残り、次回の計測時に再送します。実測値は`measured`、エミュレーターのデータは`simulation`として保存します。

定期計測では今回の実測を最初に送信し、続いて過去の未送信分をキューへの登録順に最大49件再送します。`--simulation-file`を指定した場合も、今回読み込んだ記録を優先します。再送だけを行うには同じ送信設定とSQLiteファイルを指定して`yukimiru upload --flush-only`を実行します。この場合は登録順に最大50件を処理します。送信先ごとに別のキューを使ってください。

- 既定のキューは`~/.local/state/yukimiru-client/pending.sqlite3`です。`--spool`または`YUKIMIRU_SPOOL`で変更できます。
- systemdでの保存先は`/var/lib/yukimiru-collector/pending.sqlite3`です。Raspberry Pi OSをSDカードから起動した実機では、SDカード上に送信済み・未送信の計測履歴を保存します。
- 既定のデータベース容量上限は128MiBです。`--max-storage-mib`または`YUKIMIRU_MAX_STORAGE_MIB`、Ansibleでは`yukimiru_max_storage_mib`で1〜4096MiBの範囲で変更できます。
- 容量上限に近づくと計測時刻の古い順に削除し、SQLiteの空きページを再利用します。新規レコード1件とインデックスの更新領域を確保するため、実際の履歴保持容量は設定上限よりわずかに小さくなります。長期の通信断で未送信レコードが上限に達した場合も古い計測から削除され、削除件数と未送信件数をログに記録します。過去の計測を再送する場合も、新規レコード用の領域に保存して送信を試みてから古い履歴を削除します。
- HTTP 400・409・413・415・422の応答は`rejected_reason`に記録され、自動再送の対象から外れます。データはSQLiteに残ります。原因を調べ、再送が適切な場合は運用者が対象レコードの`rejected_reason`を`NULL`に戻して再送します。
- 終了コードは、すべて送信済みの場合に0、未送信・拒否レコードが残る場合や送信処理後に容量上限で未送信レコードを削除した場合に1、入力・設定・ローカル保存エラーの場合に2です。

送信設定やネットワークを見直す際は、キューを維持してください。

### SDカードの履歴を確認する

実機で次のコマンドを実行すると、SQLiteの保持件数と送信状態を確認できます。Python標準ライブラリを使用するため追加パッケージは不要です。

```sh
sudo python3.13 - <<'PY'
import sqlite3

with sqlite3.connect(
    "file:/var/lib/yukimiru-collector/pending.sqlite3?mode=ro", uri=True
) as db:
    print(db.execute("""
        SELECT count(*) AS stored, coalesce(sum(uploaded), 0) AS uploaded,
               min(observed_at), max(observed_at)
        FROM pending
    """).fetchone())
PY
```

既存の保存ファイルは自動的に移行し、残っている送信待ち・拒否レコードを引き継ぎます。

## 検証と配布

```bash
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run --group ops pytest tests/unit --cov
uv run pytest tests/collector --collector-mode=integration --cov=yukimiru.upload
uv run pytest tests/collector --collector-mode=e2e --cov=yukimiru.upload
uv build --wheel --no-sources
```

単体テストはクライアント全体、結合テストとE2Eテストはコレクター（`yukimiru.upload`）の行・分岐カバレッジをそれぞれ80%以上にします。結合テストはローカルHTTPサーバーとSQLiteを実際に使い、E2EテストはCLIの別プロセスを起動して、rpi-emulatorの正常・全欠測・誤配線・異常応答を確認します。隣接するディレクトリにエミュレーターをセットアップするか、環境変数`RPI_EMULATOR_CLI`で実行ファイルを指定してください。実機のセンサー検証は下記のPi 4ゲストテストと実機計測で行います。

GitHub Actions はユニットテスト、行・分岐カバレッジ、ビルド、wheel のコマンド起動確認を実行します。全チェックを通過した `main` の wheel と SHA-256 は GitHub Releases に配布されます。

### 実機への自動配布

リポジトリ変数 `PI_DEPLOY_ENABLED=true` で実機への自動配布を有効にします。未設定時も Release は公開されます。PR と手動実行はテストまでです。

#### 実機から取得する場合

`PI_DEPLOY_TRANSPORT=pull` に設定すると、`Wheel release` が公開ファイルの SHA-256 を照合し、成功したステップ名にテスト済みのハッシュを記録します。SSH 配布ジョブはスキップされます。既にセットアップ済みの実機に対し、インベントリの `yukimiru_install_user` に既存の収集ユーザーを指定して次を実行します。収集設定と OS は変更しません。

```bash
uv run --group ops ansible-playbook -i ansible/inventory.yml ansible/pull-release.yml
sudo systemctl start yukimiru-pull-release.service  # 以下は実機で実行
sudo journalctl -u yukimiru-pull-release.service -n 10
systemctl list-timers yukimiru-pull-release.timer
```

起動後と以降10分ごとに公開 API から main を確認します。最新 push の CI 成功と上記ステップを確認できた場合だけ既存の検証・切替処理を使います。検証失敗時は旧版を維持し、次回再試行します。実機側で直ちに停止するには `sudo systemctl disable --now yukimiru-pull-release.timer` を実行し、実行中のサービスがあれば停止してください。

#### SSH で配布する場合

`PI_DEPLOY_TRANSPORT=ssh` または未設定で、Release 公開後に `Update the Raspberry Pi CLI` が実機を更新します。

配布先はランナーと同じ tailnet に参加させます。別の tailnet から[共有された端末](https://tailscale.com/docs/features/sharing)にはタグ付きランナーから接続できません。

実機は GitHub Releases から wheel と `pi-requirements.txt` を取得し、テスト済み成果物の SHA-256 と照合します。Ansible と同じディレクトリ構成で仮想環境を準備し、依存関係、センサードライバー、`pins --json` と最新の `main` を確認してから `~/.local/bin/yukimiru` を切り替えます。失敗時は従来の実行先が残ります。実機の電源やネットワークが復旧したら、現在の `main` の実行で失敗したジョブを再実行できます。

配布先を再構築する場合は、次の設定を確認します。

- GitHub Environment `yukidaruma-pi` は `main` ブランチ専用です。変数 `TS_OAUTH_CLIENT_ID` と `TS_AUDIENCE`、シークレット `PI_HOST`（Tailscale IPv4）、`PI_USER`、`PI_KNOWN_HOSTS`（検証済み Ed25519 ホスト鍵）、`PI_DEPLOY_KEY`（更新専用鍵）を登録します。
- Tailscale の OIDC 信頼条件でこのリポジトリの `ci-cd.yml`、`main`、`push`、上記 Environment を指定します。`tag:yukimiru-deploy` の一時ランナーから配布先の TCP/22 のみを許可します。
- 実機にはレビュー済みの `scripts/deploy-release.py` を root 所有で `/usr/local/libexec/yukimiru-deploy` に設置します。CLI を使う一般ユーザーの `authorized_keys` で配布用公開鍵に `restrict,from="100.64.0.0/10",command="/usr/bin/python3 -I /usr/local/libexec/yukimiru-deploy"` を付けます。実機側でも接続元のタグを検証します。スクリプト自体の更新は管理端末から行います。

## CI での Raspberry Pi 4 検証

GitHub Actions は対象コミットから作った wheel を [rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator) の Raspberry Pi OS ゲストで実行します。SEN0598 の通常値、応答タイムアウト、下限値を確認し、全件をゲストの microSD へ保存して読み戻します。このジョブはビルド済み wheel の公開条件に含まれます。
