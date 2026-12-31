# AGENTS.md

共通ライブラリは [README](README.md)、MCP は [専用の手順](packages/stream_helper_mcp/README.md) を参照する。MCP 固有の制約・検証手順を共通規約で置き換えない。

## 共通開発運用ルール

開始・途中参加・担当交代時に[同梱の入口](docs/development/README.md)、
[Issue・PR運用](docs/development/issue-workflow.md)、
[Project節目判断・更新要求](docs/development/project-updates.md)を明示的に読み、必要な追加規約を参照する。
正本は dj-kata/dev-workflow。適用版と元コミットは[管理情報](docs/development/.dev-workflow.json)で確認し、承認済み固定refと管理hashを照合する。
規約は外部操作の許可を与えない。本人の委任・期待値・認可・操作権限が確認できなければProject自動投稿は保留し、手動代替で開発を続ける。
CodexのローカルAGENTS探索とGitHub連携の明示読取を区別する。リンク先の暗黙読込を仮定しない。
外部最新版を無断適用しない。改善は管理元へ提案し、固有の補足は本ファイルに置く。
Dot等でも同じ入口と参照先を明示的に取得する。新規対象のProject更新は未許可。
固有手順を優先し、矛盾時は該当操作を保留する。規約導入だけでは受付Issueへの自動投稿・Project更新・standing承認・Secret操作・workflow_dispatchを許可しない。AI自己承認は禁止。P16の実運用は対象ごとの本人受入後に限る。
