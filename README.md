# feed2llm

一个入口，把各平台内容和聊天记录变成干净的 Markdown，直接喂给大模型。

- 视频：B站、抖音、快手、小红书、YouTube（以及 yt-dlp 支持的上千个站点）
  有字幕先用字幕；没有就只下载最小的音频流，用本机 NVIDIA 显卡跑 faster-whisper 转写
- 图文：知乎问题/回答/专栏、微信公众号文章、小红书图文、任意网页正文
- 聊天记录：QQChatExporter（QQNT）、WeFlow（微信 4.x）、QQ 旧版导出、留痕/MemoTrace、douyin-chat-export（抖音私信，ChatLab 格式）、微信手机端多选分享的文本，自动清洗、合并、按天分组
- 本地文件：音视频（直接转写）、SRT/VTT 字幕

粘贴整段分享文本即可，链接会自动抠出来、短链自动展开。

## 安装（Windows）

需要 Python 3.10+（推荐 3.11 或 3.12），NVIDIA 显卡可选。

```powershell
git clone https://github.com/2331629681/feed2llm.git
cd feed2llm
powershell -ExecutionPolicy Bypass -File install.ps1
# 需要代理：   -Proxy http://127.0.0.1:7890
# 用国内镜像： -Mirror
# 没有 N 卡：  -Cpu
```

脚本会创建 `.venv`，安装锁定版本的依赖（有 N 卡时连同 CUDA 运行库），把数据放在项目下的 `data\`，最后跑一次 `doctor` 自检。可以重复运行。

首次遇到没有字幕的视频时会自动下载 large-v3-turbo 模型（约 1.5GB，HuggingFace 不通时自动切 hf-mirror）。YouTube 部分视频需要 [Node.js](https://nodejs.org/) 或 Deno。

## 使用

安装时会在桌面创建两个快捷方式（重建：`powershell -ExecutionPolicy Bypass -File shortcuts.ps1`）。

| 方式 | 做法 |
| --- | --- |
| 双击「feed2llm 转Markdown」 | 处理剪贴板里的链接或复制的文件；剪贴板为空就提示输入 |
| 拖放 | 把视频、音频、字幕、聊天记录文件拖到「feed2llm 转Markdown」图标上 |
| 双击「feed2llm 剪贴板监听」 | 开着窗口，在任意 App 里"复制链接"就自动处理 |
| 终端 | `.\.venv\Scripts\feed2llm <链接/文件…> [参数]` |

结果写到桌面的 `feed2llm输出\`，同时复制到剪贴板。同一条内容再次处理会直接复用（`--force` 强制重做）。

```powershell
feed2llm https://b23.tv/5W9eJYy
feed2llm BV1VNew67EsV --parts all            # B站全部分P
feed2llm "7.66 复制打开抖音…https://v.douyin.com/xxxx/"
feed2llm 聊天记录.txt --max-chars 60000      # 超长聊天记录按天切成多段
feed2llm D:\录音\                             # 整个文件夹
feed2llm -h                                   # 全部参数
```

常用参数：`--lang zh` 指定语种，`--force-asr` 忽略平台字幕，`--model large-v3` 换模型，`--no-timestamps` 去掉时间标记，`--format txt` 纯文本，`--stdout` 输出到终端，`-j 4` 并发数。

## 聊天记录怎么导出

新版 QQ（QQNT）和微信 4.x 都没有内置"导出为文本"，需要先用导出工具生成文件，再拖到「feed2llm 转Markdown」上。格式会自动识别，QQ 号、微信号、图片表情占位、撤回和系统提示都会去掉。聊天对象名优先取导出文件里记录的会话名。

| 来源 | 做法 |
| --- | --- |
| QQNT | [QQChatExporter](https://github.com/shuakami/qq-chat-exporter)：装好后扫码登录，打开 `http://localhost:40653/qce`，选会话导出 **TXT 或 JSON** |
| 旧版 QQ | 消息管理器 → 导出消息记录 → 文本文件（.txt） |
| 微信 4.x | [WeFlow](https://github.com/hicccc77/WeFlow) 导出 TXT/JSON/CSV。注意：上游版本已不含解密组件，网上流传的整合包来源不明，自行判断风险 |
| 微信（免工具） | 手机端长按消息 → 多选 → 分享/邮件，把得到的文本存成 .txt |
| 旧版微信 3.x | 留痕/MemoTrace 导出的 TXT/CSV/JSON |
| 抖音私信 | [douyin-chat-export](https://github.com/TeamBreakerr/douyin-chat-export)（需 Docker，Cookie 登录），导出为 **ChatLab 格式 JSON 或 JSONL** |

微信聊天记录导出工具在 2025–2026 年多次被腾讯发律师函或 DMCA 下架（PyWxDump、chatlog、wechatDataBackup 等），只导出自己的聊天记录，别传播他人隐私。

`--self-name 我` 设置自己在记录里的称呼，`--keep-media` 保留 [图片] 等占位，`--max-chars 60000` 超长记录按天切成多段。

## 登录态（部分平台需要）

| 平台 | 匿名可用 | 说明 |
| --- | --- | --- |
| B站 | 是 | `feed2llm login` 扫码后可直接拿 AI 字幕，无需转写，几秒出结果 |
| 快手、公众号、YouTube | 是 | |
| 抖音 | 视风控而定 | 被拦截时导入 Cookie |
| 小红书、知乎 | 否 | 匿名访问会被安全策略拦截，需要导入 Cookie |

```powershell
feed2llm cookie xiaohongshu "a1=...; web_session=..."   # 浏览器 F12 → 网络 → 复制请求头里的 Cookie
feed2llm cookie zhihu D:\cookies.txt                     # 也支持 Netscape 格式 cookies.txt
feed2llm cookie list
feed2llm cookie zhihu --clear
```

Cookie 只保存在本机 `data\cookies\`，相当于账号登录凭证，不要分享这个目录。

## 配置

`data\config.json`，键名与命令行长参数一致：

```json
{"output_dir": "D:/笔记/语料", "proxy": "http://127.0.0.1:7890", "model": "large-v3-turbo", "self_name": "我"}
```

数据目录优先级：环境变量 `FEED2LLM_HOME` > 项目下的 `data\` > `~\.feed2llm`。

## 可靠性

- 网络请求自动重试（指数退避），下载支持断点续传和多备用地址切换
- B站 WBI 签名、buvid 指纹；抖音走移动端分享页；风控返回会识别并给出明确提示
- 转写在显存不足时自动减半 batch，CUDA 不可用时依次降级 int8_float16 → int8 → CPU
- 繁体自动转简体，中文标点规范化，过滤 Whisper 在静音处的幻觉重复
- 输出原子写入，中途中断不会留下半个文件

## 排错

先运行 `feed2llm doctor`，会逐项检查依赖、代理、各平台连通性、GPU、模型和 JS 运行时。加 `-v` 可以看到详细日志。

## 开发

```powershell
install.ps1 -Dev
.\.venv\Scripts\python -m pytest
```
