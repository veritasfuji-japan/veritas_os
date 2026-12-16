# セキュリティハードニング（日本語解説）

## 位置づけ
VERITAS の secure/prod 運用に向けたハードニング観点を日本語で把握するための文書です。

## 要点
- fail-closed を前提に、秘密情報管理・署名検証・監査ログ保全を強化します。
- posture 設定（dev/staging/secure/prod）で安全既定値を明示的に分離します。
- 運用変更は監査可能な手順と証跡を伴う必要があります。

## VERITASにおける意味
- Decision Governance の有効性は、ハードニングされた運用環境で初めて成立します。
- FUJI Gate・TrustLog・governance artifact signing を横断した統制が必要です。

## 実装上の確認ポイント
- posture関連環境変数と override 利用条件を確認する。
- 外部シークレットマネージャー、署名鍵、監査ログ保全設定を確認する。
- 詳細は英語正本または実装ファイルを確認してください。

## 現時点の制限
- 本文書はチェックリストであり、第三者セキュリティ認証ではありません。
- 本番導入前に脅威モデルと運用審査を実施してください。

## 英語正本
- [docs/en/operations/security-hardening.md](../../en/operations/security-hardening.md)

## Type B Summary: TrustLog Secure-Default Posture Gate（英語正本準拠）
- `dev`: `jsonl` は許容。ただし有効な暗号鍵は全 posture の API 起動時に必須です。
- `staging`: 診断上は `degraded`（非PostgreSQL backend、暗号キー未設定など）を表示します。なお `VERITAS_TRUSTLOG_BACKEND=postgresql` を選んだ状態で `VERITAS_DATABASE_URL` が未設定の場合は、既存の backend validation（`validate_backend_config()`）により起動失敗します。
- `secure/prod`: PostgreSQL TrustLog + `VERITAS_DATABASE_URL` + encryption key が必須で、未充足時は fail-closed で起動停止します。
- 現在の判定結果は認証・権限確認済みの `/v1/health/details` と `/v1/status/details` の `security_posture.trustlog_secure_default` で確認できます。

## Type B Summary: Bind Coverage reviewer evidence（英語正本準拠）

- 証跡ファイル（英語正本）:
  - `docs/en/validation/bind-coverage-evidence.latest.json`
  - `docs/en/validation/bind-coverage-evidence.latest.md`
- 再生成コマンド:
  - `python -m scripts.governance.export_bind_coverage_evidence`
- この証跡は runtime route の分類カバレッジを示しますが、法的認証や全業務安全性の証明ではありません。
- `audited_exemption` は定期的な governance review の対象です。


## Type B Summary: Performance evidence artifact（英語正本準拠）

- performance evidence artifact は、レビュー用の決定論的fixture証跡です。
- production SLA を示すものではありません。
- 外部LLMプロバイダや顧客インフラ環境の遅延は含みません。
- PoC / 顧客環境では再測定が必要です。
- 再生成コマンド: `python -m scripts.performance.export_performance_evidence`

## Health / Status の情報公開境界

公開の `/health`、`/v1/health`、`/status`、`/v1/status`、`/api/status` は正常な応答時に `ok` と総合 `status` のみ返す。degraded / unavailable では `ok=false`。内部情報や詳細なエラーは公開しない。詳細診断は `X-API-Key` による認証、`compliance_read` 権限（admin / auditor）、設定済みの場合はサーバー側のテナント一致を要求する。既存監視で個別 checks、alert_policy、storage_backends 等を使用する場合は `/v1/health/details` または `/v1/status/details` に移行する。 `/livez` と `/readyz` の応答と判定条件は変更しない。
