# pairfit-swagger

PairFit バックエンド API の仕様書（OpenAPI 3.0）と、開発中に AWS API Gateway がモックレスポンスを返すための定義をまとめたリポジトリ。
iOS アプリは、本実装ができるまでこのモック API のダミーレスポンスを使って開発を進める。

- Swagger UI：[https://masamasamasato.github.io/pairfit-swagger/](https://masamasamasato.github.io/pairfit-swagger/)
- 設計資料：[pairfit-project/docs](https://github.com/masamasamasato/pairfit-project/tree/main/docs)（要件定義書・UI/UX 画面一覧定義書・アーキテクチャ構成書）

## 構成

| パス | 内容 |
| --- | --- |
| `openapi/openapi.yaml` | API 仕様書の正本。全エンドポイントに日本語ダミーデータの `example` を持つ |
| `openapi/apigw-mock.yaml` | 正本から自動生成する API Gateway モック統合付きの定義 |
| `scripts/build_apigw_mock.py` | 正本から `openapi/apigw-mock.yaml` と `docs/openapi.yaml` を生成する |
| `scripts/validate.py` | OpenAPI の妥当性・API 名・モックレスポンスの JSON・生成物の一致・プライバシーのルールを検証する |
| `infra/` | AWS CDK（TypeScript）によるモック API の定義（ステージ `dev`） |
| `docs/` | Swagger UI（GitHub Pages で公開） |
| `.github/workflows/` | CI・モック API デプロイ・Swagger UI 公開 |

## エンドポイント一覧

| グループ | API名（operationId） | 日本語名 | メソッド | パス | 使う画面 |
| --- | --- | --- | --- | --- | --- |
| 認証・プロフィール | `getMe` | プロフィール取得 | GET | `/v1/me` | S-00a 起動、S-05/S-06 プロフィール、S-07 データ管理 |
| 認証・プロフィール | `updateMe` | プロフィール更新 | PUT | `/v1/me` | S-00c 初回登録、S-07 データ管理、S-08 居住エリア選択 |
| 認証・プロフィール | `resetMyData` | 記録リセット | DELETE | `/v1/me/data` | S-07 データ管理（記録リセット） |
| 認証・プロフィール | `deleteAccount` | アカウント削除 | DELETE | `/v1/account` | S-07 データ管理（アカウント削除） |
| 認証・プロフィール | `getAccountDeletion` | アカウント削除の状態取得 | GET | `/v1/account/deletion` | S-07 データ管理（アカウント削除） |
| ペア連携 | `getPair` | ペア情報取得 | GET | `/v1/pair` | S-06 プロフィール（展開） |
| ペア連携 | `createPairInvite` | 招待コード発行 | POST | `/v1/pair/invite` | S-06 プロフィール（展開） |
| ペア連携 | `joinPair` | 招待コードによるペア連携 | POST | `/v1/pair/join` | S-00b 初回利用、S-06 プロフィール（展開） |
| ペア連携 | `deletePair` | ペア解除 | DELETE | `/v1/pair` | S-06 プロフィール（展開） |
| ホーム集計 | `getHomeSummary` | ホーム集計取得 | GET | `/v1/home/summary?period=week\|month\|start\|last_week` | S-01 ホーム |
| 歩行距離 | `saveWalkingDistance` | 歩行距離保存 | PUT | `/v1/walking-distances/{recorded_date}` | S-01 ホーム、S-07 データ管理 |
| 体重記録 | `listWeights` | 体重記録一覧取得 | GET | `/v1/weights?period=week\|month\|start` | S-03 記録 |
| 体重記録 | `saveWeight` | 体重記録保存 | POST | `/v1/weights` | S-04 体重記録シート |
| 体重記録 | `deleteWeight` | 体重記録削除 | DELETE | `/v1/weights/{recorded_date}` | S-03 記録 |
| 散歩セッション | `listWalks` | 散歩記録一覧取得 | GET | `/v1/walks` | S-02d 過去の散歩一覧 |
| 散歩セッション | `createWalk` | 散歩記録登録 | POST | `/v1/walks` | S-02f 散歩の記録サマリー |
| 散歩セッション | `getWalk` | 散歩詳細取得 | GET | `/v1/walks/{walk_id}` | S-02f 散歩の記録サマリー |
| 散歩セッション | `deleteWalk` | 散歩記録削除 | DELETE | `/v1/walks/{walk_id}` | S-02d 過去の散歩一覧 |
| スポット・メディア | `listSpots` | スポット一覧取得 | GET | `/v1/spots` | S-02a 散歩 |
| スポット・メディア | `createSpot` | スポット登録 | POST | `/v1/spots` | S-02a 散歩 |
| スポット・メディア | `updateSpot` | スポット更新 | PATCH | `/v1/spots/{spot_id}` | S-02c スポット詳細シート |
| スポット・メディア | `deleteSpot` | スポット削除 | DELETE | `/v1/spots/{spot_id}` | S-02c スポット詳細シート |
| スポット・メディア | `createPresignedUpload` | メディアアップロード用URL発行 | POST | `/v1/media/presigned-upload` | S-02c スポット詳細シート（写真・動画の追加） |
| 旅チャレンジ | `listTravelChallenges` | 旅チャレンジ一覧取得 | GET | `/v1/travel-challenges` | S-02b 散歩（旅チャレンジ）、S-01 ホーム |
| 旅チャレンジ | `selectTravelChallenge` | 旅チャレンジ選択 | PUT | `/v1/travel-challenges/{course_id}/activate` | S-01 ホーム、S-02b 散歩（旅チャレンジ） |

ホームとパートナー向けのレスポンスは、生体重・BMI を返さず、体型ステージ（1〜10）と差分だけを返す。

## ローカルモック

初回は `pip install -r requirements-dev.txt` を実行してから起動する。

```bash
npm run mock
```

- ベースURL：`http://localhost:4010`（iOSシミュレータからは `http://localhost:4010/v1/...`）
- 認証：`Authorization` ヘッダーに任意の値を付ける（例：`Authorization: Bearer mock-token`）。ヘッダーがなければ 401 を返す。
- 削除済みの再現：`Authorization: Bearer deleted-account` を付けると 401 `ACCOUNT_DELETED` を返す。Bearer の大文字小文字は区別しない。`Deletion-Receipt` がある状態照会では receipt を優先し、削除済みトークンが一緒でも有効な receipt なら状態を返す。

- iPhone 実機と Mac を同じ Wi-Fi につなぎ、`npm run mock -- --host 0.0.0.0` で起動する。
- アプリの接続先には、起動時に表示される「iPhoneからの接続先（候補）」のいずれかを指定する。
- この起動方法では同じネットワークの他の端末からも接続できるため、信頼できる Wi-Fi でのみ使用する。

<details>
<summary>待ち受けアドレスとポートの変更</summary>

既定では `127.0.0.1` のポート `4010` で待ち受ける。起動時に `--host` と `--port` で変更できる。

```bash
npm run mock -- --host 0.0.0.0 --port 4020
```

- `--host 0.0.0.0` の場合、Mac の LAN の IP アドレスと `<ホスト名>.local` を使った URL を表示する。取得できなかった方は表示しない。
- 表示された URL の後ろに、各APIのパスを付ける。例：`http://My-Mac.local:4010/v1/me`
- iPhone から接続できない場合は、次の許可設定を確認する。
  - Mac のファイアウォール：Python の受信接続
  - iPhone の「設定」：アプリのローカルネットワークへのアクセス

</details>

<details>
<summary>エラーレスポンスと動作確認</summary>

`openapi/openapi.yaml` を読み込み、各APIに対して API Gateway モックと同じ成功レスポンスを返す。仕様書を変更したときはサーバーを再起動する。停止は Ctrl+C。
既定の `127.0.0.1` では、同じPC上からだけ接続できる。

エラー例は `Prefer: code=<ステータス>` で指定する。指定できるのは、`openapi/openapi.yaml` の該当APIに定義されたステータスだけである。
同じステータスに複数の例がある場合は、指定がなければ最初の例を返す。別の例は `Prefer: code=404, example=profileNotFound` のように `examples` の名前で指定する。

```bash
curl -i http://localhost:4010/v1/home/summary?period=week -H 'Authorization: Bearer mock-token'
curl -i http://localhost:4010/v1/me -H 'Authorization: Bearer mock-token' -H 'Prefer: code=404'
npm run test:mock
```

`npm run test:mock` はサーバーを起動して全25 APIを検証し、終了時に停止する。実行前に、手動で起動したサーバーは止めておく。

</details>

## AWS API Gateway モックのデプロイ

1. 初回だけ、デプロイ先の AWS アカウントとリージョンで `npx cdk bootstrap aws://<アカウントID>/ap-northeast-1` を実行する（`infra/` で実行）。
2. GitHub の OIDC を信頼する IAM ロールを AWS に作り、CDK ブートストラップのロールを引き受けられる権限を付ける。
3. リポジトリの Settings > Secrets and variables > Actions > Variables に `AWS_ROLE_ARN`（ロールの ARN）を登録する。リージョンを変える場合は `AWS_REGION` も登録する（省略時は `ap-northeast-1`）。
4. main へマージするか、Actions の「モック API デプロイ」を手動実行する。

`AWS_ROLE_ARN` が未設定の間は、デプロイのワークフローは何もせずスキップする。デプロイ後、ワークフローのログに `MockApiBaseUrl`（`https://<api-id>.execute-api.<region>.amazonaws.com/dev`）が出る。

手元から実行する場合は次のとおり。

```bash
python scripts/build_apigw_mock.py
cd infra
npm ci
npx cdk bootstrap
npx cdk deploy --require-approval never
```

モック API は、どのリクエストにも仕様書の成功時 `example` をそのまま返す（JWT は検証しない）。ホーム集計だけは `period=week|month|start|last_week` に応じて、同じ体型ステージの期間別 example を返す。歩行距離の記録日が日本時間の範囲外なら 400 を返す。`source` が `healthkit` 以外なら 400 を返す。月曜 12:00 を過ぎて前週の日付の歩行距離、または前週の散歩なら 409 `WEEKLY_RESULT_CLOSED` を返す。ペア双方の月曜の距離による早期確定は、モックでは状態を持たない。

## 仕様を変更するとき

`openapi/openapi.yaml` だけを編集し、次を実行して生成物を更新してからコミットする。

```bash
pip install -r requirements-dev.txt
python scripts/build_apigw_mock.py
python scripts/validate.py
```

## アプリ・バックエンドへの自動連携

`main` の `openapi/openapi.yaml` が更新されると、[pairfit-backend](https://github.com/masamasamasato/pairfit-backend) と [pairfit-ios](https://github.com/masamasamasato/pairfit-ios) へ通知し、各リポジトリが型・Swift モデルを再生成して PR を作ります。

1. GitHub の Settings > Developer settings > Fine-grained personal access tokens でトークンを作る。対象リポジトリは `pairfit-backend` と `pairfit-ios`、権限は Contents を Read and write にする。
2. このリポジトリの Settings > Secrets and variables > Actions > Secrets に、名前 `DISPATCH_TOKEN` でそのトークンを登録する。
3. 各リポジトリの Settings > Actions > General > Workflow permissions で「Allow GitHub Actions to create and approve pull requests」を有効にする。

`DISPATCH_TOKEN` が未設定の間は、通知のワークフローは何もせずスキップします。
