"""通信なしのテスト。HTML は構造だけを模した架空の内容で、ヤマハの文書は含まない。

実行: uv run --isolated pytest
"""

import gzip
import json
import tomllib
import urllib.error
from pathlib import Path

import pytest

from yamaha_rtpro_docs_mcp import rtpro, server
from yamaha_rtpro_docs_mcp.rtpro import DocsError, Library, Store, canonical, decode, model_listed, norm, norm_command, parse

ROOT = Path(__file__).parent.parent

M = "https://www.rtpro.yamaha.co.jp/RT/manual/rt-common/"
D = "https://www.rtpro.yamaha.co.jp/RT/docs/"
F = "https://www.rtpro.yamaha.co.jp/RT/FAQ/IP-Filter/"


def cmd(title, syntax, models, note="メモ"):
    return f"""<html><head><meta charset="utf-8"><title>{title}</title></head><body><h1>{title}</h1>
    <h2>[書式]</h2><ul><li><span>{syntax}</span></li></ul>
    <h2>[設定値及び初期値]</h2><ul><li>num<ul><li>[設定値] : <table><tr><th>設定値</th><th>説明</th></tr>
    <tr><td>on</td><td>使う</td></tr></table></li><li>[初期値] : on</li></ul></li></ul>
    <h2>[ノート]</h2><p>{note}</p><h2>[適用モデル]</h2><p>{models}</p><div>親トピック: <a href="x.html">IP</a></div></body></html>""".encode()


PAGES = {
    M + "cmdref_index.html": b"""<ul></ul><li>i<ul><li><a href=ip/ip_filter.html>ip filter</a>
      <li><a href=ip/ip_filter_dynamic.html>ip filter dynamic</a>
      <li><a href=ip/sec.html>ip interface secure filter</a><li><a href=ip/sec.html>ip pp secure filter</a>
      <li><a href=ip/acl4.html>access-group (IPv4)</a><li><a href=ip/acl6.html>access-group (IPv6)</a></ul>""",
    M + "toc.html": """<meta charset="utf-8"><ul><li><a href="ip/ip_chapter.html">IP の設定</a><ul>
      <li><a href="ip/ip_filter.html">8.1 フィルターの設定</a></li><li><a href="ip/ip_filter_dynamic.html">8.2 動的フィルターの定義</a></li>
      <li><a href="ip/sec.html">8.3 適用</a></li></ul></li></ul>""".encode(),
    M + "ip/ip_filter.html": cmd("8.1 フィルターの設定", "ip filter num", "vRX シリーズ, RTX1300, RTX830"),
    M + "ip/ip_filter_dynamic.html": cmd("8.2 動的フィルターの定義", "ip filter dynamic num", "RTX1300"),
    M + "ip/sec.html": cmd("8.3 適用", "ip interface secure filter", "RTX1300"),
    D + "index.html": """<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS"><table>
      <tr><td><a href="fw/index.html">ファイアウォール</a><a href="fw/index.html#s3">[検知]</a></td><td>vRXシリーズ RTXシリーズ</td></tr>
      <!-- <tr><td><a href="old/index.html">削除済み</a></td><td>RTX1300</td></tr> -->
      <tr><td><a href="onu/index.html">ONU</a></td><td>NVR510</td></tr>
      <tr><td><a href="a.pdf">PDF</a></td><td>RTX1300</td></tr>
      <tr><td><a href="ex/index.html">事例</a></td><td>2026/Nov/30</td></tr></table>""".encode("cp932"),
    D + "fw/index.html": """<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS"><title>ファイアウォール機能</title>
      <script>var x="ip filter";</script><h2>1. はじめに</h2><p>概要</p><h2>2. 動的なフィルタリング</h2><p>ip filter と併用する</p>
      <h3>2.1 概念</h3><pre>
  A ---- B
     |
</pre><h2>3. 検知</h2><p>別の話</p>""".encode("cp932"),
    D + "onu/index.html": b"<title>ONU</title><p>onu</p>",
    D + "ex/index.html": b"<title>ex</title><p>example</p>",
    F + "index.html": """<meta http-equiv="Content-Type" content="text/html; charset=iso-2022-jp">
      <A HREF="est.html"><code>ip filter</code>のestablishedとは</A><a href="files.html">files</a><a href="../index.html">戻る</a>""".encode("iso2022_jp"),
    F + "est.html": """<meta http-equiv="Content-Type" content="text/html; charset=iso-2022-jp"><title>FAQ</title>
      <table><tr><td>最終変更日</td><td>2026/Nov/30</td></tr></table><p>確立済みの通信</p><a href="est2.html">続き</a>""".encode("iso2022_jp"),
}


