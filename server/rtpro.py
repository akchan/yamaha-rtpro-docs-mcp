"""RTpro (www.rtpro.yamaha.co.jp) の資料を取得・解析・検索する。標準ライブラリだけで動く。

ページは必要になった時点で 1 件ずつ取得し、利用者の PC の SQLite に保存する。
一括アーカイブ (ZIP) は使わない。
"""

from __future__ import annotations

import gzip
import io
import math
import os
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

HOST = "www.rtpro.yamaha.co.jp"
ROOT = f"https://{HOST}"
MANUAL = f"{ROOT}/RT/manual/"
DOCS_INDEX = f"{ROOT}/RT/docs/index.html"
FAQ_CATEGORIES = ("IP-Filter",)
ALLOWED_PREFIXES = ("/RT/manual/", "/RT/docs/", "/RT/FAQ/", "/AP/docs/", "/SW/docs/", "/archive/RT/docs/")

USER_AGENT = "Mozilla/5.0 (compatible; docs-reader)"
TIMEOUT = 20
MIN_INTERVAL = 0.3
MAX_BYTES = 5_000_000
CACHE_TTL = 86400
MAX_LIMIT = 30  # search_docs が種類ごとに返す最大件数
PAGE_CHARS = 12_000

# (機種名, コマンドリファレンスのディレクトリ)。機種名は大文字で持つ。
MODEL_BASES: dict[str, str] = {
    **dict.fromkeys(
        ["VRX", "RTX840", "RTX3510", "RTX1300", "RTX1220", "RTX830", "RTX1210", "RTX5000", "RTX3500"],
        "rt-common",
    ),
    **dict.fromkeys(["NVR700W", "NVR510"], "nvr700w_nvr510"),
    "NVR500": "nvr500",
    "FWX120": "fwx120",
    "NWR100": "nwr100",
    "SWX3220": "swx3220/cmdref",
    "SWX3200": "swx3200/cmdref",
    "SWX3100": "swx3100/cmdref",
    **dict.fromkeys(["SWX2320", "SWX2322P"], "swx2320/cmdref"),
    "SWX2310": "swx2310/cmdref",
    "SWX2310P": "swx2310p/cmdref",
    "SWX2300": "swx2300/cmdref",
    **dict.fromkeys(["SWX2220", "SWX2221P", "SWX2220P"], "swx2220/cmdref"),
    "SWX2210": "swx2210/cmdref",
    "SWX2210P": "swx2210p/cmdref",
    **dict.fromkeys(["WLX413", "WLX333", "WLX232", "WLX323", "WLX322", "WLX222", "WLX212"], "wlx-common"),
    "WLX402": "wlx402",
    "WLX313": "wlx313",
    "WLX302": "wlx302",
}
PDF_ONLY_MODELS = {"RTX3000", "RTX1500", "RTX1100", "RTX1200", "RTX810", "RT250I", "RT107E", "SRT100"}
DEFAULT_BASE = "rt-common"


class DocsError(Exception):
    """利用者にそのまま見せるエラー。"""


# ---------------------------------------------------------------- 文字列の正規化


JA = "ぁ-んァ-ヶー一-龠"


