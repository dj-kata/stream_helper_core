# stream_helper_core

配信向けアプリ開発のための共通Pythonライブラリ。配布名は `stream-helper-core`、import名は `stream_helper_core`。Python 3.11以上に対応し、追加機能を選ばない場合は実行時の外部依存がありません。

| モジュール | 追加依存 | 各アプリに残すもの |
| --- | --- | --- |
| `loopback_http` | なし | 公開ファイル、ポート、サーバーとURLの管理 |
| `websocket` | `[websocket]` | JSONの形式、初回同期、受信メッセージの意味、待ち受け設定 |
| `obs` | `[obs]` | 選ぶシーンやソース、再接続のタイミング、UI |
| `spout` | `[spout]` | 送信元の選択、リサイズ、描画・認識、UI |

このリポジトリのチェックアウトからは、必要な機能だけ選んでインストールできます。

```sh
python -m pip install .
python -m pip install '.[websocket,obs]'
# Windows x64でSpoutを使用する場合
python -m pip install '.[spout]'
```

アプリへの組み込み時は動作確認したGitコミットを固定します。

## ローカルHTTP

`LoopbackHTTPServer(port, handler)` は `127.0.0.1` にだけバインドするスレッド型HTTPサーバー。`NoCacheStaticRequestHandler` はファイルに `Cache-Control: no-cache` を付け、通常アクセスをログ出力しない静的ファイルハンドラーです。配信するファイルの制限と起動・停止は利用側で行います。

```python
from stream_helper_core.loopback_http import LoopbackHTTPServer, NoCacheStaticRequestHandler
```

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

Spoutのネイティブ入出力手順の一部は [SDVX Helper](https://github.com/dj-kata/sdvx_helper/blob/main/src/spout_capture.py) と [打鍵カウンタ](https://github.com/dj-kata/inf_daken_counter_obsw/blob/main/src/spout_capture.py)（Apache-2.0）を基にしています。[ライセンス](src/stream_helper_core/_licenses/Apache-2.0.txt)

## テスト

```sh
python -m pip install '.[websocket,obs]'
python -m unittest discover -s tests -v
```

HTTPとWebSocketはlocalhostで通信します。OBS操作とSpoutの受信制御はテスト用バックエンドでも検証します。Windows/OBSの実機での映像受信やビルドは、これらのテストに含みません。
