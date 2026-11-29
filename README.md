<div align="center">

# feed2llm

**One-command multimodal ingestion pipeline that turns videos, articles, and chat exports into clean LLM-ready Markdown.**

<p>
  <a href="README_ZH.md">简体中文</a> ·
  <a href="使用说明.md">详细使用手册</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#quick-start-windows">Quick Start</a>
</p>

<p>
  <a href="https://github.com/Daemon0228/feed2llm/actions/workflows/ci.yml"><img src="https://github.com/Daemon0228/feed2llm/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/ASR-faster--whisper%20(CUDA%2FCPU)-0f766e?style=flat-square" alt="faster-whisper" />
  <img src="https://img.shields.io/badge/License-MIT-2563eb?style=flat-square" alt="MIT License" />
</p>

</div>

---

## Why `feed2llm`?

Feeding real-world Chinese & global media into LLMs or RAG pipelines usually means fighting share-text noise, anti-scraping signatures, missing subtitles, bloated chat export formats, and GPU OOM crashes. **`feed2llm`** unifies them behind a single CLI, drag-and-drop shortcut, and clipboard watcher.

### Supported Sources

| Category | Supported Platforms & Formats | Strategy |
| :--- | :--- | :--- |
| **Video Platforms** | Bilibili (multi-part / AI subtitles / WBI), Douyin, Kuaishou, Xiaohongshu, YouTube, 1000+ `yt-dlp` sites | Subtitle-first; falls back to smallest audio stream + local `faster-whisper` ASR |
| **Articles & Web** | Zhihu (Q&A / columns), WeChat Official Accounts, Xiaohongshu posts, arbitrary web pages | HTML cleanup, main-body extraction, structured Markdown rendering |
| **Chat Exports** | QQNT (`QQChatExporter`), WeChat 4.x (`WeFlow`), legacy QQ/WeChat (`MemoTrace`), Douyin DM (`ChatLab`), mobile WeChat multi-select shares | Auto format detection, ID/noise stripping, message merging, day-based chunking (`--max-chars`) |
| **Local Media** | Audio/video files, directories, `.srt` / `.vtt` subtitles | Direct local ASR transcription or subtitle normalization |

---

## Architecture

```mermaid
flowchart LR
    In["Share Text / URL / File / Clipboard"] --> Res["Resolver & Link Extractor<br/>(short-link expand & router)"]
    Res --> Vid["Video Sources<br/>(Bilibili / Douyin / Kuaishou / YT)"]
    Res --> Doc["Article Sources<br/>(Zhihu / WeChat / XHS / Web)"]
    Res --> Chat["Chat Parser<br/>(QQNT / WeChat / Douyin)"]

    Vid -->|Has Subtitles| Sub["Subtitle Normalizer"]
    Vid -->|No Subtitles| ASR["faster-whisper ASR<br/>(CUDA int8_float16 -> int8 -> CPU)"]

    Sub --> Clean["Text Cleanup<br/>(Trad->Simp, Punctuation, Dedup)"]
    ASR --> Clean
    Doc --> Clean
    Chat --> Clean

    Clean --> Out["Atomic Markdown Writer + Clipboard"]
```

---

## Engineering Highlights

- **Resilient Networking**: Exponential-backoff retries, resumable downloads, multi-CDN fallback, Bilibili WBI signing & `buvid` fingerprinting, and explicit risk-control diagnostics.
- **Graceful GPU/CPU Degradation**: Automatically halves ASR batch size on CUDA OOM and cascades `int8_float16 → int8 → CPU` when GPU libraries are unavailable.
- **LLM-Ready Normalization**: Traditional-to-Simplified Chinese conversion (`OpenCC`), Chinese punctuation normalization, Whisper silence-hallucination filtering, idempotent output caching, and atomic file writes.
- **Built-in Diagnostics & Tests**: `feed2llm doctor` checks dependencies, proxies, GPU/model availability, and platform reachability; offline unit test suite in `tests/test_core.py`.

---

## Quick Start (Windows)

Requires **Python 3.10+** (3.11 / 3.12 recommended). NVIDIA GPU is optional.

```powershell
git clone https://github.com/Daemon0228/feed2llm.git
cd feed2llm
powershell -ExecutionPolicy Bypass -File install.ps1
# Optional flags:
#   -Proxy http://127.0.0.1:7890
#   -Mirror   (use China PyPI mirror)
#   -Cpu      (CPU-only install without CUDA wheels)
```

### Usage Examples

```powershell
# Bilibili short link or BV id (including all parts)
feed2llm https://b23.tv/5W9eJYy
feed2llm BV1VNew67EsV --parts all

# Paste raw share text directly — URLs are extracted automatically
feed2llm "7.66 复制打开抖音…https://v.douyin.com/xxxx/"

# Chunk long chat exports by day for LLM context windows
feed2llm chat_export.txt --max-chars 60000

# Batch-transcribe an entire folder of recordings
feed2llm D:\recordings\ -j 4

# Run environment diagnostics
feed2llm doctor
```

> Desktop shortcuts (`feed2llm 转Markdown` and `feed2llm 剪贴板监听`) are created automatically during installation. See [README_ZH.md](README_ZH.md) for full platform cookie setup and chat export guides.

---

## Development & Testing

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -Dev
.\.venv\Scripts\python -m pytest -v
```

## License

Released under the [MIT License](LICENSE).