def norm(s: str) -> str:
    """検索用の正規化。全角半角、大文字小文字、カタカナ語末の長音、日本語に接する空白のゆれを吸収する。"""
    s = unicodedata.normalize("NFKC", s).lower()
    s = s.replace("ターフェース", "タフェース").replace("ターフェイス", "タフェース")
    s = re.sub(r"(?<=[ァ-ヺ])ー(?![ァ-ヺー])", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(rf"(?<=[{JA}]) | (?=[{JA}])", "", s)


INTERFACE_TOKEN = re.compile(r"^(?:lan|vlan|bridge|onu|wan|loopback)\d[\d/.:]*$")


def norm_command(s: str) -> str:
    """config の 1 行をコマンド索引と比べられる形にする（lan1 → interface、先頭の no を除く）。"""
    return norm(" ".join(query_words(s)))


def query_words(s: str) -> list[str]:
    words = [w for w in (norm(x) for x in unicodedata.normalize("NFKC", s).split()) if w]
    if len(words) > 1 and words[0] == "no":
        words = words[1:]
    return ["interface" if INTERFACE_TOKEN.match(w) else w for w in words]


# ---------------------------------------------------------------- 機種


def base_for_model(model: str | None) -> str:
    if not model or not model.strip():
        return DEFAULT_BASE
    m = unicodedata.normalize("NFKC", model).upper().strip()
    if m.startswith("VRX"):
        return MODEL_BASES["VRX"]
    m = re.split(r"[-\s(（]", m)[0]
    if m in MODEL_BASES:
        return MODEL_BASES[m]
    if m in PDF_ONLY_MODELS:
        raise DocsError(
            f"{model} のコマンドリファレンスは PDF だけが公開されています: {MANUAL}rt-common-old/Cmdref.pdf"
        )
    raise DocsError(
        f"機種 {model} に対応するコマンドリファレンスがわかりません。対応機種: {', '.join(MODEL_BASES)}"
    )


def is_router(model: str | None) -> bool:
    return not model or not norm(model).startswith(("swx", "wlx"))


def model_listed(model: str, listing: str) -> bool | None:
    """適用機種の記載に model が含まれるか。記載がなければ None。"""
    text = unicodedata.normalize("NFKC", listing).upper()
    if not re.search(r"(?<![A-Z])(?:VRX|RT[XAWV]?|NVR|NWR|FWX|SRT|SWX|WLX|YSL)(?![A-Z])", text):
        return None
    m = unicodedata.normalize("NFKC", model).upper().strip()
    m = "VRX" if m.startswith("VRX") else re.split(r"[-\s(]", m)[0]
    if re.search(rf"(?<![A-Z0-9]){re.escape(m)}(?![A-Z0-9])", text):
        return True
    return any(m.startswith(p) for p in re.findall(r"([A-Z]+\d*)\s*シリーズ", text))


# ---------------------------------------------------------------- HTML の解析


def decode(data: bytes, content_type: str = "") -> str:
    m = re.search(r"charset=([\w-]+)", content_type, re.I)
    if not m:
        b = re.search(rb"charset=[\"']?([\w-]+)", data[:4096], re.I)
        name = b.group(1).decode("ascii") if b else ""
    else:
        name = m.group(1)
    name = name.lower()
    if name in ("shift_jis", "x-sjis", "sjis", "shift-jis", "windows-31j"):
        name = "cp932"
    candidates = [name] if name else []
    if b"\x1b$" in data:
        candidates.append("iso2022_jp")
    candidates += ["utf-8", "cp932", "euc_jp"]
    for c in candidates:
        try:
            return data.decode(c)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def prose_lines(text: str) -> list[str]:
    """説明文の行だけを返す。設定例の config や図は、同じ語が大量に並ぶので順位付けから除く。"""
    out, fenced = [], False
    for line in text.split("\n"):
        if line.strip() == "```":
            fenced = not fenced
        elif not fenced and re.search(rf"[{JA}]", line):
            out.append(line)
    return out


@dataclass
class Section:
    level: int
    heading: str
    text: str


@dataclass
class Page:
    url: str
    title: str
    sections: list[Section]
    links: list[tuple[str, str]]
    images: int = 0
    text: str = field(init=False)
    normalized: str = field(init=False)
    prose: str = field(init=False)

    def __post_init__(self) -> None:
        self.text = "\n\n".join(
            (f"{'#' * s.level} {s.heading}\n{s.text}" if s.heading else s.text).strip() for s in self.sections
        ).strip()
        self.normalized = norm(self.text)
        self.prose = norm("\n".join(prose_lines(self.text)))

    @property
    def updated(self) -> str | None:
        m = re.search(r"\$Date:\s*(\d{4}/\d\d/\d\d)|最終変更日\W*(\d{4}/\w{3}/\d\d)", self.text)
        return (m.group(1) or m.group(2)) if m else None

    @property
    def models(self) -> str:
        return " ".join(s.text for s in self.sections if "適用モデル" in s.heading)


class _Parser(HTMLParser):
    SKIP = {"script", "style", "noscript"}
    BLOCK = {"p", "div", "br", "hr", "dt", "dd", "table", "blockquote", "center", "section", "article"}

    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.url = url
        self.title = ""
        self.sections = [Section(0, "", "")]
        self.links: list[tuple[str, str]] = []
        self.images = 0
        self.buf: list[str] = []
        self.skip = self.pre = self.cell = self.lists = 0
        self.in_title = False
        self.heading: list[str] | None = None
        self.link: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self.heading = []
            self.sections.append(Section(int(tag[1]), "", ""))
        elif tag == "pre":
            self.pre += 1
            self.buf.append("\n```\n")
        elif tag in ("ul", "ol"):
            self.lists += 1
        elif tag == "li":
            self.buf.append(" ; " if self.cell else "\n" + "  " * max(self.lists - 1, 0) + "- ")
        elif tag == "tr":
            self.cell = 0
            self.buf.append("\n")
        elif tag in ("td", "th"):
            if self.cell:  # 閉じタグの省略
                self.buf.append(" | ")
            self.cell = 1
        elif tag == "img":
            self.images += 1
            if a.get("alt"):
                self.buf.append(f"[画像: {a['alt']}]")
        elif tag in self.BLOCK:
            self._break()
        if tag == "a" and a.get("href"):
            self._end_link()
            self.link = (a["href"], [])

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(self.skip - 1, 0)
        elif tag == "title":
            self.in_title = False
        elif re.fullmatch(r"h[1-6]", tag) and self.heading is not None:
            self.sections[-1].heading = " ".join("".join(self.heading).split())
            self.heading = None
        elif tag == "pre" and self.pre:
            self.pre -= 1
            self.buf.append("\n```\n")
        elif tag in ("ul", "ol"):
            self.lists = max(self.lists - 1, 0)
            self._break()
        elif tag in ("td", "th"):
            self.cell = 0
            self.buf.append(" | ")
        elif tag == "table":
            self.cell = 0
            self.buf.append("\n")
        elif tag in self.BLOCK:
            self._break()
        elif tag == "a":
            self._end_link()

    def _break(self) -> None:
        if not self.pre:
            self.buf.append(" " if self.cell else "\n")

    def _end_link(self) -> None:
        if self.link:
            href, text = self.link
            self.links.append((urljoin(self.url, href), " ".join("".join(text).split())))
            self.link = None

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.title += data
            return
        if self.link:
            self.link[1].append(data)
        if self.heading is not None:
            self.heading.append(data)
        else:
            self.buf.append(data if self.pre else re.sub(r"\s+", " ", data))

    def _flush(self) -> None:
        raw, self.buf = "".join(self.buf), []
        out: list[str] = []
        fenced = False
        for line in raw.split("\n"):
            if line.strip() == "```":
                fenced = not fenced
                out.append("```")
            elif fenced:
                out.append(line.rstrip())
            else:
                indent = re.match(r" *(?=- )", line)
                body = re.sub(r"[ \t]+", " ", line).strip()
                body = re.sub(r"(?: \|)+$", "", body)
                if body in ("", "-", "|") or body.startswith("親トピック:"):
                    continue
                out.append((indent.group(0) if indent else "") + body)
        self.sections[-1].text = "\n".join(out).replace("```\n```", "").strip()

    def finish(self) -> Page:
        self.close()
        self._end_link()
        self._flush()
        sections = [s for s in self.sections if s.heading or s.text]
        title = " ".join(self.title.split())
        h1 = next((s.heading for s in sections if s.level == 1 and s.heading), "")
        return Page(self.url, h1 or title, sections, self.links, self.images)


def parse(html: str, url: str) -> Page:
    p = _Parser(url)
    p.feed(html)
    return p.finish()


# ---------------------------------------------------------------- 取得とキャッシュ


def canonical(url: str) -> str:
    """取得してよい URL だけを https の正規形にして返す。"""
    u = urlsplit(url.strip().replace("\\", "/"))
    if u.scheme not in ("http", "https") or u.hostname != HOST or u.port or u.username:
        raise DocsError(f"取得できるのは {ROOT}/ の資料だけです: {url}")
    path = urlsplit(urljoin(ROOT, u.path)).path
    # RTpro の資料のパスに % は使われていない。符号化した ../ などで対象外のパスへ移れないよう、すべて拒否する。
    if "%" in path or not path.startswith(ALLOWED_PREFIXES):
        raise DocsError(f"対象外のパスです: {path}（対象: {', '.join(ALLOWED_PREFIXES)}）")
    if path.endswith("/"):
        path += "index.html"
    if not re.search(r"\.html?$", path):
        raise DocsError(f"HTML のページだけを取得できます: {url}")
    return urlunsplit(("https", HOST, path, "", ""))


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, canonical(newurl))


