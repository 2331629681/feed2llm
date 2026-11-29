"""微信公众号文章：直接解析 mp.weixin.qq.com 页面的 #js_content。"""
from __future__ import annotations

import hashlib
import html as _html
import re

from .. import net
from ..htmltext import element_by_id, html_to_markdown, meta_content
from ..model import Item, SourceError
from .base import Context, fmt_time


def _js_var(page: str, name: str) -> str | None:
    m = re.search(rf'var\s+{name}\s*=\s*(?:htmlDecode\()?\s*["\']([^"\']*)["\']', page)
    return _html.unescape(m.group(1)).strip() if m and m.group(1).strip() else None


@net.retry(times=3, delay=2)
def fetch(url: str, ctx: Context) -> Item:
    sess = ctx.session("wechat_article")
    page = net.fetch(sess, url).text
    if "环境异常" in page or "wappoc_appmsgcaptcha" in page:
        raise net.RetryableError("微信触发了环境验证")
    content = element_by_id(page, "js_content")
    if not content:
        if "该内容已被发布者删除" in page or "此内容因违规无法查看" in page:
            raise SourceError("文章已被删除或因违规无法查看")
        raise SourceError("没有解析到文章正文（可能是图片/视频类消息或链接已失效）")
    content = re.sub(r'<img[^>]+data-src=', '<img src=', content)
    title = meta_content(page, "og:title") or _js_var(page, "msg_title") or "公众号文章"
    m = re.search(r"/s/([0-9A-Za-z_-]{10,})", url)
    aid = m.group(1) if m else hashlib.md5(url.encode()).hexdigest()[:12]
    ct = re.search(r'var\s+ct\s*=\s*["\']?(\d{9,})', page)
    return Item(
        platform="wechat_article", id=aid, url=url, title=title,
        author=_js_var(page, "nickname") or meta_content(page, "og:article:author"),
        published=fmt_time(ct.group(1)) if ct else None,
        description=meta_content(page, "og:description", "description"),
        body=html_to_markdown(content, keep_images=ctx.opts.keep_images),
    )
