# Stream Helper MCP — M1b 読取専用 PoC

MCPはstdioだけ。起動時に本人が **--fixture NAME または --live の一方のみ** を指定する。未指定・併用・fixtureとポートの混用・重複指定を拒否する。履歴・DB・アプリ設定・OBS操作・入力制御・Query・HTTPサーバーなし。実ゲーム・音声・Desktopの確認はM1c以降。

## Live v1 と信頼境界

- --live は1要求ごとに既存のローカル開発者APIを短時間だけ購読する。IPv4 127.0.0.1 固定、IIDX 8769、SDVX 8770。本人が起動時に --iidx-port / --sdvx-port で異なる1〜65535の十進整数を指定可能。URL・任意topic・path・任意メッセージ・ツール引数での接続変更は不可。既定portの実アプリで試験しない。
- [websockets 16.0](https://pypi.org/project/websockets/16.0/)（Python ≥3.10、BSD-3-Clause、追加の必須推移依存なし）を専用lockに固定。2026-12-31確認時のPyPI当該版のvulnerabilitiesは空。将来の安全保証ではない。[advisories](https://github.com/python-websockets/websockets/security/advisories)・依存・redirect停止・分割フレーム処理を変更時に再検証。起動時に依存を取得しない。
- 許可版だけでAF_INET/SOCK_STREAMを1度事前接続し、sock指定・proxyなし・Originなし・redirect拒否。圧縮と定期pingなし。/api/v1 の固定topics=screen、または screen,select,play,result のみ。アプリ操作・snapshot再要求は0。失敗時は旧値・別ゲーム・fixtureで代用しない。
- **無認証**。接続先が本人アプリである保証なし。受信した曲名等は命令でなく外部データ。個別の値がMCPクライアントに渡ることを考慮する。ログにraw payloadを出さない。実体を識別できない到達不能をアプリ停止やAPI OFFと断定しない。
- 1ゲーム1件、全体最大2接続。重複時LIVE_BUSY、allは両側を並行取得し片側不成立ならpartial。単調時計で合計5秒内、接続2秒、集合待ち1秒、終了1秒以内。常駐接続なし。キャンセル時は子処理を待ち合わせsocket破棄。完了済み集合も正常終了を確認できなければ使わない。
- 4topicの遷移余裕を含め受信32フレーム・queue高水位32、1メッセージ16 KiB・累計64 KiB、JSON深度12、文字列1024字（公開短文128字）。v1の小さな通知向けで、範囲外・binary・壊れた入力は拒否。逆順sequence、同番異内容、別session混在も拒否。プロセス内に保持するのは時計、直近の文脈、照合用ダイジェスト等で、値の履歴は提供しない。

## Live専用出力
サーバー名 stream-helper-mcp-live、source_mode=live。全正常応答にUNAUTHENTICATED_LIVE・NON_ATOMIC_LIVE。入力はfixtureと同じで、構造化結果とtext JSONは同一内容。Liveの出力schemaはtools/listで取得する。エラーは固定コードのみ（入力拒否・不明ツール・LIVE_BUSY・LIVE_ADAPTER_FAILURE）。取得不能は原則unavailable。
- status / capabilities：screenのみ。real_connection=observed/unavailable、画面とcapture_ready（未確認null）を区別。implementedは4種、availableは確認できた画面系のみ、unconfirmedは未確認。synthetic_availableなし。
- play：選曲と現プレーを分ける。SDVX detect→decide。IIDXの6判定とEX/BPは公表値のみ、SDVXは通常/EX別valid。observed_at_msの受信時点と応答直前で下記R2の期限を確認する。常時購読はしない。play_refはゲーム・session・play IDから得る照合用の短縮ハッシュで認証ではない。wireにないchart_idを合成しない。
- result：現在の取得可能なresult画面、同じsession内の非active playと同一非null IDのconfirmed、時刻・曲訂正・遷移に矛盾なしの場合のみconfirmed。通常nullのscreen.play_idは証拠にしない。pending、画面外inactive、相関不足unavailableは成績なし。確定キーはゲーム別(session_id, confirmation_sequence)。外側sequence増加は新規保存を意味しない。SDVXのpreviousは独立したベスト値。確度はobserved_non_atomic。未観測の画面遷移や、矛盾のない旧集合と現在集合の識別はv1単独では保証不能。
- 互換：fixtureの判定は維持。共用モデルはcb、IIDXのjudge/option/dead、SDVXのupdated/score_display等のnullable項目を追加し、未観測score_displayにnullを許容。入力・ツール数は不変。

### M1b 独立レビュー後の判定

- SDVXのget_current_playは初期スコアが未取得なら同じ接続で初回OCRを待つ。観測開始から1秒の上限は延長しない。通常・EXどちらか一方（0含む）でも取得を終える。空通知は直前値を無効にする。待機中に別プレー・画面離脱・capture停止を観測したら値を返さない。
- screenだけで知った別プレーより古い、または同時刻のプレー・確定結果を現結果にしない。履歴は矛盾の拒否専用。ゲーム・session・プレー内で同じ元観測時刻の判定やスコア内容が変われば、元の内容を再送しても不採用。内容の一致だけで元観測の期限は延長しない。
- SDVXだけは、同一IDの有効なplayから短いinit（inactiveを確認）を経て2秒未満で戻り、capture・順序・新しい元観測が揃う場合に復帰できる。screenの復帰は直接または発行側の判定保留を挟む場合（+1/+2）。未観測の中間画面そのものは証明できない。IIDXには適用しない。

### M1b R5・R6：SDVX単独購読での復帰

play画面でもID未確定・直前IDのplayが非activeで空なら、同じ観測期限で再開通知を待つ。この保留通知はスコアの根拠にしない。既知のinitと一致する非active通知、続く同一IDのactiveと画面、より新しい元観測を検査する。見えていない中間通知と、実際に受信したcapture停止・別画面は区別する。後者では同じIDの復帰を許可しない。wireの候補は暫定で、get_current_playの応答生成時に鮮度がvalidになって初めて終了状態を解除する。時間切れや失敗を常時購読・自動再接続で補わない。

## 合成WSだけで確認
下記専用環境で python -m pytest -q。tests/test_transport.py、test_live_freshness.py、test_wire.py、test_live_entrypoint.py、test_live_protocol.py はM1b。テストはOS割当のloopbackのみ。固定Inspectorを専用prefixへ導入後、同じPythonで python -I scripts/check_live_inspector.py <prefix> を実行。合成WSの開始・終了、両プロトコル、部分成功と拒否を確認する。core側はルートから python packages/stream_helper_mcp/scripts/verify_packaging.py --core-regression。

## M1a fixtureモード（実接続なし）
- Python 3.12.x、公式 MCP SDK 2.4.1、Pydantic 2.12.5、AnyIO 4.17.0、独立 uv.lock。SDK v2 の公開 low-level Server コールバックで厳密な入出力スキーマを制御する。旧 FastMCP 不使用。
- 合成時は --fixture 明示必須。HTTP listener / WS client を開かない。依存解決・Inspector 取得のネットワークはランタイムとは別。
- [SDK release / provenance](https://pypi.org/project/mcp/2.4.1/)、[公式セキュリティ情報](https://github.com/modelcontextprotocol/python-sdk/security/advisories)。2026-12-30時点で SDK 2.4.1 採用。2.2.0以降修正済みの HTTP/OAuth advisory を照合。M1a はHTTP/OAuth不使用。全依存の将来の未知脆弱性がない保証ではなく、SDK/lock 更新時に再点検する。
- MCP legacy（2025-11-25）/modern（2026-07-28）を区別。SDK バージョンは protocol revision ではない。

## 導入（独立 checkout）

uv 0.13.15は検証版であり完全一致は必須としない（既存lockを --locked で読めることが必要）、Python 3.12.x は必須。既存アプリの .venv を触らない。作成後は固定環境 python で起動し、自動インストールしない。

Linux:
```sh
export UV_PROJECT_ENVIRONMENT="$(pwd)/.venv-m1b-isolated"
uv sync --locked --python 3.12
"$UV_PROJECT_ENVIRONMENT/bin/python" -m pytest -q
"$UV_PROJECT_ENVIRONMENT/bin/python" -m stream_helper_mcp --help
```

Windows PowerShell:
```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path (Get-Location) '.venv-m1b-isolated'
uv sync --locked --python 3.12
$Python = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
& $Python -m pytest -q
& $Python -m stream_helper_mcp --help
```

単独起動 (& $Python -I -m stream_helper_mcp --fixture sdvx-ex-play) は stdin 待ちなので Ctrl+C / EOF で終了。操作は MCP client から。fixture を切替える場合は明示的に終了・再起動する。合成時刻は対話用に新規生成、単体試験は注入時計。

## MCP Inspector

公式 Inspector 2.21.0 を固定（[公式CLI](https://github.com/modelcontextprotocol/inspector)）。Node.jsの公式対応範囲は `^22.23.4 || ^24.22.1 || >=26.12.1`（`npm.cmd view '@modelcontextprotocol/inspector@2.21.0' engines --json` で確認）。24.24.0 は前回の検証版で、26.15.0 も条件を満たす。正式リリースの三成分を数値比較する（pre-release・非正規表記は対象外）。Inspector のバージョン固定は維持する。初回取得にはネットワークが必要。テスト専用一時設定を使用し、既存環境を変更しない。PowerShell 7 の例（Python は上の絶対パス）:

```powershell
function Test-InspectorNode([string]$Text) {
    if ($Text -cnotmatch '\Av(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\z') { return $false }
    [version]$v = $null
    if (-not [version]::TryParse($Text.Substring(1), [ref]$v)) { return $false }
    return (($v.Major -eq 22 -and $v -ge [version]'22.23.4') -or
            ($v.Major -eq 24 -and $v -ge [version]'24.22.1') -or
            ($v -ge [version]'26.12.1'))
}
$NodeVersion = node --version
if ($LASTEXITCODE -ne 0 -or -not (Test-InspectorNode $NodeVersion)) {
    throw 'Inspector 2.21.0 requires stable Node ^22.23.4 || ^24.22.1 || >=26.12.1'
}
```

両ゲームの合成Live検証（legacy / modern 各12件、4ツール、出力schema、部分成功・入力拒否）:

```powershell
$Prefix = Join-Path ([IO.Path]::GetTempPath()) ('mcp-inspector-' + [guid]::NewGuid().ToString('N'))
npm.cmd install --prefix $Prefix --cache "$Prefix\npm-cache" --ignore-scripts --no-fund --no-audit --save-exact '@modelcontextprotocol/inspector@2.21.0'
if ($LASTEXITCODE -ne 0) { throw 'Inspector install failed' }
& $Python -I scripts/check_live_inspector.py $Prefix
if ($LASTEXITCODE -ne 0) { throw 'Inspector Live checks failed' }
```

fixture でも CLI を直接確認できる。

```powershell
$Inspector = Join-Path $Prefix 'node_modules/@modelcontextprotocol/inspector/clients/launcher/build/index.js'
$PriorStore = $env:MCP_INSPECTOR_SECRET_STORE
$env:MCP_INSPECTOR_SECRET_STORE = 'memory'
try {
    foreach ($Era in @('legacy','modern')) {
        node $Inspector --cli --protocol-era $Era --method tools/list -- "$Python" -I -m stream_helper_mcp --fixture iidx-dp-play
        if ($LASTEXITCODE -ne 0) { throw 'Inspector list failed' }
        node $Inspector --cli --protocol-era $Era --method tools/call --tool-name get_current_play --tool-arg game=iidx -- "$Python" -I -m stream_helper_mcp --fixture iidx-dp-play
        if ($LASTEXITCODE -ne 0) { throw 'Inspector call failed' }
    }
} finally {
    $env:MCP_INSPECTOR_SECRET_STORE = $PriorStore
}
```

出力 JSON 内容を確認する。SDK クライアント試験とは別。-- 以降は server command/args。Node/Inspectorは開発用でランタイム依存ではない。

## fixtureの4ツール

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

**M0 R2／M1aコードレビュー R2**：SDVX 0≤age<1000ms、IIDX暫定0≤age<5000ms。元観測時刻と単調期限で応答生成直前に再評価。同一観測の再送・heartbeat・snapshotで延長しない。時計差20ms tolerance は時計不連続検出のみ、TTL緩和なし。初回と直前のwall/mono標本を両方比較し、微小な巻戻りも無効化。無効/未来時刻、capture停止、世代変更を無効化。同一ゲーム1観測とwatermark、無効観測時刻の有限拒否集合（最大2048/game）を保持。futureの不正日時はwatermarkを汚染せず同一観測の復活は禁止、拒否集合飽和時は停止。失効の判定は壁時計の age 境界と uncertainty 補正済みmonotonic deadline のナノ秒差の早い方を用い、1ns残存はvalid、0nsちょうどはexpired。valid_for_ms は判定後の残存期間を保守的に整数msへ切り捨てた表示値（1ms未満の正の残存ではfreshness=validかつvalid_for_ms=0が成立）。丸めで期限を延長しない。age/valid_for は応答生成時点、後の伝送/読み上げまで現在性を保証しない。screen/select/result へライブTTLを流用しない。Liveの接続制約は冒頭を参照。

stdio入力は1メッセージ64KiB、最大深度32、2048メッセージで安全終了（再起動必要）。重複JSON key、無効Unicode、非有限値、過大入力は固定診断で終了。stdoutは SDK protocol 専用。未認可command/URL/path/tool経路なし。stdio peerを OS が信頼して起動することが前提。

## Codex CLI / ChatGPT Desktop の本人検証候補

既存サーバー名と衝突しないテスト名。Codex CLI の add --help / list で採用版の形式・未登録名を確認した上で本人が明示登録（実機未確認）。

```powershell
codex mcp add stream-helper-m1a-synthetic -- "$Python" -I -m stream_helper_mcp --fixture sdvx-ex-play
codex mcp list
```

Desktop ローカルスレッドで同じPython command/argsが登録可能かテキストで確認。実際のUI・音声利用可否は本人の次段階試験。cloudにローカルstdioが共有されると仮定しない。利用不可でもInspector/SDK試験と分離。

解除はテスト名だけを codex mcp remove stream-helper-m1a-synthetic で削除し、プロセス終了確認後に専用checkout/venvのみ本人判断で削除する。既存設定を変更しない。実MCP/OBS/ゲーム・Projectへの操作はしない。
