"""B站：CC/AI 字幕优先；无字幕时只下载 DASH 里码率最低的音频流（通常 30216 / 64kbps）。"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from .. import cookies, net, subtitles
from ..model import Item, Part, SourceError
from ..util import log
from .base import Context, fmt_time

API = "https://api.bilibili.com"
REFERER = "https://www.bilibili.com/"

_MIXIN = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14,
          39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6,
          63, 57, 62, 11, 36, 20, 34, 44, 52]
_SUB_PREF = ("zh-CN", "zh-Hans", "zh", "ai-zh", "zh-Hant", "zh-TW", "zh-HK", "en", "ai-en", "en-US")

_lock = threading.Lock()
_wbi_key: tuple[str, float] | None = None


# ---------- WBI 签名 ----------
def mixin_key(img_key: str, sub_key: str) -> str:
    orig = img_key + sub_key
    return "".join(orig[i] for i in _MIXIN if i < len(orig))[:32]


def wbi_sign(params: dict, key: str, ts: int | None = None) -> dict:
    p = dict(params)
    p["wts"] = int(ts if ts is not None else time.time())
    p = {k: re.sub(r"[!'()*]", "", str(v)) for k, v in sorted(p.items())}
    query = urlencode(p)
    p["w_rid"] = hashlib.md5((query + key).encode()).hexdigest()
    return p


def _get_wbi_key(sess: requests.Session) -> str:
    global _wbi_key
    with _lock:
        if _wbi_key and time.time() - _wbi_key[1] < 3600:
            return _wbi_key[0]
        data = sess.get(f"{API}/x/web-interface/nav", timeout=15).json().get("data") or {}
        img = data.get("wbi_img") or {}
        stem = lambda u: u.rsplit("/", 1)[-1].split(".")[0]  # noqa: E731
        if not img.get("img_url"):
            raise net.RetryableError("获取 WBI 密钥失败")
        key = mixin_key(stem(img["img_url"]), stem(img["sub_url"]))
        _wbi_key = (key, time.time())
        return key


# ---------- 会话 ----------
def make_session(ctx: Context) -> requests.Session:
    s = ctx.session("bilibili", referer=REFERER)
    s.headers["Origin"] = "https://www.bilibili.com"
    if "buvid3" not in s.cookies:
        try:
            d = s.get(f"{API}/x/frontend/finger/spi", timeout=10).json().get("data") or {}
            s.cookies.set("buvid3", d.get("b_3", ""), domain=".bilibili.com")
            s.cookies.set("buvid4", d.get("b_4", ""), domain=".bilibili.com")
            s.cookies.set("b_nut", str(int(time.time())), domain=".bilibili.com")
        except (requests.RequestException, ValueError) as e:
            log.debug(f"获取 buvid 失败（不影响大部分功能）：{e}")
    return s


@net.retry(times=4, delay=1.5)
def _api(sess: requests.Session, path: str, params: dict, signed: bool = False) -> dict:
    if signed:
        params = wbi_sign(params, _get_wbi_key(sess))
    r = sess.get(API + path, params=params, timeout=15)
    if r.status_code == 412:
        raise net.RetryableError("请求被 B站风控拦截（412）")
    r.raise_for_status()
    j = r.json()
    code = j.get("code", 0)
    if code == -352 or code == -412:
        raise net.RetryableError(f"B站风控校验（{code}）")
    if code != 0:
        raise SourceError(_explain(code, j.get("message")))
    return j.get("data") or j.get("result") or {}


def _explain(code: int, msg: str | None) -> str:
    return {
        -404: "视频不存在或已被删除",
        62002: "视频不可见（已删除或仅自己可见）",
        62004: "视频审核中",
        62012: "视频仅 UP 主自己可见",
        -403: "没有权限访问（可能是大会员/充电专属，请先 feed2llm login）",
        -101: "需要登录，请先运行 feed2llm login",
    }.get(code, f"B站接口返回错误 {code}：{msg}")


# ---------- 链接解析 ----------
def parse_id(url: str) -> tuple[dict, int | None]:
    """返回 ({'bvid': ...} 或 {'aid': ...}, 分P序号)。"""
    u = urlparse(url)
    qs = parse_qs(u.query)
    p = int(qs["p"][0]) if qs.get("p", [""])[0].isdigit() else None
    if m := re.search(r"(BV1[0-9A-Za-z]{9})", url):
        return {"bvid": m.group(1)}, p
    if m := re.search(r"/av(\d+)|[?&]aid=(\d+)", url, re.I):
        return {"aid": m.group(1) or m.group(2)}, p
    if re.search(r"/bangumi/|/cheese/", u.path):
        raise SourceError("番剧/课程链接请直接交给 yt-dlp 通道处理")  # registry 会改走 generic
    raise SourceError(f"无法从链接中识别 B站视频号：{url}")


def select_parts(spec: str, total: int, url_p: int | None) -> list[int]:
    """spec: ''（默认：链接指定的P，否则第1P）/ 'all' / '1,3-5'。返回 1 起始的序号。"""
    spec = (spec or "").strip().lower()
    if not spec:
        return [min(max(url_p or 1, 1), total)]
    if spec == "all":
        return list(range(1, total + 1))
    out: list[int] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if "-" in chunk:
            a, b = chunk.split("-", 1)
            out += range(int(a or 1), int(b or total) + 1)
        elif chunk.isdigit():
            out.append(int(chunk))
    return [i for i in dict.fromkeys(out) if 1 <= i <= total] or [1]


# ---------- 字幕 ----------
def _pick_subtitle(subs: list[dict]) -> dict | None:
    subs = [s for s in subs if s.get("subtitle_url")]
    if not subs:
        return None
    rank = {lan: i for i, lan in enumerate(_SUB_PREF)}
    return sorted(subs, key=lambda s: rank.get(s.get("lan", ""), 50 if s.get("lan", "").startswith("ai-") else 40))[0]


def fetch_subtitle(sess, vid: dict, cid: int, duration: float | None):
    data = _api(sess, "/x/player/wbi/v2", {**vid, "cid": cid}, signed=True)
    info = data.get("subtitle") or {}
    sub = _pick_subtitle(info.get("subtitles") or [])
    if not sub:
        return None, bool(data.get("need_login_subtitle"))
    url = sub["subtitle_url"]
    url = "https:" + url if url.startswith("//") else url
    segs = subtitles.parse_bilibili(net.fetch(sess, url).json())
    # 历史上接口偶尔串台返回别的视频的字幕，用时长做一次校验
    if duration and segs and segs[-1].end > duration * 1.15 + 30:
        log.warning("字幕时长与视频不符，疑似接口串台，已丢弃改用转写")
        return None, False
    kind = "AI字幕" if sub.get("lan", "").startswith("ai-") or sub.get("ai_type") else "CC字幕"
    return (segs, f"{kind}（{sub.get('lan_doc') or sub.get('lan')}）"), False


# ---------- 音频 ----------
def _audio_urls(sess, vid: dict, cid: int) -> tuple[list[str], str]:
    data = _api(sess, "/x/player/wbi/playurl",
                {**vid, "cid": cid, "fnval": 16, "fnver": 0, "fourk": 0, "qn": 32}, signed=True)
    dash = data.get("dash") or {}
    audios = list(dash.get("audio") or [])
    if audios:
        a = min(audios, key=lambda x: x.get("bandwidth") or 1 << 30)
        urls = [a.get("baseUrl") or a.get("base_url")] + list(a.get("backupUrl") or a.get("backup_url") or [])
        log.debug(f"音频流 id={a.get('id')} {a.get('bandwidth', 0) // 1000}kbps {a.get('codecs')}")
        return [u for u in urls if u], ".m4a"
    durl = data.get("durl") or []
    if durl:
        log.warning("该视频是老式整段格式，没有独立音频流，只能下载最低画质的整段文件")
        d = durl[0]
        return [d.get("url")] + list(d.get("backup_url") or []), ".flv"
    raise SourceError("没有拿到可下载的音频流")


def _download_audio(sess, vid: dict, cid: int, stem: str, dest_dir: Path) -> Path:
    urls, ext = _audio_urls(sess, vid, cid)
    dest = dest_dir / f"{stem}{ext}"
    return net.download(urls, dest, sess, label="音频", headers={"Referer": REFERER})


# ---------- 主流程 ----------
def fetch(url: str, ctx: Context) -> Item:
    vid, url_p = parse_id(url)
    sess = make_session(ctx)
    view = _api(sess, "/x/web-interface/view", vid)
    vid = {"bvid": view["bvid"]} if view.get("bvid") else vid
    pages = view.get("pages") or [{"cid": view["cid"], "part": view.get("title"), "duration": view.get("duration")}]
    picks = select_parts(ctx.opts.parts, len(pages), url_p)
    if len(pages) > 1 and not ctx.opts.parts:
        log.info(f"  该视频共 {len(pages)}P，当前只处理第 {picks[0]}P（全部处理加 --parts all）")

    stat = view.get("stat") or {}
    item = Item(
        platform="bilibili",
        id=vid.get("bvid") or f"av{vid.get('aid')}",
        url=f"https://www.bilibili.com/video/{vid.get('bvid') or 'av' + str(vid.get('aid'))}",
        title=view.get("title", ""),
        author=(view.get("owner") or {}).get("name"),
        published=fmt_time(view.get("pubdate")),
        description=(view.get("desc") or "").strip() or None,
        meta={"播放": stat.get("view"), "分区": view.get("tname")},
    )
    if picks != [1] or len(pages) > 1:
        item.id += "_p" + (str(picks[0]) if len(picks) == 1 else "all" if len(picks) == len(pages) else f"{len(picks)}parts")

    login_hint = False
    for i in picks:
        pg = pages[i - 1]
        cid, dur = pg["cid"], pg.get("duration")
        part = Part(title=pg.get("part") if len(pages) > 1 else "", duration=dur)
        if not ctx.opts.force_asr:
            try:
                got, need_login = fetch_subtitle(sess, vid, cid, dur)
                login_hint |= need_login
                if got:
                    part.segments, part.text_source = got
            except (SourceError, requests.RequestException, ValueError, net.RetryableError) as e:
                log.debug(f"字幕获取失败：{e}")
        if part.segments is None:
            part.audio_fetcher = partial(_download_audio, sess, vid, cid, f"{item.id}_{i}")
        item.parts.append(part)

    if any(p.segments is None for p in item.parts) and not ctx.logged_in("bilibili"):
        log.info("  没有公开字幕。提示：运行 `feed2llm login` 登录后可直接拿 B站 AI 字幕，秒出结果")
    elif login_hint:
        log.info("  该视频字幕需要登录才能获取，运行 `feed2llm login` 后更快")
    return item


# ---------- 扫码登录 ----------
def qr_login(show_qr) -> dict[str, str]:
    """show_qr(url) 负责展示二维码。成功后返回并保存 Cookie。"""
    s = net.session(referer=REFERER)
    gen = s.get("https://passport.bilibili.com/x/passport-login/web/qrcode/generate", timeout=15).json()["data"]
    show_qr(gen["url"])
    key = gen["qrcode_key"]
    last = None
    deadline = time.time() + 180
    while time.time() < deadline:
        time.sleep(2)
        r = s.get("https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                  params={"qrcode_key": key}, timeout=15)
        d = r.json().get("data") or {}
        code = d.get("code")
        if code != last:
            msg = {86101: "等待扫码…", 86090: "已扫码，请在手机上确认登录"}.get(code)
            if msg:
                log.info(msg)
            last = code
        if code == 0:
            jar = {c.name: c.value for c in s.cookies if "bilibili" in (c.domain or "")}
            if "SESSDATA" not in jar and d.get("url"):
                q = parse_qs(urlparse(d["url"]).query)
                jar.update({k: v[0] for k, v in q.items() if k in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5")})
            cookies.save("bilibili", jar)
            return jar
        if code == 86038:
            raise SourceError("二维码已过期，请重新运行 feed2llm login")
    raise SourceError("扫码超时")
