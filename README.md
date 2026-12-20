# stream_helper_core

配信向けアプリ開発のための共通Pythonライブラリ。配布名は `stream-helper-core`、import名は `stream_helper_core`。Python 3.11以上に対応し、追加機能を選ばない場合は実行時の外部依存がありません。

| モジュール | 追加依存 | 各アプリに残すもの |
| --- | --- | --- |
| `loopback_http` | なし | 公開ファイル、ポート、サーバーとURLの管理 |
| `http_response` | なし | ルーティング、公開するファイルの選択、認証、LAN待ち受け |
| `network_info` | なし | 使用するNICの選択・保存、URLの組み立て、公開範囲 |
| `logging_utils` | なし | ファイル名・親ディレクトリ、書式、ログレベル、コンソールと伝播 |
| `websocket` | `[websocket]` | JSONの形式、初回同期、受信メッセージの意味、待ち受け設定 |
| `obs` | `[obs]` | 選ぶシーンやソース、再接続のタイミング、UI |
| `image_draw` | `[image]` | 配置・色・表示内容・画像合成と保存 |
| `voice_audio` | `[audio]` | 再生、デバイスIDの保存、音量、停止とタイムアウト |
| `qt` | `[qt]` | ワーカーの処理、GUIへの反映、停止順序 |
| `github_update` | `[updates]` | 確認UI、展開・exeの差し替え・再起動 |
| `spout` | `[spout]` | 送信元の選択、リサイズ、描画・認識、UI |

このリポジトリのチェックアウトからは、必要な機能だけ選んでインストールできます。

```sh
python -m pip install .
python -m pip install '.[websocket,obs]'
python -m pip install '.[qt,updates]'
python -m pip install '.[audio]'
python -m pip install '.[image]'
# Windows x64でSpoutを使用する場合
python -m pip install '.[spout]'
```

アプリへの組み込み時は動作確認したGitコミットを固定します。

## ローカルHTTP

`LoopbackHTTPServer(port, handler)` は `127.0.0.1` にだけバインドするスレッド型HTTPサーバー。`NoCacheStaticRequestHandler` はファイルに `Cache-Control: no-cache` を付け、通常アクセスをログ出力しない静的ファイルハンドラーです。配信するファイルの制限と起動・停止は利用側で行います。

```python
from stream_helper_core.loopback_http import LoopbackHTTPServer, NoCacheStaticRequestHandler
```

## HTTP応答ヘルパー

`HTTPResponseHandler` は標準ライブラリの `BaseHTTPRequestHandler` を継承した応答専用のクラスです。サーバーの起動・停止、待ち受けアドレス、ルーティング、公開範囲・DBロックは各アプリで管理してください。既存の `LoopbackHTTPServer` は引き続きループバック専用です。

```python
from http import HTTPStatus
from pathlib import Path

from stream_helper_core.http_response import HTTPResponseHandler


class Handler(HTTPResponseHandler):
    def do_GET(self):
        if self.path == "/":
            self.send_file(Path("template") / "mobile_score_viewer.html")
        elif self.path == "/api/status":
            self.send_json({"ready": True})
        else:
            self.send_json_error(HTTPStatus.NOT_FOUND, "not found")
```

- JSONはUTF-8・`no-store`、ファイルは既定で `no-cache` です。別の方針が必要な場合だけ `send_file(path, cache_control=...)` で指定します。
- リクエストのパスをそのまま `send_file` に渡さず、アプリが許可したパスを渡してください。欠損ファイル・ディレクトリはJSONの404です。バイト列を送る場合は `send_body` を使えます。
- 切断済みクライアントへのエラー応答には `try_send_json_error` が使えます。接続の切断・中断・リセットだけを処理し、その他の例外は呼び出し側に返します。