def gunzip(data: bytes, url: str) -> bytes:
    """上限を超える分は展開しない。途中で切れたデータは EOFError になる。"""
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
        out = f.read(MAX_BYTES + 1)
    if len(out) > MAX_BYTES:
        raise DocsError(f"ページが大きすぎます: {url}")
    return out


def http_get(url: str) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    with urllib.request.build_opener(_Redirect).open(req, timeout=TIMEOUT) as r:
        data = r.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise DocsError(f"ページが大きすぎます: {url}")
        if r.headers.get("Content-Encoding") == "gzip":
            data = gunzip(data, url)
        return data, r.headers.get("Content-Type", "")


def default_cache_dir() -> Path:
    if d := os.environ.get("YAMAHA_RTPRO_DOCS_CACHE_DIR"):
        return Path(d)
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "yamaha-rtpro-docs-mcp"


@dataclass
class Origin:
    """ページの入手元。hit: 保存ページ / miss: 今回取得 / stale: 取得に失敗し、期限切れの保存ページで代用"""

    url: str
    status: str
    fetched_at: float

    def __str__(self) -> str:
        return f"{self.status}（{time.strftime('%Y-%m-%d %H:%M', time.localtime(self.fetched_at))} 取得）"


def merge_origins(origins: list[Origin]) -> Origin | None:
    """複数ページの入手元を 1 つにまとめる。1 つでも stale や miss があればそれを、日時は最も古いものを採る。"""
    if not origins:
        return None
    status = next(x for x in ("stale", "miss", "hit") if any(o.status == x for o in origins))
    return Origin("", status, min(o.fetched_at for o in origins))


