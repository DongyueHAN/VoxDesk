"""LLM 厂商模板注册表：把「厂商」变成数据（spec：docs/spec/llm-providers.md）。

一条 `Template` = 协议族（family）+ 默认端点 + key 环境变量 + 默认模型 +
缓存命中原始字段；本模块只登记数据，不解析 key、不发网络请求。构造客户端在
`llm.build_transport()`（OpenAI 兼容族 → `llm.OpenAIChat`；claude →
`llm_claude.ClaudeChat`），对话路径只认 `providers.LLMProvider` 缝。

当前选择配置（环境变量；`llm.load_env` 会把 `.env` 读进进程环境后再看）：
    VOXDESK_LLM_TEMPLATE   当前模板名；默认 `deepseek`。
                           可选：openai / claude / qwen / deepseek / glm。
    DEEPSEEK_MODEL         旧行为保留：**仅 deepseek 模板**的模型覆盖。
    DEEPSEEK_BASE_URL      旧行为保留：**仅 deepseek 模板**的端点覆盖。
    <各模板 key_env>       key 仍放 `.env`，环境变量名见 TEMPLATES
                           （OPENAI_API_KEY / ANTHROPIC_API_KEY /
                           DASHSCOPE_API_KEY / DEEPSEEK_API_KEY / ZHIPU_API_KEY）。

`cache_hit_field` 是厂商响应里「缓存命中 token」的原始点分路径，C2 做 usage
归一化时消费；本票只登记、不解析。`extra_payload` 是合并进 OpenAI 兼容请求
体的厂商专属字段（deepseek 的 `thinking: disabled`，语音链路低延迟基线）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

TEMPLATE_ENV = "VOXDESK_LLM_TEMPLATE"
DEFAULT_TEMPLATE = "deepseek"


class UnknownTemplate(ValueError):
    """配置的模板名不在注册表中（配置错误；`llm` 侧翻译成 `DeepSeekError`）。"""


@dataclass(frozen=True)
class Template:
    """一条厂商模板（数据表；数据列与 spec 表一一对应）。

    `label` 只用于人类可读文案（错误前缀 / 状态展示），不参与协议。
    """

    name: str
    family: str  # "openai"（OpenAI 兼容族）| "claude"（Anthropic）
    default_base_url: str
    key_env: str
    default_model: str
    cache_hit_field: str  # 原始响应字段点分路径（C2 消费）
    label: str
    extra_payload: dict = field(default_factory=dict)


TEMPLATES: tuple[Template, ...] = (
    Template(
        name="openai",
        family="openai",
        default_base_url="https://api.openai.com/v1",
        key_env="OPENAI_API_KEY",
        default_model="gpt-4o-mini",
        cache_hit_field="usage.prompt_tokens_details.cached_tokens",
        label="OpenAI",
    ),
    Template(
        name="claude",
        family="claude",
        default_base_url="https://api.anthropic.com/v1",
        key_env="ANTHROPIC_API_KEY",
        default_model="claude-sonnet-4-5",
        cache_hit_field="usage.cache_read_input_tokens",
        label="Claude",
    ),
    Template(
        name="qwen",
        family="openai",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        key_env="DASHSCOPE_API_KEY",
        default_model="qwen-plus",
        cache_hit_field="usage.prompt_tokens_details.cached_tokens",
        label="Qwen",
    ),
    Template(
        name="deepseek",
        family="openai",
        default_base_url="https://api.deepseek.com",
        key_env="DEEPSEEK_API_KEY",
        default_model="deepseek-flash",
        cache_hit_field="usage.prompt_cache_hit_tokens",
        label="DeepSeek",
        # 语音链路优先低延迟；需要思考时改为 {"thinking": {"type": "enabled"}}。
        extra_payload={"thinking": {"type": "disabled"}},
    ),
    Template(
        name="glm",
        family="openai",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        key_env="ZHIPU_API_KEY",
        default_model="glm-4.6",
        cache_hit_field="usage.prompt_tokens_details.cached_tokens",
        label="GLM",
    ),
)

BY_NAME: dict[str, Template] = {template.name: template for template in TEMPLATES}


def selected_name() -> str:
    """当前选择的模板名（只读环境变量，不读 `.env`；调用方先 `load_env()`）。"""
    return (os.environ.get(TEMPLATE_ENV) or "").strip() or DEFAULT_TEMPLATE


def get_template(name: str | None = None) -> Template:
    """按名取模板；None → 当前选择（`VOXDESK_LLM_TEMPLATE`，默认 deepseek）。

    未知名字抛 `UnknownTemplate`（ValueError）：配置错误要明确报错，不静默兜底。
    """
    resolved = name if name is not None else selected_name()
    template = BY_NAME.get(resolved)
    if template is None:
        options = " / ".join(BY_NAME)
        raise UnknownTemplate(
            f"未知的 LLM 模板：{resolved}（{TEMPLATE_ENV}；可选：{options}）"
        )
    return template
