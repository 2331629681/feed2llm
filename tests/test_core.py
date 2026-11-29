"""离线单元测试：不访问网络、不加载模型。运行：python -m pytest -q"""
from datetime import datetime
from pathlib import Path

import pytest

from feed2llm import chat, subtitles
from feed2llm.asr import fullwidth_punct
from feed2llm.model import Seg, SourceError
from feed2llm.resolver import classify, extract_links
from feed2llm.sources import bilibili, douyin, kuaishou, xiaohongshu
from feed2llm.sources.base import extract_json_var, find_dicts, fmt_time
from feed2llm.util import safe_filename


# ---------------- 链接识别 ----------------
@pytest.mark.parametrize("text, expected", [
    ("【波普尔为什么说…】 https://b23.tv/5W9eJYy", ["https://b23.tv/5W9eJYy"]),
    ("BV1VNew67EsV", ["https://www.bilibili.com/video/BV1VNew67EsV"]),
    ("av170001", ["https://www.bilibili.com/video/av170001"]),
    ("7.66 复制打开抖音，看看【xx的作品】 https://v.douyin.com/iAbCdEf/ 12@3.com",
     ["https://v.douyin.com/iAbCdEf/"]),
    ("看这个：https://www.zhihu.com/question/123，挺好", ["https://www.zhihu.com/question/123"]),
    ("xhslink.com/a/AbC123 复制本条信息", ["https://xhslink.com/a/AbC123"]),
    ("没有链接的一段话", []),
])
def test_extract_links(text, expected):
    assert extract_links(text) == expected


@pytest.mark.parametrize("url, plat", [
    ("https://www.bilibili.com/video/BV1VNew67EsV", "bilibili"),
    ("https://b23.tv/5W9eJYy", "bilibili"),
    ("https://www.iesdouyin.com/share/video/1/", "douyin"),
    ("https://v.kuaishou.com/abc", "kuaishou"),
    ("https://www.xiaohongshu.com/explore/abc", "xiaohongshu"),
    ("https://zhuanlan.zhihu.com/p/1", "zhihu"),
    ("https://mp.weixin.qq.com/s/xyz", "wechat_article"),
    ("https://youtu.be/jNQXAC9IVRw", "youtube"),
    ("https://notbilibili.com/x", "generic"),
])
def test_classify(url, plat):
    assert classify(url) == plat


# ---------------- 各平台 ID 解析 ----------------
def test_bilibili_parse_id():
    assert bilibili.parse_id("https://www.bilibili.com/video/BV1VNew67EsV/?p=3") == ({"bvid": "BV1VNew67EsV"}, 3)
    assert bilibili.parse_id("https://www.bilibili.com/video/av170001") == ({"aid": "170001"}, None)
    with pytest.raises(SourceError):
        bilibili.parse_id("https://www.bilibili.com/")


def test_bilibili_select_parts():
    assert bilibili.select_parts("", 5, None) == [1]
    assert bilibili.select_parts("", 5, 9) == [5]
    assert bilibili.select_parts("all", 3, None) == [1, 2, 3]
    assert bilibili.select_parts("1,3-4", 5, None) == [1, 3, 4]


def test_wbi_sign_reference_vector():
    # 来自 bilibili-API-collect 文档的公开示例
    key = bilibili.mixin_key("7cd084941338484aae1ad9425b84077c", "4932caff0ff746eab6f01bf08b70ac45")
    assert key == "ea1db124af3c7062474693fa704f4ff8"
    signed = bilibili.wbi_sign({"foo": "114", "bar": "514", "zab": 1919810}, key, ts=1702204169)
    assert signed["w_rid"] == "8f6f2b5b3d485fe1886cec6a0be8c5d4"


def test_other_parse_ids():
    assert douyin.parse_id("https://www.douyin.com/video/7372484719365098803") == "7372484719365098803"
    assert douyin.parse_id("https://www.douyin.com/jingxuan?modal_id=7372484719365098803") == "7372484719365098803"
    assert kuaishou.parse_id("https://www.kuaishou.com/short-video/3x9t4cf7vwa538g") == "3x9t4cf7vwa538g"
    assert xiaohongshu.parse_id("https://www.xiaohongshu.com/explore/6a88f16a000000002800b7d3?xsec_token=x") \
        == "6a88f16a000000002800b7d3"


