"""把 Item 渲染成适合喂给大模型的 Markdown / 纯文本，并写入输出目录。"""
from __future__ import annotations

import re
from pathlib import Path

from . import subtitles
from .model import Item
from .resolver import PLATFORM_NAMES
from .util import fmt_duration, safe_filename


def render(item: Item, timestamps: bool = True, fmt: str = "md") -> str:
    md = fmt == "md"
    h1, h2 = ("# ", "## ") if md else ("", "【")
    close2 = "" if md else "】"
    lines = [f"{h1}{item.title}", ""]

    meta = [("平台", PLATFORM_NAMES.get(item.platform, item.platform)), ("作者", item.author),
            ("发布", item.published)]
    total = sum(p.duration or 0 for p in item.parts)
    if total:
        meta.append(("时长", fmt_duration(total)))
    meta += [(k, v) for k, v in item.meta.items()]
    sources = list(dict.fromkeys(p.text_source for p in item.parts if p.text_source))
    if sources:
        meta.append(("文本来源", "、".join(sources)))
    meta.append(("链接", item.url))
    lines += [f"- {k}：{v}" if md else f"{k}：{v}" for k, v in meta if v not in (None, "", 0)]

    if item.description and item.description.strip() not in ("-", item.title):
        lines += ["", f"{h2}简介{close2}", "", item.description.strip()]
    if item.body:
        lines += ["", f"{h2}正文{close2}", "", item.body.strip()]

    multi = len(item.parts) > 1
    for i, p in enumerate(item.parts, 1):
        heading = "字幕/转写" if not multi else f"P{i} {p.title}".strip()
        if multi and p.duration:
            heading += f"（{fmt_duration(p.duration)}）"
        lines += ["", f"{h2}{heading}{close2}", ""]
        if p.segments:
            lines.append(subtitles.render(p.segments, timestamps=timestamps))
        elif p.error:
            lines.append(f"（未能获取：{p.error}）")
        else:
            lines.append("（这一段没有识别到语音内容）")

    text = "\n".join(lines).strip() + "\n"
    if not md:
        text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    return text


def out_path(out_dir: Path, item: Item, fmt: str = "md") -> Path:
    return out_dir / f"{safe_filename(item.title, 60)}__{safe_filename(item.slug, 60)}.{fmt}"


def find_cached(out_dir: Path, slug: str, fmt: str = "md") -> Path | None:
    """同一内容已经处理过就直接复用（按平台+ID 匹配，标题改了也能命中）。"""
    if not out_dir.is_dir():
        return None
    suffix = f"__{safe_filename(slug, 60)}.{fmt}"
    for p in out_dir.iterdir():
        if p.name.endswith(suffix) and p.stat().st_size > 0:
            return p
    return None


def write(out_dir: Path, name: str, text: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)  # 原子替换，中途崩溃不会留下半个文件
    return path
