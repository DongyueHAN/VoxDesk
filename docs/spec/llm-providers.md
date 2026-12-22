# Spec：密钥接入模块（五厂商模板）

## 接入边界

- 通过配置切换厂商。[模板注册表](../../llm_templates.py)定义协议族、端点、凭据环境变量、默认模型和缓存字段路径。凭据放在 `.env`。缺失或无效时提示用户，TTS 与存储仍应可用。
- 保持 `providers.LLMProvider` 与 `set_llm` 接口稳定，分类器通过 `providers.get_llm` 获取客户端。工具循环最多三轮，由共享层负责，适配器只处理单轮传输。工具调用仅承诺 OpenAI 兼容族。
- [协议回归](../../tests/test_llm_templates.py)使用假 HTTP 验证两种协议。保留 DeepSeek 默认请求的字节级兼容性，包括 `thinking: disabled`。
- [用量归一化](../../usage.py)与[显示规则](../design/user-signals.md#额度显示)分开。缺失字段不补零，参见[用量测试](../../tests/test_usage_normalization.py)。

## Out of scope

密钥管理界面（**无人接管**：deployment-demo 只交付 BYOK 单次输入；缺口登记见 [tickets](../tickets.md) 后续候选「用户配置模块」）、流式输出、跨厂商工具调用对齐、自动故障转移、金额估算。
