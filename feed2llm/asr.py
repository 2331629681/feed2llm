"""本地语音转写：faster-whisper + NVIDIA GPU，显存不足/驱动问题时逐级降级，最终兜底 CPU。"""
from __future__ import annotations

import os
import re
import site
import sys
import time
from pathlib import Path

from . import config, net
from .model import Seg
from .subtitles import dedupe
from .util import Progress, fmt_duration, log

DEFAULT_MODEL = "large-v3-turbo"
REPOS = {
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "large-v3": "Systran/faster-whisper-large-v3",
    "medium": "Systran/faster-whisper-medium",
    "small": "Systran/faster-whisper-small",
    "base": "Systran/faster-whisper-base",
    "tiny": "Systran/faster-whisper-tiny",
}
_MODEL_FILES = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]

# Whisper 在片头片尾静音/音乐处常见的"幻觉"句子（训练语料里的字幕组水印）
_HALLUCINATIONS = re.compile(
    r"(请不吝点赞|订阅.{0,6}转发.{0,6}打赏|字幕由.{0,12}提供|Amara\.org|明镜与点点|"
    r"感谢观看|谢谢观看|字幕志愿者|中文字幕|Subtitles by|Thank you for watching)",
    re.I,
)
_PROMPTS = {
    "zh": "以下是普通话的句子，使用简体中文，并加上标点符号。",
    "yue": "以下系粤语嘅句子，请加上标点符号。",
    "ja": "以下は日本語の文章です。句読点を付けてください。",
}

_PROMPT_TOKENS = 200
# 音乐/静音段偶尔整段输出几百个"……"或"。。。"
_PUNCT_RUN_RE = re.compile(r"…{3,}|\.{4,}|。{2,}|·{4,}")
_WORDY_RE = re.compile(r"\w")
_HOST_OOM_RE = re.compile(r"bad.?alloc|allocate memory|memory allocation failed|not enough memory")
_SR = 16000

_dll_ready = False


def _setup_cuda_dlls() -> list[str]:
    """pip 安装的 nvidia-cublas/cudnn 把 DLL 放在 site-packages/nvidia/*/bin，
    ctranslate2 默认找不到，需要手动加入 DLL 搜索路径（Windows 专属问题）。"""
    global _dll_ready
    found: list[str] = []
    if sys.platform != "win32":
        return found
    roots = [Path(p) for p in site.getsitepackages()] + [Path(sys.prefix) / "Lib" / "site-packages"]
    for root in dict.fromkeys(roots):
        nv = root / "nvidia"
        if not nv.is_dir():
            continue
        for bin_dir in nv.glob("*/bin"):
            found.append(str(bin_dir))
    if not _dll_ready:
        for d in found:
            try:
                os.add_dll_directory(d)
            except OSError:
                pass
        # ctranslate2 内部用 LoadLibrary 按名字加载，PATH 同样需要
        os.environ["PATH"] = os.pathsep.join(found + [os.environ.get("PATH", "")])
        _dll_ready = True
    return found


def cuda_info() -> dict:
    """供 doctor 命令使用：GPU 数量与可用精度。"""
    _setup_cuda_dlls()
    import ctranslate2

    info = {"ctranslate2": ctranslate2.__version__, "cuda_devices": 0, "compute_types": []}
    try:
        info["cuda_devices"] = ctranslate2.get_cuda_device_count()
        if info["cuda_devices"]:
            info["compute_types"] = sorted(ctranslate2.get_supported_compute_types("cuda"))
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)
    return info


def _ascii_path(p: Path) -> str:
    """ctranslate2 在 Windows 上用窄字符打开模型文件，路径含中文（如用户名）时可能加载失败。
    优先用 8.3 短路径规避；取不到就原样返回并提示。"""
    s = str(p)
    if s.isascii() or sys.platform != "win32":
        return s
    import ctypes

    buf = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.kernel32.GetShortPathNameW(s, buf, 1024) and buf.value.isascii():
        return buf.value
    log.warning(f"模型目录含非 ASCII 字符：{s}\n    若加载失败，请设置环境变量 FEED2LLM_MODEL_DIR 指向纯英文路径（启动脚本已默认处理）")
    return s


def _hf_reachable(endpoint: str) -> bool:
    try:
        r = net.session().head(endpoint, timeout=6, allow_redirects=True)
        return r.status_code < 500
    except Exception:  # noqa: BLE001
        return False


