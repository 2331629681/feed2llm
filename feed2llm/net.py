"""网络层：代理修正、带重试的 Session、多线程断点续传下载。"""
from __future__ import annotations

import functools
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .util import Progress, log

UA_DESKTOP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
UA_MOBILE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
)

_PROXY: str | None = None  # None = 直连


def _normalize_proxy(p: str | None) -> str | None:
    """Windows 注册表里的系统代理常被解析成 https://127.0.0.1:7890，
    而 Clash/v2rayN 等本地客户端实际只提供 HTTP 代理，导致 TLS 握手失败。这里统一修正。"""
    if not p:
        return None
    p = p.strip()
    if p.lower() in ("none", "direct", "off", "no"):
        return None
    if "://" not in p:
        p = "http://" + p
    scheme, rest = p.split("://", 1)
    if scheme.lower() == "https":
        p = "http://" + rest
    return p


def setup_proxy(explicit: str | None = None) -> str | None:
    """确定全局代理并写入环境变量，让 yt-dlp / huggingface_hub 等第三方库一并生效。"""
    global _PROXY
    if explicit is not None:
        proxy = _normalize_proxy(explicit)
    else:
        sysp = urllib.request.getproxies()
        proxy = _normalize_proxy(sysp.get("https") or sysp.get("http") or sysp.get("all"))
    _PROXY = proxy
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(k, None)
    if proxy:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ[k] = proxy
        os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1")
    else:
        os.environ["NO_PROXY"] = "*"
    return proxy


def get_proxy() -> str | None:
    return _PROXY


def session(ua: str = UA_DESKTOP, referer: str | None = None) -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # 代理只由 setup_proxy 决定，避免读到错误的注册表代理
    if _PROXY:
        s.proxies = {"http": _PROXY, "https": _PROXY}
    retry_cfg = Retry(
        total=4, connect=4, read=3, backoff_factor=0.8,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD", "POST"}),
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry_cfg, pool_connections=16, pool_maxsize=16)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    s.headers.update({
        "User-Agent": ua,
        "Accept": "text/html,application/json,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    })
    if referer:
        s.headers["Referer"] = referer
    return s


class RetryableError(Exception):
    """业务层的临时失败（风控、限流），值得重试。"""


def retry(times: int = 3, delay: float = 1.5, exceptions: tuple = (requests.RequestException, RetryableError, OSError)):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            for i in range(times):
                try:
                    return fn(*a, **kw)
                except exceptions as e:
                    if i == times - 1:
                        raise
                    wait = delay * (2 ** i)
                    log.debug(f"{fn.__name__} 失败（{e}），{wait:.1f}s 后第 {i + 2} 次尝试")
                    time.sleep(wait)
        return wrapper
    return deco


def fetch(sess: requests.Session, url: str, **kw) -> requests.Response:
    """GET 并返回响应（跟随重定向），HTTP 错误抛异常，修正中文页面编码。"""
    r = sess.get(url, timeout=kw.pop("timeout", 20), **kw)
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding or "utf-8"
    return r


def download(
    urls: str | Iterable[str],
    dest: Path,
    sess: requests.Session,
    label: str = "下载",
    threads: int = 4,
    headers: dict | None = None,
) -> Path:
    """多线程分段下载 + 断点续传，依次尝试主地址和备用地址。"""
    url_list = [urls] if isinstance(urls, str) else [u for u in urls if u]
    last_err: Exception | None = None
    for u in url_list:
        try:
            return _download_one(u, dest, sess, label, threads, headers or {})
        except Exception as e:  # noqa: BLE001 - 换下一个 CDN 地址
            last_err = e
            log.debug(f"地址失败，切换备用地址：{e}")
            for p in dest.parent.glob(dest.name + "*"):
                p.unlink(missing_ok=True)
    raise RuntimeError(f"所有下载地址均失败：{last_err}")


def _probe(url: str, sess: requests.Session, headers: dict) -> tuple[int | None, bool]:
    r = sess.get(url, headers={**headers, "Range": "bytes=0-0"}, stream=True, timeout=20)
    try:
        r.raise_for_status()
        if r.status_code == 206:
            cr = r.headers.get("Content-Range", "")
            tail = cr.rsplit("/", 1)[-1] if "/" in cr else ""
            return (int(tail) if tail.isdigit() else None), True
        cl = r.headers.get("Content-Length")
        return (int(cl) if cl and cl.isdigit() else None), False
    finally:
        r.close()


def _download_one(url: str, dest: Path, sess: requests.Session, label: str, threads: int, headers: dict) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    total, ranged = _probe(url, sess, headers)
    prog = Progress(label, total)
    try:
        if not ranged or not total or total < 2 * 1048576:
            dest.unlink(missing_ok=True)
            _fetch_range(url, dest, sess, headers, None, None, prog)
        else:
            n = max(1, min(threads, total // 1048576))
            step = total // n
            ranges = [(i * step, (total - 1) if i == n - 1 else (i + 1) * step - 1) for i in range(n)]
            parts = [dest.with_name(f"{dest.name}.part{i}") for i in range(n)]
            with ThreadPoolExecutor(n) as pool:
                futs = [pool.submit(_fetch_range, url, p, sess, headers, a, b, prog) for p, (a, b) in zip(parts, ranges)]
                for f in futs:
                    f.result()
            with open(dest, "wb") as out:
                for p in parts:
                    with open(p, "rb") as f:
                        while chunk := f.read(1 << 20):
                            out.write(chunk)
                    p.unlink()
        if total and dest.stat().st_size != total:
            raise OSError(f"文件大小不符：{dest.stat().st_size} != {total}")
    finally:
        prog.close()
    return dest


def _fetch_range(url, path: Path, sess, headers, start, end, prog: Progress, attempts: int = 5) -> None:
    """下载 [start, end] 字节到 path；中断后从已下载位置续传。"""
    expected = None if start is None else end - start + 1
    for i in range(attempts):
        have = path.stat().st_size if path.exists() else 0
        if expected is not None and have >= expected:
            return
        h = dict(headers)
        if start is not None:
            h["Range"] = f"bytes={start + have}-{end}"
        elif have:
            h["Range"] = f"bytes={have}-"
        try:
            with sess.get(url, headers=h, stream=True, timeout=(15, 60)) as r:
                r.raise_for_status()
                resume = bool(h.get("Range")) and r.status_code == 206
                if have and not resume:
                    prog.add(-have)
                with open(path, "ab" if resume else "wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        f.write(chunk)
                        prog.add(len(chunk))
            if expected is None or path.stat().st_size >= expected:
                return
        except (requests.RequestException, OSError) as e:
            if i == attempts - 1:
                raise
            log.debug(f"分段下载中断（{e}），续传中…")
            time.sleep(1.5 * (i + 1))
    raise OSError("分段下载未完成")
