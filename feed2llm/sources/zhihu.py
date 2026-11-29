"""知乎：回答、专栏文章、问题页（取前 N 条回答）、视频回答。
优先解析页面内嵌的 js-initialData，失败再走公开 API。"""
from __future__ import annotations

import html as _html
import json
import re

import requests

from .. import net
from ..htmltext import html_to_markdown
from ..model import Item, SourceError
from ..util import log
from .base import Context, fmt_time

_ANSWER_RE = re.compile(r"/(?:question/(\d+)/)?answer/(\d+)")
_ARTICLE_RE = re.compile(r"zhuanlan\.zhihu\.com/p/(\d+)|/p/(\d+)")
_QUESTION_RE = re.compile(r"/question/(\d+)")


def _initial_data(page: str) -> dict | None:
    m = re.search(r'<script[^>]+id="js-initialData"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def _get(sess: requests.Session, url: str, ctx: Context) -> requests.Response:
    r = sess.get(url, timeout=20)
    if r.status_code in (401, 403) or "zse-ck" in r.text[:3000] or "unhuman" in r.url:
        hint = "" if ctx.logged_in("zhihu") else "，请用 feed2llm cookie zhihu \"<Cookie>\" 设置登录态后重试"
        raise SourceError(f"知乎触发了反爬验证（HTTP {r.status_code}）{hint}")
    if r.status_code == 404:
        raise SourceError("内容不存在或已被删除")
    r.raise_for_status()
    r.encoding = "utf-8"
    return r


def _render_answer(a: dict, ctx: Context) -> str:
    return html_to_markdown(a.get("content") or "", keep_images=ctx.opts.keep_images)


def _author(a: dict) -> str | None:
    au = a.get("author")
    return au.get("name") if isinstance(au, dict) else None


def _answer(ctx: Context, sess, qid: str | None, aid: str) -> Item:
    a, q = None, {}
    try:
        page = _get(sess, f"https://www.zhihu.com/question/{qid}/answer/{aid}" if qid
                    else f"https://www.zhihu.com/answer/{aid}", ctx).text
        ent = (_initial_data(page) or {}).get("initialState", {}).get("entities", {})
        a = (ent.get("answers") or {}).get(aid)
        q = next(iter((ent.get("questions") or {}).values()), {}) or {}
    except SourceError:
        raise
    except Exception as e:  # noqa: BLE001
        log.debug(f"知乎页面解析失败，改用 API：{e}")
    if not a or not a.get("content"):
        r = _get(sess, f"https://www.zhihu.com/api/v4/answers/{aid}?include=content,voteup_count,created_time,question", ctx)
        a = r.json()
        q = a.get("question") or q
    title = q.get("title") or (a.get("question") or {}).get("title") or f"知乎回答 {aid}"
    return Item(
        platform="zhihu", id=f"answer_{aid}", url=f"https://www.zhihu.com/question/{qid or q.get('id', '')}/answer/{aid}",
        title=title, author=_author(a), published=fmt_time(a.get("createdTime") or a.get("created_time")),
        description=html_to_markdown(q.get("detail") or "") or None, body=_render_answer(a, ctx),
        meta={"赞同": a.get("voteupCount") or a.get("voteup_count")},
    )


def _article(ctx: Context, sess, pid: str) -> Item:
    art = None
    try:
        page = _get(sess, f"https://zhuanlan.zhihu.com/p/{pid}", ctx).text
        ent = (_initial_data(page) or {}).get("initialState", {}).get("entities", {})
        art = (ent.get("articles") or {}).get(pid)
    except SourceError:
        raise
    except Exception as e:  # noqa: BLE001
        log.debug(f"专栏页面解析失败，改用 API：{e}")
    if not art or not art.get("content"):
        art = _get(sess, f"https://www.zhihu.com/api/v4/articles/{pid}", ctx).json()
    return Item(
        platform="zhihu", id=f"p_{pid}", url=f"https://zhuanlan.zhihu.com/p/{pid}",
        title=art.get("title") or f"知乎文章 {pid}", author=_author(art),
        published=fmt_time(art.get("created") or art.get("publishedTime")),
        body=html_to_markdown(art.get("content") or "", keep_images=ctx.opts.keep_images),
        meta={"赞同": art.get("voteupCount") or art.get("voteup_count")},
    )


def _question(ctx: Context, sess, qid: str) -> Item:
    page = _get(sess, f"https://www.zhihu.com/question/{qid}", ctx).text
    ent = (_initial_data(page) or {}).get("initialState", {}).get("entities", {})
    q = (ent.get("questions") or {}).get(qid) or {}
    answers = [a for a in (ent.get("answers") or {}).values() if a.get("content")]
    answers.sort(key=lambda a: a.get("voteupCount") or 0, reverse=True)
    answers = answers[: ctx.opts.max_answers]
    if not q and not answers:
        raise SourceError("问题页没有解析到内容")
    blocks = []
    for i, a in enumerate(answers, 1):
        blocks.append(f"## 回答 {i}：{_author(a) or '匿名用户'}（赞同 {a.get('voteupCount') or 0}）\n\n{_render_answer(a, ctx)}")
    return Item(
        platform="zhihu", id=f"q_{qid}", url=f"https://www.zhihu.com/question/{qid}",
        title=q.get("title") or _html.unescape(re.search(r"<title[^>]*>(.*?)</title>", page, re.S).group(1)),
        description=html_to_markdown(q.get("detail") or "") or None,
        body="\n\n".join(blocks) or None,
        meta={"回答数": q.get("answerCount"), "关注": q.get("followerCount"), "收录回答": len(answers)},
    )


def fetch(url: str, ctx: Context) -> Item:
    sess = ctx.session("zhihu", referer="https://www.zhihu.com/")
    if "/zvideo/" in url:
        raise SourceError("知乎视频请交给 yt-dlp 通道")  # registry 会改走 generic
    if m := _ANSWER_RE.search(url):
        return _answer(ctx, sess, m.group(1), m.group(2))
    if m := _ARTICLE_RE.search(url):
        return _article(ctx, sess, m.group(1) or m.group(2))
    if m := _QUESTION_RE.search(url):
        return _question(ctx, sess, m.group(1))
    raise SourceError(f"暂不支持的知乎链接类型：{url}")
