# Stream Helper MCP — M1a 合成 PoC

**合成データ専用・読み取り専用**。実際のIIDX/SDVXアプリ、OBS、DB、設定、トークンに接続しない。既存 core の依存、Python 3.11 対応、配布 wheel とアプリ依存は変更しない。実 Live WebSocket 接続は M1b（別 PR）、履歴・Query・操作・認証は後続。実ゲームに接続できない際の合成 fallback 機能はない。

- Python 3.12.x、公式 MCP SDK 2.4.1、Pydantic 2.12.5、AnyIO 4.17.0、独立 uv.lock。SDK v2 の公開 low-level Server コールバックで厳密な入出力スキーマを制御する。旧 FastMCP 不使用。
- stdio のみ、--fixture 明示必須。HTTP listener / WS client を開かない。依存解決・Inspector 取得のネットワークはランタイムとは別。
- [SDK release / provenance](https://pypi.org/project/mcp/2.4.1/)、[公式セキュリティ情報](https://github.com/modelcontextprotocol/python-sdk/security/advisories)。2026-12-30時点で SDK 2.4.1 採用。2.2.0以降修正済みの HTTP/OAuth advisory を照合。M1a はHTTP/OAuth不使用。全依存の将来の未知脆弱性がない保証ではなく、SDK/lock 更新時に再点検する。
- MCP legacy（2025-11-25）/modern（2026-07-28）を区別。SDK バージョンは protocol revision ではない。

## 導入（独立 checkout）

uv 0.13.15、Python3.12 検証。既存アプリの .venv を触らない。作成後は固定環境 python で起動し、自動インストールしない。

Linux:
```sh
export UV_PROJECT_ENVIRONMENT="$(pwd)/.venv-m1a-synthetic"
uv sync --locked --python 3.12
"$UV_PROJECT_ENVIRONMENT/bin/python" -m pytest -q
"$UV_PROJECT_ENVIRONMENT/bin/python" -m stream_helper_mcp --help
```

Windows PowerShell:
```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path (Get-Location) '.venv-m1a-synthetic'
uv sync --locked --python 3.12
$Python = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
& $Python -m pytest -q
& $Python -m stream_helper_mcp --help
```

単独起動 (& $Python -I -m stream_helper_mcp --fixture sdvx-ex-play) は stdin 待ちなので Ctrl+C / EOF で終了。操作は MCP client から。fixture を切替える場合は明示的に終了・再起動する。合成時刻は対話用に新規生成、単体試験は注入時計。

## MCP Inspector

公式 Inspector 2.21.0、Node 24.24.0（[公式CLI](https://github.com/modelcontextprotocol/inspector)）。初回取得にはネットワークが必要。テスト専用一時設定を使用し、既存環境を変更しない。PowerShell 7 の例（Python は上の絶対パス）:

```powershell
$Inspector = '@modelcontextprotocol/inspector@2.21.0'
$PriorStore = $env:MCP_INSPECTOR_SECRET_STORE
$env:MCP_INSPECTOR_SECRET_STORE = 'memory'
try {
    foreach ($Era in @('legacy','modern')) {
        npx --yes $Inspector --cli --protocol-era $Era --method tools/list -- "$Python" -I -m stream_helper_mcp --fixture iidx-dp-play
        if ($LASTEXITCODE -ne 0) { throw 'Inspector list failed' }
        npx --yes $Inspector --cli --protocol-era $Era --method tools/call --tool-name get_current_play --tool-arg game=iidx -- "$Python" -I -m stream_helper_mcp --fixture iidx-dp-play
        if ($LASTEXITCODE -ne 0) { throw 'Inspector call failed' }
    }
} finally {
    $env:MCP_INSPECTOR_SECRET_STORE = $PriorStore
}
```

出力 JSON 内容を確認する。SDK クライアント試験とは別。-- 以降は server command/args。Node/Inspectorは開発用でランタイム依存ではない。

## 4ツール

全応答は source_mode=synthetic、tool_schema_version=1、明示 game、ok/status/observed_at/warnings/data/error。成功時 structuredContent と text content は同じ JSON。実接続・能力は未確認 (real_connection=not_attempted)。入力は厳密な object の game のみ、additionalProperties=false。不正引数・未知ツール・adapter例外は MCP tool error の固定コード（INVALID_INPUT / UNKNOWN_TOOL / ADAPTER_FAILURE）。正常な pending/inactive/unavailable は状態観測。current result は過去履歴で補完しない。

| tool | game引数 | 目的 |
| --- | --- | --- |
| get_status | iidx/sdvx/all | 合成利用可否・画面・capture |
| get_capabilities | iidx/sdvx/all | 実装済みと合成利用可否・未実装 |
| get_current_play | iidx/sdvx | 選曲 selected_chart と active play music を別欄 |
| get_current_result | iidx/sdvx | 現在画面と相関した結果のみ |

例 get_current_play({"game":"sdvx"})、fixture=sdvx-ex-play の data.scores:

```json
{"score":null,"score_valid":false,"ex_score":0,"ex_score_valid":true,"valid":false,"score_display":"ex_score"}
```

get_current_result({"game":"iidx"})（fixture=iidx-result）は metrics EX3270/BP18/hard と previous EX3200/BP22/clear、previous_definition=saved_before_current_registration。target_result_ref は常に null。非原子的観測の合成モデル。play/session/generation/chart の肯定証拠が一致した時だけ confirmed、chart_changed=false。実画面の原子的保証なし。

## 合成期待値

| fixture | 期待 |
|---|---|
| initial / both-unavailable / iidx-only / sdvx-only / both-play | 初期capture=false、両不可、片側partial、両active |
| iidx-select / iidx-option / sdvx-select / sdvx-decide | 選曲等のみ、旧play scoreなし |
| iidx-sp-play / iidx-dp-play / iidx-hyper-play | SP/DP、ANOTHER/HYPER、EX2165/BP11、PG1020/GR125、DP RANDOM |
| iidx-zero / iidx-invalid / iidx-expired | 0とnullを区別、期限切れ旧値なし |
| sdvx-normal-play / sdvx-ex-play | 通常8765432・EX4321、集約valid=true／通常null・EX0有効、集約valid=false |
| sdvx-normal-invalid / sdvx-ex-invalid | 通常null・EX4321／通常8765432・EX null、両方とも集約valid=false、片側観測freshness=valid |
| sdvx-invalid / sdvx-calibration-insufficient | 両値null、個別/集約valid=false、観測時刻・age・残り時間null、freshness=unavailable |
| sdvx-expired / sdvx-unknown-chart | 1000ms境界の失効（観測時刻あり、両値null、freshness=expired）、曲名難易度不明 |
| iidx-result / sdvx-result | confirmed・保存結果の通常score維持、前best |
| iidx-result-null / iidx-result-no-update | null指標、前best未更新 |
| {iidx,sdvx}-pending / -delayed | pending／別プレー遅延unavailable |
| {iidx,sdvx}-retry / -ended / -capture-lost | 新play_ref、画面離脱、capture断 |
| {iidx,sdvx}-session-change / -generation-change | 旧結果の相関不能、unavailable |
| adapter-error / iidx-adapter-error / sdvx-adapter-error | 固定 ADAPTER_FAILURE・all片側異常時partial |

**M1aコードレビュー R1（M0の指摘番号とは別）**：SDVXの個別 score_valid/ex_score_valid は独立し、集約 valid = score_valid and ex_score_valid。0も有効な値。EX表示中は通常値なし。両方無効の場合は観測自体がない（score_observed_at/age_ms/valid_for_ms=null、freshness=unavailable、正常な取得不能）。有効だった観測が期限に達した場合のexpiredや、不正時刻を示すtimestamp_invalidと区別する。応答生成時刻 observed_at は共通時刻として維持する。古いスコアで補完しない。根拠：[SDVX本体の固定版](https://github.com/dj-kata/sdvx_helper/blob/7adfd877ebd75720a67fc5fc51dee8809217bbdb/src/developer_api_state.py#L241)・[既存API仕様](https://github.com/dj-kata/sdvx_helper/blob/7adfd877ebd75720a67fc5fc51dee8809217bbdb/docs/developer-api.md)。

**M0 R2／M1aコードレビュー R2**：SDVX 0≤age<1000ms、IIDX暫定0≤age<5000ms。元観測時刻と単調期限で応答生成直前に再評価。同一観測の再送・heartbeat・snapshotで延長しない。時計差20ms tolerance は時計不連続検出のみ、TTL緩和なし。初回と直前のwall/mono標本を両方比較し、微小な巻戻りも無効化。無効/未来時刻、capture停止、世代変更を無効化。同一ゲーム1観測とwatermark、無効観測時刻の有限拒否集合（最大2048/game）を保持。futureの不正日時はwatermarkを汚染せず同一観測の復活は禁止、拒否集合飽和時は停止。失効の判定は壁時計の age 境界と uncertainty 補正済みmonotonic deadline のナノ秒差の早い方を用い、1ns残存はvalid、0nsちょうどはexpired。valid_for_ms は判定後の残存期間を保守的に整数msへ切り捨てた表示値（1ms未満の正の残存ではfreshness=validかつvalid_for_ms=0が成立）。丸めで期限を延長しない。age/valid_for は応答生成時点、後の伝送/読み上げまで現在性を保証しない。screen/select/result へライブTTLを流用しない。M0 R1 redirect/実WSは未実装（M1b）。

stdio入力は1メッセージ64KiB、最大深度32、2048メッセージで安全終了（再起動必要）。重複JSON key、無効Unicode、非有限値、過大入力は固定診断で終了。stdoutは SDK protocol 専用。未認可command/URL/path/tool経路なし。stdio peerを OS が信頼して起動することが前提。

## Codex CLI / ChatGPT Desktop の本人検証候補

既存サーバー名と衝突しないテスト名。Codex CLI の add --help / list で採用版の形式・未登録名を確認した上で本人が明示登録（実機未確認）。

```powershell
codex mcp add stream-helper-m1a-synthetic -- "$Python" -I -m stream_helper_mcp --fixture sdvx-ex-play
codex mcp list
```

Desktop ローカルスレッドで同じPython command/argsが登録可能かテキストで確認。実際のUI・音声利用可否は本人の次段階試験。cloudにローカルstdioが共有されると仮定しない。利用不可でもInspector/SDK試験と分離。

解除はテスト名だけを codex mcp remove stream-helper-m1a-synthetic で削除し、プロセス終了確認後に専用checkout/venvのみ本人判断で削除する。既存設定を変更しない。実MCP/OBS/ゲーム・Projectへの操作はしない。
