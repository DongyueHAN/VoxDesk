# Spec：受控演示部署（口令、免费额度与 BYOK）

## 问题

M1 后端能力齐全，但部署面为零：服务没有鉴权、没有限流、没有 token 预算，用户自带 key（BYOK）没有入口。把链接发给别人演示时，只能靠"地址不外传"这种弱边界；一旦分享出去，任何拿到地址的人都能消耗部署者的 API 额度。

`docs/spec/llm-providers.md` 的「密钥管理界面」仍为 Out of scope：本 spec 只提供 BYOK 单次输入，**不接管**密钥管理；缺口见 [tickets](../tickets.md) 后续候选「用户配置模块」。

## 方案

**受控演示**（非公网生产）的一层薄边界：部署口令会话 + 单 IP 限流 + 全局日 token 预算（部署者 key 作免费池）+ 超额 BYOK（服务器中转、key 不落盘）+ JSONL 审计 + 状态面板数据。

- **鉴权**：`data/deploy.json` 配置访问口令；浏览器 `POST /api/deploy/login` 换 HttpOnly Cookie 会话；未登录时 `/api/*` 返回 401（静态页仍可打开，仅见登录框）。
- **限流**：单 IP 固定窗口（默认 60 请求/分钟），内存实现；超限 429 + `Retry-After`。
- **免费额度**：以 token 计（默认预算在 `data/deploy.json`，日界 00:00 Asia/Shanghai）；用量来自既有 usage 归一化（C2）本地累计；免费池请求超预算 → `402` + 提示填写自己的 key；BYOK 请求不计免费池。
- **BYOK**：仅限条款允许中转的模板。DeepSeek：用户自有 key 经服务器**按请求**中转给厂商，内存透传、不落盘、不缓存；Anthropic 条款禁止中间化、OpenAI 需事前审批 → v1 不支持这两家 BYOK。前端只把 key `POST` 给登录后的服务端，禁止写入 localStorage/sessionStorage/URL/日志。
- **审计**：JSONL 一行一请求（时间 / IP / 模板 / 模型 / usage / 是否 BYOK / 耗时），**不记正文与 key**；文件滚动上限。
- **状态面板数据**：`/api/health` 已有 `tts_engine`/`tts_degraded`/`tts_service`；新增 additive `GET /api/deploy/status`（今日已用/剩余预算、被限流次数与 BYOK 使用次数、限流窗口、BYOK 可用模板、是否启用演示模式）。
- **默认关闭**：`data/deploy.json` 不存在时保持现状（本机单用户，不鉴权/不限流/不预算），避免影响本地开发。

## 默认值（M2 落地）

`data/deploy.json` 只需写 `password`（部署者线下分发），其余可省；仓根的
`deploy.example.json` 是模板：复制后必须先把 `password` 改成你的演示口令
（模板里留空，原样复制会启动即报错）。文件**不存在**才关闭演示模式；
存在但 JSON 坏 / `password` 缺失或空 → 启动期报 `DeployConfigError`，不静默降级。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `password` | 必填，无默认 | 非空字符串；演示访问口令 |
| `daily_token_budget` | `200000` | 免费池每日 token 预算 |
| `rate_limit_per_minute` | `60` | 单 IP 固定窗口请求数/分钟 |
| `session_ttl_hours` | `12` | 登录会话有效期（小时） |
| `audit_log` | `data/audit.jsonl` | 审计 JSONL 路径 |
| `audit_max_bytes` | `5242880` | 审计文件滚动上限（字节） |
| `cookie_name` | `voxdesk_deploy` | 会话 Cookie 名（HttpOnly / SameSite=Lax / Path=/） |

## User stories

1. 未登录访客调 `/api/chat` 被拒（401），页面提示输入演示口令。
2. 口令登录后正常对话；同一 IP 短时间内刷请求会被 429，并看到重试提示。
3. 部署者的免费额度耗尽后，页面提示填写自己的 API key；填入后对话恢复，且 key 不落盘、不进浏览器存储、不进日志。
4. 部署者能查看今日用量、剩余预算、被限流次数与 BYOK 使用次数。
5. 拿到链接的任何人无法在未登录状态下消耗部署者额度。

## 实现决策

- 会话/限流/预算状态放单进程内存（演示级）；重启清零当日预算计数——可接受，持久化另票。
- 免费额度以 token 计，不做金额估算（`llm-providers.md` Out of scope 不变）。
- BYOK 只在一个请求生命周期内使用；转发后立即丢弃引用。
- 401/402/429 的响应形状与现有 `error/type` 契约一致；前端只按状态码分支。
- 审计字段白名单写进代码常量，新增字段需走本 spec。

## 测试决策

- 鉴权：无口令/错口令 401，登录后 200，Cookie 过期/伪造 401。
- 限流：窗口内第 N+1 次 429 且 `Retry-After` 合理；窗口过去后恢复。
- 额度：本地累计到上限 → 402；BYOK 请求放行且不扣免费池；跨日重置（可注入时钟）。
- BYOK：key 不出现在响应/日志/磁盘（临时目录扫描）；不支持的模板明确报错。
- 审计：JSONL 字段齐全、无正文/key；滚动上限。
- 全部离线：假厂商 HTTP + 临时目录 + 注入时钟；不真连厂商、不写真实 `data/`。

## Out of scope

账号体系与多租户、公网生产级安全（备案/内容审查/算法备案）、金额估算、配额持久化、自动故障转移、其他厂商 BYOK（待条款核实）、部署编排/容器化。
