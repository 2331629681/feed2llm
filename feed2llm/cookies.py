"""各平台登录 Cookie 的本地存储（<数据目录>/cookies/）。

两种来源：
- 浏览器开发者工具里复制的 Cookie 请求头字符串：`a=1; b=2`
- 浏览器插件导出的 Netscape 格式 cookies.txt
Cookie 只保存在本机，不会上传到任何地方。
"""
from __future__ import annotations

import json
import time
from http.cookiejar import MozillaCookieJar
from pathlib import Path

import requests

from . import config

DOMAINS = {
    "bilibili": ".bilibili.com",
    "douyin": ".douyin.com",
    "kuaishou": ".kuaishou.com",
    "xiaohongshu": ".xiaohongshu.com",
    "zhihu": ".zhihu.com",
    "youtube": ".youtube.com",
    "wechat_article": ".qq.com",
}
# 同一平台的附属域名也需要带上 Cookie
EXTRA_DOMAINS = {
    "douyin": (".iesdouyin.com",),
    "kuaishou": (".chenzhongtech.com", ".gifshow.com"),
}


def _dir() -> Path:
    p = config.data_dir() / "cookies"
    p.mkdir(parents=True, exist_ok=True)
    return p


def parse_header(text: str) -> dict[str, str]:
    text = text.strip()
    if text.lower().startswith("cookie:"):
        text = text[7:]
    out = {}
    for kv in text.split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def parse_netscape(path: Path, domain_hint: str | None = None) -> dict[str, str]:
    jar = MozillaCookieJar()
    jar.load(str(path), ignore_discard=True, ignore_expires=True)
    return {
        c.name: c.value for c in jar
        if not domain_hint or c.domain.lstrip(".").endswith(domain_hint.lstrip("."))
    }


def load(platform: str) -> dict[str, str]:
    f = _dir() / f"{platform}.json"
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data.get("cookies", {}) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(platform: str, cookies: dict[str, str]) -> Path:
    f = _dir() / f"{platform}.json"
    f.write_text(json.dumps({"saved_at": int(time.time()), "cookies": cookies}, ensure_ascii=False, indent=1),
                 encoding="utf-8")
    return f


def clear(platform: str) -> bool:
    f = _dir() / f"{platform}.json"
    if f.exists():
        f.unlink()
        return True
    return False


def import_value(platform: str, value: str) -> dict[str, str]:
    """value 可以是 Cookie 字符串或 cookies.txt 路径。"""
    p = Path(value.strip().strip('"'))
    if len(value) < 260 and p.is_file():
        cookies = parse_netscape(p, DOMAINS.get(platform))
    else:
        cookies = parse_header(value)
    if not cookies:
        raise ValueError("没有解析到任何 Cookie，请复制浏览器请求头里完整的 Cookie 值")
    save(platform, cookies)
    return cookies


def apply(sess: requests.Session, platform: str, cookies: dict[str, str] | None = None) -> None:
    cookies = load(platform) if cookies is None else cookies
    if not cookies:
        return
    for dom in (DOMAINS.get(platform, ""),) + EXTRA_DOMAINS.get(platform, ()):
        for k, v in cookies.items():
            sess.cookies.set(k, v, domain=dom or None, path="/")


def write_netscape(platform: str, dest: Path) -> Path | None:
    """给 yt-dlp 用：把已保存的 Cookie 写成 cookies.txt。"""
    cookies = load(platform)
    if not cookies:
        return None
    dom = DOMAINS.get(platform, "")
    lines = ["# Netscape HTTP Cookie File"]
    exp = int(time.time()) + 86400 * 30
    for k, v in cookies.items():
        lines.append(f"{dom}\tTRUE\t/\tTRUE\t{exp}\t{k}\t{v}")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest
