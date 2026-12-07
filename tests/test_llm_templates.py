"""C1 模板注册与密钥解析：五厂商模板 + 双协议族假厂商。

测试面（ADR-0012 内部 seam）：
- `llm_templates` 是**纯数据表**：五条严格照 `docs/spec/llm-providers.md` 的
  模板列（协议族 / 默认端点 / key 环境变量 / 缓存命中原始字段 + 默认模型），
  当前选择走 `VOXDESK_LLM_TEMPLATE`（默认 deepseek）；
- `llm.build_transport()` 按模板构造单轮 transport：OpenAI 兼容族共用
  `OpenAIChat`，claude 走独立 `llm_claude.ClaudeChat`；
- 假厂商 = 本地 stdlib `http.server`（端口 0），记录请求路径/头/JSON body，
  五个模板各跑一轮对话并断言请求形状与响应解析；
- **DeepSeek 默认路径逐字不变**作为回归基线：payload（含 `thinking: disabled`
  的键序与字节）、错误文案、`ChatReply` 字段；
- 缺 key 的错误可读，且组合根构造/health 不报错、首次 complete 才失败。

不接真厂商、不发外网请求（假 server 只绑 127.0.0.1:0）。

跑法（仓库根）：
    & 'D:\\VoxDesk\\.agents\\impl-venv\\Scripts\\python.exe' -m pytest tests/test_llm_templates.py -q
"""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import llm  # noqa: E402
import llm_claude  # noqa: E402
import llm_templates  # noqa: E402
import providers  # noqa: E402
from llm import ChatReply, DeepSeekChat, DeepSeekError  # noqa: E402

NO_ENV_FILES = [ROOT / "tests" / "_no_such_env_file.env"]

# spec 表五列（docs/spec/llm-providers.md）+ 本票面的默认模型。
SPEC_ROWS = {
    "openai": (
        "openai",
        "https://api.openai.com/v1",
        "OPENAI_API_KEY",
        "usage.prompt_tokens_details.cached_tokens",
    ),
    "claude": (
        "claude",
        "https://api.anthropic.com/v1",
        "ANTHROPIC_API_KEY",
        "usage.cache_read_input_tokens",
    ),
    "qwen": (
        "openai",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "DASHSCOPE_API_KEY",
        "usage.prompt_tokens_details.cached_tokens",
    ),
    "deepseek": (
        "openai",
        "https://api.deepseek.com",
        "DEEPSEEK_API_KEY",
        "usage.prompt_cache_hit_tokens",
    ),
    "glm": (
        "openai",
        "https://open.bigmodel.cn/api/paas/v4",
        "ZHIPU_API_KEY",
        "usage.prompt_tokens_details.cached_tokens",
    ),
}


