"""小红书：解析笔记页 __INITIAL_STATE__，图文取正文，视频取最小码率的流转写。
xsec_token 是访问笔记的凭证，分享链接里自带，必须原样保留。"""
from __future__ import annotations

import re
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import net
from ..model import Item, Part, SourceError
from ..util import log
from .base import Context, extract_json_var, find_dicts, fmt_time

_TOPIC_RE = re.compile(r"#([^#\[\n]+)\[话题\]#")


def parse_id(url: str) -> str:
    m = re.search(r"/(?:explore|discovery/item|item|note)/([0-9a-f]{24})", url)
    if not m:
        raise SourceError(f"无法从链接识别小红书笔记 ID：{url}")
    return m.group(1)


def _page_url(url: str, nid: str) -> str:
    qs = parse_qs(urlparse(url).query)
    token = qs.get("xsec_token", [""])[0]
    src = qs.get("xsec_source", ["pc_share"])[0]
    if not token:
        log.debug("链接里没有 xsec_token，可能无法访问（请使用 App 里的“复制链接”）")
        return f"https://www.xiaohongshu.com/explore/{nid}"
    return f"https://www.xiaohongshu.com/explore/{nid}?xsec_token={token}&xsec_source={src}"


@net.retry(times=3, delay=2)
def _load_note(ctx: Context, url: str, nid: str) -> dict:
    sess = ctx.session("xiaohongshu", referer="https://www.xiaohongshu.com/")
    r = net.fetch(sess, _page_url(url, nid))
    final = r.url
    hint = "" if ctx.logged_in("xiaohongshu") else "；请在浏览器登录小红书后执行 feed2llm cookie xiaohongshu \"<Cookie>\" 导入登录态"
    if "/404/sec_" in final or "sec_" in final.split("?")[0]:
        # 未登录访客缺少 JS 生成的 a1 等设备指纹 Cookie，会被安全策略直接重定向
        raise SourceError(f"被小红书安全策略拦截（未登录访客无法直接读取笔记{hint}）")
    if "/404" in final or "website-login" in final or "/login" in final:
        raise SourceError(f"小红书拒绝访问该笔记（链接失效、笔记私密或需要登录{hint}）")
    state = extract_json_var(r.text, "window.__INITIAL_STATE__")
    if not state:
        raise net.RetryableError("笔记页没有数据（可能触发了验证）")
    notes = find_dicts(state, lambda d: isinstance(d.get("note"), dict) and d["note"].get("noteId") == nid)
    if notes:
        return notes[0]["note"]
    notes = find_dicts(state, lambda d: d.get("noteId") == nid and ("desc" in d or "title" in d))
    if notes:
        return notes[0]
    raise SourceError("笔记不存在或已被删除")


def _video_urls(note: dict) -> list[str]:
    streams = ((note.get("video") or {}).get("media") or {}).get("stream") or {}
    cands = []
    for codec in ("h264", "h265", "av1", "h266"):
        for s in streams.get(codec) or []:
            urls = [s.get("masterUrl")] + list(s.get("backupUrls") or [])
            urls = [u for u in urls if u]
            if urls:
                # h265/av1 体积更小，但 PyAV 只解音轨，编码无所谓
                cands.append((s.get("size") or 1 << 40, urls))
    if cands:
        return min(cands, key=lambda x: x[0])[1]
    key = ((note.get("video") or {}).get("consumer") or {}).get("originVideoKey")
    if key:
        return [f"https://sns-video-bd.xhscdn.com/{key}"]
    return []


def _download(sess, urls: list[str], stem: str, dest_dir: Path) -> Path:
    return net.download(urls, dest_dir / f"{stem}.mp4", sess, label="音频")


def fetch(url: str, ctx: Context) -> Item:
    nid = parse_id(url)
    note = _load_note(ctx, url, nid)
    desc = _TOPIC_RE.sub(r"#\1", note.get("desc") or "").strip()
    tags = [t.get("name") for t in note.get("tagList") or [] if t.get("name")]
    interact = note.get("interactInfo") or {}
    item = Item(
        platform="xiaohongshu", id=nid, url=f"https://www.xiaohongshu.com/explore/{nid}",
        title=(note.get("title") or desc.split("\n")[0][:40] or f"小红书笔记 {nid}").strip(),
        author=(note.get("user") or {}).get("nickname") or (note.get("user") or {}).get("nickName"),
        published=fmt_time(note.get("time")),
        body=desc or None,
        meta={"点赞": interact.get("likedCount"), "收藏": interact.get("collectedCount"),
              "标签": "、".join(tags) or None, "IP属地": note.get("ipLocation")},
    )
    if note.get("type") == "video":
        urls = _video_urls(note)
        if not urls:
            raise SourceError("视频笔记没有拿到播放地址")
        dur = ((note.get("video") or {}).get("capa") or {}).get("duration")
        sess = ctx.session("xiaohongshu", referer="https://www.xiaohongshu.com/")
        item.parts.append(Part(duration=dur, audio_fetcher=partial(_download, sess, urls, f"xhs_{nid}")))
    else:
        n = len(note.get("imageList") or [])
        if n:
            item.meta["类型"] = f"图文（{n} 张图）"
    return item
