# ユキミル センサー CLI

Raspberry Pi 4 上で実センサーを読み取り、結果を標準出力に表示します。開発用の Web 作業台とシミュレーション CLI は [rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator) に移行しました。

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

## 検証と配布

```bash
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run pytest tests/unit --cov
uv build --wheel --no-sources
```

GitHub Actions はユニットテスト、行・分岐カバレッジ、ビルド、wheel のコマンド起動確認を実行します。全チェックを通過した `main` の wheel と SHA-256 は GitHub Releases に配布されます。

### 実機への自動配布

配布用の Tailscale ノードを用意し、リポジトリ変数 `PI_DEPLOY_ENABLED` を `true` にすると、`main` への push で Release の公開まで成功した後に `Update the Raspberry Pi CLI` が実機を更新します。未設定時も Release は公開されます。PR と手動実行はテストまでです。OS・カーネル・配線設定を変更する場合は管理端末から Ansible を実行します。

配布先はランナーと同じ tailnet に参加させます。別の tailnet から[共有された端末](https://tailscale.com/docs/features/sharing)にはタグ付きランナーから接続できません。

実機は GitHub Releases から wheel と `pi-requirements.txt` を取得し、テスト済み成果物の SHA-256 と照合します。Ansible と同じディレクトリ構成で仮想環境を準備し、依存関係、センサードライバー、`pins --json` と最新の `main` を確認してから `~/.local/bin/yukimiru` を切り替えます。失敗時は従来の実行先が残ります。実機の電源やネットワークが復旧したら、現在の `main` の実行で失敗したジョブを再実行できます。

配布先を再構築する場合は、次の設定を確認します。

- GitHub Environment `yukidaruma-pi` は `main` ブランチ専用です。変数 `TS_OAUTH_CLIENT_ID` と `TS_AUDIENCE`、シークレット `PI_HOST`（Tailscale IPv4）、`PI_USER`、`PI_KNOWN_HOSTS`（検証済み Ed25519 ホスト鍵）、`PI_DEPLOY_KEY`（更新専用鍵）を登録します。
- Tailscale の OIDC 信頼条件でこのリポジトリの `ci-cd.yml`、`main`、`push`、上記 Environment を指定します。`tag:yukimiru-deploy` の一時ランナーから配布先の TCP/22 のみを許可します。
- 実機にはレビュー済みの `scripts/deploy-release.py` を root 所有で `/usr/local/libexec/yukimiru-deploy` に設置します。CLI を使う一般ユーザーの `authorized_keys` で配布用公開鍵に `restrict,from="100.64.0.0/10",command="/usr/bin/python3 -I /usr/local/libexec/yukimiru-deploy"` を付けます。実機側でも接続元のタグを検証します。スクリプト自体の更新は管理端末から行います。

## CI での Raspberry Pi 4 検証

GitHub Actions は対象コミットから作った wheel を [rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator) の Raspberry Pi OS ゲストで実行します。SEN0598 の通常値、応答タイムアウト、下限値を確認し、全件をゲストの microSD へ保存して読み戻します。このジョブはビルド済み wheel の公開条件に含まれます。
