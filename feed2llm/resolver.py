"""统一识别层：从任意分享文本里抠链接、展开短链、判断平台。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import requests

from . import net
from .util import log

# 中文标点、全角括号、引号都视为链接结束
_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？、；：（）【】《》「」　]+", re.I)
_BV_RE = re.compile(r"(?<![0-9A-Za-z])(BV1[0-9A-Za-z]{9})(?![0-9A-Za-z])")
_AV_RE = re.compile(r"^\s*av(\d+)\s*$", re.I)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![\w/.])((?:b23\.tv|v\.douyin\.com|v\.kuaishou\.com|xhslink\.com|www\.bilibili\.com|youtu\.be)/[^\s，。]+)", re.I
)

PLATFORM_HOSTS = {
    "bilibili": ("bilibili.com", "b23.tv", "bili2233.cn"),
    "douyin": ("douyin.com", "iesdouyin.com"),
    "kuaishou": ("kuaishou.com", "gifshow.com", "chenzhongtech.com", "kuaishouapp.com"),
    "xiaohongshu": ("xiaohongshu.com", "xhslink.com"),
    "zhihu": ("zhihu.com",),
    "wechat_article": ("mp.weixin.qq.com",),
    "youtube": ("youtube.com", "youtu.be"),
}
SHORT_HOSTS = ("b23.tv", "bili2233.cn", "v.douyin.com", "v.kuaishou.com", "xhslink.com", "t.cn", "url.cn")

PLATFORM_NAMES = {
    "bilibili": "B站", "douyin": "抖音", "kuaishou": "快手", "xiaohongshu": "小红书",
    "zhihu": "知乎", "wechat_article": "微信公众号", "youtube": "YouTube", "generic": "网页",
    "local": "本地文件",
}


@dataclass
class Target:
    raw: str      # 用户原始输入里的片段
    url: str      # 展开后的真实地址
    platform: str


def extract_links(text: str) -> list[str]:
    """从一段分享文本中提取所有候选链接（保序去重）。"""
    found: list[str] = []
    for m in _URL_RE.finditer(text):
        found.append(m.group(0).rstrip(".,;:!?)]}>'\""))
    for m in _BARE_DOMAIN_RE.finditer(text):
        found.append("https://" + m.group(1))
    if not found:
        found += [f"https://www.bilibili.com/video/{bv}" for bv in _BV_RE.findall(text)]
        if m := _AV_RE.match(text):
            found.append(f"https://www.bilibili.com/video/av{m.group(1)}")
    seen, out = set(), []
    for u in found:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _host_match(host: str, suffixes) -> bool:
    return any(host == s or host.endswith("." + s) for s in suffixes)


def classify(url: str) -> str:
    host = host_of(url)
    for name, hosts in PLATFORM_HOSTS.items():
        if _host_match(host, hosts):
            return name
    return "generic"


def expand(url: str, sess: requests.Session | None = None, max_hops: int = 8) -> str:
    """手动跟随重定向展开短链；遇到 App 私有协议（如 bilibili://）就停在上一个 http 地址。"""
    if not _host_match(host_of(url), SHORT_HOSTS):
        return url
    sess = sess or net.session(ua=net.UA_MOBILE)
    cur = url
    for _ in range(max_hops):
        try:
            r = sess.get(cur, allow_redirects=False, timeout=15, stream=True)
            r.close()
        except requests.RequestException as e:
            log.debug(f"短链展开失败：{e}")
            break
        loc = r.headers.get("Location")
        if r.status_code not in (301, 302, 303, 307, 308) or not loc:
            break
        nxt = urljoin(cur, loc)
        if not nxt.lower().startswith("http"):
            break
        cur = nxt
        if not _host_match(host_of(cur), SHORT_HOSTS):
            break
    if cur != url:
        log.debug(f"短链 {url} → {cur}")
    return cur


def resolve(text: str) -> list[Target]:
    targets = []
    for link in extract_links(text):
        real = expand(link)
        targets.append(Target(raw=link, url=real, platform=classify(real)))
    return targets
