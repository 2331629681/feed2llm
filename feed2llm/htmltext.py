"""轻量 HTML → Markdown 转换（知乎回答、公众号文章、通用网页正文），只依赖标准库。"""
from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK = {"p", "div", "section", "article", "blockquote", "figure", "figcaption", "table", "tr", "ul", "ol", "pre"}
_SKIP = {"script", "style", "noscript", "svg", "iframe", "button", "form", "nav", "footer", "header", "select"}
_HEAD = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ", "h5": "##### ", "h6": "###### "}


class _Converter(HTMLParser):
    def __init__(self, keep_images: bool):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.pre = 0
        self.keep_images = keep_images
        self.list_stack: list[list] = []  # [类型, 计数]
        self.href: str | None = None

    def _nl(self, n: int = 2):
        self.out.append("\n" * n)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in _HEAD:
            self._nl()
            self.out.append(_HEAD[tag])
        elif tag == "br":
            self.out.append("\n")
        elif tag in ("ul", "ol"):
            self.list_stack.append([tag, 0])
            self._nl(1)
        elif tag == "li":
            depth = max(len(self.list_stack) - 1, 0)
            if self.list_stack and self.list_stack[-1][0] == "ol":
                self.list_stack[-1][1] += 1
                bullet = f"{self.list_stack[-1][1]}. "
            else:
                bullet = "- "
            self.out.append("\n" + "  " * depth + bullet)
        elif tag == "pre":
            self.pre += 1
            self._nl()
            self.out.append("```\n")
        elif tag == "blockquote":
            self._nl()
            self.out.append("> ")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag == "img" and self.keep_images:
            alt = (a.get("alt") or "").strip()
            self.out.append(f"[图片{'：' + alt if alt else ''}]")
        elif tag == "a":
            self.href = a.get("href")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag in _BLOCK:
            self._nl()

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(self.skip - 1, 0)
            return
        if self.skip:
            return
        if tag in _HEAD:
            self._nl()
        elif tag in ("ul", "ol"):
            if self.list_stack:
                self.list_stack.pop()
            self._nl()
        elif tag == "pre":
            self.pre = max(self.pre - 1, 0)
            self.out.append("\n```")
            self._nl()
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag == "a":
            self.href = None
        elif tag in _BLOCK:
            self._nl()

    def handle_data(self, data):
        if self.skip:
            return
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
        self.out.append(data)


def html_to_markdown(html: str, keep_images: bool = False) -> str:
    conv = _Converter(keep_images)
    conv.feed(html)
    conv.close()
    text = "".join(conv.out)
    text = text.replace("​", "").replace("\xa0", " ")
    text = re.sub(r"\*\*\s*\*\*", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+(?![-\d])", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_main_html(html: str) -> str:
    """通用网页正文粗提取：优先 <article>/<main>，否则取文字最多的 <div>。"""
    for tag in ("article", "main"):
        m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", html, re.S | re.I)
        if m and len(re.sub(r"<[^>]+>", "", m.group(1))) > 200:
            return m.group(1)
    body = re.search(r"<body\b[^>]*>(.*)</body>", html, re.S | re.I)
    return body.group(1) if body else html


def element_by_id(html: str, el_id: str) -> str | None:
    """按标签配对截取 id=el_id 的元素内部 HTML（正则无法处理嵌套 div）。"""
    m = re.search(rf'<(\w+)\b[^>]*\bid=["\']{re.escape(el_id)}["\'][^>]*>', html, re.I)
    if not m:
        return None
    tag = m.group(1).lower()
    depth, pos = 1, m.end()
    pat = re.compile(rf"<(/?){tag}\b[^>]*?(/?)>", re.I)
    for t in pat.finditer(html, pos):
        if t.group(2):
            continue
        depth += -1 if t.group(1) else 1
        if depth == 0:
            return html[m.end():t.start()]
    return html[m.end():]


def meta_content(html: str, *names: str) -> str | None:
    for n in names:
        m = re.search(
            rf'<meta[^>]+(?:property|name)=["\']{re.escape(n)}["\'][^>]+content=["\']([^"\']*)["\']', html, re.I
        ) or re.search(
            rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{re.escape(n)}["\']', html, re.I
        )
        if m and m.group(1).strip():
            import html as _h
            return _h.unescape(m.group(1).strip())
    return None


def page_title(html: str) -> str | None:
    t = meta_content(html, "og:title", "twitter:title")
    if t:
        return t
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if m:
        import html as _h
        return _h.unescape(re.sub(r"\s+", " ", m.group(1))).strip() or None
    return None