class Web:
    def __init__(self):
        self.calls = []
        self.down = False

    def __call__(self, url):
        self.calls.append(url)
        if self.down:
            raise OSError("down")
        if url not in PAGES:
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        return PAGES[url], "text/html"


@pytest.fixture
def web():
    return Web()


@pytest.fixture
def lib(tmp_path, web):
    return Library(Store(tmp_path, web, interval=0))


def test_norm_absorbs_spelling_variants():
    assert norm("フィルター") == norm("フィルタ")
    assert norm("インターフェース") == norm("インタフェース")
    assert norm("ＶＬＡＮ") == "vlan"
    assert norm("NAT ディスクリプター") == norm("NATディスクリプタ")
    assert rtpro.query_words("動的フィルター 適用　順序") == ["動的フィルタ", "適用", "順序"]
    assert norm_command("no ip lan1 secure filter in 1") == "ip interface secure filter in 1"


def test_decode_declared_and_undeclared():
    for enc in ("cp932", "iso2022_jp", "utf-8"):
        assert decode("設定の説明".encode(enc)) == "設定の説明"


def test_parse_keeps_diagram_table_and_list():
    p = parse(PAGES[D + "fw/index.html"].decode("cp932"), D + "fw/index.html")
    assert "  A ---- B\n     |" in p.text
    assert "var x" not in p.text
    c = parse(PAGES[M + "ip/ip_filter.html"].decode(), M + "ip/ip_filter.html")
    assert "on | 使う" in c.text and "  - [初期値] : on" in c.text
    assert "親トピック" not in c.text


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/RT/docs/a.html",
        "file:///etc/passwd",
        "https://www.rtpro.yamaha.co.jp/cgi-bin/x.html",
        "https://www.rtpro.yamaha.co.jp/RT/docs/../../cgi-bin/x.html",
        "https://www.rtpro.yamaha.co.jp/RT/docs/%2e%2e/%2e%2e/cgi-bin/x.html",
        "https://www.rtpro.yamaha.co.jp/RT/docs/..%2f..%2fcgi-bin/x.html",
        "https://www.rtpro.yamaha.co.jp/RT/docs/..%5c..%5ccgi-bin/x.html",
        "https://www.rtpro.yamaha.co.jp/RT/docs/%252e%252e/%252e%252e/cgi-bin/x.html",
        "https://www.rtpro.yamaha.co.jp@example.com/RT/docs/a.html",
        "https://www.rtpro.yamaha.co.jp/RT/manual/rt-common/Cmdref_HTML_Archive.zip",
    ],
)
def test_canonical_rejects(url):
    with pytest.raises(DocsError):
        canonical(url)


def test_gunzip_is_bounded(monkeypatch):
    monkeypatch.setattr(rtpro, "MAX_BYTES", 1000)
    assert rtpro.gunzip(gzip.compress(b"a" * 1000), "u") == b"a" * 1000
    with pytest.raises(DocsError):
        rtpro.gunzip(gzip.compress(b"a" * 1001), "u")
    with pytest.raises(EOFError):
        rtpro.gunzip(gzip.compress(b"abc" * 100)[:-10], "u")


def test_canonical_normalizes():
    assert canonical("http://www.rtpro.yamaha.co.jp/RT/docs/fw/#s3") == D + "fw/index.html"
    assert canonical(D + "a\\b\\c.html") == D + "a/b/c.html"


def test_model_listed():
    assert model_listed("RTX1300", "vRXシリーズ RTXシリーズ") is True
    assert model_listed("vRX", "vRX シリーズ, RTX5000") is True
    assert model_listed("RTX830", "RTX1300 RTX8300") is False
    assert model_listed("NVR700W", "RTXシリーズ") is False
    assert model_listed("RTX1300", "2026/Nov/30") is None


