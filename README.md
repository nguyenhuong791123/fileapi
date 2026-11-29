# fileapi

会社のファイルサーバーへファイルをアップロード・ダウンロードする API（Flask）。保存先（サーバー情報 > ファイルサーバー > 保存先）は DB・FTP・FTPS・SFTP・S3 のどれでも、同じ API（`/putsftp`・`/getsftp`）で使えます。

| 保存先 | 実装 | サーバー情報の使い方 |
|---|---|---|
| SFTP | `app/sftp.py`（paramiko） | ホスト・ポート（22）・ユーザー・パスワード |
| FTP / FTPS | `app/ftp.py`（ftplib） | ホスト・ポート（21）・ユーザー・パスワード。FTPS は AUTH TLS、暗号化 ssl は暗黙 TLS（990）。`FILE_TLS_VERIFY=false` は自己署名の証明書を許可（ローカルのみ） |
| S3 | `app/s3.py`（boto3） | ホスト = バケット（`bucket` / `bucket@region` / `bucket.s3.<region>.amazonaws.com` / S3 互換は `https://endpoint/bucket`）、ユーザー・パスワード = アクセスキー（空なら IAM ロール）。既定のリージョンは `S3_REGION` |
| DB | `app/dbstore.py` | テナント DB の `file_store`（be `/internal/file-store/<tenant>`、`INTERNAL_API_SECRET`）。1 ファイル `FILE_DB_MAX_MB`（30）まで |

データベース欄は保存先フォルダ（空なら `SFTP_BASE_DIR`）。共通の処理は `app/storage.py`。

## 起動

```sh
# リポジトリのルート（hv）で。テスト用 SFTP サーバー（sftp）も起動します
docker compose up -d --build fileapi
curl http://localhost:8083/health        # {"status":"ok"}
```

- 設定は `fileapi/.env`（`.env.example` を参照）。SFTP のアカウントは環境変数だけで設定します。
- テスト用 SFTP サーバーには `sftp -P 2222 dev@localhost` で入れます（パスワードは `fileapi/dev.env`）。

コンテナを使わない場合:

```sh
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt     # pyminizip のビルドに C コンパイラと zlib が必要
set -a && . ./.env && set +a
python wsgi.py                           # http://localhost:8083
python -m pytest -q tests
```

## 認証

`/` と `/health` 以外は、トークンサーバー（wso2）が発行したアクセストークンが必要です（`Authorization: Bearer <access_token>`）。
検証方法は API サーバー（be）と同じです。`/internal/` 以下はトークンではなく `X-Internal-Secret`（`INTERNAL_API_SECRET`、be と同じ値）で保護します。

## API

| メソッド | パス | 内容 |
|---|---|---|
| GET | `/health` | 稼働確認 |
| POST | `/putsftp` | アップロード |
| POST | `/getsftp` | ダウンロード |
| POST | `/internal/files/<tenant>/put` | 画面のファイル項目の保存 `{path, data(base64)}`（be から） |
| POST | `/internal/files/<tenant>/get` | 同・読み込み `{path}` → `{path, size, data}`（無ければ 404） |
| POST | `/internal/files/<tenant>/delete` | 同・削除 `{paths: [...]}` → `[{path, deleted, msg?}]` |

### 画面のファイル項目（/internal/files）

be（`service/common/recordFiles.ts`）が、カスタマイズ画面のファイル項目の作成・参照・更新・削除に使います。`path` は保存先フォルダからの相対パス `<画面ID>/<レコードID>/<項目名>/<key>` で、保存先（DB・FTP・FTPS・SFTP・S3）に関係なく同じです。行にはファイル本体ではなく参照 `{name, size, key, page, row, field, stored: true}` が入り、ブラウザは be `GET /record-files/<画面ID>/<レコードID>/<項目名>/<key>` で読みます（行を見られるユーザーのみ）。

### POST /putsftp

- multipart: `file`（複数可）
- JSON: `{"files": [{"filename": "a.pdf", "data": "<base64>"}]}`

`SFTP_BASE_DIR` の下に新しいフォルダ（`YYYYmmddHHMMSS.fff`）を作って保存します。

```json
[{"filename": "a.pdf", "path": "20261118011026.394", "remote": "/upload/20261118011026.394/a.pdf", "msg": "…転送完了。"}]
```

### POST /getsftp

- JSON: `{"flag": "file", "zip": false, "zippw": "", "files": [{"filename": "a.pdf", "path": "20261118011026.394"}]}`
- form: `flag`, `zip`, `zippw`, `filename`, `path`

`path` は `SFTP_BASE_DIR` からの相対パス（アップロード結果の `path`）。その外（`../` や別の絶対パス）は 403 です。

- `flag: file`（既定）: 1 ファイルならそのまま、複数または `zip: true` なら ZIP（`zippw` でパスワード付き）を返します
- `flag: json`: base64 で返します（1 ファイル: `{filename, remote, data, msg}`、複数: `{filename: null, data: [...]}`、zip: `{filename, data, files}`）

## 主な設定（環境変数）

| 変数 | 既定 | 内容 |
|---|---|---|
| `SFTP_HOST` / `SFTP_PORT` / `SFTP_USER` | – / 22 / – | 未設定なら 503 |
| `SFTP_PASSWORD` または `SFTP_PRIVATE_KEY_FILE`（+ `_PASSPHRASE`） | | 認証 |
| `SFTP_BASE_DIR` | ログインディレクトリ | 保存先・ダウンロードできる範囲 |
| `SFTP_KNOWN_HOSTS` / `SFTP_STRICT_HOST_KEY` | – / true | ホスト鍵の確認。`false` は任意の鍵を受け入れます（ローカルのみ） |
| `CORS_ORIGINS` | なし | ブラウザから呼べるオリジン（カンマ区切り、正規表現可） |
| `FILE_MAX_FILES` / `FILE_MAX_DOWNLOAD_MB` / `MAX_CONTENT_MB` | 50 / 100 / 100 | 上限 |