# ---------------- 页面数据提取 ----------------
def test_extract_json_var_handles_undefined_and_strings():
    page = '<script>window.__INITIAL_STATE__={"a":undefined,"b":"}{\\"","c":[1,{"noteId":"n1"}]};</script>'
    data = extract_json_var(page, "window.__INITIAL_STATE__")
    assert data == {"a": None, "b": '}{"', "c": [1, {"noteId": "n1"}]}
    assert find_dicts(data, lambda d: d.get("noteId") == "n1") == [{"noteId": "n1"}]
    assert extract_json_var("no data here", "window.X") is None


def test_fmt_time_seconds_and_ms():
    assert fmt_time(0) is None and fmt_time("x") is None
    assert fmt_time(1790740800) == fmt_time(1790740800000)


# ---------------- 字幕解析 ----------------
def test_parse_srt():
    srt = "1\n00:00:01,000 --> 00:00:02,500\n你好\n\n2\n00:00:03,000 --> 00:00:04,000\n<i>世界</i>\n"
    segs = subtitles.parse_any(srt, "srt")
    assert [(s.start, s.end, s.text) for s in segs] == [(1.0, 2.5, "你好"), (3.0, 4.0, "世界")]


def test_parse_rolling_vtt_dedupes():
    vtt = ("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nhello\n\n"
           "00:00:02.000 --> 00:00:04.000\nhello\nworld\n\n"
           "00:00:04.000 --> 00:00:06.000\nworld\nagain\n")
    assert [s.text for s in subtitles.parse_any(vtt, "vtt")] == ["hello", "world", "again"]


def test_parse_bilibili_and_json3():
    bjson = '{"body":[{"from":0,"to":1.5,"content":"第一句"},{"from":1.5,"to":3,"content":" "}]}'
    assert [s.text for s in subtitles.parse_any(bjson, "json")] == ["第一句"]
    j3 = {"events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Hi "}, {"utf8": "there"}]},
                     {"tStartMs": 1000, "aAppend": 1, "segs": [{"utf8": "\n"}]}]}
    assert [(s.start, s.text) for s in subtitles.parse_json3(j3)] == [(0.0, "Hi there")]


def test_dedupe_limits_repeats():
    segs = [Seg(i, i + 1, "谢谢观看") for i in range(5)] + [Seg(9, 10, "下一句")]
    assert [s.text for s in subtitles.dedupe(segs)] == ["谢谢观看", "谢谢观看", "下一句"]


# ---------------- 转写后处理 ----------------
@pytest.mark.parametrize("src, dst", [
    ("你好,世界", "你好，世界"),
    ("真的吗?是的!", "真的吗？是的！"),
    ("结论:可以", "结论：可以"),
    ("1943年,他写完了.", "1943年，他写完了。"),
    ("version 3.11, ok", "version 3.11, ok"),
    ("第3,第4", "第3，第4"),
    ("比如NIPS,也就是现在", "比如NIPS，也就是现在"),
    ("低于1%,手写数字", "低于1%，手写数字"),
    ("叫LeNet5,Le取自", "叫LeNet5，Le取自"),
    ("动物﹌交通工具﹌日常物品", "动物，交通工具，日常物品"),
    ("参数1,000个", "参数1,000个"),
])
def test_fullwidth_punct(src, dst):
    assert fullwidth_punct(src) == dst


def test_split_points_cut_at_silence():
    import numpy as np
    from feed2llm.asr import split_points
    sr = 16000
    audio = np.full(700 * sr, 0.5, dtype=np.float32)   # 700 秒"有声"
    audio[308 * sr:309 * sr] = 0.0                      # 第 308 秒有一段静音
    pts = split_points(audio, 300)
    assert pts[0] == 0 and pts[-1] == len(audio)
    assert 308 * sr <= pts[1] <= 309 * sr               # 切在静音里，而不是死板的 300 秒
    assert all(b > a for a, b in zip(pts, pts[1:]))
    assert split_points(audio[: 200 * sr], 300) == [0, 200 * sr]


def test_asr_hint_uses_description_without_tags():
    from feed2llm.cli import asr_hint
    from feed2llm.model import Item, Part
    item = Item(platform="douyin", id="1", url="u", title="卷积神经网络",
                description="卷积神经网络\n杨立昆发明了池化。https://x.com/a #人工智能 @某人 🐱")
    hint = asr_hint(item, Part())
    assert hint.startswith("卷积神经网络。杨立昆发明了池化")
    assert "#" not in hint and "http" not in hint and "@" not in hint and "🐱" not in hint
    assert hint.count("卷积神经网络") == 1


# ---------------- 聊天记录 ----------------
def test_parse_time_formats():
    assert chat.parse_time("2026-09-30 9:01:02") == datetime(2026, 9, 30, 9, 1, 2)
    assert chat.parse_time("2026年9月30日 21:10") == datetime(2026, 9, 30, 21, 10)
    assert chat.parse_time(1790740800) == chat.parse_time(1790740800000)
    assert chat.parse_time("not a time") is None