class Store:
    """ページの取得。ディスクに保存し、サーバーへのアクセスは直列かつ間隔を空けて行う。"""

    def __init__(self, cache_dir: Path | None = None, getter=http_get, interval: float = MIN_INTERVAL) -> None:
        d = cache_dir or default_cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        self.path = d / "pages.sqlite3"
        self.getter = getter
        self.interval = interval
        self._net = threading.Lock()
        self._last = 0.0
        self._parsed: dict[str, tuple[float, Page]] = {}
        self._local = threading.local()
        with self._db() as db:
            db.execute("create table if not exists pages(url text primary key, fetched_at real, ctype text, body blob)")

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    def _read(self, url: str) -> tuple[float, str, bytes] | None:
        db = self._db()
        try:
            return db.execute("select fetched_at, ctype, body from pages where url=?", (url,)).fetchone()
        finally:
            db.close()

    def cached(self, url: str) -> Page | None:
        """保存済みのページを、期限に関係なく返す。通信はしない。"""
        row = self._read(url)
        return self._parse(url, row) if row else None

    @contextmanager
    def trace(self) -> Iterator[list[Origin]]:
        """この中で get したページの入手元を記録する。"""
        log: list[Origin] = []
        self._local.log = log
        try:
            yield log
        finally:
            self._local.log = None

    def _found(self, url: str, row: tuple[float, str, bytes], status: str) -> Page:
        if (log := getattr(self._local, "log", None)) is not None:
            log.append(Origin(url, status, row[0]))
        return self._parse(url, row)

    def clear(self) -> tuple[int, int]:
        """保存したページをすべて削除し、件数と圧縮後のバイト数を返す。

        ほかのセッションが同じファイルを開いていることがあるので、ファイルは残して中身だけを消す。
        """
        with self._net:
            db = self._db()
            try:
                count, size = db.execute("select count(*), coalesce(sum(length(body)), 0) from pages").fetchone()
                db.execute("delete from pages")
                try:
                    db.execute("vacuum")
                except sqlite3.OperationalError:  # 使用中なら領域の返却は次の機会に任せる
                    pass
            finally:
                db.close()
            self._parsed.clear()
        return count, size

    def _parse(self, url: str, row: tuple[float, str, bytes]) -> Page:
        hit = self._parsed.get(url)
        if hit and hit[0] == row[0]:
            return hit[1]
        page = parse(decode(zlib.decompress(row[2]), row[1]), url)
        self._parsed[url] = (row[0], page)
        return page

    def get(self, url: str, ttl: float = CACHE_TTL) -> Page:
        url = canonical(url)
        row = self._read(url)
        if row and time.time() - row[0] < ttl:
            return self._found(url, row, "hit")
        with self._net:
            row = self._read(url)  # 待っている間に別スレッドが取得した場合
            if row and time.time() - row[0] < ttl:
                return self._found(url, row, "hit")
            time.sleep(max(0.0, self._last + self.interval - time.monotonic()))
            try:
                data, ctype = self.getter(url)
            except urllib.error.HTTPError as e:
                if e.code in (404, 410):
                    raise DocsError(f"ページがありません (HTTP {e.code}): {url}") from e
                if row:
                    return self._found(url, row, "stale")
                raise DocsError(f"取得できませんでした (HTTP {e.code}): {url}") from e
            except (OSError, zlib.error, EOFError) as e:
                if row:
                    return self._found(url, row, "stale")
                raise DocsError(f"取得できませんでした: {url} ({e})") from e
            finally:
                self._last = time.monotonic()
        new = (time.time(), ctype, zlib.compress(data))
        db = self._db()
        try:
            db.execute("insert or replace into pages values(?,?,?,?)", (url, *new))
        finally:
            db.close()
        return self._found(url, new, "miss")


