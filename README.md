# stream_helper_core

配信向けアプリ開発のための共通Pythonライブラリ。配布名は `stream-helper-core`、import名は `stream_helper_core`。Python 3.11以上を対象とし、実行時の外部依存はありません。

## 最初の部品: OBSブラウザソース向けのローカルHTTP

打鍵カウンタと `otoge_input_viewer` に共通する、ローカルHTML配信の小さな土台です。

- `LoopbackHTTPServer(port, handler)`: `127.0.0.1` にだけバインドするスレッド型HTTPサーバー。
- `NoCacheStaticRequestHandler`: ファイルレスポンスに `Cache-Control: no-cache` を付け、通常アクセスをログ出力しない静的ファイルハンドラー。

```python
from stream_helper_core.loopback_http import LoopbackHTTPServer, NoCacheStaticRequestHandler
```

配信するディレクトリやファイル、ポート番号の選択、スレッドの開始・停止、エラー表示は各アプリの責務です。LAN公開用サーバーの代替には使いません。

## 共通化の候補

| 候補 | 境界 |
| --- | --- |
| ブラウザソースURL | 打鍵カウンタとotoge_input_viewerで共通するOBS向けの名前・サイズの指定だけ。画面ごとのクエリやレイアウトは各アプリ側。 |
| WebSocket配信 | 打鍵カウンタ・SDVX・シレン・otoge_input_viewerの接続管理やブロードキャスト。JSONの項目、初回同期、認証・待ち受け設定はアプリ側に残す。 |
| ロガーとLAN向けIP | ローテーションの初期化やアドレスの選択を候補にする。シレンのデバッグ設定やSDVXのQtによるNIC取得はそのまま取り込まない。 |
| OBS操作 | oraja_helperも含め、接続・再接続、シーン／ソース操作の重複を確認してから分ける。Qt/Tkの通知とゲーム固有のトリガーはアプリ側。 |
| Spout・オーバーレイ | 受信やウィンドウ制御に重複はあるが、解像度、色変換、描画方針が異なる。Windows／OBSで比較できるまでは保留。 |

利用側ではGitコミットを固定し、確認したリビジョンにだけ更新します。
