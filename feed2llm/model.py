"""统一数据模型：所有平台适配器都产出 Item，后续处理与渲染与平台无关。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class Seg:
    start: float
    end: float
    text: str


@dataclass
class Part:
    """一段需要转成文字的媒体（视频的一个分P、一条笔记里的视频等）。"""
    title: str = ""
    duration: float | None = None
    segments: list[Seg] | None = None        # 已拿到的字幕/转写
    text_source: str = ""                     # 例如 "CC字幕(zh-CN)"、"AI字幕"、"本地转写"
    audio_fetcher: Callable[[Path], Path] | None = None  # 下载最小音频流到指定目录，返回文件路径
    audio_path: Path | None = None
    error: str | None = None


@dataclass
class Item:
    platform: str
    id: str
    url: str
    title: str
    author: str | None = None
    published: str | None = None
    description: str | None = None
    body: str | None = None                   # 图文/文章正文（Markdown）
    parts: list[Part] = field(default_factory=list)
    meta: dict = field(default_factory=dict)  # 额外展示在头部的字段

    @property
    def slug(self) -> str:
        return f"{self.platform}_{self.id}"


class SourceError(Exception):
    """适配器可预期的失败，message 直接展示给用户（附带解决提示）。"""