# ---------------------------------------------------------------- 索引


@dataclass
class Entry:
    source: str  # command / docs / faq
    url: str
    title: str
    category: str = ""
    names: list[str] = field(default_factory=list)
    models: str = ""


def _is_html_under(url: str, prefix: str) -> str | None:
    try:
        u = canonical(url)
    except DocsError:
        return None
    return u if u.startswith(prefix) else None


def command_entries(index: Page, toc: Page, base_url: str) -> list[Entry]:
    titles: dict[str, tuple[str, str]] = {}
    chapter = ""
    for href, text in toc.links:
        if not (u := _is_html_under(href, base_url)):
            continue
        if u.endswith("_chapter.html"):
            chapter = text
        titles.setdefault(u, (text, chapter))
    entries: dict[str, Entry] = {}
    for href, name in index.links:
        if not name or not (u := _is_html_under(href, base_url)):
            continue
        title, category = titles.get(u, ("", ""))
        entries.setdefault(u, Entry("command", u, title, category)).names.append(name)
    return list(entries.values())


def docs_entries(html: str) -> list[Entry]:
    """技術資料の目次。1 行目のセルがリンク、2 行目のセルが対応機種の表になっている。"""
    html = re.sub(r"(?s)<!--.*?-->", "", html)
    entries: dict[str, Entry] = {}
    for row in re.split(r"(?i)<tr\b", html)[1:]:
        cells = re.split(r"(?i)<td\b", re.split(r"(?i)</tr>", row)[0])[1:]
        if not cells:
            continue
        listing = parse("<td" + cells[1], DOCS_INDEX).text if len(cells) > 1 else ""
        for href, text in parse("<td" + cells[0], DOCS_INDEX).links:
            u = _is_html_under(href, f"{ROOT}/RT/docs/")
            if u and text and u != DOCS_INDEX:
                entries.setdefault(u, Entry("docs", u, text, models=" ".join(listing.split())))
    return list(entries.values())


def faq_entries(page: Page, category: str) -> list[Entry]:
    prefix = f"{ROOT}/RT/FAQ/{category}/"
    entries: dict[str, Entry] = {}
    for href, text in page.links:
        u = _is_html_under(href, prefix)
        if u and text and not u.endswith(("/index.html", "/files.html")):
            entries.setdefault(u, Entry("faq", u, text, category))
    return list(entries.values())


# ---------------------------------------------------------------- 検索


@dataclass
class Hit:
    entry: Entry
    score: float
    section: str = ""
    excerpt: str = ""