class TemplateRegistryTests(unittest.TestCase):
    """模板 = 数据：五条严格照 spec 表，选择走配置，未知名字明确报错。"""

    def test_five_templates_registered_in_spec_order(self) -> None:
        self.assertEqual(
            [t.name for t in llm_templates.TEMPLATES],
            ["openai", "claude", "qwen", "deepseek", "glm"],
        )
        self.assertEqual(list(llm_templates.BY_NAME), [t.name for t in llm_templates.TEMPLATES])

    def test_rows_match_spec_table(self) -> None:
        for name, (family, base_url, key_env, cache_field) in SPEC_ROWS.items():
            with self.subTest(template=name):
                template = llm_templates.BY_NAME[name]
                self.assertEqual(template.family, family)
                self.assertEqual(template.default_base_url, base_url)
                self.assertEqual(template.key_env, key_env)
                self.assertEqual(template.cache_hit_field, cache_field)

    def test_default_models_registered(self) -> None:
        # deepseek 默认模型是旧行为（DeepSeek 默认路径逐字不变的一部分）。
        self.assertEqual(llm_templates.BY_NAME["deepseek"].default_model, "deepseek-flash")
        for template in llm_templates.TEMPLATES:
            with self.subTest(template=template.name):
                self.assertTrue(template.default_model, "每个模板必须有默认模型")

    def test_deepseek_extra_payload_is_thinking_disabled_and_others_empty(self) -> None:
        self.assertEqual(
            llm_templates.BY_NAME["deepseek"].extra_payload,
            {"thinking": {"type": "disabled"}},
        )
        for name in ("openai", "claude", "qwen", "glm"):
            with self.subTest(template=name):
                self.assertEqual(llm_templates.BY_NAME[name].extra_payload, {})

    def test_selected_template_defaults_to_deepseek(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(llm_templates.TEMPLATE_ENV, None)
            self.assertEqual(llm_templates.selected_name(), "deepseek")
            self.assertIs(llm_templates.get_template(), llm_templates.BY_NAME["deepseek"])

    def test_selection_reads_environment_variable(self) -> None:
        with mock.patch.dict(os.environ, {llm_templates.TEMPLATE_ENV: "glm"}, clear=False):
            self.assertEqual(llm_templates.selected_name(), "glm")
            self.assertIs(llm_templates.get_template(), llm_templates.BY_NAME["glm"])

    def test_unknown_template_raises_clear_config_error(self) -> None:
        with mock.patch.dict(os.environ, {llm_templates.TEMPLATE_ENV: "nope"}, clear=False):
            with self.assertRaises(llm_templates.UnknownTemplate) as ctx:
                llm_templates.get_template()
        message = str(ctx.exception)
        self.assertIn("nope", message)
        self.assertIn(llm_templates.TEMPLATE_ENV, message)
        for name in SPEC_ROWS:
            self.assertIn(name, message)

    def test_five_templates_are_importable_data_without_network(self) -> None:
        # 纯数据模块：import/构造不读 key、不发网络（key 解析在 transport 构造时）。
        self.assertEqual(len(llm_templates.TEMPLATES), 5)
        for template in llm_templates.TEMPLATES:
            self.assertIn(template.family, {"openai", "claude"})
            self.assertFalse(template.default_base_url.endswith("/"))


# ============================================================== 假厂商 / 回归基线
MESSAGES = [{"role": "system", "content": "系统提示"}, {"role": "user", "content": "你好"}]
USER_ONLY = [{"role": "user", "content": "现在几点"}]

OPENAI_RESPONSE = {
    "id": "chatcmpl-fake",
    "model": "fake-openai-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": " 你好！ "},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
}

