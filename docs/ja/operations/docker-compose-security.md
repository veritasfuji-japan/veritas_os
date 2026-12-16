# Docker Compose セキュリティノート

> 英語版が正本であり、日本語版は補助説明です。

`docker-compose.yml` は DB password / admin BFF token のデフォルト値を提供しません。

- `.env.example` を `.env` にコピーする
- `CHANGE_ME` をすべて置き換える
- `.env` の `VERITAS_API_KEY` に、ブラウザー用トークンとは別に生成したランダムな値を設定する。Compose がこのキーを BFF とバックエンドの両方に渡す
- `.env` をコミットしない
- local compose secrets を staging / production で使い回さない
- 本番では managed secrets / managed database を使う
- これは本番SLAではない、また本番ハードニング完了を意味しない

## TrustLog 暗号鍵の必須化

標準のローカル Compose では `VERITAS_ENCRYPTION_KEY` に Base64 形式の32バイト鍵を設定する。鍵はバックエンドにのみ渡し、再起動時も同じ鍵を保持する。既存の暗号化記録の復号に必要な鍵を失わないこと。鍵を毎回生成し直してはいけない。

API は dev / staging を含め、鍵が未設定・不正・取得不能の場合にストレージ初期化前に起動を拒否する。既存の secure / prod の追加要件は変更しない。これは起動時の鍵取得可否の検証であり、過去の記録の復号可能性や起動後の鍵プロバイダーの継続可用性を保証するものではない。

## ホスト側の公開範囲

標準 Compose の frontend (3000)、backend (8000)、PostgreSQL (5432) は
`127.0.0.1` のみに公開する。ホストからは IPv4 ループバックを使用する。
コンテナ間の `backend:8000` と `postgres:5432` は維持し、内部リスナーや
既存の認証・TLS・実行権限の境界は変更しない。

Docker Engine 28.0.0 以降を使用する。旧版では同一 L2 セグメントから
localhost 公開ポートに到達し得ると Docker 公式文書が注意している。
ループバック公開はファイアウォールやネットワーク分離の代替ではない。

CI は実 PostgreSQL と軽量な HTTP テストリスナーを使用し、実際の公開設定、
ホストのループバック・非ループバック IPv4 接続、コンテナ間通信を確認する。
VERITAS/BFF 全体の実稼働、別端末からの L2 到達性、IPv6 パケット経路、
独自 Compose 上書きや本番環境の安全性を保証する試験ではない。