def test_base_for_model():
    assert rtpro.base_for_model("swx2322p-16mt") == "swx2320/cmdref"
    assert rtpro.base_for_model(None) == "rt-common"
    with pytest.raises(DocsError, match="PDF"):
        rtpro.base_for_model("RTX1200")
    with pytest.raises(DocsError):
        rtpro.base_for_model("C9300")


def test_search_across_sources(lib):
    lib.store.get(D + "fw/index.html")
    result, notes = lib.search("ip filter", "RTX1300")
    assert result["command"][0].entry.names == ["ip filter"]
    assert result["docs"][0].entry.url == D + "fw/index.html"
    assert result["docs"][0].section == "2. 動的なフィルタリング"
    assert result["faq"][0].entry.url == F + "est.html"
    assert any("1 件を除いた" in n for n in notes)  # ONU は NVR510 だけ


def test_search_title_with_spelling_variant(lib):
    result, _ = lib.search("動的フィルタ", "RTX1300", "command")
    assert [h.entry.names[0] for h in result["command"]] == ["ip filter dynamic"]


def test_command_search_does_not_fetch_bodies(lib, web):
    lib.search("ip filter", source="command")
    assert web.calls == [M + "cmdref_index.html", M + "toc.html"]


def test_switch_model_skips_router_guides(lib, web):
    result, notes = lib.search("vlan", "SWX2320", "docs")
    assert result == {} and notes and web.calls == []


def test_resolve_command_from_config_line(lib):
    names = lambda t: [e.names[0] for e in lib.resolve_command(t, None)]  # noqa: E731
    assert names("ip lan1 secure filter in 100 dynamic 1") == ["ip interface secure filter"]
    assert names("no ip filter 100") == ["ip filter"]
    assert names("access-group") == ["access-group (IPv4)", "access-group (IPv6)"]
    assert names("hostname x") == []


def test_cache_and_stale_fallback(lib, web):
    url = M + "ip/ip_filter.html"
    lib.store.get(url)
    lib.store.get(url)
    assert web.calls == [url]
    web.down = True
    assert lib.store.get(url, ttl=0).title == "8.1 フィルターの設定"
    with pytest.raises(DocsError):
        lib.store.get(M + "ip/sec.html")


def test_search_fetches_only_indexes_and_lists_titles(lib, web):
    result, notes = lib.search("ip filter", "RTX1300", "docs")
    assert web.calls == [D + "index.html", F + "index.html"]
    assert result["docs"] == []
    assert any("ファイアウォール / 事例" in n for n in notes)
    _, notes = lib.search("ファイアウォール", "RTX1300", "docs")
    assert not any("get_doc" in n for n in notes)


def test_config_examples_do_not_dominate_ranking():
    text = "\n".join(["ip filter 1 pass * *"] * 50 + ["ip filter の説明", "```", "図 ip filter", "```"])
    assert rtpro.prose_lines(text) == ["ip filter の説明"]


def test_cache_lifetime_is_one_day(lib, web, monkeypatch):
    url = M + "ip/ip_filter.html"
    lib.store.get(url)
    now = rtpro.time.time()
    monkeypatch.setattr(rtpro.time, "time", lambda: now + 86400 - 60)
    with lib.store.trace() as log:
        lib.store.get(url)
    assert len(web.calls) == 1 and log[0].status == "hit"
    monkeypatch.setattr(rtpro.time, "time", lambda: now + 86400 + 60)
    with lib.store.trace() as log:
        lib.store.get(url)
    assert len(web.calls) == 2 and log[0].status == "miss"