def count(token: str, text: str) -> int:
    """出現回数。ip が ipsec や ipv6 に一致しないよう、短い英数字の語は単語として数える。"""
    if len(token) <= 3 and token.isascii():
        return len(re.findall(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text))
    return text.count(token)


def command_part(tokens: list[str]) -> str:
    """「ip filter 動作」のような検索語から、コマンド名とみられる英数字の並びを取り出す。"""
    ascii_words = [t for t in tokens if t.isascii()]
    return " ".join(ascii_words) if 2 <= len(ascii_words) < len(tokens) else ""


def score(entry: Entry, page: Page | None, phrase: str, tokens: list[str], require_all: bool) -> float:
    names = [norm(n) for n in entry.names]
    head = norm(f"{entry.title} {entry.category}")
    body = page.normalized if page else ""
    prose = page.prose if page else ""
    part = command_part(tokens)
    found = [any(count(t, n) for n in names) or bool(count(t, head)) or bool(count(t, body)) for t in tokens]
    if not (all(found) if require_all else any(found)) and not (part and part in names):
        return 0.0
    s = float(sum(found))
    if phrase in names:
        s += 100
    elif part and part in names:
        s += 80
    elif any(n.startswith(phrase + " ") for n in names):
        s += 60
    elif any(phrase in n for n in names):
        s += 40
    elif any(all(count(t, n) for t in tokens) for n in names):
        s += 30
    s += 25 if phrase in head else 8 * sum(bool(count(t, head)) for t in tokens)
    s += 5 * math.log2(1 + prose.count(phrase)) + sum(math.log2(1 + count(t, prose)) for t in tokens)
    if part:
        s += 5 * math.log2(1 + prose.count(part))
    return s


def best_section(page: Page, phrase: str, tokens: list[str]) -> tuple[str, str]:
    part = command_part(tokens) or phrase

    def weight(s: Section) -> int:
        t, p = norm(f"{s.heading} {s.text}"), norm("\n".join([s.heading, *prose_lines(s.text)]))
        return (
            100 * (p.count(phrase) + p.count(part))
            + 10 * sum(count(x, p) for x in tokens)
            + (part in t)
            + any(count(x, t) for x in tokens)
        )

    best = max(page.sections, key=weight, default=None)
    if not best or not weight(best):
        return "", ""
    lines = prose_lines(best.text) + best.text.split("\n")
    lines = [x.strip(" -|") for x in lines if x.strip() not in ("", "```")]

    def value(line: str) -> int:
        n = norm(line)
        return 10 * (phrase in n) + 5 * (part in n) + sum(bool(count(t, n)) for t in tokens)

    return best.heading, max(lines, key=value, default="")[:160]


