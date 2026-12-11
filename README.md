# ユキミル クライアント

DCON 2027 チームゆきだるまの屋根雪モニターです。住民・家族画面で観測値と 24・48・72 時間後の予測、自治体画面で住宅ごとの確認優先度と対応状況を確認できます。

## 開発

Node.js 22.13 以上の 22 系と npm を使用します。`.nvmrc` で 22 系を指定しています。

```bash
gh repo clone dcon2027-yukidaruma/yukimiru-client
cd yukimiru-client
nvm install
nvm use
npm ci
npm run dev
```

ターミナルに表示されたローカル URL を開きます。既定のデモでは「積雪の増加」「経過観察」「観測データなし」を切り替えられます。自治体画面で変更した対応状況は同じページ内で保持され、デモシナリオの変更やページの再読み込みで初期値に戻ります。

デモは架空の住宅と観測値を使用します。API を接続する場合は `.env.example` を `.env.local` にコピーし、`VITE_API_BASE_URL` を設定してください。Vite はこの値を配信ファイルに埋め込むため、環境変数には公開可能な URL を入れます。API の形式は [仕様](docs/spec.md) に記載しています。

## 検証

```bash
npm run format:check
npm run lint
npm run test:coverage
npm run build
npx playwright install chromium
npm run test:e2e
```

整形するには `npm run format` を実行します。Linux でブラウザー用の OS パッケージも必要な場合は `npx playwright install --with-deps chromium` を使います。

E2E はビルド済みのクライアントを起動し、デスクトップ Chromium と Pixel 7 相当のモバイル Chromium で同じ操作を確認します。画面を見ながら試すには、ビルド後に `npm run test:e2e:ui` を実行し、Playwright UI で `mobile` プロジェクトを選択します。手動の確認には、開発サーバーを開いてブラウザー開発者ツールの端末モードも使えます。

カバレッジの対象は `src/` の TypeScript と TSX 全体で、statements・branches・functions・lines の4指標いずれも 80% 以上が必須です。HTML レポートは `coverage/index.html` に出力されます。

## CI/CD

- Pull request と `main` への push で、整形、lint、ユニット／コンポーネントテスト、型チェック、ビルド、E2E を自動実行します。
- すべてのチェックを通過した `main` のビルドを、同じ非公開リポジトリの GitHub Releases に `preview-<コミットSHAの先頭12文字>` として配布します。配布物は E2E に使用した静的ファイルと SHA-256 チェックサムです。
- 配布物をローカルで試す場合は、GitHub Releases から取得して解凍し、展開先を `python3 -m http.server 8000 --bind 127.0.0.1` で配信します。継続的配布の対象はデモ版です。接続先の本番サーバーが決まった時点でデプロイ先を追加できます。
- Actions の実行結果からカバレッジと Playwright のレポートをダウンロードできます。

参照元は [ユキミル要件定義 v0.3](https://github.com/dcon2027-yukidaruma/docs/blob/main/docs/specs.md) です。実装の範囲と API 契約は [クライアント仕様](docs/spec.md) を参照してください。