def ensure_model(name: str = DEFAULT_MODEL) -> Path:
    """确保模型已下载到本地目录并返回路径。国内网络自动切换 hf-mirror.com 镜像。"""
    if Path(name).is_dir():
        return Path(name)
    repo = REPOS.get(name, name)
    target = config.model_dir() / repo.replace("/", "--")
    if (target / "model.bin").is_file() and (target / "config.json").is_file():
        return target

    if not os.environ.get("HF_ENDPOINT"):
        if not _hf_reachable("https://huggingface.co"):
            os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
    if "hf-mirror" in os.environ.get("HF_ENDPOINT", ""):
        os.environ["HF_HUB_DISABLE_XET"] = "1"  # 镜像站不支持 xet 协议
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")

    import huggingface_hub  # 必须在设置 HF_ENDPOINT 之后导入

    log.info(f"首次使用，下载语音识别模型 {repo}（约 1.6GB，只需一次）")
    log.info(f"  来源：{os.environ.get('HF_ENDPOINT', 'https://huggingface.co')}  →  {target}")
    last: Exception | None = None
    for i in range(4):
        try:
            huggingface_hub.snapshot_download(repo, local_dir=str(target), allow_patterns=_MODEL_FILES)
            if (target / "model.bin").is_file():
                return target
        except Exception as e:  # noqa: BLE001 - 断点续传重试
            last = e
            log.warning(f"模型下载中断（{type(e).__name__}: {e}），{3 * (i + 1)}s 后续传…")
            time.sleep(3 * (i + 1))
    raise RuntimeError(
        f"模型下载失败：{last}\n    可手动从 https://hf-mirror.com/{repo} 下载 {', '.join(_MODEL_FILES)} 放到 {target}"
    )


