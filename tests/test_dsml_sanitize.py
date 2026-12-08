"""DSML 标记泄漏健壮性（S3）测试：预算耗尽强制无工具末轮的 content 清洗。

背景（旧 `docs/impl/PITFALLS.md` #55，证据 `git show 4f8c632:docs/impl/PITFALLS.md`）：
3 轮工具预算耗尽后强制无工具末轮，DeepSeek 仍可能把它的内部工具调用标记
（DSML，`<｜DSML｜...>` 一类）写进 content；这些标记不是用户可读文本，不得
进 `Reply.text`。

测试面 = 行为：
- `providers.run_tool_loop` 的「强制无工具末轮」出口（本文件的核心形状：
  3 轮 tool_calls + 第 4 次带 DSML 的 content → Reply.text 无标记）；
- `llm.sanitize_dsml` 纯函数（清洗规则要窄：只删已知标记块，不碰正常尖括号）；
- `llm.DeepSeekChat.chat` 响应解析（本地 fake HTTP，不接真模型/外网）。

DeepSeek 实际形态来自公开资料（DSML = DeepSeek 内部工具调用序列化，规范形 +
网关重解码后的畸变：双竖线、竖线/全角竖线、少 `tool_`、小写等）；测试把支持
的全部形态写死。

跑法（仓库根）：
    & 'D:\\VoxDesk\\.agents\\impl-venv\\Scripts\\python.exe' -m pytest tests/test_dsml_sanitize.py -q
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from llm import ChatReply, DeepSeekChat, sanitize_dsml  # noqa: E402
from providers import LLMError, run_tool_loop  # noqa: E402

MESSAGES = [{"role": "user", "content": "现在几点"}]

# 规范形（全角竖线 ｜ = U+FF5C；DeepSeek 文档/实测的 DSML 序列化）：
#   <｜DSML｜tool_calls> / <｜DSML｜invoke ...> / <｜DSML｜parameter ...>
CANONICAL_BLOCK = (
    "<｜DSML｜tool_calls>\n"
    '<｜DSML｜invoke name="get_time">\n'
    '<｜DSML｜parameter name="timezone" string="true">Asia/Shanghai</｜DSML｜parameter>\n'
    "</｜DSML｜invoke>\n"
    "</｜DSML｜tool_calls>"
)
DSML_CANONICAL = "现在是 12 点。\n" + CANONICAL_BLOCK

# 网关重解码后的畸变：全角竖线成双、`tool_` 丢成空格 + 裸 `calls`。
# 2026-12-08 真机复现（DeepSeek 强制无工具末轮）返回的正是这一形态。
MANGLED_BLOCK = (
    "<｜｜DSML｜｜ calls>\n"
    '<｜｜DSML｜｜ invoke name="bash">\n'
    '<｜｜DSML｜｜ parameter name="command" string="true">ls -la</｜｜DSML｜｜ parameter>\n'
    "</｜｜DSML｜｜ invoke>\n"
    "</｜｜DSML｜｜ calls>"
)
DSML_MANGLED = "我先看一下。\n" + MANGLED_BLOCK

# ASCII 竖线 + `function_calls` 变体（旧文档形态）。
FUNCTION_CALLS_BLOCK = (
    "<|DSML| function_calls>\n"
    '<|DSML| invoke name="x">\n'
    '<|DSML| parameter name="k" string="true">v</|DSML| parameter>\n'
    "</|DSML| invoke>\n"
    "</|DSML| function_calls>"
)
DSML_FUNCTION_CALLS = "答案：\n" + FUNCTION_CALLS_BLOCK

# 小写 + 标记前多一个竖线（`|<|dsml|`）：
LOWERCASE_LEADING_PIPE_BLOCK = (
    '|<|dsml|invoke name="x">'
    '<|dsml|parameter name="q" string="true">北京</|dsml|parameter>'
    "</|dsml|invoke>"
)
DSML_LOWERCASE_LEADING_PIPE = "好\n" + LOWERCASE_LEADING_PIPE_BLOCK

# ASCII 大写 + 标记前多一个竖线（题面点名的 `|<|DSML|`）。
UPPERCASE_LEADING_PIPE_BLOCK = (
    '|<|DSML|invoke name="x">'
    '<|DSML|parameter name="q" string="true">北京</|DSML|parameter>'
    "</|DSML|invoke>"
)
DSML_UPPERCASE_LEADING_PIPE = "好\n" + UPPERCASE_LEADING_PIPE_BLOCK

# 空白变体：全角空格 U+3000 / 普通空格夹在 `<`、竖线、DSML、标签之间。
WHITESPACE_VARIANT_BLOCK = (
    "<　｜　DSML　｜　tool_calls >\n"
    '<\u3000｜ DSML ｜\u3000invoke name="x" >\n'
    '< ｜ DSML ｜ parameter name="q" string="true" >北京< / ｜ DSML ｜ parameter >\n'
    "< / ｜ DSML ｜ invoke >\n"
    "< / ｜ DSML ｜ tool_calls >"
)
DSML_WHITESPACE_VARIANT = "好\n" + WHITESPACE_VARIANT_BLOCK

# 「只有开头被截断」：外层 tool_calls 包络缺失，只剩 invoke/parameter。
ENVELOPE_MISSING_BLOCK = (
    '<｜DSML｜invoke name="web_search">\n'
    '<｜DSML｜parameter name="query" string="true">现在几点</｜DSML｜parameter>\n'
    "</｜DSML｜invoke>"
)
DSML_ENVELOPE_MISSING = "好\n" + ENVELOPE_MISSING_BLOCK

# 截断到 EOF：标签开完但没有闭合（工具调用写一半被切）。
TRUNCATED_OPEN_TAGS_BLOCK = (
    '<｜DSML｜invoke name="web_search">\n'
    '<｜DSML｜parameter name="query" string="true">现在几点'
)
DSML_TRUNCATED_OPEN_TAGS = "好的，现在时间是" + TRUNCATED_OPEN_TAGS_BLOCK

# 截断到连标签的 `>` 都没有。
TRUNCATED_MARKER_PREFIX = "<|DSML|invoke name="
DSML_TRUNCATED_MARKER = "好的，现在时间是" + TRUNCATED_MARKER_PREFIX

# 开头一个标签被截断 + 后面是完整内层块。
TRUNCATED_OPEN_TAG_THEN_BLOCK = (
    '<｜DSML｜tool_calls<｜DSML｜invoke name="x">'
    '<｜DSML｜parameter name="q" string="true">北京</｜DSML｜parameter>'
    "</｜DSML｜invoke>"
)
DSML_TRUNCATED_OPEN_TAG_THEN_BLOCK = "回答：" + TRUNCATED_OPEN_TAG_THEN_BLOCK


def tool_call_reply(text: str = "") -> ChatReply:
    """单轮 transport 返回的 tool_calls ChatReply（OpenAI-compatible）。"""
    return ChatReply(
        text=text,
        tool_calls=[
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "web_search", "arguments": '{"query": "now"}'},
            }
        ],
        model="scripted-model",
    )


class ScriptedTransport:
    """内部 seam fake：单轮 chat 脚本（ChatReply 或 Exception），记录调用。"""

    model = "scripted-model"

    def __init__(self, script=None, default=None) -> None:
        self.calls: list[dict] = []
        self.script = list(script or [])
        self.default = default or ChatReply(text="最终回答", model=self.model)

    def chat(self, messages, *, tools=None, max_tokens=900, temperature=0.7):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": tools,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        item = self.script.pop(0) if self.script else self.default
        if isinstance(item, Exception):
            raise item
        return item


class FakeTools:
    """ToolExecutor fake：canned (content, sources)，记录调用。"""

    def __init__(self, content: str = "工具结果") -> None:
        self.calls: list[tuple[str, dict]] = []
        self.content = content
        self._schemas = [{"type": "function", "function": {"name": "web_search"}}]

    @property
    def schemas(self) -> list[dict]:
        return self._schemas

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return self.content, []


class ForcedFinalLeakTests(unittest.TestCase):
    """核心验收形状：3 轮工具预算耗尽 + 强制无工具末轮返回 DSML。"""

    def test_budget_exhausted_forced_final_with_dsml_block_returns_clean_text(self) -> None:
        transport = ScriptedTransport(
            script=[
                tool_call_reply(text=DSML_CANONICAL),
                tool_call_reply(text=DSML_CANONICAL),
                tool_call_reply(text=DSML_CANONICAL),
                ChatReply(text=DSML_CANONICAL),
            ]
        )
        tools = FakeTools()
        reply = run_tool_loop(transport, MESSAGES, tools=tools)

        self.assertEqual(len(transport.calls), 4)  # 3 工具轮 + 1 强制末轮
        self.assertEqual(reply.tool_rounds, 3)
        self.assertIsNone(transport.calls[3]["tools"])  # 末轮强制无工具
        self.assertEqual(reply.text, "现在是 12 点。")
        for marker in ("DSML", "｜", "<|"):
            self.assertNotIn(marker, reply.text)


class SanitizeFormsTests(unittest.TestCase):
    """`llm.sanitize_dsml`：DeepSeek 实际可能的标记形态都要删干净。"""

    def test_canonical_fullwidth_block_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_CANONICAL), "现在是 12 点。")

    def test_mangled_double_bar_block_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_MANGLED), "我先看一下。")

    def test_ascii_function_calls_block_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_FUNCTION_CALLS), "答案：")

    def test_lowercase_and_leading_pipe_block_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_LOWERCASE_LEADING_PIPE), "好")
        self.assertEqual(sanitize_dsml(DSML_UPPERCASE_LEADING_PIPE), "好")

    def test_whitespace_variant_block_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_WHITESPACE_VARIANT), "好")

    def test_envelope_missing_block_stripped(self) -> None:
        # 「只有开头被截断」：没有外层 tool_calls 包络，直接是 invoke 块。
        self.assertEqual(sanitize_dsml(DSML_ENVELOPE_MISSING), "好")

    def test_truncated_open_tags_to_eof_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_TRUNCATED_OPEN_TAGS), "好的，现在时间是")

    def test_truncated_marker_without_closing_gt_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_TRUNCATED_MARKER), "好的，现在时间是")

    def test_truncated_opening_tag_then_complete_block_stripped(self) -> None:
        self.assertEqual(sanitize_dsml(DSML_TRUNCATED_OPEN_TAG_THEN_BLOCK), "回答：")

    def test_multiple_blocks_keep_text_between(self) -> None:
        text = (
            f"开头\n{ENVELOPE_MISSING_BLOCK}\n中间这句保留\n{CANONICAL_BLOCK}\n结尾"
        )
        self.assertEqual(sanitize_dsml(text), "开头\n中间这句保留\n结尾")

    def test_multiline_block_between_text_keeps_both_sides(self) -> None:
        text = f"前段\n{CANONICAL_BLOCK}\n后段"
        self.assertEqual(sanitize_dsml(text), "前段\n后段")

    def test_marker_only_text_becomes_empty(self) -> None:
        for marker_text in (
            CANONICAL_BLOCK,
            MANGLED_BLOCK,
            FUNCTION_CALLS_BLOCK,
            ENVELOPE_MISSING_BLOCK,
            TRUNCATED_OPEN_TAGS_BLOCK,
            TRUNCATED_MARKER_PREFIX,
        ):
            with self.subTest(marker_text=marker_text[:20]):
                self.assertEqual(sanitize_dsml(marker_text), "")

    def test_dangling_closing_tag_fragment_removed(self) -> None:
        self.assertEqual(sanitize_dsml("回答：</｜DSML｜invoke>"), "回答：")

    def test_crlf_block_stripped(self) -> None:
        text = "现在是 12 点。\r\n" + CANONICAL_BLOCK.replace("\n", "\r\n")
        self.assertEqual(sanitize_dsml(text), "现在是 12 点。")


class SanitizeNarrownessTests(unittest.TestCase):
    """清洗规则要窄：正常文本（含尖括号/其他竖线标记）原样不动。"""

    def test_normal_text_untouched(self) -> None:
        for text in (
            "用 <div> 包起来，注意 a < b > c，还有 <3 和 <>。",
            "其他竖线标记 <|endoftext|>、<|im_start|>、<|tool_call|> 都不是 DSML。",
            "竖线 |x| 和 || 以及 ｜ 都不是标记。",
            "DSML 是 DeepSeek 的内部标记，这段话不该被删。",
            "普通回答，没有标记。",
            "",
        ):
            with self.subTest(text=text):
                self.assertEqual(sanitize_dsml(text), text)

    def test_normal_text_with_markdown_and_code_fence_untouched(self) -> None:
        text = "看 `a <|x|> b` 和 ```\nif a < b:\n    pass\n``` 这两处。"
        self.assertEqual(sanitize_dsml(text), text)

    def test_sanitize_is_idempotent(self) -> None:
        cleaned = sanitize_dsml(DSML_CANONICAL)
        self.assertEqual(sanitize_dsml(cleaned), cleaned)


class _FakeDeepSeekHandler(BaseHTTPRequestHandler):
    """本地 fake DeepSeek `/chat/completions`（端口 0，不连外网）。"""

    response: dict = {}

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = json.dumps(self.response, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # 静音测试输出
        pass


def _chat_with_content(content: str) -> ChatReply:
    """起本地 fake HTTP 服务，让 `DeepSeekChat.chat` 解析指定 content。"""
    handler = type("FakeDeepSeekHandler", (_FakeDeepSeekHandler,), {})
    handler.response = {
        "model": "fake-model",
        "choices": [{"message": {"content": content, "tool_calls": []}}],
        "usage": {"total_tokens": 1},
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        chat = DeepSeekChat(
            api_key="test-key", base_url=f"http://127.0.0.1:{server.server_port}", timeout=5
        )
        return chat.chat(MESSAGES)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


class DeepSeekChatParsingTests(unittest.TestCase):
    """`llm.py` 响应解析层也清洗（transport 是 DeepSeek 形态的归属地）。"""

    def test_leaked_marker_in_content_stripped_by_transport(self) -> None:
        reply = _chat_with_content(DSML_CANONICAL)
        self.assertEqual(reply.text, "现在是 12 点。")
        self.assertEqual(reply.tool_calls, [])

    def test_normal_content_unchanged_by_transport(self) -> None:
        reply = _chat_with_content("现在是 12 点。")
        self.assertEqual(reply.text, "现在是 12 点。")

    def test_marker_only_content_becomes_empty_text_not_raised(self) -> None:
        # transport 只返回空 text；空文本契约由 run_tool_loop 统一抛 LLMError。
        reply = _chat_with_content(CANONICAL_BLOCK)
        self.assertEqual(reply.text, "")


class ForcedFinalLeakErrorTests(unittest.TestCase):
    """强制末轮清洗后为空：走既有 LLMError 契约，不静默返回空回答。"""

    def test_forced_final_only_markers_raises_existing_llm_error(self) -> None:
        transport = ScriptedTransport(
            script=[
                tool_call_reply(),
                tool_call_reply(),
                tool_call_reply(),
                ChatReply(text=CANONICAL_BLOCK),
            ]
        )
        with self.assertRaises(LLMError) as ctx:
            run_tool_loop(transport, MESSAGES, tools=FakeTools())
        self.assertEqual(str(ctx.exception), "工具调用后模型仍未返回文本")

    def test_forced_final_normal_text_unchanged(self) -> None:
        transport = ScriptedTransport(
            script=[tool_call_reply(), tool_call_reply(), tool_call_reply(), ChatReply(text="现在是 12 点。")]
        )
        reply = run_tool_loop(transport, MESSAGES, tools=FakeTools())
        self.assertEqual(reply.text, "现在是 12 点。")

    def test_forced_final_multi_block_and_truncated_cleaned(self) -> None:
        leaked = (
            "好\n"
            f"{ENVELOPE_MISSING_BLOCK}\n正文保留\n{TRUNCATED_OPEN_TAGS_BLOCK}"
        )
        transport = ScriptedTransport(
            script=[tool_call_reply(), tool_call_reply(), tool_call_reply(), ChatReply(text=leaked)]
        )
        reply = run_tool_loop(transport, MESSAGES, tools=FakeTools())
        self.assertEqual(reply.text, "好\n正文保留")

    def test_early_final_leak_also_cleaned(self) -> None:
        transport = ScriptedTransport(
            script=[tool_call_reply(), ChatReply(text=DSML_CANONICAL)]
        )
        reply = run_tool_loop(transport, MESSAGES, tools=FakeTools())
        self.assertEqual(reply.tool_rounds, 1)
        self.assertEqual(reply.text, "现在是 12 点。")

    def test_single_shot_leak_also_cleaned(self) -> None:
        transport = ScriptedTransport(script=[ChatReply(text=DSML_CANONICAL)])
        reply = run_tool_loop(transport, MESSAGES, tools=None)
        self.assertEqual(reply.tool_rounds, 0)
        self.assertEqual(reply.text, "现在是 12 点。")


if __name__ == "__main__":
    unittest.main()
