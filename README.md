# yamaha-rtpro-docs-mcp

ヤマハネットワーク機器（RTX/NVR/vRX ルーター、SWX スイッチ、WLX 無線AP）の資料を、
AI アシスタントから出典URL付きで検索・参照するための MCP サーバーです。

コマンドの書式・初期値・適用モデルの確認、機能の動作の調査、config の読み書き・レビューに使えます。

## できること

- コマンドリファレンス、ルーターの技術資料、IP フィルタの FAQ を横断検索
- コマンド名や config の 1 行（`ip lan1 secure filter in 100` など）から、該当するリファレンスのページを取得
- 機種名からリファレンスを選び、適用モデルに記載があるかを照合

| ツール | 内容 |
|---|---|
| `search_docs(query, model, source, limit)` | 横断検索。題名、URL、該当箇所を返す |
| `get_doc(doc, model, section, part)` | 本文を返す。`doc` は URL、題名、コマンド名、config の 1 行 |
| `clear_cache()` | PC に保存したページをすべて削除する |

## 必要なもの

[uv](https://docs.astral.sh/uv/)。Python と依存パッケージは uv が用意します。

## インストール

### Claude Code

```
/plugin marketplace add akchan/yamaha-rtpro-docs-mcp
/plugin install yamaha-rtpro-docs-mcp
```

以前の `yamaha-network-docs` を使っている場合は、先に `/plugin uninstall yamaha-network-docs` を実行してください。

### その他の MCP クライアント

[PyPI](https://pypi.org/project/yamaha-rtpro-docs-mcp/) のパッケージを stdio サーバーとして登録します。

```json
{
  "mcpServers": {
    "rtpro": {
      "command": "uvx",
      "args": ["--no-config", "--quiet", "yamaha-rtpro-docs-mcp"]
    }
  }
}
```

## 動作

資料は同梱していません。利用者の PC が `www.rtpro.yamaha.co.jp` からページを 1 件ずつ取得し、`~/.cache/yamaha-rtpro-docs-mcp/` に保存します。

- 検索時に取得するのは索引と目次だけです。本文は、AI アシスタントが参照したページだけを取得します。
- 検索対象はコマンド名と題名です。本文は取得済みのページだけが検索対象になります。
- 題名が一致する技術資料や FAQ がないときは、題名の一覧を返し、AI アシスタントが関係する資料を選びます。
- 保存したページの期限は 1 日です。期限が切れたページは、次に使うときに取得し直します。取得できなければ、警告を付けて保存済みのページを表示します。
- 返答には `cache` の行が付きます。`hit` は保存済みのページ、`miss` は今回取得したページ、`stale` は取得に失敗して期限切れのページで代用したことを表します。取得日時も添えます。
- `clear_cache` で、保存したページをすべて削除できます。
- 作業中のフォルダにある `uv.toml` などで依存パッケージの取得元を変えられないよう、uvx は `--no-config` を付けて起動します。取得元を変えるときは、環境変数 `UV_DEFAULT_INDEX` を使います。
- 保存先は環境変数 `YAMAHA_RTPRO_DOCS_CACHE_DIR` で変更できます。

次の資料は未対応です。

- 設定例集（`network.yamaha.com/setting`）
- IP フィルタ以外の FAQ、スイッチと無線AP の技術資料の検索
- PDF だけが公開されている機種（RTX1200、RTX810 など）のコマンドリファレンス

## 開発

```
uv run --isolated pytest
```

### リリース

1. `pyproject.toml`、`.claude-plugin/plugin.json`、`.claude-plugin/marketplace.json` の `version` を同じ値に上げ、`uv lock` を実行して main に push します。
2. `v` を付けた同じ番号のタグを push すると、GitHub Actions がテストとビルドを行い、PyPI に公開します。

```
git tag v0.4.0
git push origin v0.4.0
```

タグと `version` が一致しないときは、公開せずにエラーで終了します。

## アップデート

Claude Code：

```
/plugin marketplace update yamaha-rtpro-docs-mcp
/reload-plugins
```

その他の MCP クライアント：`uvx yamaha-rtpro-docs-mcp@latest` を一度実行すると、最新バージョンに更新されます（起動を確認したら Ctrl+C で終了します）。

## アンインストール

```
/plugin uninstall yamaha-rtpro-docs-mcp
```

## ライセンス

[MIT](https://github.com/akchan/yamaha-rtpro-docs-mcp/blob/main/LICENSE) © 2026 akchan

ライセンスの対象はこのリポジトリのコードです。取得した資料の著作権はヤマハ株式会社などの権利者にあります。

## 免責

本ツールはヤマハ株式会社が提供・承認するものではなく、有志が作成した第三者ツールです。
同社とは無関係であり、参照先の YAMAHA ドキュメントの内容・可用性について保証しません。実機への適用前に必ず YAMAHA のドキュメントと適用モデルをご確認ください。
