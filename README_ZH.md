<div align="center">

# feed2llm

**一站式多模态内容清洗工具：将主流平台视频、图文与聊天记录转换为干净的 LLM 友好 Markdown 语料。**

<p>
  <a href="README.md">English</a> ·
  <a href="使用说明.md">详细使用手册</a> ·
  <a href="#处理流水线架构">架构图</a> ·
  <a href="#安装windows">快速安装</a>
</p>

<p>
  <a href="https://github.com/Daemon0228/feed2llm/actions/workflows/ci.yml"><img src="https://github.com/Daemon0228/feed2llm/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/ASR-faster--whisper%20(CUDA%2FCPU)-0f766e?style=flat-square" alt="faster-whisper" />
  <img src="https://img.shields.io/badge/License-MIT-2563eb?style=flat-square" alt="MIT License" />
</p>

</div>

---

## 核心支持范围

一个入口，把各平台内容和聊天记录变成干净的 Markdown，直接喂给大模型（粘贴整段分享文本即可，链接会自动抠出、短链自动展开）：

- **视频**：B站、抖音、快手、小红书、YouTube（以及 `yt-dlp` 支持的上千个站点）——有字幕优先取字幕；无字幕则仅下载最小音频流，用本机 NVIDIA 显卡跑 `faster-whisper` 转写。
- **图文**：知乎问题/回答/专栏、微信公众号文章、小红书图文、任意网页正文。
- **聊天记录**：QQChatExporter（QQNT）、WeFlow（微信 4.x）、QQ 旧版导出、留痕/MemoTrace、douyin-chat-export（抖音私信 ChatLab 格式）、微信手机端多选分享文本，自动清洗、合并、按天分组。
- **本地文件**：音视频文件/文件夹（直接转写）、SRT/VTT 字幕。

---

## 处理流水线架构

```mermaid
flowchart LR
    In["分享文本 / URL / 本地文件 / 剪贴板"] --> Res["链接提取与平台路由<br/>(短链展开 + 类型分发)"]
    Res --> Vid["视频源<br/>(B站 / 抖音 / 快手 / YouTube)"]
    Res --> Doc["图文源<br/>(知乎 / 公众号 / 小红书 / 网页)"]
    Res --> Chat["聊天记录解析<br/>(QQNT / 微信 / 抖音私信)"]

    Vid -->|已有字幕| Sub["字幕解析与规范化"]
    Vid -->|无字幕| ASR["faster-whisper 本地转写<br/>(CUDA int8_float16 -> int8 -> CPU)"]

    Sub --> Clean["语料清洗<br/>(繁转简 / 标点规范 / 静音幻觉过滤)"]
    ASR --> Clean
    Doc --> Clean
    Chat --> Clean

    Clean --> Out["原子写入 Markdown + 剪贴板复用"]
```

---

## 安装（Windows）

需要 Python 3.10+（推荐 3.11 或 3.12），NVIDIA 显卡可选。

```powershell
git clone https://github.com/Daemon0228/feed2llm.git
cd feed2llm
powershell -ExecutionPolicy Bypass -File install.ps1
# 需要代理：   -Proxy http://127.0.0.1:7890
# 用国内镜像： -Mirror
# 没有 N 卡：  -Cpu
```

脚本会创建 `.venv`，安装锁定版本的依赖（有 N 卡时连同 CUDA 运行库），把数据放在项目下的 `data\`，最后跑一次 `doctor` 自检，可重复运行。首次遇到无字幕视频时会自动下载 `large-v3-turbo` 模型（约 1.5GB，HuggingFace 不通时自动切换 `hf-mirror`）。

---

## 使用方式

安装时会在桌面创建两个快捷方式（重建：`powershell -ExecutionPolicy Bypass -File shortcuts.ps1`）：

| 方式 | 做法 |
| :--- | :--- |
| 双击「feed2llm 转Markdown」 | 处理剪贴板里的链接或复制的文件；剪贴板为空就提示输入 |
| 拖放 | 把视频、音频、字幕、聊天记录文件拖到「feed2llm 转Markdown」图标上 |
| 双击「feed2llm 剪贴板监听」 | 开着窗口，在任意 App 里"复制链接"就自动处理 |
| 终端 | `.\.venv\Scripts\feed2llm <链接/文件…> [参数]` |

结果写入桌面的 `feed2llm输出\`，同时复制到剪贴板。同一条内容再次处理会直接复用缓存（`--force` 强制重做）。

```powershell
feed2llm https://b23.tv/5W9eJYy
feed2llm BV1VNew67EsV --parts all            # B站全部分P
feed2llm "7.66 复制打开抖音…https://v.douyin.com/xxxx/"
feed2llm 聊天记录.txt --max-chars 60000      # 超长聊天记录按天切成多段
feed2llm D:\录音\ -j 4                       # 整个文件夹并发转写
feed2llm doctor                              # 环境与连通性自检
```

常用参数：`--lang zh`、`--force-asr`、`--model large-v3`、`--no-timestamps`、`--format txt`、`--stdout`、`-j 4`。

---

## 聊天记录导出与登录态说明

| 来源 | 做法 |
| :--- | :--- |
| QQNT | [QQChatExporter](https://github.com/shuakami/qq-chat-exporter) 导出 TXT 或 JSON |
| 旧版 QQ | 消息管理器 → 导出消息记录 → `.txt` |
| 微信 4.x | [WeFlow](https://github.com/hicccc77/WeFlow) 导出 TXT/JSON/CSV，或手机端多选分享保存为 `.txt` |
| 旧版微信 3.x | 留痕 / MemoTrace 导出的 TXT/CSV/JSON |
| 抖音私信 | [douyin-chat-export](https://github.com/TeamBreakerr/douyin-chat-export) 导出 ChatLab 格式 JSON/JSONL |

> 请仅导出个人聊天记录，切勿传播他人隐私。登录态（小红书/知乎/B站 AI 字幕）可通过 `feed2llm login` 或 `feed2llm cookie <platform> ...` 管理，Cookie 仅保存在本机 `data\cookies\`。

---

## 工程可靠性与测试

- 网络请求指数退避重试，下载支持断点续传和多备用地址切换；
- B站 WBI 签名与 `buvid` 指纹，抖音移动端分享页适配，风控识别明确提示；
- 转写显存不足自动减半 batch，CUDA 不可用依次降级 `int8_float16 → int8 → CPU`；
- 繁转简、中文标点规范化、Whisper 静音幻觉过滤、输出原子写入防半截文件。

```powershell
install.ps1 -Dev
.\.venv\Scripts\python -m pytest -v
```

## License

[MIT License](LICENSE)
