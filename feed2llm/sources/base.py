"""适配器共享的上下文与工具函数。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import requests

from .. import cookies, net


@dataclass
class Options:
    parts: str = ""              # B站分P选择："" = 链接指定的那一P；"all"；"1,3-5"
    lang: str | None = None      # 强制转写语种
    force_asr: bool = False      # 忽略平台字幕，强制本地转写
    keep_images: bool = False    # 图文里保留 [图片] 占位
    max_answers: int = 5         # 知乎问题页最多取几条回答


@dataclass
class Context:
    opts: Options = field(default_factory=Options)
    tmp: Path = Path(".")

    def session(self, platform: str, ua: str = net.UA_DESKTOP, referer: str | None = None) -> requests.Session:
        s = net.session(ua=ua, referer=referer)
        cookies.apply(s, platform)
        return s

    def logged_in(self, platform: str) -> bool:
        return bool(cookies.load(platform))


def extract_json_var(html: str, name: str) -> dict | None:
    """提取页面里 `window.X = {...}` 形式的 JSON，按括号配对截取，兼容 undefined。"""
    m = re.search(rf"{re.escape(name)}\s*=\s*", html)
    if not m:
        return None
    start = html.find("{", m.end())
    if start < 0:
        return None
    raw = _balanced(html, start)
    if raw is None:
        return None
    raw = re.sub(r"(?<=[:\[,])\s*undefined(?=\s*[,}\]])", "null", raw)
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _balanced(s: str, start: int) -> str | None:
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
            if depth == 0:
                return s[start:i + 1]
    return None


def find_dicts(obj, pred, limit: int = 50) -> list[dict]:
    """在嵌套 JSON 里找出所有满足条件的 dict（各平台页面数据结构经常变，按特征找比按路径取更稳）。"""
    out: list[dict] = []
    stack = [obj]
    while stack and len(out) < limit:
        cur = stack.pop()
        if isinstance(cur, dict):
            try:
                if pred(cur):
                    out.append(cur)
            except Exception:  # noqa: BLE001
                pass
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
    return out


def fmt_time(ts) -> str | None:
    """秒或毫秒时间戳 → 'YYYY-MM-DD HH:MM'。"""
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    if ts > 1e11:
        ts /= 1000
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def guess_ext(url: str, default: str = ".mp4") -> str:
    m = re.search(r"\.(m4a|m4s|mp3|mp4|aac|webm|flv|ogg|opus)(?:\?|$)", url, re.I)
    return "." + m.group(1).lower() if m else default