class Transcriber:
    """懒加载，整个进程只加载一次模型。"""

    def __init__(self, model: str = DEFAULT_MODEL, device: str = "auto", compute_type: str | None = None,
                 batch_size: int = 8, language: str | None = None):
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self.batch_size = batch_size
        self.language = language
        self._model = None
        self._pipe = None
        self.backend = ""

    # ---------- 加载 ----------
    def _candidates(self) -> list[tuple[str, str]]:
        if self.device == "cpu":
            return [("cpu", self.compute_type or "int8")]
        cands: list[tuple[str, str]] = []
        info = cuda_info()
        if info["cuda_devices"]:
            supported = set(info["compute_types"])
            order = [self.compute_type] if self.compute_type else ["float16", "int8_float16", "int8"]
            cands += [("cuda", c) for c in order if c in supported or self.compute_type]
        elif self.device == "cuda":
            raise RuntimeError(f"未检测到可用的 NVIDIA GPU（{info.get('error', '驱动或 CUDA 运行库缺失')}）")
        if self.device == "auto":
            cands.append(("cpu", "int8"))
        return cands

    def load(self):
        if self._pipe is not None:
            return self._pipe
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        path = _ascii_path(ensure_model(self.model_name))
        errors = []
        for dev, ct in self._candidates():
            try:
                t0 = time.monotonic()
                self._model = WhisperModel(path, device=dev, compute_type=ct,
                                           cpu_threads=min(os.cpu_count() or 4, 8) if dev == "cpu" else 0)
                self._pipe = BatchedInferencePipeline(self._model)
                self.backend = f"{dev}/{ct}"
                log.info(f"语音识别模型已加载：{self.model_name}  [{self.backend}]  {time.monotonic() - t0:.1f}s")
                if dev == "cpu":
                    log.warning("正在使用 CPU 转写，速度较慢（约为 GPU 的 1/10）。运行 `feed2llm doctor` 排查 GPU 问题")
                return self._pipe
            except Exception as e:  # noqa: BLE001 - 逐级降级
                errors.append(f"{dev}/{ct}: {e}")
                log.debug(f"加载失败 {dev}/{ct}：{e}")
        detail = "\n    ".join(errors)
        if all(re.search(r"allocate memory|out of memory|bad_alloc", e, re.I) for e in errors):
            raise RuntimeError(
                "语音识别模型加载失败：系统内存（含虚拟内存）不足。\n"
                "    关掉一些占内存的程序（浏览器标签、IDE 等）后重试；若 C 盘已满，可把虚拟内存（页面文件）"
                "移到其他盘，或用 --model small 换小模型。\n    " + detail)
        raise RuntimeError("语音识别模型加载失败：\n    " + detail)

    # ---------- 转写 ----------
    def _detect_language(self, audio) -> str:
        try:
            lang, prob, _ = self._model.detect_language(audio, vad_filter=True, language_detection_segments=3)
            log.debug(f"语种检测：{lang}（{prob:.0%}）")
            return lang
        except Exception as e:  # noqa: BLE001
            log.debug(f"语种检测失败，默认中文：{e}")
            return "zh"

    def transcribe(self, audio_path: Path, label: str = "转写", language: str | None = None,
                   hint: str | None = None) -> tuple[list[Seg], str]:
        """返回 (片段列表, 语种)。GPU 显存不足时自动减小 batch 重试，再不行降级到下一档精度。
        hint：视频标题等上下文，拼进提示词，能改善人名、书名等专有名词的识别。"""
        from faster_whisper.audio import decode_audio

        self.load()
        audio = decode_audio(str(audio_path), sampling_rate=16000)
        duration = len(audio) / 16000
        lang = language or self.language or self._detect_language(audio)
        log.info(f"  本地转写中：音频 {fmt_duration(duration)}，语种 {lang}，后端 {self.backend}")

        batch, chunk = self.batch_size, None
        while True:
            try:
                return self._run_chunked(audio, duration, lang, batch, label, hint, chunk), lang
            except Exception as e:  # noqa: BLE001 - onnxruntime 等抛出的异常不是 RuntimeError 子类
                msg = str(e).lower()
                if isinstance(e, MemoryError) or _HOST_OOM_RE.search(msg):
                    # 内存（非显存）不足：先减 batch，再把长音频切段处理以降低峰值内存
                    if batch > 2:
                        batch = max(2, batch // 2)
                        log.warning(f"内存不足，batch 降为 {batch} 重试")
                    elif chunk is None or chunk > 60:
                        chunk = 300 if chunk is None else chunk // 2
                        log.warning(f"内存不足，改为每 {chunk // 60} 分钟一段分段转写")
                    else:
                        raise RuntimeError("系统内存不足，分段后仍无法转写。请关掉一些占内存的程序后重试") from e
                    continue
                if not isinstance(e, RuntimeError):
                    raise
                oom = "out of memory" in msg or "cublas_status_alloc_failed" in msg
                if oom and batch > 1:
                    batch = max(1, batch // 2)
                    log.warning(f"显存不足，batch 降为 {batch} 重试")
                    continue
                if self.backend.startswith("cuda"):
                    log.warning(f"GPU 转写出错（{e}），降级重试")
                    self._downgrade()
                    batch = self.batch_size
                    continue
                raise

    def _downgrade(self):
        cands = self._candidates()
        cur = tuple(self.backend.split("/"))
        idx = cands.index(cur) if cur in cands else -1
        rest = cands[idx + 1:]
        if not rest:
            raise RuntimeError("所有转写后端均失败")
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        self._model = self._pipe = None
        path = _ascii_path(ensure_model(self.model_name))
        for dev, ct in rest:
            try:
                self._model = WhisperModel(path, device=dev, compute_type=ct)
                self._pipe = BatchedInferencePipeline(self._model)
                self.backend = f"{dev}/{ct}"
                log.info(f"已切换到 {self.backend}")
                return
            except Exception as e:  # noqa: BLE001
                log.debug(f"{dev}/{ct} 也失败：{e}")
        raise RuntimeError("所有转写后端均失败")

    def _run_chunked(self, audio, duration: float, lang: str, batch: int, label: str,
                     hint: str | None, chunk: int | None) -> list[Seg]:
        if not chunk or duration <= chunk * 1.2:
            return self._run(audio, duration, lang, batch, label, hint)
        bounds = split_points(audio, chunk)
        out: list[Seg] = []
        for i, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
            piece = audio[a:b]
            segs = self._run(piece, len(piece) / _SR, lang, batch, f"{label} {i}/{len(bounds) - 1}", hint)
            off = a / _SR
            out += [Seg(s.start + off, s.end + off, s.text) for s in segs]
        return dedupe(out)

    def _fit_prompt(self, base: str, hint: str | None) -> str | None:
        """提示词超过 Whisper 上限（223 token）时会从开头被截掉，这里按 token 数截取 hint 的前缀。"""
        hint = re.sub(r"\s+", " ", hint or "").strip()
        if not hint:
            return base or None
        tok = getattr(self._model, "hf_tokenizer", None)
        count = (lambda s: len(tok.encode(s, add_special_tokens=False).ids)) if tok else len
        budget = _PROMPT_TOKENS - count(base)
        if count(hint) > budget:
            lo, hi = 0, len(hint)
            while lo < hi:  # 二分找能放下的最长前缀
                mid = (lo + hi + 1) // 2
                if count(hint[:mid]) <= budget:
                    lo = mid
                else:
                    hi = mid - 1
            hint = hint[:lo]
        return base + hint

    def _run(self, audio, duration: float, lang: str, batch: int, label: str, hint: str | None) -> list[Seg]:
        prompt = self._fit_prompt(_PROMPTS.get(lang, ""), hint)
        segments, _info = self._pipe.transcribe(
            audio,
            language=lang,
            batch_size=batch,
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            initial_prompt=prompt,
            without_timestamps=True,
        )
        prog = Progress(label, duration, unit="s", scale=1)
        out: list[Seg] = []
        try:
            for s in segments:
                # 多字节字符被切断时解码会出现 U+FFFD
                text = squeeze_punct(s.text.replace("�", "")).strip()
                prog.set(min(s.end, duration))
                if not _WORDY_RE.search(text) or _HALLUCINATIONS.search(text):
                    continue
                out.append(Seg(s.start, s.end, text))
        finally:
            prog.close()
        if lang in ("zh", "yue"):
            out = [Seg(s.start, s.end, fullwidth_punct(_to_simplified(s.text))) for s in out]
        return dedupe(out)


_FW = {",": "，", "?": "？", "!": "！", ":": "：", ";": "；"}
_CJK_CH = r"㐀-鿿　-〿＀-￯《》「」『』“”"
# Whisper 偶尔吐出的怪异分隔符（实测出现过 "动物﹌交通工具﹌"）
_ODD_SEP_RE = re.compile(r"[﹌﹋﹏～]")


def _comma(m: re.Match) -> str:
    s, i = m.string, m.start()
    if 0 < i < len(s) - 1 and s[i - 1].isdigit() and s[i + 1].isdigit():
        return ","  # 1,000 这类千分位
    return "，"


def squeeze_punct(text: str) -> str:
    """把成串的省略号/句号压成一个。"""
    return _PUNCT_RUN_RE.sub(lambda m: "。" if m.group()[0] == "。" else "……", text)


def fullwidth_punct(text: str) -> str:
    """Whisper 中文输出常混用半角标点（"1943年,卡尔"），紧邻汉字的半角标点换成全角。
    只用于中文转写结果：其中后面不跟空格的半角逗号几乎都是中文逗号（"NIPS,也就是"、"LeNet5,Le取自"）。"""
    text = _ODD_SEP_RE.sub("，", text)
    text = re.sub(rf"(?<=[{_CJK_CH}])\s*([,?!:;])\s*", lambda m: _FW[m.group(1)], text)
    text = re.sub(rf"(?<=[0-9A-Za-z%）)])\s*([,?!;])\s*(?=[{_CJK_CH}])", lambda m: _FW[m.group(1)], text)
    text = re.sub(r",(?=\S)", _comma, text)
    text = re.sub(r"，{2,}", "，", text)
    return re.sub(rf"(?<=[{_CJK_CH}])\.(?=[{_CJK_CH}]|$)", "。", text)


def split_points(audio, chunk_sec: int, search_sec: int = 15) -> list[int]:
    """按约 chunk_sec 秒切段，切点选在目标位置前后 search_sec 秒内最安静的 0.1 秒处，尽量不切断句子。
    返回采样点下标列表（含首尾）。"""
    import numpy as np

    n, step, win = len(audio), chunk_sec * _SR, _SR // 10
    points, pos = [0], 0
    while n - pos > step * 1.2:
        lo, hi = pos + step - search_sec * _SR, min(pos + step + search_sec * _SR, n - win)
        seg = np.abs(audio[lo:hi])
        frames = len(seg) // win
        if frames > 0:
            energy = seg[:frames * win].reshape(frames, win).mean(axis=1)
            cut = lo + int(energy.argmin()) * win + win // 2
        else:
            cut = pos + step
        points.append(cut)
        pos = cut
    points.append(n)
    return points


_cc = None


def _to_simplified(text: str) -> str:
    """Whisper 对中文偶尔输出繁体，统一转简体。"""
    global _cc
    if _cc is None:
        from opencc import OpenCC
        _cc = OpenCC("t2s")
    return _cc.convert(text)
