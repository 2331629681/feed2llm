"""聊天记录清洗。支持：QQ 旧版官方 TXT 导出、QQChatExporter（QQNT）TXT/JSON、WeFlow（微信 4.x）TXT/JSON/CSV、
留痕/MemoTrace TXT/CSV/JSON、微信手机端多选分享的文本、ChatLab 标准格式 JSON/JSONL（douyin-chat-export 等导出）、
通用 "[时间] 名字: 内容" 格式。

输出面向大模型：按天分组、去掉 QQ 号/系统提示/纯表情图片占位、同一人 3 分钟内的连续消息合并。
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .util import log


@dataclass
class Msg:
    time: datetime | None
    sender: str
    text: str


# ---------- 读取与编码 ----------
def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


# ---------- 各格式解析 ----------
# QQ 官方 / 留痕 TXT："2024-05-01 12:34:56 昵称(123456)" 或 "昵称<a@b.com>"，内容在下面几行
_HEAD_RE = re.compile(
    r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)\s+(.+?)\s*$"
)
_QQ_ID_RE = re.compile(r"[（(]\d{5,12}[)）]$|<[^<>@\s]+@[^<>\s]+>$")
# 单行格式："[2024-05-01 12:34] 名字: 内容" / "2024-05-01 12:34:56 名字：内容"
_LINE_RE = re.compile(
    r"^\[?(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?)\]?\s+([^:：\n]{1,40}?)\s*[:：]\s?(.*)$"
)
_DT_RE = re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?")


def parse_time(s) -> datetime | None:
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)) or (isinstance(s, str) and s.strip().isdigit()):
        ts = float(s)
        if ts > 1e11:
            ts /= 1000
        try:
            return datetime.fromtimestamp(ts)
        except (OverflowError, OSError, ValueError):
            return None
    m = _DT_RE.match(str(s).strip())
    if not m:
        return None
    try:
        return datetime(*(int(x) for x in m.groups(default="0")))
    except ValueError:
        return None


def _clean_name(name: str) -> str:
    name = _QQ_ID_RE.sub("", name.strip()).strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in "'\"":  # WeFlow TXT："2026-09-30 21:15:03 '张三'"
        name = name[1:-1].strip()
    return name or "未知"


def parse_block_txt(text: str) -> list[Msg]:
    """头行（时间 + 发送者）+ 若干内容行。QQ 官方导出、留痕 TXT 都是这种。"""
    msgs: list[Msg] = []
    cur: Msg | None = None
    buf: list[str] = []

    def flush():
        if cur is not None:
            cur.text = "\n".join(buf).strip()
            msgs.append(cur)

    for line in text.splitlines():
        m = _HEAD_RE.match(line)
        t = parse_time(m.group(1)) if m else None
        if m and t:
            flush()
            cur, buf = Msg(t, _clean_name(m.group(2)), ""), []
        elif cur is not None:
            buf.append(line.rstrip())
    flush()
    return msgs


# QQChatExporter（QQNT 导出工具）TXT：发送者一行（以冒号结尾），下面"时间: …""内容: …"等字段行
_QCE_FIELD_RE = re.compile(r"^(时间|类型|内容|资源|提及|回复)\s*[:：]\s?(.*)$")
_QCE_SKIP_RE = re.compile(r"^(\[\d+\]|={5,}|-{5,}|\[QQChatExporter.*\]|导出完成|总计导出\s*\d+\s*条消息)\s*$")


def parse_qce_txt(text: str) -> list[Msg]:
    msgs: list[Msg] = []
    sender, cur, field = None, None, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or _QCE_SKIP_RE.match(line):
            continue
        f = _QCE_FIELD_RE.match(line)
        if f and sender is not None:
            field = f.group(1)
            if field == "时间":
                cur = Msg(parse_time(f.group(2)), sender, "")
                msgs.append(cur)
            elif field == "内容" and cur is not None:
                cur.text = f.group(2).strip()
            continue
        if line.endswith((":", "：")) and len(line) <= 60:
            sender, cur, field = _clean_name(re.sub(r"^\[[^\]]{1,20}\]\s*", "", line[:-1])), None, None
        elif cur is not None and field == "内容":
            cur.text += "\n" + line  # 多行内容
    return [m for m in msgs if m.text]


# 微信手机端 多选 → 分享/邮件 的纯文本："—————  2026-09-30  —————" 日期行 + "名字  21:15" 头行 + 内容
_WX_DATE_RE = re.compile(r"^[—\-]{3,}\s*(\d{4}-\d{1,2}-\d{1,2})\s*[—\-]{3,}$")
_WX_HEAD_RE = re.compile(r"^(.{1,40}?)\s{2,}(\d{1,2}:\d{2})$")


def parse_wx_share(text: str) -> list[Msg]:
    msgs: list[Msg] = []
    day, cur = None, None
    for raw in text.splitlines():
        line = raw.strip()
        if d := _WX_DATE_RE.match(line):
            day, cur = d.group(1), None
            continue
        h = _WX_HEAD_RE.match(line)
        if h and day:
            cur = Msg(parse_time(f"{day} {h.group(2)}"), _clean_name(h.group(1)), "")
            msgs.append(cur)
        elif cur is not None and line:
            cur.text = (cur.text + "\n" + line).strip()
    return [m for m in msgs if m.text]


# ChatLab 标准格式（douyin-chat-export 等工具导出，douyin-chat-export 用 ChatLab 0.0.2）：
# JSON 一整个对象，或 JSONL 逐行 {"_type": "header"/"member"/"message", ...}；消息的 content 字段已经是
# 现成的可读文本（含图片/语音/视频占位、系统消息渲染），不需要再按 type 码翻译。
_CHATLAB_MARKER_RE = re.compile(r'"platformMessageId"\s*:|"chatlab"\s*:\s*\{')


def _is_chatlab(text: str, ext: str) -> bool:
    if ext == ".jsonl":
        first = next((l for l in text.splitlines() if l.strip()), "")
        try:
            return json.loads(first).get("_type") == "header"
        except (ValueError, AttributeError):
            return False
    return bool(_CHATLAB_MARKER_RE.search(text[:2000]))


def _chatlab_title(meta: dict) -> str:
    name = str(meta.get("name") or "")
    m = re.match(r"^与(.+)的对话$", name)  # douyin-chat-export：私聊会话名是"与X的对话"
    return m.group(1) if m else name


def _chatlab_msg(d: dict, self_name: str, owner_id) -> Msg | None:
    content = d.get("content")
    if not content:
        return None
    content = str(content)
    if content.startswith("data:"):  # 内嵌的 base64 图片，对大模型没用，换成占位
        content = "[图片]"
    sender = self_name if owner_id is not None and d.get("sender") == owner_id \
        else (d.get("accountName") or d.get("sender") or "未知")
    return Msg(parse_time(d.get("timestamp")), _clean_name(str(sender)), content)


def parse_chatlab(text: str, ext: str, self_name: str = "我") -> list[Msg]:
    if ext == ".jsonl":
        msgs: list[Msg] = []
        owner_id = None
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("_type") == "header":
                owner_id = (d.get("meta") or {}).get("ownerId")
            elif d.get("_type") == "message" and (m := _chatlab_msg(d, self_name, owner_id)):
                msgs.append(m)
        return msgs
    data = json.loads(text)
    owner_id = (data.get("meta") or {}).get("ownerId")
    return [m for d in data.get("messages", []) if isinstance(d, dict) and (m := _chatlab_msg(d, self_name, owner_id))]


def parse_line_txt(text: str) -> list[Msg]:
    msgs: list[Msg] = []
    for line in text.splitlines():
        m = _LINE_RE.match(line.strip())
        if m and (t := parse_time(m.group(1))):
            msgs.append(Msg(t, _clean_name(m.group(2)), m.group(3).strip()))
        elif msgs and line.strip():
            msgs[-1].text += "\n" + line.strip()  # 多行消息的续行
    return msgs


# 常见导出工具的字段名（留痕/MemoTrace、WeChatMsg、QQ 导出插件）
_K_TIME = ("StrTime", "CreateTime", "createTime", "formattedTime", "time", "timestamp", "create_time", "msgTime", "date", "datetime", "时间")
_K_SENDER = ("senderDisplayName", "Remark", "NickName", "nickname", "sender", "talker", "from", "name", "senderName",
             "sender_name", "user", "发送者", "发送人", "昵称")
_K_TEXT = ("StrContent", "content", "text", "message", "msg", "body", "消息内容", "内容")
_K_TYPE = ("localType", "Type", "type", "msg_type", "类型")
_K_SELF = ("IsSender", "is_sender", "isSend", "is_self")


def _pick(d: dict, keys) -> object:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


_ELEM_PLACEHOLDER = {"image": "[图片]", "face": "[表情]", "market_face": "[表情]", "audio": "[语音]",
                     "video": "[视频]", "file": "[文件]"}


def _from_record(d: dict, self_name: str) -> Msg | None:
    if d.get("system") is True or d.get("recalled") is True:  # QQChatExporter 的系统/撤回消息
        return None
    typ = _pick(d, _K_TYPE)
    if isinstance(typ, int) or (isinstance(typ, str) and typ.isdigit()):
        typ = str(int(typ) & 0xFFFFFFFF)  # 微信 4.x 的 localType 高 32 位是子类型
    # 留痕 CSV：Type=1 文本、10000 系统消息；其他（图片 3、语音 34、视频 43、表情 47…）只保留占位
    if str(typ) in ("10000", "10002"):
        return None
    text = _pick(d, _K_TEXT)
    if isinstance(text, dict):  # QQChatExporter：content = {text, elements, …}
        elems = text.get("elements") or []
        text = text.get("text") or next(
            (_ELEM_PLACEHOLDER[e.get("type")] for e in elems if isinstance(e, dict) and e.get("type") in _ELEM_PLACEHOLDER),
            None)
    if text is None:
        return None
    text = str(text)
    if typ is not None and str(typ) not in ("1", "text", "文本", "49") and str(typ).isdigit():
        text = {"3": "[图片]", "34": "[语音]", "43": "[视频]", "47": "[表情]", "48": "[位置]"}.get(str(typ), text)
    sender = _pick(d, _K_SENDER)
    if isinstance(sender, dict):  # QQChatExporter：sender = {uid, uin, name, remark}
        sender = sender.get("remark") or sender.get("name") or sender.get("uin")
    if str(_pick(d, _K_SELF) or "0") in ("1", "True", "true"):
        sender = self_name
    return Msg(parse_time(_pick(d, _K_TIME)), _clean_name(str(sender or "未知")), text)


def parse_csv(text: str, self_name: str = "我") -> list[Msg]:
    reader = csv.DictReader(io.StringIO(text))
    return [m for row in reader if (m := _from_record(row, self_name))]


def parse_json(text: str, self_name: str = "我") -> list[Msg]:
    data = json.loads(text)
    if isinstance(data, dict):
        # 优先 messages 字段，否则取第一个"由 dict 组成的列表"字段
        data = data.get("messages") if isinstance(data.get("messages"), list) else next((v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)), [])
    if not isinstance(data, list):
        return []
    return [m for d in data if isinstance(d, dict) and (m := _from_record(d, self_name))]


def parse_file(path: Path, self_name: str = "我") -> list[Msg]:
    text = read_text(path)
    ext = path.suffix.lower()
    if ext == ".csv":
        return parse_csv(text, self_name)
    if ext == ".jsonl":
        return parse_chatlab(text, ext, self_name)
    if ext == ".json":
        if _is_chatlab(text, ext):
            return parse_chatlab(text, ext, self_name)
        return parse_json(text, self_name)
    if "QQChatExporter" in text[:500] or _is_qce(text):
        return parse_qce_txt(text)
    if any(_WX_DATE_RE.match(l.strip()) for l in text.splitlines()[:30]):
        return parse_wx_share(text)
    block, line = parse_block_txt(text), parse_line_txt(text)
    # 两种都试。单行格式的行也能被头行正则匹配（名字会吞掉内容），数量相当时优先单行解析
    return line if line and len(line) >= len(block) * 0.8 else block


def _is_qce(text: str) -> bool:
    head = text[:5000]
    return len(re.findall(r"^\s*时间\s*[:：]", head, re.M)) >= 2 and len(re.findall(r"^\s*内容\s*[:：]", head, re.M)) >= 2


def looks_like_chat(path: Path) -> bool:
    """判断一个 txt/csv/json 是否是聊天记录（而不是普通文档）。"""
    try:
        head = read_text(path)[:20000]
    except OSError:
        return False
    ext = path.suffix.lower()
    if ext == ".csv":
        first = head.splitlines()[0] if head else ""
        return any(k in first for k in _K_TEXT) and any(k in first for k in _K_TIME + _K_SENDER)
    if ext == ".jsonl":
        return _is_chatlab(head, ext)
    if ext == ".json":
        if _is_chatlab(head, ext):
            return True
        return bool(re.search(r'"(StrContent|content|message|text)"\s*:', head)) and \
            bool(re.search(r'"(StrTime|CreateTime|createTime|time|timestamp|sender|senderDisplayName|NickName)"\s*:', head))
    if "QQChatExporter" in head[:500] or _is_qce(head) or any(_WX_DATE_RE.match(l.strip()) for l in head.splitlines()[:30]):
        return True
    lines = [l for l in head.splitlines() if l.strip()][:200]
    hits = sum(1 for l in lines if (_HEAD_RE.match(l) or _LINE_RE.match(l.strip())))
    return hits >= 3 and hits >= len(lines) * 0.15


# ---------- 清洗 ----------
_SYSTEM_RE = re.compile(
    r"^(\[系统消息\]|\[无文本内容\]|.{0,30}(撤回了一条消息|加入了群聊|邀请.{0,30}加入了群聊|退出了群聊|修改群名为|拍了拍|"
    r"已成为新群主|开启了群聊邀请确认|与群聊的邀请|以下是新消息|你已添加了|现在可以开始聊天了|"
    r"is now your friend|recalled a message)).*$"
)
_PLACEHOLDER_RE = re.compile(
    r"^\s*(\[(图片|表情|语音|视频|文件|动画表情|视频通话|语音通话|位置|名片|红包|转账|QQ红包|闪照|戳一戳|"
    r"Image|Sticker|Voice|Video|Photo|Emoji)[^\]]{0,20}\]|\S{0,4}\[图片\]|/[一-龥]{1,4})\s*$"
)
_INLINE_EMOJI_RE = re.compile(r"\[(?:表情|动画表情|图片|Emoji)\]|/(?:微笑|撇嘴|色|发呆|得意|流泪|害羞|闭嘴|睡|大哭|尴尬"
                              r"|发怒|调皮|呲牙|惊讶|难过|酷|冷汗|抓狂|吐|偷笑|可爱|白眼|傲慢|饥饿|困|惊恐|流汗|憨笑|"
                              r"大兵|奋斗|咒骂|疑问|嘘|晕|折磨|衰|骷髅|敲打|再见|擦汗|抠鼻|鼓掌|糗大了|坏笑|左哼哼|"
                              r"右哼哼|哈欠|鄙视|委屈|快哭了|阴险|亲亲|吓|可怜|OK|强|弱|握手|胜利|抱拳|勾引|拳头|爱你|NO)")
_QQ_SEP_RE = re.compile(r"^[=\-]{8,}$|^消息分组[:：]|^消息对象[:：]|^={3,}")


def clean(msgs: list[Msg], keep_media: bool = False) -> list[Msg]:
    out: list[Msg] = []
    for m in msgs:
        lines = [l for l in m.text.splitlines() if l.strip() and not _QQ_SEP_RE.match(l.strip())]
        text = "\n".join(lines).strip()
        if not text or _SYSTEM_RE.match(text) or m.sender in ("系统消息", "10000"):
            continue
        if _PLACEHOLDER_RE.match(text):
            if not keep_media:
                continue
        else:
            text = _INLINE_EMOJI_RE.sub("", text).strip()
            if not text:
                continue
        out.append(Msg(m.time, m.sender, text))
    return out


def merge(msgs: list[Msg], window: int = 180) -> list[Msg]:
    """同一发送者 window 秒内的连续消息合并成一条（聊天里一句话常被拆成好几条发）。"""
    out: list[Msg] = []
    for m in msgs:
        prev = out[-1] if out else None
        if (prev and prev.sender == m.sender and prev.time and m.time
                and 0 <= (m.time - prev.time).total_seconds() <= window
                and prev.time.date() == m.time.date()):
            joiner = "" if prev.text.endswith(tuple("。！？!?…~～")) else "，"
            prev.text = prev.text + joiner + m.text
            prev.time = m.time  # 窗口以最后一条为准滑动
        else:
            out.append(Msg(m.time, m.sender, m.text))
    return out


def _title_from_file(path: Path) -> str | None:
    """导出文件里自带的会话名比文件名可靠：QQ"消息对象:"、QQChatExporter"聊天名称:"、JSON 的 chatInfo/session/ChatLab meta。"""
    text = read_text(path)
    ext = path.suffix.lower()
    m = re.search(r"^\s*(?:消息对象|聊天名称)\s*[:：]\s*(.+?)\s*$", text[:3000], re.M)
    if m:
        return m.group(1)
    if ext == ".jsonl":
        first = next((l for l in text.splitlines() if l.strip()), "")
        try:
            d = json.loads(first)
        except ValueError:
            return None
        meta = d.get("meta") if d.get("_type") == "header" else None
        return _chatlab_title(meta) if meta else None
    if ext == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if isinstance(data, dict):
            if isinstance(data.get("meta"), dict) and "chatlab" in data:
                return _chatlab_title(data["meta"])
            for k in ("chatInfo", "session", "sessionInfo", "chat"):
                info = data.get(k)
                if isinstance(info, dict):
                    name = _pick(info, ("name", "displayName", "remark", "nickname", "nickName"))
                    if name:
                        return str(name)
    return None


# ---------- 渲染 ----------
def render(msgs: list[Msg], title: str, max_chars: int = 0) -> list[str]:
    """返回若干段 Markdown（max_chars>0 时按天边界切分，方便分批喂给大模型）。"""
    senders: dict[str, int] = {}
    for m in msgs:
        senders[m.sender] = senders.get(m.sender, 0) + 1
    times = [m.time for m in msgs if m.time]
    span = f"{times[0]:%Y-%m-%d} ~ {times[-1]:%Y-%m-%d}" if times else "未知"
    top = "、".join(f"{k}({v})" for k, v in sorted(senders.items(), key=lambda x: -x[1])[:12])
    header = (f"# 聊天记录：{title}\n\n"
              f"- 时间范围：{span}\n- 消息数：{len(msgs)}（已合并连续消息）\n- 参与者：{top}\n")

    chunks: list[str] = []
    cur = [header]
    cur_len = len(header)
    day = None
    for m in msgs:
        lines = []
        d = m.time.date() if m.time else None
        if d != day and d is not None:
            if max_chars and cur_len > max_chars * 0.9 and len(cur) > 1:
                chunks.append("\n".join(cur))
                cur, cur_len = [f"# 聊天记录：{title}（续 {len(chunks) + 1}）\n"], 0
            lines.append(f"\n## {d:%Y-%m-%d}\n" if len(cur) > 1 else f"## {d:%Y-%m-%d}\n")
            day = d
        ts = f"[{m.time:%H:%M}] " if m.time else ""
        body = m.text.replace("\n", "\n  ")
        lines.append(f"{ts}{m.sender}：{body}")
        cur.extend(lines)
        cur_len += sum(len(l) + 1 for l in lines)
    chunks.append("\n".join(cur))
    return chunks


def process(path: Path, self_name: str = "我", keep_media: bool = False, max_chars: int = 0) -> tuple[str, list[str], int]:
    """返回 (标题, Markdown 分段, 原始消息数)。"""
    raw = parse_file(path, self_name)
    if not raw:
        raise ValueError("没有识别出聊天消息。支持：QQChatExporter（QQNT）、WeFlow（微信 4.x）、QQ 旧版导出 TXT、"
                         "留痕/MemoTrace、ChatLab 标准格式（douyin-chat-export 等）、微信手机端多选分享的文本")
    msgs = merge(clean(raw, keep_media))
    title = _title_from_file(path) or (re.sub(r"^(QQ|微信)?(聊天记录|消息记录)[\s_\-—]*", "", path.stem).strip() or path.stem)
    log.info(f"  聊天记录：原始 {len(raw)} 条 → 清洗合并后 {len(msgs)} 条")
    return title, render(msgs, title, max_chars), len(raw)
