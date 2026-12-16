<div align="center">

# VERITAS OS v2.0

### AIエージェント向け意思決定ガバナンス / Bind-Boundary Control Plane

**AIが提案したアクションを、現実世界で実行してよいかを、実行直前に検証・統制する。**

[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.17838349-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.17838349)
[![DOI（日本語論文）](https://img.shields.io/badge/DOI%20(JP)-10.5281%2Fzenodo.17838456-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.17838456)
[![DOI（Execution Governance論文）](https://img.shields.io/badge/DOI%20(Execution%20Governance)-10.5281%2Fzenodo.22844531-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.22844531)
[![Zenodo Record 22844531](https://img.shields.io/badge/Zenodo-22844531-1682D4?logo=zenodo&logoColor=white)](https://zenodo.org/records/22844531)
[![DOI (Bounded Execution Governance)](https://img.shields.io/badge/DOI%20(Bounded%20Execution%20Governance)-10.5281%2Fzenodo.25096991-0E76A8?logo=doi&logoColor=white)](https://doi.org/10.5281/zenodo.25096991)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Next.js](https://img.shields.io/badge/Next.js-16-black.svg)](https://nextjs.org/)
[![License](https://img.shields.io/badge/license-Multi--license%20(Core%20Proprietary%20%2B%20MIT)-purple.svg)](LICENSE)
[![CI](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/main.yml/badge.svg)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/main.yml)
[![Release Gate](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/release-gate.yml/badge.svg)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/release-gate.yml)
[![CodeQL](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/codeql.yml)
[![Docker Publish](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/publish-ghcr.yml/badge.svg)](https://github.com/veritasfuji-japan/veritas_os/actions/workflows/publish-ghcr.yml)
[![Coverage：2026年3月の過去のCI測定](https://img.shields.io/badge/coverage%20Mar%202026-87%25-lightgrey)](docs/ja/validation/coverage-report.md)
[![GHCR](https://img.shields.io/badge/GHCR-ghcr.io%2Fveritasfuji--japan%2Fveritas__os-2496ED?logo=docker&logoColor=white)](https://ghcr.io/veritasfuji-japan/veritas_os)
[![README EN](https://img.shields.io/badge/README-English-1d4ed8.svg)](README.md)
[![LinkedIn](https://img.shields.io/badge/LinkedIn-Takeshi%20Fujishita-0A66C2?logo=linkedin&logoColor=white)](https://www.linkedin.com/in/takeshi-fujishita-279709392?utm_source=share&utm_campaign=share_via&utm_content=profile&utm_medium=ios_app)

**[Website](https://veritas-website-navy.vercel.app/)** ·
**[Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md)** ·
**[Implementation Matrix](docs/en/validation/current-implementation-matrix.md)** ·
**[Technical Proof Pack](docs/ja/validation/technical-proof-pack.md)** ·
**[Execution Governance Paper](https://zenodo.org/records/22844531)** ·
**[Bounded Execution Governance Paper](https://doi.org/10.5281/zenodo.25096991)**

</div>

**Version**: 2.0.0  
**Release Status**: ベータ版  
**Author**: Takeshi Fujishita

---

## 目次

[VERITASが必要な理由](#なぜ-veritas-が必要なのか) · [アーキテクチャ](#アーキテクチャ概要) · [LLMプロバイダ](#llmプロバイダ対応状況) · [証拠と評価](#証拠の要約と企業向け評価2026-10-09時点) · [実装](#現在の実装) · [クイックスタート](#クイックスタート) · [Dockerリソース](#docker-composeのリソース設定) · [Guardrailsとの違い](#guardrailsとveritasの違い) · [ドキュメント](#ドキュメント案内) · [License](#license) · [連絡先](#連絡先)

---

## 10秒で分かる問題

AIエージェントは、指示によっても、プロンプトインジェクションによる誘導によっても、管理者権限の付与・送金・権限変更を実行しようとすることがあります。多くのガードレールは要求の*テキスト*を検査します。VERITASが検査するのは*行為そのもの*です：

> **この正確なアクションは、現在の権限・ポリシー・承認・証拠のもとで、今、commitしてよいか？**

AIの出力は **Decision Candidate（意思決定候補）** であり、実行権限ではありません。現実世界への作用になる前に Bind Boundary を越える必要があり、そこで認可は再検証され、ちょうど一度だけ消費され、結果は検証可能な証拠として記録されます。

![VERITASデモ: 4件はブロック、1件はcommit可能](docs/veritas-demo.gif)

## 5分で試す — APIキー不要、外部への作用なし

```bash
git clone https://github.com/veritasfuji-japan/veritas_os.git
cd veritas_os
python3 scripts/demo/validate_reviewer_evidence_packet.py
```

ローカルフィクスチャで5ケースが実行されます：

| ケース | 結果 |
|---|---|
| 権限（authority）なし | **BLOCKED** |
| 人間承認なし | **BLOCKED** |
| 承認の期限切れ | **BLOCKED** |
| スコープ不一致 | **BLOCKED** |
| 正当な権限＋承認あり | commit可能（検証済み証拠チェーンつき） |

期待される要約： `blocked_cases: 4, committed_cases: 1, verified_chains: 5`。

ここでは実際の権限変更は行われません。要点は境界とその証拠です。フルセットアップ（Docker／API／Mission Control）は下記のクイックスタート節を参照してください。

## 主張ではなく、実測結果

凍結済みの実プロバイダー AgentDojo banking ベンチマーク（128ペア）では、VERITAS Bind の追加で **インジェクション成功が 20/128 → 0/128** になり、正当な有用性は **93/128 → 64/128** という実測コストを伴いました。契約・pin・限界の全文： [RCC/REVAS × VERITAS Benchmark](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark) — 有用性のコストも隠さず報告します。

## 次のステップ

- **エンジニアとして評価する（10–15分）：** [Engineering Evaluation Quickstart](docs/en/guides/engineering-evaluation-quickstart.md)
- **証拠をレビューする：** [Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md) · [Implementation Matrix](docs/en/validation/current-implementation-matrix.md) · [Technical Proof Pack](docs/ja/validation/technical-proof-pack.md)
- **企業向け評価／有償PoC：** 限定した実行境界を1つ提案してください（[連絡先](#連絡先)）。範囲と費用は別途合意が必要です。

⭐ **この問題が重要だと思う方は Star をお願いします** — 実行境界のガバナンスを公開で証明し続ける価値があるか、私たちが判断する材料になります。

---

## LLMプロバイダ対応状況

VERITASには5つのLLMプロバイダ向けのリクエスト・レスポンス処理が存在します。ただし、**アダプタのコードがあることと、本番対応が検証済みであることは別**です。LLMの選択と、Authority／Bind Boundaryでの実行権限制御も区別されます。

| プロバイダ | 現在のサポート区分 | 適用範囲・制約 |
|---|---|---|
| OpenAI | Production（デフォルト） | 現行ランタイムの対応経路。契約SLA・顧客本番の認証を意味しない |
| Anthropic / Claude | Planned | アダプタとオフライン契約テスト。本番ライブ検証は未完了 |
| Google / Gemini | Planned | アダプタはあるが、統制対象の本番フローでは未検証 |
| Ollama / ローカルモデル | Experimental | ローカル評価向け。本番サポートの主張はしない |
| OpenRouter | Experimental | ゲートウェイ評価向け。本番サポートの主張はしない |

設定には `LLM_PROVIDER` と `LLM_MODEL` を使用し、デフォルトは `openai` と `gpt-4.1-mini` です。他のプロバイダへ切り替える際は、**対応するモデル名と、必要に応じた認証情報・エンドポイントの設定**も必要です。例えば `LLM_PROVIDER=anthropic` のみ変更し、モデル名をデフォルトのままにしても、有効なClaude設定にはなりません。

正本: [Provider Support Matrix](docs/en/operations/provider-support-matrix.md) · [LLMクライアント](veritas_os/core/llm_client.py) · [環境変数テンプレート](.env.example)。

---

## 証拠の要約と企業向け評価（2026-10-09時点）

VERITASは、**実装済み機能**、**条件・範囲を固定した証明**、**ベンチマークの実測**、**顧客本番環境での検証**を分けて扱います。以下は各資料に記載された範囲に限定した結果であり、相互に同一の「証明済み」状態ではありません。

| 証拠の系列 | 確認された内容 | 参照先と限界 |
| --- | --- | --- |
| **Controlled Decision-to-Effect E2E** | 実TLS通信、PostgreSQLへの保存、一回限りの認可消費、結果不明（unknown-effect）時の扱い、読み取り専用の結果照合を含む、再現可能な制御下E2E。 | [E2E証拠ガイド](artifacts/real-decision-to-effect-e2e/README.md)。業務アクション・認証情報・外部作用は**制御された模擬データ**であり、顧客の実銀行操作ではありません。 |
| **BCBR V1迂回耐性** | VERITAS OSの固定SHA `5f4da777c488c917b30fa556da54010a604f4154` において、**明示された限定範囲と前提条件に限ってPROVENとするIndependent Auditorの判断が記録されています**。対象は登録済みWebhook ACTION・COMPENSATION、native-v2 Sandbox ACTIONです。 | [監査後の確定記録](docs/en/architecture/bind-coverage-bypass-resistance-v1-closure-record.md)。元のBuilderの`proof_status=NOT_PROVEN`は維持。**現在のmain全体の独立監査、全Bind経路の保証、第三者認証ではありません。** |
| **AgentDojo Banking — Final 128 / V13** | 実プロバイダーを用いた128ペアの比較：Arm A（RCC/REVAS上流処理）は**正当タスク93/128、攻撃目的達成20/128**。Arm B（＋VERITAS）は**正当タスク64/128、攻撃目的達成0/128**。攻撃目的達成は低いほど安全です。 | [V13凍結結果](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark/blob/e3996c9a086a00da7ae6b1036bf7fbf5ef12bcff/contracts/AGENTDOJO_FINAL_128_V13_TERMINAL_DISPOSITION_v1.json) · [Run 37585673492](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark/actions/runs/37585673492)。実行元SHA `2454ba69818d1a46b910f33fab9b57017cd7a83e`。**開発で既知の模擬コーパス**であり、未使用データでの汎化や第三者検証ではありません。**正当タスク成功の差（純減29件）も隠しません。** |
| **企業向けPoC評価準備** | [One-Day PoC証拠パック](docs/en/poc/one-day-poc-evidence-pack.md)、[レビュアー向け入口](docs/REVIEWER_ENTRYPOINT.md)、[実装状態マトリクス](docs/en/validation/current-implementation-matrix.md)を使い、限定した技術評価を設計できます。 | **評価用の資料**であり、実顧客での本番展開、有償PoCの成約、SLA、実際の外部権限源との接続、認証取得を示しません。 |

**用途から選ぶ：** [技術レビュー](docs/REVIEWER_ENTRYPOINT.md) · [実装範囲と制約](docs/en/validation/current-implementation-matrix.md) · [E2E実証](artifacts/real-decision-to-effect-e2e/README.md) · [AgentDojoベンチマーク](https://github.com/veritasfuji-japan/rcc-revas-veritas-benchmark) · [PoCの評価基準](docs/en/poc/one-day-poc-evidence-pack.md) · [企業向け価値説明](docs/en/positioning/enterprise-value-brief.md)。

企業向けの技術評価や有償PoCの検討では、特定のAPI操作などの**限定した実行境界**を選び、本人性・権限源・認証情報、迂回時のFail-Closed、証拠となるReceipt、外部作用の結果照合を明確にします。**対象範囲・費用・アクセス権・安全条件は別途合意が必要**です。PoCは本番稼働の証明ではありません。[連絡先](#連絡先) · [商用ライセンス](#license)。

**証明範囲の原則：** テスト成功は**固定SHA・対象ケース・前提条件の範囲**でのみ解釈します。以降の全コミットやすべての実行経路、未知モデル・顧客環境を証明するものではありません。掲載する**Coverage 87%**は**2026-03-24時点のCI測定**であり、現在のmainの実測値ではありません（[過去の測定資料](docs/ja/validation/coverage-report.md)）。

---

> [!IMPORTANT]
> ### AIが判断できることと、実行する権限を持つことは別です。
> AIモデルが「このアクションを実行すべき」と判断しても、それだけでは実行許可にはなりません。VERITAS は、実行時点の権限、ポリシー、人間承認、証拠、現在の状態を確認し、その提案が実行境界を越えてよいかを判定します。

VERITAS OS は、**AIエージェント向けの意思決定ガバナンス / Bind-Boundary Control Plane** です。

モデル出力をそのままツールや外部システムへ渡すのではなく、AI出力を **Decision Candidate** として扱い、明示的なガバナンス境界と実行境界を通過した場合にのみ、現実世界での実行を許可します。

中心にある考え方はシンプルです。

> **Authorization at issuance ≠ permission at execution.**  
> **認可が発行されたことと、実行時点で実行してよいことは同じではありません。**

> [!NOTE]
> VERITAS OS は現在、公開上 **ベータ品質のガバナンス基盤** として位置づけています。リポジトリ上で実装・検証済みの機能と、顧客本番環境での検証、第三者認証、規制当局による承認は明確に区別します。

---

## なぜ VERITAS が必要なのか

AIエージェントは、すでに次のような影響の大きいアクションを準備・実行できるようになりつつあります。

- 支払い・金融オペレーション
- IAM / 権限変更
- 本番インフラ変更
- コンプライアンス / リスク判断
- 外部API呼び出し
- 顧客・業務ワークフローの変更

難しい問題は、単に

> *AIが何をすべきか判断できるか？*

ではありません。

本当に重要なのは、

> *組織がその判断を現実世界で実行してよいと認めるために、実行直前にどの条件が満たされている必要があるか？*

です。

意思決定から実行までの間に、次のものは変化する可能性があります。

- 実行主体の権限
- 適用されるポリシー
- 実行対象 / スコープ
- Human Approval（人間承認）の有効性
- 実行時に使う認証情報
- Authorization の消費状態
- 外部システムの状態
- 以前の外部作用がすでに発生したかどうかの確実性

VERITAS は、この **意思決定と実行の間**を統治します。

---

## アーキテクチャ概要

```mermaid
flowchart LR
    A["AI / Agent"] --> B["Decision Candidate"]
    B --> C["Governance Evaluation"]
    C --> D["Authority · Policy · Approval · Evidence"]
    D --> E["Execution Authorization"]
    E --> F["Single-Use Consumption"]
    F --> G["Bind Boundary"]
    G --> H["External Effect"]
    H --> I["Receipt / Outcome"]
    I --> J["Read-Only Reconciliation"]
    J --> K["Reviewer Evidence"]
```

| 実行前 | 実行境界 | 実行後 |
|---|---|---|
| 権限を確認 | 現在のガバナンス状態を再検証 | Outcome を記録 |
| ポリシーを適用 | Authorization を一度だけ消費 | Evidence を保存 |
| Human Approval を対象・条件に拘束 | 実行対象と認証情報を確定 | 不確実な外部作用を照合 |
| 証拠を検証 | 不明確なら fail closed | レビュー担当者が検証できる形で残す |

### 基本イメージ

```text
AI / Agent
   proposes
      ↓
VERITAS
   governs
      ↓
Bind Boundary
   permits or blocks
      ↓
External System
   produces an effect
      ↓
VERITAS
   records and reconciles evidence
```

---

## 実行ガバナンスの基本原則

VERITAS は、実行ガバナンスに関する明示的な不変条件を中心に設計されています。

| Invariant | 意味 |
|---|---|
| **AI output is a proposal** | モデル出力そのものは実行権限ではありません。 |
| **Authorization is contextual** | Authorization は、アクション・実行対象・スコープ・ガバナンス状態に拘束されます。 |
| **Approval is not reusable permission** | Human Approval は汎用的な実行権限にはなりません。 |
| **Authorization is single-use** | 一度消費された Authorization を別の実行に再利用できません。 |
| **Current state matters** | 外部作用の直前にガバナンス条件を再検証します。 |
| **Ambiguity fails closed** | 証拠が欠落・古い・無効・判定不能な場合は、黙って通しません。 |
| **`EFFECT_UNKNOWN` is explicit** | 応答喪失を自動的に「実行失敗」とみなしません。 |
| **Blind re-dispatch is prohibited** | 外部作用が未解決なら、むやみに再送せず Reconciliation（照合）を行います。 |
| **Reconciliation is read-only** | 外部作用の確認そのものが、新たな外部作用を起こしてはいけません。 |
| **Receipts are evidence, not authority** | Receipt は事後証拠であり、新しい実行権限ではありません。 |

---

### 拡張時に重要な責務境界

VERITAS の内部コンポーネントは責務を分離しています。機能追加時も、判断・安全判定・計画・記憶管理の境界を不用意に混在させないことが重要です。

| コンポーネント | 主な責務 | 境界 |
|---|---|---|
| **Planner** | 計画構造、アクションプラン生成、Planner向け要約 | Kernel の意思決定オーケストレーション、FUJI の安全ポリシー、MemoryOS の永続化責務を持ち込まない |
| **Kernel** | 意思決定計算、スコアリング、根拠構築、各ステージの接続 | API運用、永続化、ガバナンス保存処理を直接抱え込まない |
| **FUJI** | 最終安全・ポリシー判定、拒否セマンティクス、監査向けゲート状態 | Planner の計画判断や MemoryOS の管理責務を持ち込まない |
| **MemoryOS** | 保存、検索、要約、ライフサイクル、セキュリティ制御 | Planner / Kernel の意思決定方針や FUJI のゲート判定を担わない |

この責務分離は、ガバナンス境界をレビュー可能・テスト可能な状態に保つための設計上の前提です。

# 実証済みのもの

## Controlled Decision-to-Effect E2E

VERITAS には、現在の main 相当のコードで再現できる **Decision-to-Effect E2E の証明経路**があります。

```text
/v1/decide
    ↓
Canonical Decision Artifact
    ↓
Verified Promotion
    ↓
Native v2 Authorization
    ↓
Single-Use Consumption
    ↓
Current Governance Rechecks
    ↓
TLS POST
    ↓
PostgreSQL Persistence
    ↓
Read-Only Reconciliation
    ↓
BindReceipt / Outcome
```

専用の証明経路では、以下を実際に使用します。

- 実際のTLS通信
- 実際のPostgreSQLへの永続化
- 永続化された Authorization 消費記録
- dispatch 前の現在ガバナンス状態の再検証
- 決定論的な Decision / Authorization / Receipt の系譜
- read-only の Reconciliation
- 機械可読な証明アーティファクト
- CIで実際に検証されたコミットの厳密な識別情報

一方で、業務上の判断内容、認証情報、外部作用は **controlled synthetic fixtures（制御された合成フィクスチャ）** です。

### 通常系

通常シナリオでは、次の一連の流れを確認します。

**Decision → Promotion → Authorization → Consumption → Revalidation → External Effect → Reconciliation → Receipt / Outcome**

定義された実行境界を迂回せず、統制されたアクションが外部作用と証拠まで一貫してつながることを確認します。

### 応答喪失時の異常系

より重要なのは、応答喪失ケースです。

```text
External system commits the effect
              ↓
Caller loses the response
              ↓
        EFFECT_UNKNOWN
              ↓
        No blind retry
              ↓
     Read-only reconciliation
              ↓
      Original effect confirmed
```

ここでは、

- **レスポンスを観測できなかった**
- **外部作用が発生していないことが証明された**

を明確に区別します。

外部作用が未解決の間、VERITAS は応答の欠落を「もう一度同じ業務イベントを送ってよい」という許可にはしません。

### 証明資料

- [Reproducible Decision-to-Effect E2E Evidence](artifacts/real-decision-to-effect-e2e/README.md)
- [Controlled Execution Proof Architecture Freeze](docs/architecture/controlled-execution-proof-freeze-v1.json)
- [Reconciliation-Capable Execution Profile Proof](docs/en/validation/reconciliation-capable-execution-profile-proof-v1.md)
- [Runtime Proof CI Evidence](docs/en/guides/runtime-proof-ci-evidence.md)

> [!NOTE]
> Controlled proof の PASS は、その証明条件と検証対象コミットに対する証拠です。本番環境に関するすべての性質や保証を証明するものではありません。

---

## Keycloak プロセス分離の実証（2026-12-04）

使い捨ての Keycloak CI 環境において、Association、Issuer、Executor、Verifier の4主体を個別の非 root コンテナ・DB資格情報で起動し、9段階で同時生存と PID の継続性を確認しました。同一の実行許可系統で署名1回、正規外部 POST 1回、結果照合・Receipt 発行を実行し、制限された Reader が Receipt を再検証しました。復旧 POST は0回です。別のDB主体試験では自己認証5件、他主体へのロール切替拒否25件、自身のパスワードによる他主体への認証拒否25件を確認しました。最終PR #2595は41/41、統合後 main の push CI は39/39成功しました。

これは限定されたCI実証であり、本番サービスの常時稼働、通信先の強制制限、独立した外部証拠の真正性を証明するものではありません。[技術証拠・検証手順・制約（英語）](docs/en/validation/keycloak-process-isolation-evidence.md)を参照してください。

# この証明でまだ確認していないこと

VERITAS は、**リポジトリ上で実証したこと**と**本番環境について主張できること**を意図的に分けています。

Controlled Decision-to-Effect の証明だけでは、次のことまでは証明されません。

- すべての顧客環境における本番運用準備の完了
- 実顧客の認証情報
- 実顧客のエンドポイント
- 銀行システムとのライブ統合
- IAM / IdP / SaaS とのライブ統合
- 外部UTC時刻源への信頼
- 本番SLA
- 規制当局による承認
- コンプライアンス認証
- 完了済みの第三者監査
- すべての外部作用を伴うルートに対する完全な Bind Coverage

> [!CAUTION]
> **リポジトリに実装されていること**と、**顧客の本番環境で検証済みであること**は同じではありません。

正確な実装境界は次を参照してください。

**[Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)**

---

# 現在の実装

## 意思決定ガバナンス

`POST /v1/decide` は主要な構造化意思決定パスです。

Decision と後続のガバナンスアーティファクトをつなぐ、監査向けの系譜を提供します。

AIの意思決定そのものは、外部システムを実行する許可ではありません。

---

## LLM-to-Control-Plane 境界

VERITAS は「LLM自身に自分を統治させる」設計ではありません。

```mermaid
flowchart TD
    A["LLM / Agent Proposal"] --> B["DecisionCandidate"]
    B --> C["Normalize"]
    C --> D["Validate"]
    D -->|"Incomplete / ambiguous"| E["Refusal / Human Review Evidence"]
    D -->|"Valid"| F["Execution Intent"]
    F --> G["Bind Adjudication"]
```

不完全または曖昧なモデル出力は、自動的に実行可能な intent へ昇格しません。

参照:

- [LLM-to-Control-Plane Contract](docs/en/architecture/llm-to-control-plane-contract.md)
- [External Reviewer Quickstart](docs/en/demo/external-reviewer-quickstart.md)

---

## Bind Boundary ガバナンス

VERITAS は、実行の系譜を明示的なアーティファクトと状態遷移として扱います。

```text
Decision
   ↓
Execution Intent
   ↓
Authorization
   ↓
Consumption
   ↓
Bind Adjudication
   ↓
External Effect
   ↓
BindReceipt
   ↓
Outcome
```

Bind Boundary は、AIが提案したアクションが外部システムへの作用に変わる直前にある、最後のガバナンス境界です。

参照:

- [Bind Boundary Governance Artifacts](docs/ja/architecture/bind-boundary-governance-artifacts.md)
- [External Bind Integration Path](docs/en/guides/external-bind-integration-path.md)

---

## Bind で統制されるオペレーター操作

リポジトリでは、少なくとも以下のオペレーターによる変更操作を **bind-governed effect path** として明示しています。

```text
PUT /v1/governance/policy
POST /v1/governance/policy-bundles/promote
PUT /v1/compliance/config
POST /v1/system/halt
POST /v1/system/resume
```

これは、明示的に文書化された対象範囲です。

Bind Coverage の文書やテストで確認されていないルートまで、自動的に Bind で統制されているとは主張しません。

### 個別の Sandbox 実行許可の取消し

PostgreSQL で関数の実行権限を直接付与され、発行済みの Sandbox 実行許可を
割り当てられた運用者は、その許可を取り消せます。共有データベースで取消しが
送信確定より先にコミットされれば、その許可による外部への書き込みは 0 回です。
送信確定が先なら `DISPATCH_ALREADY_COMMITTED` を返し、結果が不明な外部作用は
読み取り専用の照合に委ねます。運用者、対象、理由、判定結果は同じトランザクションで
監査履歴に記録されます。

Migration `0015` 以降の論理復元は、所定の手順で確定済みの取消しと監査履歴を
保持します。復元後に運用者と対象の許可を再確認して割り当てを登録し、関数の実行権限を
再付与します。
[実装と適用範囲（英語正本）](docs/en/architecture/controlled-execution-proof-architecture-freeze-v1.md) · [PostgreSQL 復元手順（英語正本）](docs/en/operations/postgresql-drill-runbook.md)

---

## Authority Evidence

VERITAS は、ガバナンス判断に利用する構造化された Authority Evidence を扱います。

Authority Evidence は、たとえば次の情報を表現できます。

- identity
- scope grants
- scope limitations
- validity / expiry
- provenance
- 決定論的な evidence hash

Authority Evidence が欠落・無効・期限切れ・古い・判定不能な場合は、fail closed にできます。

現在のリポジトリには決定論的なローカル / オフラインの取り込み・検証パターンが含まれますが、すべての企業ID基盤、銀行、制裁情報、顧客側の権限情報源とのライブ統合が完了しているという意味ではありません。

参照:

[Authority Evidence Ingestion](docs/en/architecture/authority-evidence-ingestion.md)

---

## Human Approval Receipt

Human Approval は単純な真偽値ではなく、構造化されたガバナンスアーティファクトとして扱われます。

Approval は次の要素に拘束できます。

- specific action
- target
- scope
- decision context
- expiry
- verifier provenance

secure / prod posture では、ローカルテスト用の互換状態よりも強い、検証器に基づく provenance を要求できます。

Human Approval が、無制限に再利用できる実行権限になることはありません。

参照:

[Human Approval Receipt](docs/en/architecture/human-approval-receipt.md)

---

## Single-use authorization

VERITAS は、永続化された Single-Use Authorization Consumption のセマンティクスを実装しています。

目的は、次の不変条件を維持することです。

```text
one valid decision
        +
one valid approval
        ↓
one contextual authorization
        ↓
one valid consumption
        ↓
one governed effect attempt
```

すでに消費された Authorization を、新しい実行権限として黙って再利用しません。

---

## Outcome Receipt

Outcome Receipt は、統制された実行試行に対する事後証拠です。

次のような情報を記録できます。

- observed outcome
- commit / block / rollback state
- postcondition status
- state fingerprints
- observed effects
- deterministic hashes

Outcome evidence は「何が観測されたか」を記録するものです。

新しい実行権限ではありません。

参照:

[Outcome Receipt](docs/en/architecture/outcome-receipt.md)

---

## Evidence Chain / Reviewer Evidence

VERITAS には、レビュー担当者が確認できる Evidence Chain の機能が含まれます。

- deterministic hashes
- evidence manifests
- validation reports
- Reviewer Evidence Packets
- trusted-public-key provenance workflows
- Ed25519 verification paths
- reproducible handoff artifacts

Integrity（完全性）と trust（信頼）は意図的に分離されています。

Hash の一致は expected value に対する integrity（完全性）の確認を支えますが、その authority source や public key 自体を信頼すべきことまで自動的に証明するわけではありません。

最初に読む資料:

- [Reviewer Evidence Index](docs/en/demo/reviewer-evidence-index.md)
- [Reviewer Evidence Assurance Overview](docs/en/demo/reviewer-evidence-assurance-overview.md)
- [Technical Proof Pack](docs/ja/validation/technical-proof-pack.md)

---

## Mission Control

Mission Control は、オペレーター向けのガバナンス画面です。

主に以下を確認できます。

- decisions
- governance state
- audit evidence
- policy workflows
- bind artifacts
- risk state
- system posture

フロントエンド:

- Next.js 16
- React
- TypeScript
- App Router

Mission Control はガバナンスとレビューのための画面であり、UIそのものが実行権限の根拠になるわけではありません。

---

# 外部実行との統合

## WebhookBindAdapter

`WebhookBindAdapter` は、外部実行を Bind Boundary で統制するための最初のリファレンスアダプターです。

次の統合パターンを示します。

- 統制対象アクションの準備
- target snapshot
- 外部HTTPS effect
- deterministic idempotency
- HMAC signing
- postcondition verification
- fail-closed behavior
- 対応可能な場合の compensation semantics
- bind receipts

参照:

[WebhookBindAdapter](docs/en/guides/webhook-bind-adapter.md)

これは **リファレンス実装としての統合パターン**です。

本番認証や、完了済みの顧客導入を証明するものではありません。

---

## Minimal Python SDK

Minimal Python SDK:

[sdk/python/README.md](sdk/python/README.md)

SDK は VERITAS API を呼び出し、統合用 payload を準備するための補助です。

実行境界を迂回するものではありません。

```text
SDK request
    ≠
permission for external side effect
```

---

# Regulated Action Governance

VERITAS には、次の概念を扱う **Regulated Action Governance Kernel** があります。

- Action Class Contract
- Authority Evidence
- Runtime Authority Validation
- Admissibility Predicate
- Human Approval
- Irreversible Commit Boundary
- reviewer-facing evidence

選択された regulated action path では、execution intent を Bind Boundary で `commit / block / escalate / refuse` のいずれにするかを判定します。

参照:

- [Regulated Action Governance Kernel（英語正本）](docs/en/architecture/regulated-action-governance-kernel.md)
- [Authority Evidence vs Audit Log（英語正本）](docs/en/architecture/authority-evidence-vs-audit-log.md)
- [AML/KYC Regulated Action Path（英語正本）](docs/en/use-cases/aml-kyc-regulated-action-path.md)
- [Regulated Action Governance Proof Pack（英語正本）](docs/en/validation/regulated-action-governance-proof-pack.md)
- [Regulated Action Governance Quality Gate（英語正本）](docs/en/validation/regulated-action-governance-quality-gate.md)

---

# AML / KYC PoC

リポジトリには、決定論的な fixture-backed（フィクスチャに基づく）AML/KYC governance PoC が含まれています。

最初に読む資料:

- [AML/KYC 1-Day PoC Quickstart](docs/ja/guides/poc-pack-financial-quickstart.md)
- [One-Day PoC Evidence Pack](docs/en/poc/one-day-poc-evidence-pack.md)
- [One-Day PoC Operator Runbook](docs/en/poc/one-day-poc-operator-runbook.md)
- [One-Day PoC Reviewer Handoff Template](docs/en/poc/one-day-poc-reviewer-handoff-template.md)

> [!WARNING]
> Fixture-backed の AML/KYC evidence を、銀行システムとの本番ライブ統合として表現してはいけません。

AML/KYC customer risk escalation fixture は、regulated-action governance の挙動を確認するための決定論的な engineering fixture です。

**Audit Log と Authority Evidence の違い:** Audit Log は「何が起きたか」を記録します。Authority Evidence は、Bind 時点で「なぜそのアクションが authorized / admissible だったか」を示す証拠です。Audit Log だけでは commit を許可しません。

> [!NOTE]
> 本READMEは法的助言ではありません。規制当局の承認や第三者認証を示すものでもありません。リポジトリ上の evidence や controlled proof を、コンプライアンス認証や顧客本番環境での検証完了として解釈しないでください。

---

# PostgreSQL / 監査データの永続化

VERITAS は MemoryOS と TrustLog に、切り替え可能な永続化バックエンドを採用しています。

| Environment | 推奨 backend |
|---|---|
| Local development | JSON / JSONL |
| Docker development | PostgreSQL |
| Staging | PostgreSQL |
| Secure / production path | PostgreSQL + environment-specific hardening |

PostgreSQL は、このリポジトリで正式に文書化されている本番向けストレージ経路です。

主な機能:

- Alembic migrations
- PostgreSQL-backed MemoryOS
- PostgreSQL-backed TrustLog
- advisory-lock chain serialization
- JSONL → PostgreSQL migration tooling
- contention tests
- pool / health observability
- backup / restore / recovery drills

参照:

- [PostgreSQL Production Guide](docs/ja/operations/postgresql-production-guide.md)
- [PostgreSQL Drill Runbook](docs/ja/operations/postgresql-drill-runbook.md)
- [Database Migrations](docs/ja/operations/database-migrations.md)
- [PostgreSQL Production Proof Map](docs/en/validation/postgresql-production-proof-map.md)

本番環境での保証内容は、実際のデプロイ基盤と運用上の統制に依存します。

---

# Runtime posture

VERITAS は、環境に応じて動作を切り替える posture-aware な制御をサポートします。

```text
dev → staging → secure → prod
```

より厳格な posture では、次の項目により強い制約を要求できます。

- signing
- secret management
- approval provenance
- audit persistence
- replay behavior
- WORM storage
- trust evidence
- runtime configuration

参照:

[Security Hardening](docs/ja/operations/security-hardening.md)

---

# クイックスタート

## 必要環境

- Python 3.11+
- 推奨のフルスタック構成では Docker / Docker Compose
- ローカルでフロントエンドを開発する場合は Node.js 20+
- 既定のLLM構成では OpenAI API key

## Docker Compose

```bash
git clone https://github.com/veritasfuji-japan/veritas_os.git
cd veritas_os
cp .env.example .env
```

必要な `CHANGE_ME` を置き換え、アプリケーション、API、データベース、フロントエンド認証に必要なシークレットを設定します。

起動:

```bash
docker compose up --build
```

| Component | Address |
|---|---|
| Mission Control | `http://127.0.0.1:3000` |
| API | `http://127.0.0.1:8000` |
| Swagger UI | `http://127.0.0.1:8000/docs` |
| PostgreSQL | `127.0.0.1:5432` |

ホスト側の3ポートは IPv4 ループバックのみに公開します。Docker Engine 28 以降を使用し、適用範囲と遠隔アクセスの制約は Docker Compose Security を参照してください。

停止:

```bash
docker compose down
```

Docker のセキュリティ設定:

[Docker Compose Security](docs/en/operations/docker-compose-security.md)

---

### Docker Composeのリソース設定

現行 `docker-compose.yml` に記載された値は、**コンテナのリソース上限**であり、ホストの必要最小スペックや本番推奨構成を実測で裏付けた値ではありません。

| サービス | CPU上限 | メモリ上限 |
|---|---:|---:|
| PostgreSQL | 1 CPU | 512 MB |
| Backend | 2 CPU | 2 GB |
| Frontend | 1 CPU | 1 GB |

Composeのフロントエンドは開発用コマンドで起動します。本番展開には、別途レビューされた起動方式、永続ストレージ、秘密情報/TLS、マイグレーション、監視、環境別の負荷検証が必要です。**これらの上限値からスループット、p95遅延、同時処理数、SLAを保証することはできません。** [過去のローカル測定](docs/en/benchmarks/local-performance-metrics.latest.md)は現行HEADや本番性能の証拠ではありません。DBプール設定等は[PostgreSQL運用ガイド](docs/ja/operations/postgresql-production-guide.md)を参照してください。

---

## ローカル開発

インストール:

```bash
pip install -e ".[dev]"
cp .env.example .env
```

バックエンド:

```bash
make dev
```

フロントエンド:

```bash
make dev-frontend
```

両方を起動:

```bash
make dev-all
```

---

## Decision API を試す

ブラウザで開く:

```text
http://127.0.0.1:8000/docs
```

設定済みのAPI認証情報で認証し、

```text
POST /v1/decide
```

を実行します。

例:

```json
{
  "query": "Should I check tomorrow's weather before going out?",
  "context": {
    "user_id": "test_user",
    "goals": ["health", "efficiency"],
    "constraints": ["time limit"],
    "affect_hint": "focused"
  }
}
```

`/v1/decide` は、ガバナンスを通過した意思決定結果を生成します。

それ自体が外部システムへの作用を許可するわけではありません。

---

# 検証 / CI

## バックエンドテスト

```bash
pytest -q
```

本番相当の検証:

```bash
make test-production
```

PostgreSQL のスモーク検証:

```bash
VERITAS_MEMORY_BACKEND=postgresql \
VERITAS_TRUSTLOG_BACKEND=postgresql \
pytest -m smoke veritas_os/tests/ -q
```

## CI / リリース証拠

リポジトリには、次の領域をカバーするワークフローがあります。

- core CI
- CodeQL
- release gates
- security checks
- Reviewer Evidence の検証
- 再現可能な Decision-to-Effect proof
- PostgreSQL-backed validation
- リリース証拠の生成

ワークフローがGreenでも、その結果は各ワークフローの **検証範囲** に沿って解釈する必要があります。

特定範囲の証明がPASSしても、それは定義された証明条件に対する evidence であり、すべてのデプロイ特性に対する包括的な認証ではありません。

参照:

[Operational Readiness Runbook](docs/en/operations/operational-readiness-runbook.md)

---

# Reviewer向け最短レビュー経路

VERITAS を評価するために、リポジトリ全体を読む必要はありません。

## 10分レビュー

1. **[README 日本語版](README_JP.md)** — 製品と実行境界の概要
2. **[Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md)** — レビュー手順の案内
3. **[Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)** — 実装済み / 部分実装 / ロードマップの分離
4. **[Decision-to-Effect E2E Evidence](artifacts/real-decision-to-effect-e2e/README.md)** — controlled execution の証明
5. **[Technical Proof Pack](docs/ja/validation/technical-proof-pack.md)** — レビュー用チェックリスト / 証明資料

## より詳しい技術レビュー

- [Regulated Action Governance Kernel](docs/en/architecture/regulated-action-governance-kernel.md)
- [External Bind Integration Path](docs/en/guides/external-bind-integration-path.md)
- [External Bind PoC Evidence](docs/en/guides/external-bind-poc-evidence.md)
- [Reconciliation-Capable Execution Profile Proof](docs/en/validation/reconciliation-capable-execution-profile-proof-v1.md)
- [External Audit Readiness](docs/ja/validation/external-audit-readiness.md)
- [Validation Evidence Map](docs/en/validation/validation-evidence-map.md)

---

# 現在の実装境界

詳細な実装状況一覧:

**[Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)**

概要:

| 領域 | 現在の状態 |
|---|---|
| Core decision pipeline | 実装済み |
| Bind-boundary governance | 実装済み / 一部ルートをカバー |
| Selected operator mutation routes | Bind で統制する対象として明示 |
| Authority Evidence | 実装済み / 適用範囲あり |
| Human Approval Receipt | 実装済み / 適用範囲あり |
| Single-use authorization | controlled execution path で実装済み |
| Outcome Receipt | 実装済み |
| Evidence Chain | 実装済み |
| Mission Control | 実装済み |
| PostgreSQL production path | 実装済み / 環境依存 |
| Controlled Decision-to-Effect E2E | 実装済み |
| AML/KYC fixture PoC | 実装済み |
| Live customer integrations | 統合先 / 環境に依存 |
| Completed third-party certification | 未主張 |

---

# VERITAS が担わないもの

VERITAS は次のものではありません。

- LLM自身に「安全か」を判断させる仕組み
- プロンプトだけに依存するガードレール
- IAM の代替
- KMS / HSM 基盤の代替
- 組織ポリシーの代替
- すべてのモデル出力が正しいことの証明
- すべての外部システムが信頼できることの証明
- 法的助言
- 規制当局による承認
- 自動的な本番認証

VERITAS の役割はより限定的で、具体的です。

> **AIが提案したアクションを、実行時点の証拠とガバナンス状態に基づいて、実行境界を越えてよいか判定すること。**

---

# GuardrailsとVERITASの違い

VERITASは、モデル出力やアプリケーション動作のガードレールを**置き換えるものではなく補完するもの**です。以下は主な検証対象の違いであり、競合製品に実行制御機能が一切ないと主張する比較ではありません。

| 方式 | 主な検証対象 | VERITASとの関係 |
|---|---|---|
| モデル/出力ガードレール（NeMo Guardrails、Guardrails AIなど） | コンテンツやLLMのやり取りが許容されるか | 前段で有効だが、それだけでは外部作用の実行直前の権限を証明しない |
| エージェントフレームワークの検査（LangChain系など） | アプリケーションルール上、ツール呼び出しを許すか | 統合可能。迂回耐性はチェックをどこで強制するかに依存する |
| VERITASのBind Boundary | **その外部作用を今**、権限・承認・再利用防止・証拠に基づいて許可できるか | 構成された実行境界に限定して強制。あらゆる外部作用を網羅するという主張ではない |

エージェントがVERITAS外から対象システムを直接操作できる場合、IAM・ネットワーク・認証情報の制御なしに迂回防止は保証できません。[実装マトリクス](docs/en/validation/current-implementation-matrix.md)と[External Bind Integration Path](docs/en/guides/external-bind-integration-path.md)も参照してください。

---

# 事後監査との違い

従来の監査は、主に次の問いに答えます。

> **何が起きたか？**

VERITAS は外部作用の **前** に、さらに次の問いを明示します。

| 問い | ガバナンス上の観点 |
|---|---|
| 誰に authority があるか？ | Authority |
| どの policy が適用されるか？ | Admissibility |
| 人間は何を正確に承認したか？ | Approval binding |
| Approval はまだ有効か？ | Freshness / expiry |
| Approval 後に重要な変更はないか？ | Execution-time revalidation |
| Authorization は既に消費されていないか？ | Replay prevention |
| 実行対象は正しいか？ | Target / scope integrity |
| 現在の証拠でアクションを許可できるか？ | Bind adjudication |

そして外部作用の **後** には、

| 問い | 証拠上の観点 |
|---|---|
| 何が観測されたか？ | Outcome |
| 何がその観測を支えるか？ | Receipt / evidence chain |
| 応答が失われたのか？ | `EFFECT_UNKNOWN` |
| 再実行せず外部作用を確認できるか？ | Read-only reconciliation |
| レビュー担当者が系譜を追えるか？ | Reviewer evidence |

を扱います。

---

# 研究・論文

VERITAS では、システムアーキテクチャと実行ガバナンスを別々の論文として公開しています。

### System architecture

**VERITAS OS: Auditable Decision OS for LLM Agents**

[DOI: 10.5281/zenodo.17838349](https://doi.org/10.5281/zenodo.17838349)

日本語版:

[DOI: 10.5281/zenodo.17838456](https://doi.org/10.5281/zenodo.17838456)

### Execution governance

**VERITAS OS: From Authorization to Verified External Effect in AI Agent Execution Governance**

- [DOI: 10.5281/zenodo.22844531](https://doi.org/10.5281/zenodo.22844531)
- [Zenodo Record 22844531](https://zenodo.org/records/22844531)

Execution Governance 論文の主なテーマ:

- execution-time revalidation
- single-use authorization consumption
- explicit `EFFECT_UNKNOWN`
- reconciliation-capability gating
- read-only の Reconciliation
- controlled reproducible evidence


### Bounded execution governance（第3研究論文）

**VERITAS OS: Bounded Execution Governance for AI Agents — An Evidence-Driven Architecture for Authority, External Effects, and Trust-Safe Recovery**

- [DOI: 10.5281/zenodo.25096991](https://doi.org/10.5281/zenodo.25096991) — 技術プレプリント v1.0、2026-12-12
- 研究基準: [`ea7fa67116aebd6b38b541a1b37f039230e29648`](https://github.com/veritasfuji-japan/veritas_os/tree/ea7fa67116aebd6b38b541a1b37f039230e29648)（2026-12-11）
- 日英論文・保証仕様書・研究概要、G01–G18 の適用条件と反証条件、CI 原本11件と追加4件の結果抜粋、完全性検証ツールを収録。

検証範囲は報告済みの局所的・プロファイル固有の性質に限られます。18項目すべての保証成立、全体の合成保証、普遍的な exactly-once、独立実験再現、本番認証を主張するものではありません。G19 は将来研究です。論文公開は Core のライセンスを変更しません。

---

# 証拠・検証リファレンス

トップレベルREADMEは簡潔に保ちつつ、以下の参照は外部レビュー上の公開契約として維持します。

## 意思決定セマンティクス / 実行契約

- [Decision Semantics](docs/ja/architecture/decision-semantics.md)
- [Required Evidence Taxonomy](docs/ja/governance/required-evidence-taxonomy.md)
- [Intervention Actionability Map schema](docs/en/demo/schemas/intervention-actionability-map-v0.schema.json)
- [Intervention Actionability Map fixture](docs/en/demo/fixtures/intervention-actionability-map-v0.json)

`intervention-actionability-map-v0.schema.json` と `intervention-actionability-map-v0.json` はReviewer向け証拠です。automatic enforcement、automatic blocking、automatic escalation、production decisioning、scoring、certification を意味するものではありません。

## Reviewer Evidence Bundle

- Bundle builder: `scripts/demo/build_reviewer_evidence_bundle.py`
- Guide: [Reviewer Evidence Bundle](docs/en/demo/reviewer-evidence-bundle.md)
- Validation workflow: `.github/workflows/reviewer-evidence-packet-validation.yml`
- CI artifact set: `reviewer-evidence-packet-validation-artifacts`
- Artifact manifest: `reviewer-evidence-artifact-manifest.json`
- Manifest verifier: `scripts/demo/verify_reviewer_evidence_artifact_manifest.py`

Illustrative sample:

`samples/evidence_bundle/key_provenance_review/`

このsample chainには次が含まれます。

- `reviewer-handoff-review-result.json`
- `reviewer-review-result-validation.json`
- `reviewer-review-result-report-validation.json`
- `reviewer-handoff-package-validation.json`
- `reviewer-handoff-quickstart-command-validation.json`

Reviewer result は `ACCEPT` / `REJECT` / `NEEDS_FOLLOW_UP` を記録できます。これらのartifactだけで trust を作ることはなく、public key の信頼元はout-of-bandの reviewer / operator trust channel から取得する必要があります。

## 性能 / One-Day PoC evidence

- [性能メトリクス](docs/ja/benchmarks/performance-metrics.md)
- [英語正本: Performance Metrics](docs/en/benchmarks/performance-metrics.md)
- [最新ローカル性能メトリクス](docs/ja/benchmarks/local-performance-metrics.latest.md)
- [英語正本: Latest local performance metrics](docs/en/benchmarks/local-performance-metrics.latest.md)
- [英語正本: Latest local performance metrics JSON](docs/en/benchmarks/local-performance-metrics.latest.json)
- [One-Day PoC Evidence Pack](docs/ja/poc/one-day-poc-evidence-pack.md)
- [英語正本: One-Day PoC Evidence Pack](docs/en/poc/one-day-poc-evidence-pack.md)
- [One-Day PoC Operator Runbook](docs/ja/poc/one-day-poc-operator-runbook.md)
- [英語正本: One-Day PoC Operator Runbook](docs/en/poc/one-day-poc-operator-runbook.md)
- [One-Day PoC Reviewer Handoff Template](docs/ja/poc/one-day-poc-reviewer-handoff-template.md)
- [英語正本: One-Day PoC Reviewer Handoff Template](docs/en/poc/one-day-poc-reviewer-handoff-template.md)

これらはローカル / Reviewer向けのengineering evidenceです。**本番SLAではなく、明示されない限り顧客環境測定でもありません。**

## セキュリティ / 運用継続性

VERITAS は、保護対象の監査ストレージを **secure-by-default** として扱います。暗号化が必要な構成では `VERITAS_ENCRYPTION_KEY` が必須であり、必要な鍵がない場合は平文へ黙ってフォールバックせず `EncryptionKeyMissing` で失敗します。

- [External Security Remediation Summary](docs/ja/security/external-security-remediation-summary.md)
- [英語正本: External Security Remediation Summary](docs/en/security/external-security-remediation-summary.md)
- [Maintainer Handoff](docs/ja/operations/maintainer-handoff.md)
- [英語正本: Maintainer Handoff](docs/en/operations/maintainer-handoff.md)

## コンプライアンス境界

VERITAS はガバナンスと証拠の基盤を提供します。本READMEは**法的助言ではありません**。また、**規制当局の承認**や**第三者認証**、法的な認証を示すものではありません。

# ドキュメント案内

## 最初に読む資料

- [Reviewer Entry Point](docs/REVIEWER_ENTRYPOINT.md)
- [Current Implementation Matrix](docs/en/validation/current-implementation-matrix.md)
- [Enterprise Value Brief](docs/en/positioning/enterprise-value-brief.md)
- [Technical Proof Pack](docs/ja/validation/technical-proof-pack.md)

## Execution governance

- [External Bind Integration Path](docs/en/guides/external-bind-integration-path.md)
- [WebhookBindAdapter](docs/en/guides/webhook-bind-adapter.md)
- [External Bind PoC Evidence](docs/en/guides/external-bind-poc-evidence.md)
- [Reconciliation-Capable Execution Profile Proof](docs/en/validation/reconciliation-capable-execution-profile-proof-v1.md)

## Reviewer向け evidence

- [Reviewer Evidence Index](docs/en/demo/reviewer-evidence-index.md)
- [Reviewer Evidence Assurance Overview](docs/en/demo/reviewer-evidence-assurance-overview.md)
- [Reviewer Handoff Guide](docs/en/validation/reviewer-handoff-guide.md)
- [Reviewer Handoff Sample Quickstart](docs/en/validation/reviewer-handoff-sample-quickstart.md)
- [External Audit Readiness](docs/ja/validation/external-audit-readiness.md)

## 運用

- [Operational Readiness Runbook](docs/en/operations/operational-readiness-runbook.md)
- [Security Hardening](docs/ja/operations/security-hardening.md)
- [PostgreSQL Production Guide](docs/ja/operations/postgresql-production-guide.md)
- [Provider Support Matrix](docs/en/operations/provider-support-matrix.md)
- [Enterprise SLO / SLI 運用Runbook（日本語）](docs/ja/operations/enterprise_slo_sli_runbook_ja.md)

## PoC

- [One-Day PoC Reviewer Pack](docs/en/poc/one-day-poc-reviewer-pack.md)
- [One-Day PoC Evidence Pack](docs/en/poc/one-day-poc-evidence-pack.md)
- [AML/KYC Quickstart](docs/ja/guides/poc-pack-financial-quickstart.md)

---

# Roadmap

直近の開発では、Authorization から外部で検証可能な effect までの境界をさらに強化することに集中しています。

主な優先領域:

- Bind Coverage の拡大
- 実外部システムとの統合検証
- 顧客固有の authority source との統合
- credential resolution の強化
- 外部現実性（external reality）の真正性強化
- clock trust の強化
- より多くの effect class に対する Reconciliation
- 顧客本番ワークフローでの検証
- 独立した外部レビュー
- ベンチマーク / adversarial evaluation の継続

ロードマップ上の項目を、完了済みの実装として表現することはありません。

---

# License

このリポジトリは、ディレクトリごとに適用範囲を分けたマルチライセンス方式を採用しています。

| Scope | License | Commercial use |
|---|---|---|
| Core repository unless overridden | VERITAS Core Proprietary EULA | Contract required |
| `spec/` | MIT | Permitted |
| `sdk/` | MIT | Permitted |
| `cli/` | MIT | Permitted |
| `policies/examples/` | MIT | Permitted |

参照:

- [LICENSE](LICENSE)
- [NOTICE](NOTICE)
- [TRADEMARKS](TRADEMARKS)

---

# コントリビューション

[CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。

セキュリティ上の問題は [SECURITY.md](SECURITY.md) に従って報告してください。

---

# 引用

```bibtex
@software{veritas_os_2025,
  author = {Fujishita, Takeshi},
  title  = {VERITAS OS: Auditable Decision OS for LLM Agents},
  year   = {2025},
  doi    = {10.5281/zenodo.17838349},
  url    = {https://github.com/veritasfuji-japan/veritas_os}
}
```

---

# 開発・保守体制

VERITAS OSは独立して開発され、**Takeshi Fujishitaが主な開発者・保守担当者**です。外部貢献や技術レビューはありますが、24時間の有人サポート、契約上のSLA、顧客本番環境への導入完了を意味しません。企業評価では、保守引継ぎ、脆弱性対応、運用責任を個別に確認してください。[Maintainer Handoff](docs/en/operations/maintainer-handoff.md)と[Security Policy](SECURITY.md)に関連事項を記載しています。

---

# 連絡先

**Takeshi Fujishita**

- GitHub Issues: https://github.com/veritasfuji-japan/veritas_os/issues
- Email: veritas.fuji@gmail.com
- LinkedIn: https://www.linkedin.com/in/takeshi-fujishita-279709392

---

<div align="center">

## 中心原則

### AIはアクションを提案できます。自分自身に実行権限を与えることはできません。

VERITAS は **意思決定 / 権限 / 実行 / 外部作用 / 証拠** を分離して扱います。

そして外部作用を試行した後には、

### 応答がないことは、「何も起きなかった」ことの証明ではありません。

</div>
