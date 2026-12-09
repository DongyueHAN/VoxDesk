# GLOSSARY

一个本地语音陪伴桌面应用：说话进去，模型作答，说话出来。让它的回答风格、规矩和本事能随使用而改变，而不是写死在代码里。

## Language

**Mode**:
产品层的交互形态（通用 / 陪伴），决定前端行为，并选定使用哪张 **Persona**。
_Avoid_: 人设、profile

**Character（角色）**:
产品层可选的"和谁交互"包：2D **形象**、音色与多个性格变体；一个性格变体对应一张 **Persona** 卡。与 **Mode** 的分别：Mode 是怎么交互，Character 是和谁交互。
_Avoid_: 人设包、2D 模型

**形象**:
**Character** 的视觉呈现（2D live 形态）。"模型"一词保留给 LLM / TTS。
_Avoid_: 2D 模型

**Persona**:
一段描述"它是谁"的文本——角色、语气、称呼、边界，每轮对话恒常注入；是 **Character** 一个性格变体的文本投影。
_Avoid_: 人格、prompt、system prompt、模式

**Policy**:
一条"必须怎样、禁止怎样"的约束，独立于 **Persona** 存在，可单独增删。
_Avoid_: 规则、指令、偏好

**Skill**:
一类任务的程序性做法，带触发条件与步骤；常驻的只有它的名字与一句话说明，正文按需取用。
_Avoid_: 工具、插件、模板、技能包

**Signal**:
用户对某一条回答的一次反应（喜欢、不喜欢、重新生成、复制、朗读），是 **Correction** 与 **Candidate** 的唯一来源。对话文本里的纠正性语句也会被记为 Signal（见 **Implicit Signal**）。
_Avoid_: 反馈、评价数据、打分、点赞

**Implicit Signal**:
用户对话文本里出现的纠正性语句（如「别用列表」「太长了」）被自动记为的 **Signal**；同一 **Facet** 累计 ≥2 次才允许晋升（ADR-0004）。
_Avoid_: 隐式反馈、自动打分

**Tail Note**:
回答正文下方、不参与朗读的那条操作条，承载 **Signal**。
_Avoid_: 工具栏、按钮条、footer、附注

**Facet**:
一条 **Signal** 所指的子系统与属性，例如音色归 TTS、性格归 **Persona**；不同 **Facet** 路由到不同子系统。
_Avoid_: 标签、分类、维度、方面

**Correction**:
由 **Signal** 触发的一次带 **Facet** 的不满表达，是新增或修改 **Policy** 或 **Persona** 的来源。
_Avoid_: 反馈、修正、差评

**Candidate**:
由模型自动提出、尚未被用户确认的 **Policy** 或 **Persona** 改动；晋升之前不参与任何输出。
_Avoid_: 草稿、建议、待办

**Promote**:
把一条 **Candidate** 变成生效的 **Policy** 或 **Persona** 修订；只发生在会话边界（归档、上下文被迫压缩、判断器认定），不发生在对话中途。
_Avoid_: 固化、学习、入库、采纳

**Compile**:
把已生效的 **Persona**、**Policy** 与 **Skill** 索引拼成一段注入文本的动作，发生在写入时而不是每轮对话时；它与 **Promote** 是两件事，启动时重建缓存属于 **Compile** 而非 **Promote**。
_Avoid_: 检索、召回、RAG、拼提示词

**Recall**:
取回具体发生过的事实，须按当下提问检索；与 **Compile** 是两条彼此独立的读路径。
_Avoid_: 记忆、回忆录、知识库

**Memory**:
歧义词，本仓不使用。需要指向具体东西时改说 **Persona**、**Policy**、**Skill** 或 **Recall**。
_Avoid_: 记忆库、长期记忆、人设记忆

**Template**:
一家 LLM 厂商的协议族、端点与鉴权方式的预设；当前只有 OpenAI 兼容与 Anthropic 两个协议族。
_Avoid_: preset、厂商配置、渠道

**Key**:
绑定到某个 **Template** 的凭据；两者合起来构成一个可用的 LLM 连接，对话路径只认连接不认厂商名。
_Avoid_: secret、token、API 字符串

**Golden Set**:
一组固定输入及其期望行为，用来验证 **Persona** 与 **Policy** 是否真的改变了输出。
_Avoid_: 测试集、评测集、回归集

**受控演示**:
把本机服务临时分享给他人试用的一层薄边界：演示口令会话、单 IP 限流、部署者 key 的全局日 **免费额度**、超额 **BYOK**、**审计**；它不是公网生产形态，不做账号体系与内容审查。
_Avoid_: 公网部署、上线、SaaS
_Avoid_: demo mode、演示环境

**演示口令**:
部署者写在 `data/deploy.json` 里的访问口令，访客用它换一个 HttpOnly 会话 Cookie；口令不落前端存储，由部署者线下分发。
_Avoid_: 密码、admin 密码、token

**免费额度**:
受控演示里由部署者 key 承担的每日 token 预算（默认 20 万，日界 00:00 Asia/Shanghai，单进程内存计数）；用尽后请求返回 402，提示改用 **BYOK**。
_Avoid_: 配额、quota、限额

**BYOK**:
Bring Your Own Key：访客自带 **Key**，随单次聊天请求经服务器中转给厂商，用后即弃、不落盘、不缓存、不进日志；v1 只接受 DeepSeek。
_Avoid_: 自带密钥、用户 key、自带账号

**审计**:
受控演示的一行一请求 JSONL 记录，字段白名单为时间 / IP / **Template** / 模型 / usage / 是否 **BYOK** / 耗时；不含正文与 **Key**。
_Avoid_: 日志、access log、埋点

## Engineering

**ASR**:
自动语音识别：语音 → 文本。

**TTS**:
文本转语音：回答文字 → 音频文件。

**WAV**:
波形音频文件格式；语音合成的输出载体。

**LLM**:
大语言模型：生成回答的云端脑子。

**seam**:
不改其内部就能替换行为的位置，即模块接口所在处。
_Avoid_: 边界、boundary

**adapter**:
在 seam 上满足接口的具体实现（一个模型或运行时）；一个 adapter 是假想 seam，两个才是真 seam。

**内部 seam**:
模块实现内部私有的 seam（如共享工具循环背后的单轮 transport），不经外部接口暴露。

**资产清单**:
大文件资产（音色包、知识原件、模型权重）的登记表：数据库存登记行，文件系统存文件；跨模型统一存储的钩子。
_Avoid_: 文件列表、资源表

**差距优先（mind the gap）**:
治理原则：所有现状（实现）都可以更改，从 intent 出发、依据事实判断；更改优先级 = 理想与现实差距的降序。agent 供料（grilling 讨论理想、可视化现状、复述 intent 以明确不变量），开发者感受差距并排序。硬规定见 AGENTS.md。
_Avoid_: 现状豁免、技术债优先、实现惯性