応答処理は[打鍵カウンタの実装](https://github.com/dj-kata/inf_daken_counter_obsw/blob/52423a3b7b0162f33561bff9be551ae8cac0f543/src/mobile_http_server.py)（Apache-2.0）から移植しました。[移植元表記](src/stream_helper_core/_licenses/HTTPResponse-NOTICE.txt)

## ローカルIPv4アドレス

`stream_helper_core.network_info.get_local_ipv4_interfaces()` は候補の `name` と `address` を返します。Windowsでは `ipconfig` の見出しを名前に使い、取得できない場合はアドレスを名前に使います。アドレスだけなら `get_local_ipv4_addresses()` を使えます。Windows以外のフォールバックはホスト名解決とルーティングに基づく候補の取得で、実NICをすべて列挙するものではありません。列挙は同期処理で、設定画面など必要なときだけ呼んでください。待ち受けアドレスは変更しません。

[打鍵カウンタの実装](https://github.com/dj-kata/inf_daken_counter_obsw/blob/0d2b3bf6ebaeef2c331b44516f16b2944ae15b5d/src/network_info.py)（Apache-2.0）からIPv4列挙処理を移植しています。

### GUIから非同期で列挙する

`IPv4Discovery` は同じスレッド（例: GUIスレッド）のタイマーからポーリングします。既定では有効時に検索開始から5秒間隔、同時実行は1件だけです。実行中は直近の結果を返し、検索失敗や検索済み候補なしでは空のタプルを返します。内容に変化がない間は同じ不変タプルを再利用するので、利用側はURLなどの再計算を省けます。

```python
from stream_helper_core.network_info import IPv4Discovery

discovery = IPv4Discovery()
# タイマーで呼び出す。設定変更があった回だけ refresh=True にする。
interfaces = discovery.poll(enabled=viewer_enabled, refresh=viewer_settings_changed)
# NICの選択・表示はアプリ側で行う。ウィンドウを閉じるとき:
discovery.close()
```

無効化や `refresh=True` はキャッシュを消し、先に開始した列挙結果を破棄します。古い列挙と新しい列挙を重ねず、次のポーリングで再開します。`close()` はOSの同期列挙をキャンセルせず、完了も待ちません。ワーカーからGUIへのコールバックはありません。独自の列挙関数を渡す場合、ワーカーから安全に呼べる関数にしてください。既定の同期列挙APIはそのまま使えます。

## 音声出力と WAV

`[audio]` をインストールすると、Qt の音声出力一覧と PCM WAV の処理を利用できます。
空のデバイスIDは既定出力を選び、指定IDが見つからなければ例外を返します。
WAV は 8・16・32 bit PCM を扱い、パンは -100〜100 の範囲で、中央以外ではモノラルをステレオにします。
再生の開始・監視や出力デバイスの抜き差しへの対応はアプリ側の責務です。

```python
from pathlib import Path

from stream_helper_core.voice_audio import (
    apply_pan, audio_output_devices, resolve_audio_device, wav_pcm,
)

outputs = audio_output_devices()  # [(デバイスIDのhex文字列, 説明), ...]
device = resolve_audio_device("")  # 既定出力
pcm, audio_format = wav_pcm(Path("voice.wav").read_bytes())
pcm, audio_format = apply_pan(pcm, audio_format, -25)
# device, pcm, audio_format をアプリ側の再生処理に渡す
```

比較計測: `python benchmarks/voice_audio.py /path/to/inf_daken_counter_obsw/src/voice_audio.py`。
旧版と同じ入力でPCM・形式の一致を確認し、0.15秒と30秒のWAVについて変換時間を交互に測ります。再生時間は計測しません。

## Pillowの描画補助

`[image]` を選ぶと、`load_font`、`truncate_text`、`draw_rounded_rectangle`、`draw_text_with_glow` をPillowと使えます。フォントは描画ループの外で読み込み、同じフォントを再利用します。描画は渡された `ImageDraw` を直接使い、画像のコピー・形式変換・保存は行いません。

```python
from PIL import ImageDraw
from stream_helper_core.image_draw import (
    draw_rounded_rectangle, draw_text_with_glow, load_font, truncate_text,
)

font = load_font(size=28, bold=True)  # 初期化時に一度だけ
draw = ImageDraw.Draw(image)
draw_rounded_rectangle(draw, (20, 20, 300, 90), fill=(0, 0, 0, 180))
title = truncate_text(draw, "曲名", font, max_width=260)
draw_text_with_glow(draw, (30, 35), title, font)
```

フォントの探索順はメイリオ・游ゴシック・MSゴシック、全候補が使えなければPillow標準フォントです。旧版同様、極端に狭い幅でも省略結果は `...` です。[移植元表記](src/stream_helper_core/_licenses/ImageDraw-NOTICE.txt)

### 打鍵カウンタへの試験導入の比較

同じPython・Pillow環境で、旧版の実装と、4関数だけを差し替えた一時候補を比較できます。打鍵カウンタの使い捨てチェックアウトを移植直前の `519a41a36289b23f05fbd18375ecddb09b99d6ea` に合わせ、そちらの開発用環境で元の依存を準備してください。候補はこのcoreチェックアウトの `image_draw.py` から比較用にだけ読み込むため、打鍵カウンタ側の依存固定・インストール内容・環境変数を変更する必要はありません。候補のcoreチェックアウトからPowerShellで実行します。

```powershell
& '..\infdc-baseline\.codex-venv\Scripts\python.exe' '.\benchmarks\compare_result_stats.py' --app '..\infdc-baseline'
```

OS・Python・Pillow、比較元と候補の出所、選んだフォント、24条件の画素一致、SP/DP別の描画のみ／PNG保存込みの中央値・p95を出力します。中央値とp95は版ごとに全組の個別サンプルをまとめて集計し（p95は昇順の95%順位を切り上げ）、版ごとのサンプル数と、組の中央値で候補が遅かった組数も表示します。画素差かフォント差があれば失敗します。Windowsでは `--font` を指定せず実機フォントを使い、Linuxでフォントを揃える場合は `--font` でTTF/TTCを渡せます。PNGは一時ディレクトリだけに保存し、OCR・API・利用者データは使用しません。

## WebSocket

ブラウザ向けの配信例。HTMLを開くURLのオリジンを許可し、接続直後の状態や更新データはアプリで決めます。

```python
from stream_helper_core.websocket import WebSocketServer

async def send_initial(peer):
    await peer.send_json({"type": "count", "data": get_count()})

async def serve_count_updates(updates):
    async with WebSocketServer(
        8765, origins=["http://127.0.0.1:8766"], on_connect=send_initial,
    ) as server:
        async for count in updates:
            await server.broadcast_json({"type": "count", "data": count})
```

ブラウザは `ws://127.0.0.1:8765` に接続します。アプリからメッセージを受ける場合は `on_message(peer, message)` を指定できます。既定ではIPv4ループバックにバインドし、Originヘッダーのないクライアントだけを許可します。OBSのローカルファイルなど、Originが文字列 `null` になるときは必要に応じて明示的に許可します。`host="0.0.0.0"` はLAN公開を明示する場合だけ指定し、アクセス制限・認証はアプリや配備側で行ってください。Originの許可リストは認証ではありません。

アプリ側で所有する同じasyncioループ上で起動・停止・配信します。Qtなどの別スレッドから送る場合は `asyncio.run_coroutine_threadsafe(server.broadcast_json(data), loop)` でそのループに渡します。

### 最新状態を購読する場合

`broadcast` と `broadcast_json` は `on_connect` 完了後の接続への実送信成功件数を返します。初回状態や再送を含めて順序を管理する場合は、同じ状態を以下の経路に統一します。

```python
import json
from stream_helper_core.state_publisher import StatePublisher
from stream_helper_core.websocket import WebSocketServer

async def run(stop_event):
    pub = StatePublisher(
        ["meter", "phase"], limit=16, timeout=2, close_code=1013,
        encode=lambda k, v: json.dumps({"key": k, "value": v}, allow_nan=False),
    )

    async def subscribe(peer):
        if peer.path != "/panel?view=small":
            await peer.close(1008, "unknown view")
            return
        pub.attach(peer, ["meter"])  # 許可したキーだけ登録

    async def receive(peer, message):
        if message == "refresh":
            pub.replay(peer)

    try:
        pub.publish("meter", {})
        async with WebSocketServer(
            8765, on_connect=subscribe, on_message=receive, on_disconnect=pub.detach,
            origins=["http://127.0.0.1:8766"],
        ):
            pub.publish("phase", 1, ordered=True, group="starting")
            await stop_event.wait()
    finally:
        await pub.aclose()
```

- サーバーのループ上で生成・購読・再送・解除します。`peer.path` はクエリを含みます。認証は登録前に完了させてください。`on_disconnect` は拒否・初期化失敗時も呼ばれ、`await pub.detach(peer)` は繰り返せます。サーバーは再起動可能です。`aclose()` 後は新しい配信器を作ります。
- `publish` だけは別スレッドからも呼べます。発行元で1回エンコードし、既定では値のみをJSONにします。独自関数はスレッド安全にし、文字列かbytesを返してください。失敗時は呼び出し元に例外が返り、前の値を保持します。未発行キーは送信せず、空辞書・Noneも値として扱います。
- 同一キーは単一の発行元を推奨します。複数スレッドの呼び出しが重なると、エンコード後にロックを取得してキューに入れた順に受け付けます。生成順・呼び出し開始順は保証しません。古い値の変換が遅いと、新しい値の送信後に古い値を受け付け、次の初回同期でも古い値を送ることがあります。生成順が必要な通常状態はアプリ側でキーごとに発行を直列化し、生成元の世代と更新番号を確認して古い値を発行前に除外してください。
- 通常は発行側と接続側でキーごとに未送信の最新1件を保持し、最初の投入順に送ります。`ordered=True` はFIFOで、同じキーの未送信の通常値を置き換えます。連続する同一キー・同一 `group` の遷移だけを統合し、省略時は統合しません。初回と再送は選択キーの最新値です。
- 戻り値の `True` は受付成功を示します。送信完了は保証せず、未送信の通常値は置換され得ます。発行側のFIFOが `limit` を超えると待機分を今回分も含め最新値にまとめ、履歴欠落を `False` で知らせます。終了後も `False`（受付なし）です。接続側のFIFO超過・送信例外・1通の送信期限超過では、その接続のみ購読解除して切断を試みます。終了時は未送信分を破棄します。

### 状態配信の移植時に確認するコスト

`publish` は待機中の値を集約する**前**に発行スレッドで毎回エンコードします。接続がない場合や対象キーの購読者がいない場合も同じです。購読者が増えても変換は発行1回につき1回です。これにより、発行後の辞書の変更が送信内容に混入せず、変換例外を発行元で処理できます。

リポジトリ直下で `PYTHONPATH=src python benchmarks/state_publish.py` を実行すると、約121 KBの合成JSONで発行コストを比較できます。10回の予熱を除き、同じキーに連続発行する間はイベントループを進めません。下表はLinux・CPython 3.12での1回あたりの所要時間（p95、ms）の一例です。ネットワーク送信・描画は含みません。

| 発行回数 | 接続なし | 別キーのみ1接続 | 対象キー3接続 | 最終値 |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 0.4553 | 0.3944 | 0.3837 | 99 |
| 1,000 | 0.4056 | 0.3794 | 0.3534 | 999 |
| 10,000 | 0.3408 | 0.3641 | 0.3858 | 9999 |

全条件でループの処理予約と発行側の待機は各1件、変換回数は発行回数と同じでした。ループ再開後、対象キーの購読者だけに最終値を各1回送信しました。

移植前に実データと発行頻度で計測し、発行元の処理時間の予算を超える場合に限り、不変スナップショットの所有権を明示的に渡す別経路を検討してください。遅延変換する場合も、初回・再要求・ライブで変換結果を共有し、ロック外で変換して失敗時は直前の正常値を保持する必要があります。

## OBS WebSocket v5

```python
from stream_helper_core.obs import OBSClient

with OBSClient(host="127.0.0.1", port=4455, password=obs_password) as obs:
    scenes = obs.list_scenes()
    obs.set_scene("Game")
    item_id = obs.get_scene_item_id("Game", "Counter")
    obs.set_scene_item_enabled("Game", item_id, True)
    obs.set_text("Count label", "1234")
```

同期APIです。バックグラウンド監視はアプリ側で行い、疎通確認には `get_version()`、明示的な再接続には `reconnect()` を使います。切断されたリクエストを自動再送しないため、シーン変更などが予期せず繰り返されません。未対応コマンドには `request("GetVersion")` のようにOBS v5のリクエスト名を指定できます。

## Spout

Windows x64、CPython 3.11～3.13、SpoutGL 0.1.1とPySide6を対象とします。追加のDLLはこのリポジトリに含めません。`QGuiApplication` または `QApplication` の起動後、GUIスレッドで次のように使います。

```python
from stream_helper_core.spout import SpoutReceiver

receiver = SpoutReceiver("Spout_OBS_Filter")
receiver.start()
# GUIのタイマーなどから取得。受信前なら None。
frame = receiver.latest_frame
status = receiver.status
# 終了時に同じGUIスレッドから呼ぶ。Falseなら未停止なので再度呼ぶ。
receiver.stop()
```

フレームは送信元サイズのRGB（読み取り専用の `height × width × 3` のNumPy配列）。向き・サイズの補正はアプリ側です。オプションの `on_frame` は受信スレッドで呼ばれます。そこでGUIを操作せず、QtシグナルなどでGUIスレッドへ渡してください。依存・プラットフォームを先に確認するには `SpoutReceiver.check_dependencies()` を使います。

同じサイズで新着がない間は画像を保持します。再確保・無効寸法・切断では次の有効画像まで `latest_frame` は `None` です。停止要求後に読み戻しが終わった画像は破棄します。通知開始済みの場合は完了を待ち、`stop()` が `False` ならGUI側から再度停止を確認してから再開してください。通知例外は連続時に5秒間隔で記録し、受信を継続します。

Spoutのネイティブ入出力手順の一部は [SDVX Helper](https://github.com/dj-kata/sdvx_helper/blob/main/src/spout_capture.py) と [打鍵カウンタ](https://github.com/dj-kata/inf_daken_counter_obsw/blob/main/src/spout_capture.py)（Apache-2.0）を基にしています。[ライセンス](src/stream_helper_core/_licenses/Apache-2.0.txt)

### 世代付きの受信と読み戻し周期

```python
def consume(sample):
    print(sample.generation, sample.sequence, sample.completed_ns, sample.fallback)

receiver = SpoutReceiver("source", on_sample=consume, read_interval=1 / 20)
receiver.read_interval = 0  # 解析中は読み戻しの制限を解除
sample = receiver.latest_sample  # プロパティ。未受信・失効時は None
```

`on_sample` と `on_frame` は択一です。受信スレッドで読み戻しごとに通知し、再開・再確保で世代が変わります。連番は世代内の読み戻し順で、送信元の全画像の取得は保証しません。`completed_ns` は変換完了時の `perf_counter_ns()`、`rgb` は従来の `latest_frame` と同じ画像です。

`read_interval` は有限の非負秒（既定0）。受信と寸法確認を終えた後に、前回成功した読み戻しの開始からの経過時間で判定します。変換時間も間隔に含めます。制限中も監視を続け、受信成功時の新着だけを保留し、期限以降に1回読みます。途中の受信失敗では保留を消しません。新着フラグなしでも100 ms以上かつ指定間隔以上で読みます（`fallback=True`）。世代変更時には待ちを解除します。

既定のNumPy変換を置き換えるには、アプリで `import cv2` し、コンストラクターに `rgb_converter=lambda rgba: cv2.cvtColor(rgba, cv2.COLOR_RGBA2RGB)` を渡します。入力RGBAは再利用されるため変更・保持禁止です。向きと寸法を維持したRGB uint8を返してください。ビューと非連続配列はコピーし、独立した所有配列はそのまま読み取り専用にします。返却した所有配列の再利用・後からの書き換えは禁止です。変換例外や不正な型・形状は受信エラーとして状態に記録し、再接続します。

## Qtとワーカーの受け渡し

`QtRelay` はGUIスレッドで作り、他のスレッドから `post(value)` を呼びます。受信側の
`received` は所有するQtスレッドで発行されます。打鍵のように取りこぼせないイベントは既定のFIFO、
プレビューだけなら `latest=True` で未処理のフレームを最新の1枚に置き換えます。
データはコピーされないため、投稿後に変更されない値を渡してください。
親ウィジェットを破棄する前に `close()` を呼べば、遅れて届いたワーカー結果は無視されます。

```python
from stream_helper_core.qt import QtRelay, QtShutdownPoll

relay = QtRelay(parent=window, latest=True)
relay.received.connect(window.draw_preview)
# worker側: relay.post(frame)

poll = QtShutdownPoll(lambda: not worker.is_alive(), parent=window)
poll.finished.connect(window.finish_close)
# GUI側: relay.close(); stop_event.set(); poll.start()
```

停止要求と解放の順番はアプリが決めます。`QtShutdownPoll` のチェックにブロッキングな
`join()` を入れず、完了状態のみを見ます。チェックの例外は `failed` で通知され、ポーリングは止まります。
SpoutのQtサーフェスやOpenGLコンテキストの所有スレッドは変えません。

## GitHubリリースからの更新準備

```python
from pathlib import Path
from stream_helper_core.github_update import GitHubReleases, download_verified_asset

github = GitHubReleases("owner", "game-tool")
release = github.latest(include_prereleases=False)
update = github.inspect(release, current_version="1.2.0", asset_name="game-tool.zip")
if update.asset:
    # 確認ダイアログで了承を得たあと、アプリが用意した一時ディレクトリへ保存。
    asset = update.asset
    download_verified_asset(asset.url, Path("staging/game-tool.zip"), asset.digest)
```

新しいリリースに配布物がまだ揃っていなくても、ノートを表示できます。
ダウンロードは同じディレクトリの部分ファイルに書き、GitHubのSHA-256と一致するときだけ
保存先に移します。エラー時に既存ファイルを上書きしません。展開・差し替え・再起動の判断と
失敗時の画面表示はアプリ側です。SHA-256比較は配布元の情報との照合で、独立した署名検証ではありません。

## ローテーションログ

設定時に `attach_rotating_file_handler` を呼ぶと、同じ解決済みパスのファイルを同一プロセス内で共有します。ハンドラーを使う全呼び出しで、ローテーション設定と同じフォーマッターインスタンスを指定してください。異なる設定がすでに登録されている場合は `ValueError` になります。ロガー取得関数から繰り返し設定する場合は、アプリのモジュール定数としてフォーマッターを1つ作って共用します。親ディレクトリはアプリが作成します。

```python
import logging
from pathlib import Path

from stream_helper_core.logging_utils import attach_rotating_file_handler

path = Path("log/example.log")
path.parent.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger("example")
logger.setLevel(logging.INFO)
logger.propagate = False
handler = attach_rotating_file_handler(
    logger, path, max_bytes=2 * 1024 * 1024, backup_count=3,
    formatter=logging.Formatter("%(levelname)s %(message)s"),
)
logger.info("started")
# 本ファイルへの出力を全て終了した後（通常のプロセス終了時はlogging.shutdownが実行）:
handler.close()
```

`close()` はこの関数で登録した全ロガーからハンドラーを取り外します。同じ呼び出しを複数回しても重複登録されず、close後は再作成できます。共有はこのAPI経由で行い、同じパスを外部ハンドラーや別プロセスから同時に開く運用は対象外です。読み込みだけでログやディレクトリを作成しません。

## テスト

```sh
python -m pip install '.[websocket,obs,qt,updates]'
python -m unittest discover -s tests -v
```

HTTPとWebSocketはlocalhostで通信します。OBS操作とSpoutの受信制御はテスト用バックエンドでも検証します。Windows/OBSの実機での映像受信やビルドは、これらのテストに含みません。

Qtはヘッドレスのイベントループ、GitHubの更新処理はHTTPの代替応答で検証します。
