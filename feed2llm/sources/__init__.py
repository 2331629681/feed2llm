"""平台适配器注册表：resolver 判定平台 → 调对应适配器；专用适配器处理不了的交给 yt-dlp 通用通道。"""
from __future__ import annotations

import requests

from .. import net
from ..model import Item, SourceError
from ..resolver import Target
from ..util import log
from . import bilibili, douyin, generic, kuaishou, wechat_article, xiaohongshu, zhihu
from .base import Context, Options

ADAPTERS = {
    "bilibili": bilibili.fetch,
    "douyin": douyin.fetch,
    "kuaishou": kuaishou.fetch,
    "xiaohongshu": xiaohongshu.fetch,
    "zhihu": zhihu.fetch,
    "wechat_article": wechat_article.fetch,
    "youtube": generic.fetch,
    "generic": generic.fetch,
}
# 专用适配器失败后值得再试 yt-dlp 的平台（yt-dlp 对这些站也有提取器）
_YTDLP_FALLBACK = {"bilibili", "douyin", "kuaishou", "zhihu"}


def fetch(target: Target, ctx: Context) -> Item:
    fn = ADAPTERS.get(target.platform, generic.fetch)
    try:
        return fn(target.url, ctx)
    except (SourceError, net.RetryableError, requests.RequestException, ValueError, KeyError) as e:
        if target.platform not in _YTDLP_FALLBACK or fn is generic.fetch:
            raise _friendly(e)
        log.debug(f"专用通道失败（{e}），改用 yt-dlp 通道")
        try:
            return generic.fetch(target.url, ctx)
        except Exception:  # noqa: BLE001 - 报原始错误更有用
            raise _friendly(e) from None


def _friendly(e: Exception) -> Exception:
    if isinstance(e, SourceError):
        return e
    if isinstance(e, requests.ConnectionError):
        return SourceError(f"网络连接失败：{e.__class__.__name__}（检查网络/代理，或用 --proxy 指定）")
    if isinstance(e, requests.Timeout):
        return SourceError("网络请求超时（已自动重试多次）")
    if isinstance(e, net.RetryableError):
        return SourceError(f"{e}（已自动重试多次）")
    return SourceError(f"{e.__class__.__name__}: {e}")


__all__ = ["ADAPTERS", "Context", "Options", "fetch"]