class Library:
    def __init__(self, store: Store | None = None) -> None:
        self.store = store or Store()

    # --- 索引

    def commands(self, base: str) -> list[Entry]:
        url = f"{MANUAL}{base}/"
        index = self.store.get(url + "cmdref_index.html")
        toc = self.store.get(url + "toc.html")
        return command_entries(index, toc, url)

    def guides(self) -> list[Entry]:
        """技術資料と FAQ の一覧。"""
        self.store.get(DOCS_INDEX)
        row = self.store._read(DOCS_INDEX)
        assert row
        entries = docs_entries(decode(zlib.decompress(row[2]), row[1]))
        for c in FAQ_CATEGORIES:
            entries += faq_entries(self.store.get(f"{ROOT}/RT/FAQ/{c}/index.html"), c)
        return entries

    def title_of(self, page: Page) -> str:
        """FAQ などは <title> が全ページ共通なので、目次の題名を優先する。目次が未取得なら通信せずに諦める。"""
        folder = page.url.split("/RT/FAQ/")[-1].split("/")[0]
        if "/RT/FAQ/" in page.url and (index := self.store.cached(f"{ROOT}/RT/FAQ/{folder}/index.html")):
            for e in faq_entries(index, folder):
                if e.url == page.url:
                    return e.title
        return page.title

    # --- 検索

    def search(
        self, query: str, model: str | None = None, source: str = "all", limit: int = 8
    ) -> tuple[dict[str, list[Hit]], list[str]]:
        phrase = norm_command(query)
        tokens = list(dict.fromkeys(query_words(query)))
        if not tokens:
            raise DocsError("検索語を指定してください。")
        notes: list[str] = []
        result: dict[str, list[Hit]] = {}
        if source in ("all", "command"):
            base = base_for_model(model)
            if not model:
                notes.append("機種の指定がないため、コマンドは rt-common（vRX/RTX の現行機種）から検索した。")
            result["command"] = self._rank(self.commands(base), phrase, tokens, limit, notes, "コマンド")
        if source in ("all", "docs", "faq"):
            if not is_router(model):
                notes.append("技術資料と FAQ の検索はルーターだけに対応している。")
            else:
                guides = self.guides()
                for kind, label in (("docs", "技術資料"), ("faq", "FAQ")):
                    if source not in ("all", kind):
                        continue
                    pool = [e for e in guides if e.source == kind]
                    if model:
                        kept = [e for e in pool if model_listed(model, e.models) is not False]
                        if len(kept) < len(pool):
                            notes.append(f"{label}のうち、対応機種に {model} の記載がない {len(pool) - len(kept)} 件を除いた。")
                        pool = kept
                    hits = result[kind] = self._rank(pool, phrase, tokens, limit, notes, label)
                    if not any(all(count(t, norm(h.entry.title)) for t in tokens) for h in hits):
                        notes.append(
                            f"{label}には、題名が検索語に一致するものがない。本文の検索は取得済みのページだけが対象なので、"
                            "次の題名から関係しそうなものを選び、題名をそのまま get_doc の doc に渡す: "
                            + " / ".join(dict.fromkeys(e.title for e in pool))
                        )
        return result, notes

    def _rank(
        self, entries: list[Entry], phrase: str, tokens: list[str], limit: int, notes: list[str], label: str
    ) -> list[Hit]:
        pages = {e.url: self.store.cached(e.url) for e in entries}
        for require_all in (True, False):
            hits = [Hit(e, s) for e in entries if (s := score(e, pages[e.url], phrase, tokens, require_all))]
            if hits or len(tokens) == 1:
                break
        if hits and not require_all:
            notes.append(f"{label}には全部の語を含むものがなく、一部の語を含むものを表示した。")
        if len(hits) > limit:
            notes.append(
                f"{label}の一致は {len(hits)} 件で、上位 {limit} 件を表示した。目的のものがなければ、"
                + ("検索語を絞るか limit を増やす。" if limit < MAX_LIMIT else "検索語を絞る。")
            )
        hits.sort(key=lambda h: (-h.score, len(h.entry.names[0]) if h.entry.names else 0, h.entry.url))
        for h in hits[:limit]:
            if page := pages[h.entry.url]:
                h.section, h.excerpt = best_section(page, phrase, tokens)
        return hits[:limit]

    # --- コマンド名の解決

    def resolve_title(self, text: str) -> list[Entry]:
        """技術資料と FAQ を題名で引く。"""
        return [e for e in self.guides() if norm(e.title) == norm(text)]

    def resolve(self, text: str, model: str | None) -> list[Entry]:
        """コマンド名、config の 1 行、技術資料や FAQ の題名のどれかからページを探す。

        英数字だけならコマンドを先に調べ、技術資料と FAQ の目次を取得せずに済ませる。
        """
        lookups = [lambda: self.resolve_command(text, model)]
        if is_router(model):
            lookups.insert(1 if text.isascii() else 0, lambda: self.resolve_title(text))
        return next((found for f in lookups if (found := f())), [])

    def resolve_command(self, text: str, model: str | None) -> list[Entry]:
        """コマンド名または config の 1 行から、最も長く一致するコマンドのページを返す。"""
        table: dict[str, list[Entry]] = {}
        for e in self.commands(base_for_model(model)):
            for n in e.names:
                for key in {norm(n), norm(re.sub(r"\s*[(（].*$", "", n))}:
                    if e not in table.setdefault(key, []):
                        table[key].append(e)
        for form in dict.fromkeys((norm(text), norm_command(text))):
            words = form.split(" ")
            for n in range(len(words), 0, -1):
                if found := table.get(" ".join(words[:n])):
                    return found
        return []