TOOL_SCHEMAS = [
    {"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}
]
TOOL_CALL = {
    "id": "call-1",
    "type": "function",
    "function": {"name": "web_search", "arguments": '{"query": "时间"}'},
}

CLAUDE_RESPONSE = {
    "id": "msg_fake",
    "type": "message",
    "role": "assistant",
    "model": "fake-claude-model",
    "content": [
        {"type": "text", "text": "你好"},
        {"type": "text", "text": "！"},
    ],
    "usage": {"input_tokens": 4, "output_tokens": 6},
    "stop_reason": "end_turn",
}

# 真实编排会带两条 system（人设提示 + 联网关闭提示）+ 用户消息（voice_app._build_messages）。
CLAUDE_MESSAGES = [
    {"role": "system", "content": "系统提示"},
    {"role": "system", "content": "联网工具已关闭"},
    {"role": "user", "content": "你好"},
]

# 重构前 DeepSeekChat 实测的请求体（键序 + 字节）：作为「逐字不变」回归基线。
DEEPSEEK_PAYLOAD = (
    '{"model": "deepseek-flash", "messages": [{"role": "user", "content": "现在几点"}], '
    '"temperature": 0.7, "max_tokens": 900, "stream": false, '
    '"thinking": {"type": "disabled"}}'
)
DEEPSEEK_PAYLOAD_WITH_TOOLS = (
    '{"model": "deepseek-flash", "messages": [{"role": "user", "content": "现在几点"}], '
    '"temperature": 0.7, "max_tokens": 900, "stream": false, '
    '"thinking": {"type": "disabled"}, "tools": [{"type": "function", "function": '
    '{"name": "web_search", "parameters": {"type": "object"}}}], "tool_choice": "auto"}'
)

ALL_ENV_KEYS = [
    llm_templates.TEMPLATE_ENV,
    "DEEPSEEK_MODEL",
    "DEEPSEEK_BASE_URL",
    *(template.key_env for template in llm_templates.TEMPLATES),
]


@contextmanager
def clean_env(**env):
    """屏蔽真实 .env 兜底与宿主环境：只保留显式注入的变量（key/模板/模型）。"""
    with mock.patch.object(llm, "ENV_FILES", NO_ENV_FILES):
        with mock.patch.dict(os.environ, env, clear=False):
            for key in ALL_ENV_KEYS:
                if key not in env:
                    os.environ.pop(key, None)
            yield


class FakeVendorServer:
    """本地假厂商（stdlib http.server，端口 0）：记录 POST，按预设返回。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.response: object = OPENAI_RESPONSE
        self.raw_response: bytes | None = None
        self.status = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                outer.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": raw,
                    }
                )
                payload = outer.raw_response
                if payload is None:
                    payload = json.dumps(outer.response).encode("utf-8")
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args) -> None:  # pragma: no cover - 静默
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_port}"

    def last_request(self) -> dict:
        return self.requests[-1]

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


class OpenAICompatibleFakeHTTPTests(unittest.TestCase):
    """OpenAI 兼容族（四个模板）共用一套实现：假 HTTP 各跑一轮。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = FakeVendorServer()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.close()

    def setUp(self) -> None:
        self.server.requests.clear()
        self.server.response = OPENAI_RESPONSE
        self.server.raw_response = None
        self.server.status = 200

    def build(self, template_name: str):
        template = llm_templates.BY_NAME[template_name]
        with clean_env(**{template.key_env: f"env-key-{template_name}"}):
            return llm.build_transport(template=template_name, base_url=self.server.base_url)

    def test_openai_family_templates_each_complete_one_round(self) -> None:
        for name in ("openai", "qwen", "deepseek", "glm"):
            with self.subTest(template=name):
                self.server.requests.clear()
                transport = self.build(name)
                reply = transport.chat(MESSAGES)
                request = self.server.last_request()
                self.addCleanup(self.server.requests.clear)

                self.assertEqual(request["path"], "/chat/completions")
                self.assertEqual(
                    request["headers"].get("authorization"), f"Bearer env-key-{name}"
                )
                self.assertEqual(request["headers"].get("content-type"), "application/json")
                body = json.loads(request["body"].decode("utf-8"))
                self.assertEqual(body["model"], llm_templates.BY_NAME[name].default_model)
                self.assertEqual(body["messages"], MESSAGES)
                self.assertEqual(body["temperature"], 0.7)
                self.assertEqual(body["max_tokens"], 900)
                self.assertIs(body["stream"], False)
                self.assertEqual("thinking" in body, name == "deepseek")

                self.assertIsInstance(reply, ChatReply)
                self.assertEqual(reply.text, "你好！")  # 响应 content 已 strip
                self.assertEqual(reply.model, "fake-openai-model")
                self.assertEqual(reply.usage, OPENAI_RESPONSE["usage"])
                self.assertEqual(reply.tool_calls, [])
                self.assertIsNone(reply.first_token_ms)
                self.assertGreaterEqual(reply.total_ms, 0.0)

    def test_openai_family_shares_openai_chat_implementation(self) -> None:
        for name in ("openai", "qwen", "deepseek", "glm"):
            with self.subTest(template=name):
                transport = self.build(name)
                self.assertIsInstance(transport, llm.OpenAIChat)
                self.assertIs(transport.template, llm_templates.BY_NAME[name])
                self.assertTrue(callable(getattr(transport, "chat", None)))


class DeepSeekRegressionTests(unittest.TestCase):
    """DeepSeek 默认路径逐字不变：payload 字节、错误文案、ChatReply/属性。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = FakeVendorServer()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.close()

    def setUp(self) -> None:
        self.server.requests.clear()
        self.server.response = OPENAI_RESPONSE
        self.server.raw_response = None
        self.server.status = 200

    def test_compat_class_payload_byte_identical(self) -> None:
        with clean_env():
            transport = DeepSeekChat(api_key="ds-key", base_url=self.server.base_url)
        self.assertEqual(transport.model, "deepseek-flash")
        self.assertEqual(transport.base_url, self.server.base_url)
        self.assertEqual(transport.timeout, 90.0)
        reply = transport.chat(USER_ONLY)
        request = self.server.last_request()
        self.assertEqual(request["path"], "/chat/completions")
        self.assertEqual(request["headers"].get("authorization"), "Bearer ds-key")
        self.assertEqual(request["headers"].get("accept"), "application/json")
        self.assertEqual(request["body"].decode("utf-8"), DEEPSEEK_PAYLOAD)
        self.assertEqual(reply.text, "你好！")
        self.assertEqual(reply.model, "fake-openai-model")
        self.assertEqual(reply.usage, OPENAI_RESPONSE["usage"])

    def test_compat_class_tools_payload_byte_identical(self) -> None:
        self.server.response = {
            "model": "fake-openai-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
                }
            ],
        }
        with clean_env():
            transport = DeepSeekChat(api_key="ds-key", base_url=self.server.base_url)
        reply = transport.chat(USER_ONLY, tools=TOOL_SCHEMAS)
        self.assertEqual(
            self.server.last_request()["body"].decode("utf-8"), DEEPSEEK_PAYLOAD_WITH_TOOLS
        )
        self.assertEqual(reply.text, "")
        self.assertEqual(reply.tool_calls, [TOOL_CALL])
        self.assertIsNone(reply.usage)

    def test_default_provider_path_payload_byte_identical(self) -> None:
        # 组合根默认路径：DeepSeekLLM() 懒构造 → llm.build_transport()（配置默认 deepseek）
        with clean_env(DEEPSEEK_API_KEY="ds-key", DEEPSEEK_BASE_URL=self.server.base_url):
            adapter = providers.DeepSeekLLM()
            self.assertIsNone(adapter.model)  # 构造不构造 transport
            reply = adapter.complete(USER_ONLY)
            self.assertEqual(llm.active_template().name, "deepseek")
        body = self.server.last_request()["body"].decode("utf-8")
        self.assertEqual(body, DEEPSEEK_PAYLOAD)
        self.assertEqual(reply.text, "你好！")
        self.assertEqual(reply.model, "fake-openai-model")
        self.assertEqual(reply.usage, OPENAI_RESPONSE["usage"])
        self.assertEqual(reply.tool_rounds, 0)
        self.assertIsNone(reply.first_token_ms)
        self.assertEqual(adapter.model, "deepseek-flash")  # health: 已构造 transport 的模型

    def test_legacy_model_env_override_still_effective(self) -> None:
        with clean_env(
            DEEPSEEK_API_KEY="ds-key",
            DEEPSEEK_MODEL="deepseek-chat",
            DEEPSEEK_BASE_URL=self.server.base_url,
        ):
            transport = llm.build_transport()
            transport.chat(USER_ONLY)
        payload = self.server.last_request()["body"].decode("utf-8")
        self.assertIn('"model": "deepseek-chat"', payload)

    def test_error_texts_byte_identical(self) -> None:
        cases = [
            (
                401,
                {"error": "invalid key"},
                None,
                'DeepSeek HTTP 401：{"error": "invalid key"}',
            ),
            (
                200,
                {"model": "deepseek-flash"},
                None,
                "DeepSeek 没有 choices：{'model': 'deepseek-flash'}",
            ),
            (200, None, b"<html>bad gateway</html>", "DeepSeek 返回的不是 JSON"),
        ]
        for status, response, raw, expected in cases:
            with self.subTest(expected=expected):
                self.server.status = status
                self.server.response = response
                self.server.raw_response = raw
                with clean_env():
                    transport = DeepSeekChat(api_key="ds-key", base_url=self.server.base_url)
                with self.assertRaises(DeepSeekError) as ctx:
                    transport.chat(USER_ONLY)
                self.assertEqual(str(ctx.exception), expected)


class TemplateConfigTests(unittest.TestCase):
    """当前选择走配置：模板名 → transport → 请求；未知模板/缺 key 明确报错。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = FakeVendorServer()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.close()

    def setUp(self) -> None:
        self.server.requests.clear()
        self.server.response = OPENAI_RESPONSE
        self.server.raw_response = None
        self.server.status = 200

    def test_selected_template_switches_provider_transport(self) -> None:
        with clean_env(VOXDESK_LLM_TEMPLATE="glm", ZHIPU_API_KEY="zhipu-env-key"):
            adapter = providers.DeepSeekLLM(base_url=self.server.base_url)
            reply = adapter.complete(USER_ONLY)
        request = self.server.last_request()
        self.assertEqual(request["path"], "/chat/completions")
        self.assertEqual(request["headers"].get("authorization"), "Bearer zhipu-env-key")
        body = json.loads(request["body"].decode("utf-8"))
        self.assertEqual(body["model"], llm_templates.BY_NAME["glm"].default_model)
        self.assertEqual("thinking" in body, False)
        self.assertEqual(reply.text, "你好！")

    def test_unknown_template_selection_raises_clear_error(self) -> None:
        with clean_env(VOXDESK_LLM_TEMPLATE="nope"):
            with self.assertRaises(DeepSeekError) as ctx:
                llm.active_template()
        message = str(ctx.exception)
        self.assertIn("未知的 LLM 模板：nope", message)
        self.assertIn(llm_templates.TEMPLATE_ENV, message)
        for name in SPEC_ROWS:
            self.assertIn(name, message)

    def test_unknown_template_fails_at_first_complete_not_construction(self) -> None:
        with clean_env(VOXDESK_LLM_TEMPLATE="nope"):
            adapter = providers.DeepSeekLLM()  # 构造不 raise
            self.assertIsNone(adapter.model)
            with self.assertRaises(providers.LLMError) as ctx:
                adapter.complete(USER_ONLY)
        self.assertIn("未知的 LLM 模板：nope", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, DeepSeekError)

    def test_missing_key_fails_at_first_complete_not_construction(self) -> None:
        with clean_env(VOXDESK_LLM_TEMPLATE="openai"):
            adapter = providers.DeepSeekLLM()  # 缺 key：构造不 raise（health 也不报错）
            self.assertIsNone(adapter.model)
            with self.assertRaises(providers.LLMError) as ctx:
                adapter.complete(USER_ONLY)
        self.assertIn("没有 API key", str(ctx.exception))
        self.assertIn("OPENAI_API_KEY", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, DeepSeekError)


class MissingKeyTests(unittest.TestCase):
    def test_missing_key_error_names_template_key_env(self) -> None:
        for name in ("openai", "qwen", "deepseek", "glm"):
            template = llm_templates.BY_NAME[name]
            with self.subTest(template=template.name):
                with clean_env():
                    with self.assertRaises(DeepSeekError) as ctx:
                        llm.build_transport(template=template.name)
                self.assertIn("没有 API key", str(ctx.exception))
                self.assertIn(template.key_env, str(ctx.exception))

    def test_deepseek_compat_missing_key_message_byte_identical(self) -> None:
        with clean_env():
            with self.assertRaises(DeepSeekError) as ctx:
                DeepSeekChat()
        self.assertEqual(
            str(ctx.exception),
            f"没有 API key：请在 {NO_ENV_FILES[0]} 写 DEEPSEEK_API_KEY=sk-...",
        )

    def test_get_api_key_stays_deepseek_for_legacy_consumers(self) -> None:
        # 公开名/旧语义保留：search.py 与 /api/health 仍读 DeepSeek key
        with clean_env(DEEPSEEK_API_KEY="ds-key", OPENAI_API_KEY="oa-key"):
            self.assertEqual(llm.get_api_key(), "ds-key")
            self.assertEqual(llm.get_api_key_for("openai"), "oa-key")
            self.assertEqual(llm.get_api_key_for(llm_templates.BY_NAME["claude"]), "")


class ClaudeAdapterTests(unittest.TestCase):
    """claude 独立 adapter：Anthropic 协议形状 + 响应解析 + 工具调用明确拒绝。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = FakeVendorServer()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.close()

    def setUp(self) -> None:
        self.server.requests.clear()
        self.server.response = CLAUDE_RESPONSE
        self.server.raw_response = None
        self.server.status = 200

    def build(self):
        with clean_env(ANTHROPIC_API_KEY="claude-env-key"):
            return llm.build_transport(
                template="claude", base_url=f"{self.server.base_url}/v1"
            )

    def test_claude_request_shape_and_response_parsing(self) -> None:
        transport = self.build()
        self.assertIsInstance(transport, llm_claude.ClaudeChat)
        self.assertNotIsInstance(transport, llm.OpenAIChat)  # 独立 adapter，不套 OpenAI 形状
        reply = transport.chat(CLAUDE_MESSAGES)
        request = self.server.last_request()

        self.assertEqual(request["path"], "/v1/messages")
        headers = request["headers"]
        self.assertEqual(headers.get("x-api-key"), "claude-env-key")
        self.assertEqual(headers.get("anthropic-version"), "2023-06-01")
        self.assertEqual(headers.get("content-type"), "application/json")
        self.assertNotIn("authorization", headers)  # 不用 OpenAI 的 Bearer 鉴权

        body = json.loads(request["body"].decode("utf-8"))
        self.assertEqual(body["model"], llm_templates.BY_NAME["claude"].default_model)
        self.assertEqual(body["max_tokens"], 900)
        self.assertEqual(body["temperature"], 0.7)
        self.assertEqual(body["system"], "系统提示\n\n联网工具已关闭")  # system 是顶层字符串
        self.assertEqual(body["messages"], [{"role": "user", "content": "你好"}])  # 已抽出 system
        self.assertNotIn("stream", body)
        self.assertNotIn("thinking", body)

        self.assertEqual(reply.text, "你好！")  # content[*].text 拼接
        self.assertEqual(reply.model, "fake-claude-model")
        self.assertEqual(reply.usage, CLAUDE_RESPONSE["usage"])  # usage 原样带出（C2 再归一化）
        self.assertEqual(reply.tool_calls, [])
        self.assertIsNone(reply.first_token_ms)
        self.assertGreaterEqual(reply.total_ms, 0.0)

    def test_claude_without_system_messages_omits_top_level_system(self) -> None:
        transport = self.build()
        reply = transport.chat([{"role": "user", "content": "你好"}])
        body = json.loads(self.server.last_request()["body"].decode("utf-8"))
        self.assertNotIn("system", body)
        self.assertEqual(reply.text, "你好！")

    def test_claude_tools_raise_clear_error_and_send_nothing(self) -> None:
        transport = self.build()
        with self.assertRaises(DeepSeekError) as ctx:
            transport.chat(CLAUDE_MESSAGES, tools=TOOL_SCHEMAS)
        message = str(ctx.exception)
        self.assertIn("Claude", message)
        self.assertIn("不支持工具调用", message)
        self.assertEqual(self.server.requests, [])  # 明确报错，不静默忽略、不发请求

    def test_claude_tools_degrade_to_single_round_with_warning(self) -> None:
        """code-review D：编排层把 claude 的工具轮降级为单轮无工具（不抛错）。"""
        from contextlib import redirect_stdout
        from io import StringIO

        class _Tools:
            schemas = TOOL_SCHEMAS

            def execute(self, name, arguments):
                raise AssertionError("降级单轮不应执行工具")

        out = StringIO()
        with clean_env(VOXDESK_LLM_TEMPLATE="claude", ANTHROPIC_API_KEY="claude-env-key"):
            adapter = providers.DeepSeekLLM(base_url=f"{self.server.base_url}/v1")
            with redirect_stdout(out):
                reply = adapter.complete(USER_ONLY, tools=_Tools())
        self.assertIn("不支持工具调用", out.getvalue())
        self.assertIn("降级为单轮无工具", out.getvalue())
        self.assertEqual(reply.text, "你好！")
        self.assertEqual(reply.tool_rounds, 0)
        self.assertEqual(len(self.server.requests), 1)  # 只发单轮请求
        body = json.loads(self.server.last_request()["body"].decode("utf-8"))
        self.assertNotIn("tools", body)

    def test_claude_missing_key_error_readable(self) -> None:
        with clean_env():
            with self.assertRaises(DeepSeekError) as ctx:
                llm.build_transport(template="claude")
        message = str(ctx.exception)
        self.assertIn("没有 API key", message)
        self.assertIn("ANTHROPIC_API_KEY", message)

    def test_claude_http_error_text_readable(self) -> None:
        self.server.status = 401
        self.server.response = {"error": {"message": "invalid x-api-key"}}
        transport = self.build()
        with self.assertRaises(DeepSeekError) as ctx:
            transport.chat(USER_ONLY)
        self.assertIn("Claude HTTP 401", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
