"""抖音：走 iesdouyin 分享页（移动端 SSR，无需签名），视频/图文都支持。"""
from __future__ import annotations

import re
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import net, subtitles
from ..model import Item, Part, Seg, SourceError
from ..util import log
from .base import Context, extract_json_var, find_dicts, fmt_time, guess_ext


def parse_id(url: str) -> str:
    qs = parse_qs(urlparse(url).query)
    for k in ("modal_id", "aweme_id", "vid"):
        if qs.get(k, [""])[0].isdigit():
            return qs[k][0]
    m = re.search(r"/(?:video|note|slides|share/video|share/note|share/slides)/(\d{15,21})", url)
    if not m:
        raise SourceError(f"无法从链接识别抖音作品 ID：{url}")
    return m.group(1)


@net.retry(times=3, delay=2)
def _load_item(sess, aweme_id: str) -> dict:
    last_html = ""
    for kind in ("video", "note"):
        r = net.fetch(sess, f"https://www.iesdouyin.com/share/{kind}/{aweme_id}/")
        last_html = r.text
        data = extract_json_var(r.text, "window._ROUTER_DATA")
        if not data:
            continue
        items = find_dicts(data, lambda d: isinstance(d.get("item_list"), list))
        for holder in items:
            for it in holder["item_list"]:
                if str(it.get("aweme_id")) == aweme_id or len(holder["item_list"]) == 1:
                    return it
        filtered = find_dicts(data, lambda d: d.get("filter_list"))
        if filtered:
            reason = (filtered[0]["filter_list"][0] or {}).get("filter_reason") or ""
            if "NOT_EXIST" in reason:
                raise SourceError("作品不存在（ID 有误或已被删除）")
            raise SourceError(f"作品设为私密或因审核不可见（{reason or '未知原因'}）")
    if "验证" in last_html or "captcha" in last_html.lower():
        raise net.RetryableError("触发抖音验证码")
    raise net.RetryableError("分享页里没有找到作品数据")


def _caption_segments(sess, video: dict) -> list[Seg] | None:
    """部分视频带有平台自动字幕（cla_info），能拿到就省去转写。"""
    infos = ((video.get("cla_info") or {}).get("caption_infos")) or []
    for info in infos:
        url = info.get("url") or ((info.get("url_list") or [None])[0])
        if not url:
            continue
        try:
            data = net.fetch(sess, url).json()
            utts = data.get("utterances") or data.get("captions") or []
            segs = [Seg(u.get("start_time", 0) / 1000, u.get("end_time", 0) / 1000, (u.get("text") or "").strip())
                    for u in utts if (u.get("text") or "").strip()]
            if segs:
                return subtitles.dedupe(segs)
        except Exception as e:  # noqa: BLE001
            log.debug(f"抖音字幕获取失败：{e}")
    return None


def _audio_urls(it: dict) -> tuple[list[str], str]:
    """抖音没有独立音轨。若背景音乐就是作者"原声"且时长一致，它就是这条视频的音频（mp3，体积最小）；
    否则退回最低码率的视频文件（短视频一般只有几 MB）。"""
    video = it.get("video") or {}
    dur = (video.get("duration") or it.get("duration") or 0) / 1000
    music = it.get("music") or {}
    mdur = music.get("duration") or 0
    if "原声" in (music.get("title") or "") and mdur and abs(mdur - dur) <= 2:
        urls = (music.get("play_url") or {}).get("url_list") or []
        if urls:
            return urls, ".mp3"
    cands = []
    for br in video.get("bit_rate") or []:
        pa = br.get("play_addr") or {}
        if pa.get("url_list"):
            cands.append((br.get("bit_rate") or 1 << 30, pa["url_list"]))
    if cands:
        return min(cands, key=lambda x: x[0])[1], ".mp4"
    urls = ((video.get("play_addr") or {}).get("url_list")) or []
    urls = [u.replace("playwm", "play") for u in urls]
    if not urls:
        raise SourceError("没有拿到视频地址")
    return urls, ".mp4"


def _download(sess, it: dict, stem: str, dest_dir: Path) -> Path:
    urls, ext = _audio_urls(it)
    return net.download(urls, dest_dir / f"{stem}{ext if ext != '.mp4' else guess_ext(urls[0])}", sess, label="音频")


def fetch(url: str, ctx: Context) -> Item:
    aweme_id = parse_id(url)
    sess = ctx.session("douyin", ua=net.UA_MOBILE, referer="https://www.douyin.com/")
    it = _load_item(sess, aweme_id)
    desc = (it.get("desc") or "").strip()
    author = (it.get("author") or {}).get("nickname")
    stats = it.get("statistics") or {}
    item = Item(
        platform="douyin", id=aweme_id, url=f"https://www.douyin.com/video/{aweme_id}",
        title=(desc.split("\n")[0][:60] or f"抖音作品 {aweme_id}"), author=author,
        published=fmt_time(it.get("create_time")), description=desc or None,
        meta={"点赞": stats.get("digg_count"), "评论": stats.get("comment_count")},
    )
    images = it.get("images") or []
    if images:
        item.meta["类型"] = f"图文（{len(images)} 张图）"
        texts = [im.get("description") or "" for im in images if isinstance(im, dict)]
        item.body = "\n\n".join(t for t in texts if t.strip()) or None
        # 图文作品配乐不是内容本身，不转写
        return item

    video = it.get("video") or {}
    part = Part(duration=(video.get("duration") or 0) / 1000 or None)
    if not ctx.opts.force_asr:
        segs = _caption_segments(sess, video)
        if segs:
            part.segments, part.text_source = segs, "抖音自动字幕"
    if part.segments is None:
        part.audio_fetcher = partial(_download, sess, it, f"douyin_{aweme_id}")
    item.parts.append(part)
    return item
