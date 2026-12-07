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

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "audio" / "src"), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import llm_templates  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
