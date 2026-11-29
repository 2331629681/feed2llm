"""命令行入口。

    feed2llm <链接/分享文本/文件…>     处理并输出 Markdown（默认同时复制到剪贴板）
    feed2llm                           不带参数：读剪贴板里的链接或复制的文件，没有就进入交互输入
    feed2llm watch                     监听剪贴板，复制链接即自动处理
    feed2llm login                     B站扫码登录（可直接拿 AI 字幕）
    feed2llm cookie <平台> <值>        导入其他平台 Cookie（字符串或 cookies.txt）
    feed2llm doctor                    环境自检
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sys
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, chat, clipboard, config, cookies, net, output, subtitles
from .model import Item, Part, SourceError
from .resolver import PLATFORM_NAMES, Target, extract_links, resolve
from .util import fmt_duration, log, setup_console

AUDIO_VIDEO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma", ".amr", ".silk",
                   ".mp4", ".mkv", ".mov", ".avi", ".flv", ".webm", ".wmv", ".ts", ".m4s", ".3gp"}
SUB_EXT = {".srt", ".vtt", ".json3"}
CHAT_EXT = {".txt", ".csv", ".json", ".jsonl"}
SUBCOMMANDS = ("login", "cookie", "doctor", "watch")


_TAG_RE = re.compile(r"#\S+|@\S+|https?://\S+|[\U0001F000-\U0001FFFF☀-➿]")


def asr_hint(item: Item, part: Part) -> str:
    """标题 + 分P名 + 简介作为转写提示词：简介里的人名、术语能纠正大量同音错字。
    话题标签、@、链接、emoji 对识别没用，去掉；按 token 截断在 asr 里做。"""
    pieces = [item.title, part.title or "", item.author or ""]  # UP 主常在片尾念自己的名字
    desc = _TAG_RE.sub("", item.description or "")
    if desc.startswith(item.title):  # 抖音等平台的简介常以标题开头
        desc = desc[len(item.title):]
    pieces.append(desc)
    text = "。".join(p.strip(" 。\n") for p in pieces if p and p.strip(" 。\n"))
    return re.sub(r"\s+", " ", text)


# ======================================================================
# 参数
# ======================================================================
def _main_parser(cfg: dict) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="feed2llm", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="把 B站/抖音/快手/小红书/知乎/公众号/YouTube 链接和 QQ/微信聊天记录转成干净的 Markdown 语料。",
        epilog="子命令：login（B站扫码）、cookie（导入 Cookie）、doctor（环境自检）、watch（监听剪贴板）\n"
               "示例：feed2llm https://b23.tv/5W9eJYy\n      feed2llm BV1VNew67EsV --parts all\n"
               "      feed2llm 聊天记录.txt --max-chars 60000",
    )
    p.add_argument("inputs", nargs="*", help="链接、整段分享文本、BV号、本地音视频/字幕/聊天记录文件或文件夹")
    g = p.add_argument_group("视频")
    g.add_argument("--parts", default="", help="B站分P：all 或 1,3-5（默认只处理链接指定的那一P）")
    g.add_argument("--lang", default=cfg.get("lang"), help="强制转写语种，如 zh / en / ja（默认自动检测）")
    g.add_argument("--force-asr", action="store_true", help="忽略平台字幕，强制本地转写")
    g.add_argument("--no-term-fix", action="store_true",
                   help="不用标题/简介里的术语校正转写中的同音错字（默认开启，仅中文）")
    g.add_argument("--model", default=cfg.get("model", "large-v3-turbo"),
                   help="Whisper 模型：large-v3-turbo（默认）/ large-v3 / medium / small，或本地目录")
    g.add_argument("--device", default=cfg.get("device", "auto"), choices=("auto", "cuda", "cpu"))
    g.add_argument("--compute-type", default=cfg.get("compute_type"), help="float16 / int8_float16 / int8")
    g.add_argument("--batch-size", type=int, default=int(cfg.get("batch_size", 8)))
    g.add_argument("--no-timestamps", action="store_true", default=not cfg.get("timestamps", True),
                   help="正文不带 [mm:ss] 时间标记")
    g = p.add_argument_group("图文 / 聊天记录")
    g.add_argument("--keep-images", action="store_true", help="保留 [图片] 占位")
    g.add_argument("--max-answers", type=int, default=5, help="知乎问题页最多收录几条回答")
    g.add_argument("--self-name", default=cfg.get("self_name", "我"), help="聊天记录里\"自己\"显示的名字")
    g.add_argument("--keep-media", action="store_true", help="聊天记录保留 [图片]/[语音] 等占位")
    g.add_argument("--max-chars", type=int, default=int(cfg.get("max_chars", 0)),
                   help="聊天记录按天切分成多个文件，每个不超过约 N 字（0 = 不切分）")
    g = p.add_argument_group("输出")
    g.add_argument("-o", "--out", default=cfg.get("output_dir"), help=f"输出目录（默认 {config.default_output_dir()}）")
    g.add_argument("--format", choices=("md", "txt"), default=cfg.get("format", "md"))
    g.add_argument("--no-copy", action="store_true", default=not cfg.get("copy", True), help="不复制到剪贴板")
    g.add_argument("--stdout", action="store_true", help="结果打印到标准输出（日志走 stderr）")
    g.add_argument("--force", action="store_true", help="忽略已有结果，重新处理")
    g = p.add_argument_group("网络 / 其他")
    g.add_argument("--proxy", default=cfg.get("proxy"),
                   help="代理，如 http://127.0.0.1:7890；none = 强制直连（默认跟随系统代理）")
    g.add_argument("-j", "--jobs", type=int, default=4, help="并发解析/下载数")
    g.add_argument("-v", "--verbose", action="store_true")
    g.add_argument("-V", "--version", action="version", version=f"feed2llm {__version__}")
    return p


# ======================================================================
# 任务
# ======================================================================
@dataclass
class Job:
    label: str
    target: Target | None = None
    path: Path | None = None
    item: Item | None = None
    fut: Future | None = None
    audio_futs: list = field(default_factory=list)
    cached: Path | None = None
    error: str | None = None
    t0: float = field(default_factory=time.monotonic)


class Runner:
    def __init__(self, args):
        from .sources import Context, Options

        self.args = args
        self.out_dir = Path(args.out).expanduser() if args.out else config.default_output_dir()
        # 进程被强杀（如内存不足崩溃）时 close() 来不及执行，启动时顺手清理 6 小时前的残留
        for old in config.tmp_dir().glob("run_*"):
            try:
                if time.time() - old.stat().st_mtime > 6 * 3600:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
        self.tmp = config.tmp_dir() / f"run_{uuid.uuid4().hex[:8]}"
        self.ctx = Context(Options(parts=args.parts, lang=args.lang, force_asr=args.force_asr,
                                   keep_images=args.keep_images, max_answers=args.max_answers), self.tmp)
        self._asr = None
        self.pool = ThreadPoolExecutor(max(1, args.jobs), thread_name_prefix="fetch")
        self.dl_pool = ThreadPoolExecutor(2, thread_name_prefix="audio")
        self.results: list[tuple[Path, str]] = []

    @property
    def asr(self):
        if self._asr is None:
            from .asr import Transcriber
            a = self.args
            self._asr = Transcriber(a.model, device=a.device, compute_type=a.compute_type,
                                    batch_size=a.batch_size, language=a.lang)
        return self._asr

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.dl_pool.shutdown(wait=False, cancel_futures=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 收集输入 ----------
    def collect(self, inputs: list[str]) -> list[Job]:
        jobs: list[Job] = []
        for raw in inputs:
            s = raw.strip().strip('"').strip("'")
            if not s:
                continue
            p = Path(s)
            if len(s) < 260 and p.exists():
                files = sorted(x for x in p.iterdir() if x.is_file()) if p.is_dir() else [p]
                for f in files:
                    if f.suffix.lower() in AUDIO_VIDEO_EXT | SUB_EXT | CHAT_EXT:
                        jobs.append(Job(label=f.name, path=f))
                    elif not p.is_dir():
                        jobs.append(Job(label=f.name, path=f, error=f"不支持的文件类型：{f.suffix}"))
                continue
            links = extract_links(s)
            if not links:
                if len(s) < 260 and "://" not in s and (p.suffix or "\\" in s or "/" in s):
                    log.warning(f"文件不存在：{s}")
                    continue
                log.warning(f"没有在输入里找到链接：{s[:60]}")
                continue
            for link in links:
                jobs.append(Job(label=link))
        return jobs

    # ---------- 执行 ----------
    def run(self, jobs: list[Job]) -> int:
        # 1) 并发：展开短链 + 拉元数据/字幕；拿到后立即预取音频
        for job in jobs:
            if job.path is None and job.error is None:
                job.fut = self.pool.submit(self._fetch, job)
        failed = 0
        # 2) 主线程按输入顺序收尾：GPU 转写串行（显存只够一个模型），下载与转写重叠
        for i, job in enumerate(jobs, 1):
            prefix = f"[{i}/{len(jobs)}] " if len(jobs) > 1 else ""
            try:
                if job.error:
                    raise SourceError(job.error)
                if job.path is not None:
                    log.info(f"{prefix}{job.label}")
                    self._local(job)
                else:
                    job.fut.result()
                    self._finish_remote(job, prefix)
            except KeyboardInterrupt:
                raise
            except Exception as e:  # noqa: BLE001 - 单条失败不影响其他
                failed += 1
                msg = str(e) if isinstance(e, (SourceError, ValueError)) else f"{type(e).__name__}: {e}"
                log.error(f"{prefix}{job.label}\n    {msg}")
                log.debug("详细错误", exc_info=True)
        return failed

    def _fetch(self, job: Job) -> None:
        from . import sources
        from .resolver import classify, expand

        url = expand(job.label)
        job.target = Target(raw=job.label, url=url, platform=classify(url))
        item = sources.fetch(job.target, self.ctx)
        job.item = item
        if not self.args.force:
            job.cached = output.find_cached(self.out_dir, item.slug, self.args.format)
            if job.cached:
                return
        for n, part in enumerate(item.parts):
            if part.segments is None and part.audio_fetcher:
                job.audio_futs.append((part, self.dl_pool.submit(self._get_audio, part)))

    def _get_audio(self, part: Part) -> Path:
        self.tmp.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        path = part.audio_fetcher(self.tmp)
        log.debug(f"音频下载完成：{path.name} {path.stat().st_size / 1048576:.1f}MB {time.monotonic() - t0:.1f}s")
        return path

    def _fix_terms(self, segs, item: Item, part: Part):
        vocab = "\n".join(x for x in (item.title, part.title, item.author, item.description) if x)
        try:
            from .terms import correct_terms
            segs, fixes = correct_terms(segs, vocab)
        except Exception as e:  # noqa: BLE001 - 校正失败不影响主流程
            log.debug(f"术语校正跳过：{e}")
            return segs
        if fixes:
            shown = "、".join(f"{k}×{v}" if v > 1 else k for k, v in fixes.most_common(8))
            log.info(f"  按简介校正同音错字 {sum(fixes.values())} 处：{shown}")
            part.text_source += f"，按简介校正 {sum(fixes.values())} 处同音字"
        return segs

    def _finish_remote(self, job: Job, prefix: str) -> None:
        item = job.item
        plat = PLATFORM_NAMES.get(item.platform, item.platform)
        log.info(f"{prefix}{plat}｜{item.title}" + (f"｜{item.author}" if item.author else ""))
        if job.cached:
            log.info(f"  已处理过，直接复用：{job.cached}（重新处理加 --force）")
            self.results.append((job.cached, job.cached.read_text(encoding="utf-8")))
            return
        for part, fut in job.audio_futs:
            label = f"转写 {part.title}"[:24] if part.title else "转写"
            try:
                audio = fut.result()
                segs, lang = self.asr.transcribe(audio, label=label, language=self.args.lang,
                                                 hint=asr_hint(item, part))
                part.text_source = f"本地转写（whisper {self.asr.model_name}，{self.asr.backend}，{lang}）"
                if lang in ("zh", "yue") and not self.args.no_term_fix:
                    segs = self._fix_terms(segs, item, part)
                part.segments = segs
                audio.unlink(missing_ok=True)
            except KeyboardInterrupt:
                raise
            except Exception as e:  # noqa: BLE001 - 多P时单P失败继续
                if len(item.parts) == 1:
                    raise
                part.error = str(e)
                log.error(f"  {part.title or '该段'} 失败：{e}")
        self._emit(item, output.out_path(self.out_dir, item, self.args.format).name, job.t0)

    def _emit(self, item: Item, name: str, t0: float) -> None:
        text = output.render(item, timestamps=not self.args.no_timestamps, fmt=self.args.format)
        path = output.write(self.out_dir, name, text)
        self.results.append((path, text))
        src = "、".join(dict.fromkeys(p.text_source.split("（")[0] for p in item.parts if p.text_source)) or "正文"
        log.info(f"  ✓ {len(text)} 字｜{src}｜用时 {time.monotonic() - t0:.1f}s\n    → {path}")

    # ---------- 本地文件 ----------
    def _local(self, job: Job) -> None:
        f = job.path
        ext = f.suffix.lower()
        st = f.stat()
        fid = hashlib.md5(f"{f.resolve()}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:10]
        item = Item(platform="local", id=fid, url=str(f.resolve()), title=f.stem)
        if ext in CHAT_EXT and (ext not in (".json", ".jsonl") or chat.looks_like_chat(f)):
            if ext in (".txt", ".jsonl") and not chat.looks_like_chat(f):
                raise SourceError("这个文件看起来不是聊天记录（支持 QQ 导出、留痕/MemoTrace、ChatLab 等格式）")
            self._chat(f, fid, job.t0)
            return
        if ext in SUB_EXT or ext == ".json":
            segs = subtitles.parse_any(chat.read_text(f), ext)
            if not segs:
                raise SourceError("字幕文件里没有解析到内容")
            item.parts.append(Part(duration=segs[-1].end, segments=segs, text_source=f"字幕文件（{ext[1:]}）"))
        else:
            cached = None if self.args.force else output.find_cached(self.out_dir, item.slug, self.args.format)
            if cached:
                log.info(f"  已处理过，直接复用：{cached}")
                self.results.append((cached, cached.read_text(encoding="utf-8")))
                return
            segs, lang = self.asr.transcribe(f, language=self.args.lang, hint=f.stem)
            dur = segs[-1].end if segs else None
            item.parts.append(Part(duration=dur, segments=segs,
                                   text_source=f"本地转写（whisper {self.asr.model_name}，{self.asr.backend}，{lang}）"))
        self._emit(item, output.out_path(self.out_dir, item, self.args.format).name, job.t0)

    def _chat(self, f: Path, fid: str, t0: float) -> None:
        a = self.args
        title, chunks, _ = chat.process(f, self_name=a.self_name, keep_media=a.keep_media, max_chars=a.max_chars)
        base = f"聊天记录_{output.safe_filename(title, 50)}__chat_{fid}"
        for i, text in enumerate(chunks, 1):
            name = f"{base}.{a.format}" if len(chunks) == 1 else f"{base}_{i:02d}.{a.format}"
            path = output.write(self.out_dir, name, text)
            self.results.append((path, text))
            log.info(f"  ✓ {len(text)} 字 → {path}")
        if len(chunks) > 1:
            log.info(f"  已按天切分为 {len(chunks)} 个文件（每个约 {a.max_chars} 字以内）")
        log.info(f"  用时 {time.monotonic() - t0:.1f}s")

    # ---------- 结果交付 ----------
    def deliver(self) -> None:
        if not self.results:
            return
        combined = "\n\n---\n\n".join(t for _, t in self.results)
        if self.args.stdout:
            sys.stdout.write(combined)
            sys.stdout.flush()
        if not self.args.no_copy and clipboard.available():
            if len(combined) > 2_000_000:
                log.info("内容过大，未复制到剪贴板，请直接打开输出文件")
            elif clipboard.set_text(combined):
                log.info(f"已复制到剪贴板（{len(combined)} 字），可直接粘贴给大模型")


# ======================================================================
# 无参数时的输入来源
# ======================================================================
def _implicit_inputs() -> list[str]:
    files = clipboard.get_files()
    usable = [str(f) for f in files if f.is_dir() or f.suffix.lower() in AUDIO_VIDEO_EXT | SUB_EXT | CHAT_EXT]
    if usable:
        log.info(f"从剪贴板读取到 {len(usable)} 个文件")
        return usable
    text = clipboard.get_text()
    if text and extract_links(text):
        log.info(f"从剪贴板读取到链接：{extract_links(text)[0]}" + ("…" if len(extract_links(text)) > 1 else ""))
        return [text]
    if not sys.stdin.isatty():
        return [sys.stdin.read()]
    print("粘贴链接/分享文本，或把文件拖进来，回车确认（空行开始处理，Ctrl+C 退出）：", file=sys.stderr)
    lines = []
    while True:
        try:
            line = input("> ").strip()
        except EOFError:
            break
        if not line:
            if lines:
                break
            continue
        lines.append(line)
    return lines


# ======================================================================
# 子命令
# ======================================================================
def cmd_login(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="feed2llm login", description="B站扫码登录，登录后可直接获取 AI 字幕")
    p.add_argument("platform", nargs="?", default="bilibili", choices=("bilibili",))
    p.add_argument("--proxy")
    a = p.parse_args(argv)
    net.setup_proxy(a.proxy)
    from .sources import bilibili

    def show(url: str):
        import qrcode
        import qrcode.image.svg

        qr = qrcode.QRCode(border=2)
        qr.add_data(url)
        qr.make(fit=True)
        svg = config.tmp_dir() / "bilibili_login_qr.svg"
        qr.make_image(image_factory=qrcode.image.svg.SvgPathFillImage).save(str(svg))
        print("\n用 B站 App 扫描下方二维码（显示错乱时打开图片文件扫码）：\n", file=sys.stderr)
        try:
            qr.print_ascii(out=sys.stderr, invert=True)
        except Exception:  # noqa: BLE001 - 某些终端字体不支持方块字符
            pass
        print(f"\n二维码图片：{svg}", file=sys.stderr)
        if sys.platform == "win32":
            try:
                os.startfile(str(svg))  # noqa: S606 - 用默认程序打开二维码图片
            except OSError:
                pass

    try:
        jar = bilibili.qr_login(show)
    except SourceError as e:
        log.error(str(e))
        return 1
    log.info(f"登录成功（UID {jar.get('DedeUserID', '?')}），Cookie 已保存在本机 {config.data_dir() / 'cookies'}")
    (config.tmp_dir() / "bilibili_login_qr.svg").unlink(missing_ok=True)
    return 0


def cmd_cookie(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="feed2llm cookie",
        description="导入平台登录 Cookie（浏览器 F12 → 网络 → 任一请求 → 请求头 Cookie 整段复制；或插件导出的 cookies.txt）",
        epilog="示例：feed2llm cookie zhihu \"z_c0=...; d_c0=...\"\n      feed2llm cookie youtube D:\\cookies.txt\n"
               "      feed2llm cookie list\n      feed2llm cookie douyin --clear",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("platform", choices=list(cookies.DOMAINS) + ["list"])
    p.add_argument("value", nargs="?", help="Cookie 字符串或 cookies.txt 路径；省略则从剪贴板读取")
    p.add_argument("--clear", action="store_true", help="删除该平台已保存的 Cookie")
    a = p.parse_args(argv)
    if a.platform == "list":
        for plat in cookies.DOMAINS:
            c = cookies.load(plat)
            print(f"  {PLATFORM_NAMES.get(plat, plat):<8} {'已设置（%d 项）' % len(c) if c else '-'}")
        return 0
    if a.clear:
        log.info("已删除" if cookies.clear(a.platform) else "该平台没有保存 Cookie")
        return 0
    value = a.value or clipboard.get_text()
    if not value:
        log.error("请提供 Cookie 字符串或文件路径")
        return 2
    try:
        c = cookies.import_value(a.platform, value)
    except (ValueError, OSError) as e:
        log.error(str(e))
        return 1
    log.info(f"已保存 {PLATFORM_NAMES.get(a.platform, a.platform)} Cookie（{len(c)} 项）：{', '.join(list(c)[:8])}…")
    return 0


def cmd_doctor(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="feed2llm doctor")
    p.add_argument("--proxy")
    p.add_argument("--model", default=config.load_config().get("model", "large-v3-turbo"))
    a = p.parse_args(argv)
    ok_all = True

    def row(name: str, ok: bool | None, detail: str):
        nonlocal ok_all
        mark = {True: "OK ", False: "ERR", None: " - "}[ok]
        ok_all &= ok is not False
        print(f"  [{mark}] {name:<14} {detail}")

    print(f"feed2llm {__version__} 环境自检\n")
    row("Python", sys.version_info >= (3, 10), sys.version.split()[0] + f"  ({sys.executable})")
    from importlib.metadata import PackageNotFoundError, version

    for pkg, need in (("yt-dlp", True), ("faster-whisper", True), ("ctranslate2", True), ("av", True),
                      ("requests", True), ("opencc-python-reimplemented", True), ("qrcode", False),
                      ("nvidia-cublas-cu12", False), ("nvidia-cudnn-cu12", False)):
        try:
            row(pkg, True, version(pkg))
        except PackageNotFoundError:
            row(pkg, False if need else None, "未安装" + ("" if need else "（可选）"))

    proxy = net.setup_proxy(a.proxy)
    row("代理", None, proxy or "直连")
    s = net.session()
    for name, url in (("B站接口", "https://api.bilibili.com/x/web-interface/nav"),
                      ("抖音", "https://www.iesdouyin.com/"), ("YouTube", "https://www.youtube.com/"),
                      ("HuggingFace", "https://huggingface.co"), ("hf-mirror", "https://hf-mirror.com")):
        t0 = time.monotonic()
        try:
            r = s.head(url, timeout=8, allow_redirects=True)
            row(name, r.status_code < 500, f"HTTP {r.status_code}  {(time.monotonic() - t0) * 1000:.0f}ms")
        except Exception as e:  # noqa: BLE001
            row(name, None if name in ("YouTube", "HuggingFace", "hf-mirror") else False, f"不可达（{type(e).__name__}）")

    try:
        from .asr import REPOS, cuda_info

        info = cuda_info()
        if info["cuda_devices"]:
            row("NVIDIA GPU", True, f"{info['cuda_devices']} 块，精度 {', '.join(info['compute_types'])}")
        else:
            row("NVIDIA GPU", None, f"不可用，将用 CPU 转写（{info.get('error', '未检测到 CUDA 设备')}）")
        repo = REPOS.get(a.model, a.model)
        mdir = Path(a.model) if Path(a.model).is_dir() else config.model_dir() / repo.replace("/", "--")
        have = (mdir / "model.bin").is_file()
        row("转写模型", True if have else None, f"{mdir}" if have else f"未下载（首次转写时自动下载到 {mdir}）")
    except Exception as e:  # noqa: BLE001
        row("NVIDIA GPU", False, f"检测失败：{e}")

    js = next((shutil.which(x) for x in ("deno", "node", "bun") if shutil.which(x)), None)
    row("JS 运行时", True if js else None, js or "未找到 deno/node（YouTube 部分视频需要，安装 deno 可解决）")
    row("ffmpeg", None, shutil.which("ffmpeg") or "未安装（可选，本工具不依赖）")
    logged = [PLATFORM_NAMES.get(k, k) for k in cookies.DOMAINS if cookies.load(k)]
    row("已登录平台", None, "、".join(logged) or "无（B站运行 feed2llm login 可秒拿 AI 字幕）")
    row("输出目录", None, str(Path(config.load_config().get("output_dir") or config.default_output_dir())))
    row("数据目录", None, str(config.data_dir()))
    print("\n" + ("一切正常" if ok_all else "存在问题，请按上面 ERR 项处理"))
    return 0 if ok_all else 1


def cmd_watch(argv: list[str], cfg: dict) -> int:
    args = _main_parser(cfg).parse_args(argv)
    net.setup_proxy(args.proxy)
    if not clipboard.available():
        log.error("watch 模式目前仅支持 Windows")
        return 2
    log.info("正在监听剪贴板：在任意 App 里复制分享链接即自动处理（Ctrl+C 退出）")
    seen: set[str] = set(extract_links(clipboard.get_text()))  # 启动前已在剪贴板里的不处理
    last_seq = clipboard.sequence()
    runner = Runner(args)
    try:
        while True:
            time.sleep(0.6)
            seq = clipboard.sequence()
            if seq == last_seq:
                continue
            last_seq = seq
            links = [l for l in extract_links(clipboard.get_text()) if l not in seen]
            if not links:
                continue
            seen.update(links)
            runner.results.clear()
            runner.run(runner.collect(links))
            runner.deliver()
            last_seq = clipboard.sequence()  # 跳过我们自己写入剪贴板引起的变化
            log.info("\n继续监听中…")
    except KeyboardInterrupt:
        log.info("已退出监听")
        return 0
    finally:
        runner.close()


# ======================================================================
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    verbose = "-v" in argv or "--verbose" in argv
    setup_console(verbose)
    cfg = config.load_config()
    if cfg.get("hf_endpoint"):
        os.environ.setdefault("HF_ENDPOINT", cfg["hf_endpoint"])

    try:
        if argv and argv[0] in SUBCOMMANDS:
            cmd, rest = argv[0], argv[1:]
            if cmd == "login":
                return cmd_login(rest)
            if cmd == "cookie":
                return cmd_cookie(rest)
            if cmd == "doctor":
                return cmd_doctor(rest)
            return cmd_watch(rest, cfg)

        args = _main_parser(cfg).parse_args(argv)
        net.setup_proxy(args.proxy)
        inputs = args.inputs or _implicit_inputs()
        runner = Runner(args)
        try:
            jobs = runner.collect(inputs)
            if not jobs:
                log.error("没有可处理的内容。用法：feed2llm <链接或文件>，feed2llm -h 查看帮助")
                return 2
            failed = runner.run(jobs)
            runner.deliver()
        finally:
            runner.close()
        if len(jobs) > 1:
            log.info(f"\n完成 {len(jobs) - failed}/{len(jobs)}，输出目录：{runner.out_dir}")
        return 1 if failed else 0
    except KeyboardInterrupt:
        log.info("\n已取消")
        return 130