QQ_EXPORT = """消息记录（此消息记录为文本格式，不支持重新导入）

================================================================
消息对象:张三
================================================================

2026-09-30 9:01:02 张三(123456789)
早

2026-09-30 9:01:30 张三(123456789)
[图片]

2026-09-30 9:01:45 张三(123456789)
书单发群里了

2026-09-30 9:05:00 李四<lisi@example.com>
收到[表情]

2026-10-01 20:00:00 张三(123456789)
国庆快乐
"""


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "gb18030", "utf-16"])
def test_qq_export_end_to_end(tmp_path: Path, encoding):
    f = tmp_path / "聊天记录_张三.txt"
    f.write_bytes(QQ_EXPORT.encode(encoding))
    title, chunks, raw = chat.process(f)
    text = "\n".join(chunks)
    assert title == "张三"
    assert "123456789" not in text and "lisi@example.com" not in text
    assert "[图片]" not in text and "[表情]" not in text
    assert "[09:01] 张三：早，书单发群里了" in text   # 同一人 180 秒内的连续消息合并
    assert "[09:05] 李四：收到" in text
    assert "## 2026-10-01" in text


def test_chat_title_from_header_or_filename(tmp_path: Path):
    f = tmp_path / "QQ聊天记录 随便起的名字.txt"
    f.write_text(QQ_EXPORT.replace("消息对象:张三", "消息对象:读书会"), encoding="utf-8")
    title, chunks, _ = chat.process(f)
    assert title == "读书会" and chunks[0].startswith("# 聊天记录：读书会\n")
    g = tmp_path / "微信聊天记录 王五.txt"
    g.write_text("[2026-09-30 10:00] 王五: 一\n[2026-09-30 10:05] 我: 二\n[2026-09-30 10:09] 王五: 三\n",
                 encoding="utf-8")
    assert chat.process(g)[0] == "王五"


def test_memotrace_csv(tmp_path: Path):
    f = tmp_path / "wx.csv"
    f.write_text(
        "localId,TalkerId,Type,SubType,IsSender,CreateTime,Status,StrContent,StrTime,Remark,NickName,Sender\n"
        "1,1,1,0,0,1790740800,2,几点开会？,2026-09-30 10:00:00,,王五,wxid_a\n"
        "2,1,1,0,1,1790740860,2,十点,2026-09-30 10:01:00,,,wxid_me\n"
        '3,1,10000,0,0,1790740870,2,"""王五""拍了拍你",2026-09-30 10:01:10,,,\n',
        encoding="utf-8-sig")
    _, chunks, _ = chat.process(f, self_name="我")
    text = "\n".join(chunks)
    assert "王五：几点开会？" in text and "我：十点" in text and "拍了拍" not in text


def test_render_chunks_on_day_boundary():
    msgs = [chat.Msg(datetime(2026, 9, d, 10), "甲", "字" * 100) for d in range(1, 6)]
    chunks = chat.render(msgs, "t", max_chars=250)
    assert len(chunks) > 1
    assert all(c.count("## 2026-09-") >= 1 for c in chunks)


# 格式取自 QQChatExporter 源码 text_exporter.rs
QCE_TXT = """[QQChatExporter V5 / https://github.com/shuakami/qq-chat-exporter]
===============================================
           QQ聊天记录导出文件
===============================================
聊天名称: 读书会
聊天类型: 群聊
消息总数: 4

[1]
[管理员] 张三:
时间: 2026-09-30 20:01:02
内容: 今晚聊第三章

[2]
张三:
时间: 2026-09-30 20:01:30
内容: [图片消息]
资源: 1 个文件
  - image: a.jpg

[3]
李四:
时间: 2026-09-30 20:05:00
内容: 好
第二行
回复: 2026-09-30 20:01:02 张三 - 今晚聊第三章

[4]
系统:
时间: 2026-09-30 20:06:00
内容: [系统消息]

导出完成
总计导出 4 条消息
"""


def test_qq_chat_exporter_txt(tmp_path: Path):
    f = tmp_path / "export.txt"
    f.write_text(QCE_TXT, encoding="utf-8")
    assert chat.looks_like_chat(f)
    title, chunks, raw = chat.process(f)
    text = "\n".join(chunks)
    assert title == "读书会" and raw == 4
    assert "[20:01] 张三：今晚聊第三章" in text and "管理员" not in text
    assert "[20:05] 李四：好\n  第二行" in text
    assert "图片消息" not in text and "系统消息" not in text and "回复:" not in text