def test_cache_flag(lib, web, monkeypatch):
    monkeypatch.setattr(server, "library", lambda: lib)
    url = M + "ip/ip_filter.html"
    first = server.search_docs("ip filter")
    assert first.startswith("cache: command=miss（") and "docs=miss（" in first and "faq=miss（" in first
    assert "cache: miss（" in server.get_doc(url)
    second = server.search_docs("ip filter")
    assert "command=hit（" in second and "miss" not in second and "期限切れ" not in second
    assert "cache: hit（" in server.get_doc(url)
    lib.store.clear()
    lib.store.get(url)
    lib.commands("rt-common")
    assert "cache: command=hit（" in server.search_docs("ip filter")  # 種類ごとに判定する
    now = rtpro.time.time()
    monkeypatch.setattr(rtpro.time, "time", lambda: now + 2 * 86400)
    web.down = True
    lib.store.cached(url) or pytest.fail("保存ページがない")
    assert "cache: stale（" in server.get_doc(url)
    assert "警告: RTpro から取得できなかった" in server.get_doc(url)
    assert "期限切れの保存ページ" in server.search_docs("ip filter")


def test_command_lookup_skips_guide_indexes(lib, web):
    assert lib.resolve("ip filter 100 pass *", "RTX1300")[0].names == ["ip filter"]
    assert web.calls == [M + "cmdref_index.html", M + "toc.html"]
    assert lib.resolve("ip filterのestablishedとは", None)[0].source == "faq"
    assert lib.resolve("ONU", None)[0].source == "docs"


def test_truncated_results_are_noted(lib):
    result, notes = lib.search("ip", source="command", limit=30)
    total = len(result["command"])
    assert total > 1 and not any("の一致は" in n for n in notes)
    result, notes = lib.search("ip", source="command", limit=total)
    assert not any("の一致は" in n for n in notes)
    result, notes = lib.search("ip", source="command", limit=1)
    assert len(result["command"]) == 1
    assert any(f"コマンドの一致は {total} 件で、上位 1 件を表示した。" in n and "limit を増やす" in n for n in notes)


def test_truncation_note_at_max_limit(lib, monkeypatch):
    monkeypatch.setattr(rtpro, "MAX_LIMIT", 1)
    _, notes = lib.search("ip", source="command", limit=1)
    note = next(n for n in notes if "の一致は" in n)
    assert "検索語を絞る。" in note and "limit" not in note


def test_clear_cache(lib, web, monkeypatch):
    monkeypatch.setattr(server, "library", lambda: lib)
    url = M + "ip/ip_filter.html"
    lib.store.get(url)
    assert "1 ページ" in server.clear_cache()
    assert lib.store.cached(url) is None
    assert "空だった" in server.clear_cache()
    lib.store.get(url)
    assert web.calls == [url, url]


def test_short_token_matches_whole_word():
    assert rtpro.count("ip", "ipsec と ipv6") == 0
    assert rtpro.count("ip", "ipフィルタと ip filter") == 2


def test_command_name_with_japanese_word(lib):
    result, _ = lib.search("ip filter 動作", source="command")
    assert result["command"][0].entry.names == ["ip filter"]


def test_split_parts_keeps_lines_and_fences():
    text = "説明\n```\n" + "\n".join(f"| {i:03} |" for i in range(100)) + "\n```\n終わり"
    parts = server.split_parts(text, 200)
    assert len(parts) > 2
    assert all(p.count("```") % 2 == 0 for p in parts)
    assert [x for p in parts for x in p.split("\n") if x.startswith("|")] == [f"| {i:03} |" for i in range(100)]


def test_tools(lib, monkeypatch):
    monkeypatch.setattr(server, "library", lambda: lib)
    assert "## 技術資料" in server.search_docs("ip filter")
    out = server.get_doc("ip filter 100 pass *", "RTX1300")
    assert f"出典: {M}ip/ip_filter.html" in out and "記載あり" in out
    assert "警告: 適用モデル" in server.get_doc("ip filter dynamic", "RTX830")
    assert f"出典: {D}fw/index.html" in server.get_doc("ファイアウォール", "RTX1300")
    sec = server.get_doc(D + "fw/", section="動的なフィルタリング")
    assert "2.1 概念" in sec and "3. 検知" not in sec
    assert "更新日: 2026/Nov/30" in server.get_doc(F + "est.html")
    assert "題名: ip filterのestablishedとは" in server.get_doc(F + "est.html")
    assert "関連ページ" in server.get_doc(F + "est.html")
    assert server.get_doc("https://example.com/a.html").startswith("エラー")


def test_versions_match():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    assert plugin["version"] == market["plugins"][0]["version"] == version
