"""快手：优先移动端分享页（INIT_STATE），失败再试桌面端（__APOLLO_STATE__）。"""
from __future__ import annotations

import re
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import net
from ..model import Item, Part, SourceError
from ..util import log
from .base import Context, extract_json_var, find_dicts, fmt_time, guess_ext


def parse_id(url: str) -> str:
    qs = parse_qs(urlparse(url).query)
    for k in ("photoId", "shareObjectId"):
        if qs.get(k):
            return qs[k][0]
    m = re.search(r"/(?:short-video|photo|fw/photo|fw/long-video|long-video)/([0-9A-Za-z_-]{6,})", url)
    if not m:
        raise SourceError(f"无法从链接识别快手作品 ID：{url}")
    return m.group(1)


def _from_mobile(sess, url: str, pid: str) -> dict | None:
    r = net.fetch(sess, url)
    data = extract_json_var(r.text, "window.INIT_STATE") or extract_json_var(r.text, "window.__APOLLO_STATE__")
    if not data:
        return None
    hits = find_dicts(data, lambda d: isinstance(d.get("photo"), dict) and (
        d["photo"].get("mainMvUrls") or d["photo"].get("photoId") or d["photo"].get("caption") is not None))
    for h in hits:
        p = h["photo"]
        return {
            "caption": p.get("caption"), "author": p.get("userName"), "time": p.get("timestamp"),
            "duration": (p.get("duration") or 0) / 1000,
            "urls": [x.get("url") for x in (p.get("mainMvUrls") or []) if x.get("url")],
            "images": ((p.get("ext_params") or {}).get("atlas") or {}).get("list") or [],
            "likes": p.get("likeCount"),
        }
    return None


def _from_desktop(sess, pid: str) -> dict | None:
    r = net.fetch(sess, f"https://www.kuaishou.com/short-video/{pid}")
    data = extract_json_var(r.text, "window.__APOLLO_STATE__")
    if not data:
        return None
    client = data.get("defaultClient") or data
    photo = next((v for k, v in client.items() if k.startswith("VisionVideoDetailPhoto:")), None)
    if not photo:
        return None
    author = next((v for k, v in client.items() if k.startswith("VisionVideoDetailAuthor:")), {}) or {}
    return {
        "caption": photo.get("caption"), "author": author.get("name"), "time": photo.get("timestamp"),
        "duration": (photo.get("duration") or 0) / 1000,
        "urls": [u for u in (photo.get("photoUrl"), photo.get("photoH265Url")) if u],
        "images": [], "likes": photo.get("realLikeCount"),
    }


@net.retry(times=3, delay=2)
def _load(ctx: Context, url: str, pid: str) -> dict:
    mob = ctx.session("kuaishou", ua=net.UA_MOBILE)
    try:
        info = _from_mobile(mob, url, pid)
        if info and (info["urls"] or info["images"]):
            return info
    except Exception as e:  # noqa: BLE001
        log.debug(f"快手移动端页面解析失败：{e}")
    desk = ctx.session("kuaishou", referer="https://www.kuaishou.com/")
    info = _from_desktop(desk, pid)
    if info and info["urls"]:
        return info
    raise net.RetryableError("快手页面没有返回作品数据（可能触发了滑块验证，可尝试 feed2llm cookie kuaishou 设置登录 Cookie）")


def _download(sess, urls: list[str], stem: str, dest_dir: Path) -> Path:
    return net.download(urls, dest_dir / f"{stem}{guess_ext(urls[0])}", sess, label="音频")


def fetch(url: str, ctx: Context) -> Item:
    pid = parse_id(url)
    info = _load(ctx, url, pid)
    caption = (info.get("caption") or "").strip()
    item = Item(
        platform="kuaishou", id=pid, url=f"https://www.kuaishou.com/short-video/{pid}",
        title=caption.split("\n")[0][:60] or f"快手作品 {pid}", author=info.get("author"),
        published=fmt_time(info.get("time")), description=caption or None, meta={"点赞": info.get("likes")},
    )
    if info["images"] and not info["urls"]:
        item.meta["类型"] = f"图集（{len(info['images'])} 张图）"
        return item
    part = Part(duration=info.get("duration") or None)
    sess = ctx.session("kuaishou", ua=net.UA_MOBILE, referer="https://www.kuaishou.com/")
    part.audio_fetcher = partial(_download, sess, info["urls"], f"kuaishou_{pid}")
    item.parts.append(part)
    return item
