"""转写后的专有名词校正：用标题/简介里写对的词，修正转写里的同音错字。

Whisper 对生僻术语、人名常写成同音字（池化→驰化/迟化，杨立昆→杨立坤），而视频简介里通常写对了。
规则偏保守，宁可漏改不误改：
  - 术语来自简介分词（jieba），不取跨词的片段
  - 只改"不成词"的片段：转写里的写法本身是常用词（只能、实验、没有人…）就不动
  - 拼音（不计声调）一致，且至少有一个字相同；3 字以上允许 z/zh、c/ch、s/sh、in/ing、en/eng 混淆
  - 2 字术语的易混音（磁化→池化）只在该术语已被精确命中过时才改；只在分词边界上替换
"""
from __future__ import annotations

import logging
import re
from collections import Counter

from .model import Seg

_CJK_RUN = re.compile(r"^[一-鿿]+$")
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9\-]{2,}")
_FUZZY = ((r"^zh", "z"), (r"^ch", "c"), (r"^sh", "s"), (r"ing$", "in"), (r"eng$", "en"))
_RARE_FREQ = 1000  # jieba 词频低于此值视为罕见词（如"磁化"），允许被替换
# 同音高频虚词：他/她、的/地/得、是/时 这类替换大概率是误改
_STOP = set("的地得他她它们在再是事这那哪了啦吗嘛呢吧着和与或就也都还又很太更最一不有没个么为未位做作坐座以已")

_jieba = None


def _jb():
    global _jieba
    if _jieba is None:
        import jieba

        from . import config
        jieba.setLogLevel(logging.WARNING)
        jieba.dt.tmp_dir = str(config.tmp_dir())  # 词典缓存默认写系统 TEMP（C 盘），改到数据目录
        jieba.initialize()
        _jieba = jieba
    return _jieba


def _py(text: str) -> tuple:
    from pypinyin import lazy_pinyin
    out = lazy_pinyin(text, errors=lambda s: ["?"] * len(s))
    return tuple(out) if len(out) == len(text) else ("?",) * len(text)


def _fuzzy(py: tuple) -> tuple:
    out = []
    for p in py:
        for pat, rep in _FUZZY:
            p = re.sub(pat, rep, p)
        out.append(p)
    return tuple(out)


class Corrector:
    def __init__(self, vocab_text: str, max_len: int = 6):
        jb = _jb()
        self.vocab_text = vocab_text
        self.max_len = max_len
        self.freq = jb.dt.FREQ
        self.exact: dict[tuple, set[str]] = {}
        self.fuzzy: dict[tuple, set[str]] = {}
        for tok in set(jb.lcut(vocab_text)):
            if 2 <= len(tok) <= max_len and _CJK_RUN.match(tok):
                py = _py(tok)
                if "?" not in py:
                    self.exact.setdefault(py, set()).add(tok)
                    self.fuzzy.setdefault(_fuzzy(py), set()).add(tok)
        self.latin: dict[str, str] = {}
        for w in _LATIN.findall(vocab_text):
            # "LeNet-5" 同时登记 "LeNet"，转写里常写成 "Lenet 5"
            for v in [w] + re.split(r"[-\d]+", w):
                if len(v) >= 3 and (v.isupper() or any(c.isupper() for c in v[1:])):
                    self.latin.setdefault(v.lower(), v)
        self.active: set[str] = set()
        self.fixes: Counter = Counter()

    def __bool__(self) -> bool:
        return bool(self.exact or self.latin)

    def _is_common(self, w: str) -> bool:
        """w 本身是常用词，或包含常用词（只能、实验、没有人…）：这么写多半没错，不改。"""
        if self.freq.get(w, 0) >= _RARE_FREQ:
            return True
        return any(len(t) > 1 and self.freq.get(t, 0) >= _RARE_FREQ for t in _jb().lcut(w, HMM=False))

    def _pick(self, window: str, pool) -> str | None:
        best = None
        for term in pool:
            diff = [(a, b) for a, b in zip(window, term) if a != b]
            if not diff or len(diff) == len(term) or any(a in _STOP or b in _STOP for a, b in diff):
                continue
            if best is None or len(diff) < best[0]:
                best = (len(diff), term)
        return best[1] if best else None

    def _match(self, window: str, py: tuple, fuzzy_pass: bool) -> str | None:
        if window in self.vocab_text or self._is_common(window):
            return None
        term = self._pick(window, self.exact.get(py, ()))
        if term is None and fuzzy_pass:
            pool = [t for t in self.fuzzy.get(_fuzzy(py), ()) if len(t) >= 3 or t in self.active]
            term = self._pick(window, pool)
        return term

    def _fix_cjk(self, text: str, fuzzy_pass: bool) -> str:
        py_all = _py(text)
        # 只在分词边界上替换，避免把"那识别"改成"那时别"这种跨词误改
        cuts = {0, len(text)}
        for _w, a, b in _jb().tokenize(text, HMM=False):
            cuts.update((a, b))
        out, i = [], 0
        while i < len(text):
            hit = None
            if i in cuts:
                for n in range(min(self.max_len, len(text) - i), 1, -1):
                    if i + n not in cuts:
                        continue
                    window, py = text[i:i + n], py_all[i:i + n]
                    if "?" in py or not _CJK_RUN.match(window):
                        continue
                    term = self._match(window, py, fuzzy_pass)
                    if term:
                        hit = (n, window, term)
                        break
            if hit:
                n, window, term = hit
                if not fuzzy_pass:
                    self.active.add(term)
                self.fixes[f"{window}→{term}"] += 1
                out.append(term)
                i += n
            else:
                out.append(text[i])
                i += 1
        return "".join(out)

    def _fix_latin(self, text: str) -> str:
        def rep(m: re.Match) -> str:
            w = m.group(0)
            right = self.latin.get(w.lower())
            if right and right != w:
                self.fixes[f"{w}→{right}"] += 1
                return right
            return w
        return _LATIN.sub(rep, text) if self.latin else text

    def correct(self, segs: list[Seg]) -> list[Seg]:
        # 第一遍只做拼音完全一致的替换，并记下命中的术语；第二遍放宽到易混音和已确认术语的罕见同音词
        segs = [Seg(s.start, s.end, self._fix_cjk(s.text, False)) for s in segs]
        return [Seg(s.start, s.end, self._fix_latin(self._fix_cjk(s.text, True))) for s in segs]


def correct_terms(segs: list[Seg], vocab_text: str) -> tuple[list[Seg], Counter]:
    if not segs or not vocab_text.strip():
        return segs, Counter()
    c = Corrector(vocab_text)
    if not c:
        return segs, Counter()
    return c.correct(segs), c.fixes
