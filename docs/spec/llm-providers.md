# Spec：密钥接入模块（五厂商模板）

## 问题（立项时点；现状以代码为唯一事实依据）

对话路径只有一个写死的 DeepSeek 客户端（`llm.py`）：协议、端点、key 的环境变量名全部写在代码里，换厂商等于改代码。分类器与对话共用这个客户端，厂商差异会直接漏到上层。

## 方案

把"厂商"变成数据：**Template**（协议族 + 端点 + 鉴权方式 + 默认模型 + 缓存字段路径）加上 **Key**（凭据）等于一个可用连接。对话路径只认 `LLMProvider` 缝，不认厂商。

| 模板 | 协议族 | 默认端点 | key 环境变量 | 缓存命中原始字段 |
|---|---|---|---|---|
| openai | OpenAI 兼容 | `https://api.openai.com/v1` | `OPENAI_API_KEY` | `usage.prompt_tokens_details.cached_tokens` |
| claude | Anthropic | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` | `usage.cache_read_input_tokens` |
| qwen | OpenAI 兼容 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` | `usage.prompt_tokens_details.cached_tokens` |
| deepseek | OpenAI 兼容 | `https://api.deepseek.com` | `DEEPSEEK_API_KEY` | `usage.prompt_cache_hit_tokens` |
| glm | OpenAI 兼容 | `https://open.bigmodel.cn/api/paas/v4` | `ZHIPU_API_KEY` | `usage.prompt_tokens_details.cached_tokens` |

- OpenAI 兼容族共用一套请求与响应实现，四个模板之间只是数据差异。
- claude 走独立 adapter：`/messages` 路径、`x-api-key` 与 `anthropic-version` 头、system 为顶层字段、usage 字段名不同。
- usage 归一化为 `{prompt_tokens, completion_tokens, total_tokens, cache_hit_tokens?}`；**缓存字段缺失就不产出该键**；显示规则见 `docs/design/user-signals.md`。
- key 仍放 `.env`（复用现有 `load_env`），模板表与当前选择放配置；v1 不做密钥管理界面。

## User stories

1. 写一个 key、改一行配置，对话就走那家厂商，代码零改动。
2. claude 模板发出的请求头与请求体符合 Anthropic 协议，而不是套错的 OpenAI 形状。
3. 返回缓存字段的厂商，尾注显示缓存命中；不返回的只显示 tokens。
4. 没 key 或 key 错时给出人类可读的错误，不拖垮 TTS 与存储。

## 实现决策

- 缝不变：`providers.LLMProvider` 协议与 `set_llm` 注入点保持原样，模板只改工厂。
- 循环写一次的理由（承原实现 ADR-0012 否决表）：工具循环折叠进每个 adapter，换模型就得重写循环，违背换厂商诉求；循环放编排层，编排会再胖。所以 ≤3 轮循环在共享实现里写一次，adapter 只做单轮 transport（内部 seam）。
- 现有 DeepSeek 默认行为逐字保留（含 `thinking: disabled`），作为回归基线。
- 工具循环 v1 只保证 OpenAI 兼容族；claude 的工具调用映射不在本期。
- 分类器经 `providers.get_llm` 取客户端，不碰 `llm.py` 内部。

## 测试决策

- 假 HTTP 钉住两个协议族的请求形状与响应解析；五个模板各跑一轮。
- usage 归一化表测试：带缓存字段 / 不带 / 部分带，三种情况。
- 既有测试保持绿；DeepSeek 默认路径的断言不改。

## Out of scope

密钥管理界面（**无人接管**：deployment-demo 只交付 BYOK 单次输入；缺口登记见 [tickets](../tickets.md) 后续候选「用户配置模块」）、流式输出、跨厂商工具调用对齐、自动故障转移、金额估算。
