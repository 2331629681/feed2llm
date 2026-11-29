"""通用通道：yt-dlp（YouTube 及上千个视频站）→ 取字幕或最小音频流；不是视频就按网页正文提取。"""
from __future__ import annotations

import hashlib
import shutil
from functools import partial
from pathlib import Path

from .. import config, cookies, net, subtitles
from ..htmltext import extract_main_html, html_to_markdown, meta_content, page_title
from ..model import Item, Part, SourceError
from ..resolver import classify
from ..util import Progress, log
from .base import Context, fmt_time

_LANG_PREF = ("zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "zh-HK", "en", "en-US", "en-GB", "ja")
_SUB_EXT_PREF = ("json3", "vtt", "srv3", "srt")
# 音频尽量小，但低于 ~45kbps 的"超低码率"流会明显拉低识别准确率
_AUDIO_FORMAT = "worstaudio[abr>=45]/worstaudio/worst[acodec!=none]/worst"


class _YdlLogger:
    def debug(self, msg):
        if not msg.startswith("[download]"):
            log.debug(f"yt-dlp: {msg}")

    def info(self, msg):
        log.debug(f"yt-dlp: {msg}")

    def warning(self, msg):
        log.debug(f"yt-dlp 警告: {msg}")

    def error(self, msg):
        log.debug(f"yt-dlp 错误: {msg}")


def _base_opts(url: str) -> dict:
    opts = {
        "quiet": True, "no_warnings": True, "noprogress": True, "logger": _YdlLogger(),
        "noplaylist": True, "socket_timeout": 20, "retries": 5, "fragment_retries": 5,
        "extractor_retries": 3, "concurrent_fragment_downloads": 4,
        "proxy": net.get_proxy() or "",
    }
    # YouTube 的签名/n 参数挑战需要 JS 运行时，yt-dlp 默认只启用 deno，这里把本机有的都启用
    runtimes = {name: {} for name in ("deno", "node", "bun") if shutil.which(name)}
    if runtimes:
        opts["js_runtimes"] = runtimes
    plat = classify(url)
    if plat in cookies.DOMAINS:
        cf = cookies.write_netscape(plat, config.tmp_dir() / f"ydl_cookies_{plat}.txt")
        if cf:
            opts["cookiefile"] = str(cf)
    return opts


def _pick_subtitle(info: dict):
    """人工字幕优先（任意语言按偏好排序）；自动字幕只用原语种，机翻的其他语种不要。"""
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat" and v}
    auto = info.get("automatic_captions") or {}
    orig = (info.get("language") or "").split("-")[0] or None

    def rank(lang: str) -> int:
        if orig and lang.split("-")[0] == orig:
            return -1
        return _LANG_PREF.index(lang) if lang in _LANG_PREF else 99

    if manual:
        lang = sorted(manual, key=rank)[0]
        return lang, manual[lang], "CC字幕"
    for key in ([f"{orig}-orig", orig] if orig else []) + [k for k in auto if k.endswith("-orig")]:
        if key and auto.get(key):
            return key, auto[key], "自动字幕"
    return None


def _sub_segments(ydl, fmts: list[dict]):
    by_ext = {f.get("ext"): f for f in fmts if f.get("url")}
    for ext in _SUB_EXT_PREF:
        f = by_ext.get(ext)
        if not f:
            continue
        try:
            text = ydl.urlopen(f["url"]).read().decode("utf-8", "replace")
            segs = subtitles.parse_any(text, ext if ext != "srv3" else "vtt")
            if segs:
                return segs
        except Exception as e:  # noqa: BLE001
            log.debug(f"字幕 {ext} 下载失败：{e}")
    return None


def _download_audio(url: str, stem: str, dest_dir: Path) -> Path:
    import yt_dlp

    prog: dict[str, Progress] = {}

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            p = prog.get("p") or prog.setdefault("p", Progress("音频", total))
            p.total = total or p.total
            p.set(d.get("downloaded_bytes") or 0)
        elif d.get("status") == "finished" and "p" in prog:
            prog.pop("p").close()

    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {**_base_opts(url), "format": _AUDIO_FORMAT, "progress_hooks": [hook],
            "outtmpl": str(dest_dir / f"{stem}.%(ext)s"), "overwrites": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    reqs = info.get("requested_downloads") or []
    path = Path(reqs[0]["filepath"]) if reqs and reqs[0].get("filepath") else None
    if not path or not path.exists():
        found = sorted(dest_dir.glob(f"{stem}.*"))
        if not found:
            raise SourceError("yt-dlp 没有下载到音频文件")
        path = found[0]
    return path


def _from_ytdlp(url: str, ctx: Context) -> Item | None:
    import yt_dlp
    from yt_dlp.utils import DownloadError

    try:
        with yt_dlp.YoutubeDL({**_base_opts(url), "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("_type") == "playlist" or info.get("entries") is not None:
                raise SourceError("这是一个合集/播放列表链接，请粘贴其中单个视频的链接")
            sub = None if ctx.opts.force_asr else _pick_subtitle(info)
            segs = _sub_segments(ydl, sub[1]) if sub else None
    except DownloadError as e:
        msg = str(e)
        if "Unsupported URL" in msg or "No video formats" in msg or "no suitable" in msg.lower():
            return None
        if "Sign in to confirm" in msg or "bot" in msg.lower():
            raise SourceError("YouTube 要求验证身份，请用 feed2llm cookie youtube <cookies.txt> 导入登录 Cookie")
        raise SourceError(f"yt-dlp 解析失败：{msg.replace('ERROR: ', '')[:300]}")

    extractor = (info.get("extractor_key") or info.get("extractor") or "").lower()
    platform = "youtube" if "youtube" in extractor else classify(url)
    if platform not in ("youtube", "bilibili", "zhihu"):
        platform = "generic"
    item = Item(
        platform=platform, id=str(info.get("id") or hashlib.md5(url.encode()).hexdigest()[:12]),
        url=info.get("webpage_url") or url, title=info.get("title") or "未命名",
        author=info.get("uploader") or info.get("channel"),
        published=fmt_time(info.get("timestamp")) or _ymd(info.get("upload_date")),
        description=(info.get("description") or "").strip() or None,
        meta={"来源站点": info.get("extractor_key"), "播放": info.get("view_count")},
    )
    part = Part(duration=info.get("duration"))
    if segs:
        part.segments, part.text_source = segs, f"{sub[2]}（{sub[0]}）"
    else:
        part.audio_fetcher = partial(_download_audio, item.url, f"{platform}_{item.id}")
    item.parts.append(part)
    return item


def _ymd(s: str | None) -> str | None:
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if s and len(s) == 8 and s.isdigit() else None


def _from_html(url: str, ctx: Context) -> Item:
    sess = ctx.session(classify(url))
    r = net.fetch(sess, url)
    ctype = r.headers.get("Content-Type", "")
    if "html" not in ctype and "xml" not in ctype:
        raise SourceError(f"不支持的内容类型：{ctype or '未知'}")
    page = r.text
    body = html_to_markdown(extract_main_html(page), keep_images=ctx.opts.keep_images)
    if len(body) < 80:
        raise SourceError("网页里没有提取到有效正文（可能需要登录或由 JavaScript 动态渲染）")
    return Item(
        platform="generic", id=hashlib.md5(r.url.encode()).hexdigest()[:12], url=r.url,
        title=page_title(page) or url, author=meta_content(page, "author", "og:site_name"),
        description=meta_content(page, "description", "og:description"), body=body,
    )


def fetch(url: str, ctx: Context) -> Item:
    item = _from_ytdlp(url, ctx)
    if item:
        return item
    log.debug("yt-dlp 不支持该链接，按网页正文提取")
    return _from_html(url, ctx)
