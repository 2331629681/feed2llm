"""字幕格式解析（B站 JSON / YouTube json3 / VTT / SRT）与分段排版。"""
from __future__ import annotations

import html
import json
import re

from .model import Seg
from .util import fmt_ts

_TAG_RE = re.compile(r"<[^>]+>")
_TIME_RE = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_CJK_RE = re.compile(r"[㐀-鿿぀-ヿ가-힯]")
_SENT_END = tuple("。！？!?….;；")


def parse_bilibili(data: dict | str) -> list[Seg]:
    if isinstance(data, str):
        data = json.loads(data)
    return [
        Seg(float(x.get("from", 0)), float(x.get("to", 0)), x.get("content", "").strip())
        for x in data.get("body", []) if x.get("content", "").strip()
    ]


def parse_json3(data: dict | str) -> list[Seg]:
    if isinstance(data, str):
        data = json.loads(data)
    out = []
    for ev in data.get("events", []):
        if ev.get("aAppend") or "segs" not in ev:
            continue
        text = "".join(s.get("utf8", "") for s in ev["segs"]).replace("\n", " ").strip()
        if not text:
            continue
        start = ev.get("tStartMs", 0) / 1000
        out.append(Seg(start, start + ev.get("dDurationMs", 0) / 1000, text))
    return dedupe(out)


def _t(m: re.Match) -> float:
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_vtt(text: str) -> list[Seg]:
    """VTT/SRT 通用解析。YouTube 自动字幕是"滚动式"的，每条都重复上一条的内容，这里逐行去重。"""
    out: list[Seg] = []
    seen_tail: list[str] = []
    for block in re.split(r"\r?\n\s*\r?\n", text.replace("﻿", "")):
        lines = [l for l in block.strip().splitlines() if l.strip()]
        idx = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if idx is None:
            continue
        times = list(_TIME_RE.finditer(lines[idx]))
        if len(times) < 2:
            continue
        start, end = _t(times[0]), _t(times[1])
        new_lines = []
        for raw in lines[idx + 1:]:
            line = html.unescape(_TAG_RE.sub("", raw)).strip()
            if not line or line in seen_tail:
                continue
            new_lines.append(line)
        if not new_lines:
            continue
        seen_tail = (seen_tail + new_lines)[-3:]
        out.append(Seg(start, end, " ".join(new_lines)))
    return dedupe(out)


parse_srt = parse_vtt


def parse_any(text: str, ext: str) -> list[Seg]:
    ext = ext.lower().lstrip(".")
    if ext == "json3":
        return parse_json3(text)
    if ext == "json":
        data = json.loads(text)
        return parse_bilibili(data) if "body" in data else parse_json3(data)
    return parse_vtt(text)


def dedupe(segs: list[Seg], max_repeat: int = 2) -> list[Seg]:
    """去掉连续重复的片段（Whisper 在静音/音乐处会反复输出同一句）。"""
    out: list[Seg] = []
    run = 0
    for s in segs:
        if out and s.text == out[-1].text:
            run += 1
            if run >= max_repeat:
                continue
        else:
            run = 0
        out.append(s)
    return out


def is_cjk(text: str) -> bool:
    sample = text[:2000]
    return bool(sample) and len(_CJK_RE.findall(sample)) > len(sample) * 0.2


def render(segs: list[Seg], timestamps: bool = True, max_chars: int = 360, gap: float = 1.6) -> str:
    """把碎片化的字幕合并成适合大模型阅读的段落，每段前标注起始时间方便回溯。"""
    if not segs:
        return ""
    cjk = is_cjk(" ".join(s.text for s in segs[:200]))
    paras: list[tuple[float, str]] = []
    cur, cur_start, last_end = "", segs[0].start, segs[0].start
    for s in segs:
        text = s.text.strip()
        if not text:
            continue
        pause = s.start - last_end
        if cur and ((pause >= gap and len(cur) >= max_chars // 4)
                    or (len(cur) >= max_chars and cur.endswith(_SENT_END))
                    or len(cur) >= max_chars * 1.6):
            paras.append((cur_start, cur))
            cur, cur_start = "", s.start
        if not cur:
            cur = text
        elif cjk and cur.endswith(_SENT_END + tuple("，,、")):
            cur += text
        else:
            cur += " " + text  # 无标点的 AI 字幕用空格保留停顿，不擅自加逗号改动原意
        last_end = max(last_end, s.end)
    if cur:
        paras.append((cur_start, cur))
    if cjk:
        paras = [(t, _tidy_cjk(p)) for t, p in paras]
    if timestamps:
        return "\n\n".join(f"[{fmt_ts(t)}] {p}" for t, p in paras)
    return "\n\n".join(p for _, p in paras)


def _tidy_cjk(text: str) -> str:
    # 中文之间多余的空格去掉会粘连语义，保留单个空格作为停顿标记；只压缩连续空白
    return re.sub(r"\s{2,}", " ", text).strip()