def test_qq_chat_exporter_json(tmp_path: Path):
    import json
    data = {"metadata": {}, "chatInfo": {"name": "读书会", "type": "group"}, "statistics": {},
            "messages": [
                {"id": "1", "timestamp": 1790740800000, "time": "2026-09-30T12:00:00Z", "type": "normal",
                 "recalled": False, "system": False, "sender": {"uid": "u1", "uin": "123456", "name": "张三"},
                 "content": {"text": "大家好", "elements": [{"type": "text"}]}},
                {"id": "2", "timestamp": 1790740810000, "recalled": False, "system": False,
                 "sender": {"uid": "u2", "name": "李四", "remark": "老李"},
                 "content": {"text": "", "elements": [{"type": "image"}]}},
                {"id": "3", "timestamp": 1790740900000, "recalled": True, "system": False,
                 "sender": {"name": "李四"}, "content": {"text": "撤回的话"}},
                {"id": "4", "timestamp": 1790741000000, "recalled": False, "system": False,
                 "sender": {"name": "李四", "remark": "老李"}, "content": {"text": "收到"}}]}
    f = tmp_path / "qce.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert chat.looks_like_chat(f)
    title, chunks, _ = chat.process(f)
    text = "\n".join(chunks)
    assert title == "读书会"
    assert "张三：大家好" in text and "老李：收到" in text
    assert "撤回的话" not in text and "[图片]" not in text and "123456" not in text


# 格式取自 WeFlow 源码 TxtFormatter.ts / JsonFormatter.ts
def test_weflow_txt_and_json(tmp_path: Path):
    import json
    f = tmp_path / "微信聊天记录 王五.txt"
    f.write_text("2026-09-30 21:15:03 '王五'\n几点开会？\n\n2026-09-30 21:16:00 '我'\n十点\n\n"
                 "2026-09-30 21:16:30 '王五'\n好\n\n", encoding="utf-8")
    assert chat.looks_like_chat(f)
    title, chunks, _ = chat.process(f)
    assert title == "王五" and "王五：几点开会？" in chunks[0] and "我：十点" in chunks[0] and "'" not in chunks[0]
    msgs = [
        {"localId": 1, "createTime": 1790740800, "formattedTime": "2026-09-30 12:00:00", "type": "文本消息",
         "localType": 1, "content": "在吗", "isSend": 0, "senderUsername": "wxid_a", "senderDisplayName": "王五"},
        {"localId": 2, "createTime": 1790740860, "type": "表情", "localType": 47, "content": "<emoji/>",
         "isSend": 1, "senderUsername": "wxid_me", "senderDisplayName": "刘"},
        {"localId": 3, "createTime": 1790740900, "type": "文本消息", "localType": 1, "content": "在",
         "isSend": 1, "senderUsername": "wxid_me", "senderDisplayName": "刘"},
        {"localId": 4, "createTime": 1790740950, "type": "系统消息", "localType": 10000,
         "content": "你撤回了一条消息", "isSend": 1}]
    g = tmp_path / "weflow.json"
    g.write_text(json.dumps({"session": {"displayName": "王五"}, "messages": msgs}, ensure_ascii=False),
                 encoding="utf-8")
    assert chat.looks_like_chat(g)
    title, chunks, _ = chat.process(g)
    text = "\n".join(chunks)
    assert title == "王五" and "王五：在吗" in text and "我：在" in text
    assert "emoji" not in text and "撤回" not in text and "wxid" not in text


def test_wechat_mobile_share_text(tmp_path: Path):
    f = tmp_path / "share.txt"
    f.write_text("Below is the chat history between 王五 and 刘\n\n—————  2026-09-30  —————\n\n\n"
                 "王五  21:15\n\n几点开会？\n\n\n刘  21:16\n\n十点\n\n—————  2026-10-01  —————\n\n\n"
                 "王五  09:00\n\n国庆快乐\n", encoding="utf-8")
    assert chat.looks_like_chat(f)
    _, chunks, raw = chat.process(f)
    text = "\n".join(chunks)
    assert raw == 3 and "[21:15] 王五：几点开会？" in text and "[21:16] 刘：十点" in text
    assert "## 2026-10-01" in text and "Below is" not in text


# 格式取自 douyin-chat-export 源码 extractor/exporter.py（ChatLab 标准格式 0.0.2）
def test_chatlab_json_private_chat(tmp_path: Path):
    import json
    data = {
        "chatlab": {"version": "0.0.2", "exportedAt": 1790740800, "generator": "douyin-chat-export"},
        "meta": {"name": "与王五的对话", "platform": "douyin", "type": "private", "ownerId": "me_uid"},
        "members": [{"platformId": "me_uid", "accountName": "刘"}, {"platformId": "u2", "accountName": "王五"}],
        "messages": [
            {"sender": "u2", "accountName": "王五", "timestamp": 1790740800, "type": 0,
             "content": "在吗", "platformMessageId": "1"},
            {"sender": "me_uid", "accountName": "刘", "timestamp": 1790740830, "type": 0,
             "content": "在", "platformMessageId": "2"},
            {"sender": "u2", "accountName": "王五", "timestamp": 1790740860, "type": 1,
             "content": "data:image/png;base64,abc123", "platformMessageId": "3"},
        ],
    }
    f = tmp_path / "export.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert chat.looks_like_chat(f)
    title, chunks, raw = chat.process(f, self_name="我")
    text = "\n".join(chunks)
    assert title == "王五" and raw == 3
    assert "王五：在吗" in text and "我：在" in text
    assert "base64" not in text and "[图片]" not in text  # 没有 keep_media，图片占位被清洗掉


# 格式取自 douyin-chat-export 源码 extractor/exporter.py（JSONL：header/member/message 逐行）
def test_chatlab_jsonl_group_chat(tmp_path: Path):
    import json
    lines = [
        {"_type": "header", "chatlab": {"version": "0.0.2"},
         "meta": {"name": "读书会", "platform": "douyin", "type": "group", "ownerId": "me", "groupId": "g1"}},
        {"_type": "member", "platformId": "me", "accountName": "刘"},
        {"_type": "member", "platformId": "u2", "accountName": "张三"},
        {"_type": "message", "sender": "u2", "accountName": "张三", "timestamp": 1790740800, "type": 0,
         "content": "今晚聊第三章", "platformMessageId": "1"},
        {"_type": "message", "sender": "me", "accountName": "刘", "timestamp": 1790740830, "type": 0,
         "content": "好", "platformMessageId": "2"},
    ]
    f = tmp_path / "export.jsonl"
    f.write_text("\n".join(json.dumps(l, ensure_ascii=False) for l in lines), encoding="utf-8")
    assert chat.looks_like_chat(f)
    title, chunks, raw = chat.process(f, self_name="我")
    text = "\n".join(chunks)
    assert title == "读书会" and raw == 2
    assert "张三：今晚聊第三章" in text and "我：好" in text


def test_safe_filename():
    out = safe_filename('a/b:c*?"<>|d\\e')
    assert out and not set('/\\:*?"<>|') & set(out)
    assert len(safe_filename("长" * 200, 60)) <= 60


# ---------------- 术语校正 ----------------
def test_term_fix_corrects_homophones_from_description():
    from feed2llm.terms import correct_terms
    vocab = "卷积神经网络。再加上池化压缩和反向传播，三块积木搭成了LeNet-5。学术界说这是炼金术。杨立昆没有认输。"
    segs = [Seg(0, 1, "再加上驰化层压缩数据。然后迟化压一下。你叫杨立坤。"),
            Seg(1, 2, "磁化再压一下。你们就是在练经术。Lenet 5 处理灰度图。")]
    out, fixes = correct_terms(segs, vocab)
    text = "".join(s.text for s in out)
    assert "池化层" in text and "然后池化" in text and "杨立昆" in text
    assert "池化再压" in text          # 2 字易混音：池化已确认后才改
    assert "炼金术" in text and "LeNet 5" in text
    assert sum(fixes.values()) == 6


def test_term_fix_leaves_real_words_alone():
    from feed2llm.terms import correct_terms
    vocab = "那时，人们开始识别图片。他们说这只是实验。人工智能。"
    original = "那是一个只能识别数字的网络，她做了实验，没有人相信。"
    out, fixes = correct_terms([Seg(0, 1, original)], vocab)
    assert out[0].text == original and not fixes


def test_squeeze_punct_runs():
    from feed2llm.asr import squeeze_punct
    assert squeeze_punct("…" * 300) == "……"
    assert squeeze_punct("好的。。。走吧......") == "好的。走吧……"
    assert squeeze_punct("等等……然后") == "等等……然后"


def test_term_fix_uses_author_name():
    from feed2llm.cli import Runner  # noqa: F401 - 确保导入路径正常
    from feed2llm.terms import correct_terms
    out, fixes = correct_terms([Seg(0, 1, "别忘记一键三连并关注汉马网。")], "女性是否天生政治意识落后？\n捍马网")
    assert out[0].text == "别忘记一键三连并关注捍马网。" and fixes["汉马网→捍马网"] == 1
