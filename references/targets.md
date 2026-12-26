# 各目标配置文件细节

目录

- [OpenCode](#opencode)
- [Codex](#codex)
- [Claude Code](#claude-code)
- [WorkBuddy](#workbuddy)
- [msagent](#msagent)
- [DeepSeek Harness](#deepseek-harness)
- [探测结果的含义](#探测结果的含义)

## OpenCode

文件：`~/.config/opencode/opencode.json`（与 `opencode.jsonc` 并存，后者常放其它 provider）。

两个 provider 分工：

| provider key | npm | 用途 |
| --- | --- | --- |
| `CodeasierRouterOpenAIChat` | `@ai-sdk/openai-compatible` | 走 `/v1/chat/completions`，放偏好 Chat 的模型（默认策略下是非 GPT 家族） |
| `CodeasierRouterOpenAIResponses` | `@ai-sdk/openai` | 走 Responses API，放偏好 Responses 的模型（默认策略下是 `gpt` / `new-gpt` 家族） |

偏好由 `--protocol-policy` 决定：`family`（默认，按模型家族）或 `responses-first`（能力优先）。

单个模型条目：

```json
"glm-5.3-flash": {
  "name": "glm-5.3-flash",
  "limit": { "context": 1024000, "output": 65536 },
  "modalities": { "input": ["text", "image"], "output": ["text"] },
  "reasoning": true,
  "tool_call": true,
  "variants": { "low": { "reasoningEffort": "low" }, "high": { "reasoningEffort": "high" } }
}
```

要点：

- `variants` 的键必须与路由器 `thinkingLevels` 一致，值固定为 `{ "reasoningEffort": "<同键>" }`。少一个档位不影响启动，多一个不存在的档位会导致该档位请求报错。
- `modalities.input` 依 `vision`/`pdf`/`audioInput`/`videoInput` 决定；`glm-5.3` 没有视觉，不能写 `image`。
- `name` 是显示名，老条目里可能是简称（`gemini`、`astra`、`dsv4.1-flash`），同步时保留。
- 顶层 `model` 是默认模型，值为 `providerID/modelID`；模型被删掉时必须同时改掉，否则启动报错。

## Codex

文件：`~/.codex/config.toml` + `~/.codex/models.json`。

`config.toml` 只需四行（其余表不要动）：

```toml
model = "gpt-6.2-sol"
model_provider = "CodeasierRouter"
model_catalog_json = 'C:\Users\<name>\.codex\models.json'

[model_providers.CodeasierRouter]
name = "CodeasierRouter"
base_url = "http://<host>:<port>/v1"
wire_api = "responses"
requires_openai_auth = false
experimental_bearer_token = "<key>"
```

要点：

- 用逐行替换维护 `model` / `model_provider` / `model_catalog_json`，不要用 TOML 库整体重写——会丢注释、打乱 `[projects.*]`、`[plugins.*]`、`[hooks.state.*]`。
- 网关只认 `x-api-key` 时，provider 段要补 `http_headers = { "x-api-key" = "<key>" }`；只设 `experimental_bearer_token` 会走“远程 API 访问”分支并返回 401/504。
- Codex 的 HTTP 客户端会读取 Windows 系统代理；内网端点必须在 `NO_PROXY` 里，否则会拿到公司代理的 504 HTML 页面。
- `disable_response_storage` 在 0.171+ 已失效，会被警告，遇到就删掉。
- `models.json` 顶层是 `{"models": [...]}`，条目必须有 `slug`、`display_name`、`context_window`、`input_modalities`、`supported_reasoning_levels` 等字段；缺目录文件时 Codex 只会警告并用兜底上下文。
- Codex 走 Responses API，只放 `responses = true` 的模型；否则选中即失败。

## Claude Code

文件：`~/.claude/settings.json`。

两类配置：

1. 四档别名管线（Claude Code 内部会按 `opus`/`sonnet`/`haiku`/`fable` 发请求）：

```json
"ANTHROPIC_DEFAULT_OPUS_MODEL": "glm-5.3[1m]",
"ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": "glm-5.3",
"ANTHROPIC_DEFAULT_OPUS_MODEL_SUPPORTED_CAPABILITIES": "thinking,rejects_disabled_thinking"
```

2. `modelPicker` 展示真实模型名：

```json
"modelPicker": {
  "replaceBuiltInOptions": true,
  "options": [
    { "model": "glm-5.3[1m]", "label": "glm-5.3",
      "description": "1,024,000 ctx / 65,536 out", "behavesAs": "claude-sonnet-4-5" }
  ]
}
```

要点：

- `replaceBuiltInOptions: true` 才会隐藏内置 Opus/Sonnet/Haiku 行；`options` 里的 `model` 原样发给 API，`label` 只是显示名。
- `behavesAs` 必填思路：Claude Code 不认识第三方模型 id，没有它该行不会被提供。取值用本机版本认识的 Anthropic id（如 `claude-sonnet-4-5`），只影响客户端行为，不改变发出去的模型名。
- `_SUPPORTED_CAPABILITIES` 取 `thinking`；若 `thinkingCanDisable = false` 再加 `rejects_disabled_thinking`。
- 始终思考的模型（`thinkingCanDisable = false`，如 glm 系列）在非交互 `claude -p` 下会被要求关闭思考而报 400，需要 `"MAX_THINKING_TOKENS": "2048"`。
- `[1m]` 后缀只在上下文 ≥ 1M 时添加。
- 可以用 `claude -p "只回复 OK" --model <id>` 逐个冒烟验证；带上工具的模型额外用 `/v1/messages` 带 `tools` 探测，能过滤掉工具转换有问题的模型。
- 应用前退出正在运行的 Claude Code，写入后重启生效。

## WorkBuddy

文件：`~/.workbuddy/models.json`，是一个数组，没有外层包装：

```json
[{ "id": "glm-5.3", "name": "glm-5.3", "vendor": "Custom",
   "url": "http://<host>:<port>/v1", "apiKey": "sk-...",
   "supportsToolCall": true, "supportsImages": false, "supportsReasoning": true,
   "useCustomProtocol": false, "onlyReasoning": false,
   "reasoning": { "supportedEfforts": ["low","high"], "canDisableThinking": false },
   "maxInputTokens": 1024000, "maxOutputTokens": 65536 }]
```

字段映射：

| 字段 | 来源 |
| --- | --- |
| `supportsToolCall` | `capabilities.tools` |
| `supportsImages` | `capabilities.vision` |
| `supportsReasoning` | `capabilities.reasoning` |
| `onlyReasoning` | `reasoning && !thinkingCanDisable` |
| `reasoning.supportedEfforts` | `capabilities.thinkingLevels` |
| `reasoning.canDisableThinking` | `capabilities.thinkingCanDisable` |
| `maxInputTokens` / `maxOutputTokens` | `contextWindow` / `maxOutput` |

要点：

- 该文件就是完整模型列表，同步等于整表替换；收录 `chat` 可用且策略偏好 Chat 的模型（默认 `chat-first`，因此包含 GPT 家族）。
- `useCustomProtocol` 对 OpenAI 兼容端点保持 `false`。
- WorkBuddy 运行时会回写配置，务必退出应用后写入，再重启。

## msagent

文件：`~/.msagent/config/config.llms.yml`，顶层是 `llms:` 列表。

```yaml
llms:
- version: 26.1.3
  provider: openai
  alias: glm-5.3
  model: glm-5.3
  api_key_env: CODEASIER_API_KEY
  base_url: http://<host>:<port>/v1
  max_tokens: 0
  temperature: 0.7
  streaming: true
  request_timeout_seconds: 300.0
  context_window: 1024000
  params:
    reasoning_effort: medium
```

要点：

- 每条必须以 `- ` 开头；漏掉就会变成同一个 mapping 的重复键，只剩最后一条生效（msagent 校验只会看到 1 条）。
- `LLMConfig` 没有明文字段，Key 只能通过 `api_key_env` 指向环境变量；变量缺失时依次回退 `OPENAI_API_KEY` 和 msagent 自身 settings。
- `provider` 只接受 `openai` / `anthropic` / `google`（`gemini` 会归一化成 `google`）。OpenAI 兼容路由器统一用 `openai`。
- 只有 `base_url` 的 host 是 `api.openai.com` 时才走 Responses API，自建/局域网端点会走 chat completions，所以只收录 `chat` 可用且策略偏好 Chat 的模型（默认 `chat-first`，包含 GPT 家族）。
- `alias` 必须唯一，是 `--model` 和会话内切换使用的名字；额外保留一条 `alias: default` 供缺省选择。
- `version` 取自现有文件首条，避免 schema 版本漂移。
- 思考强度：`params.reasoning_effort` 会被 `LLMFactory` 透传给 `init_chat_model`，最终成为 ChatOpenAI 的 `reasoning_effort`；路由器 chat completions 接受 `low` / `medium` / `high` 等取值（已实测）。默认档取 `thinkingLevels` 中 `medium` → `high` → `low` 的第一个。`LLMConfig` 里还有个 `extended_reasoning` 字段，但当前版本没有任何代码读取它，写了不生效。
- 写入后用 msagent 自己的 `BatchLLMConfig.from_yaml` 校验条目数，再 `msagent config --show` 确认 Model / API Key / Base URL。

## DeepSeek Harness

文件：`~/.dsh/profiles/desktop/cordis.patch.yml`（桌面端 profile 的 patch 层）。

顶层是一个 YAML 数组，每个元素形如：

```yaml
- id: llm-pi-ai
  name: '@deepseek-ai/dsh-llm-pi-ai'
  config:
    providers:
      my-router:
        displayName: 9Router
        apiKeyEnv: MY_ROUTER_API_KEY
        api: openai-responses          # 决定协议：含 responses → Responses，否则 Chat
        baseURL: http://<host>:<port>/v1
        models:
          - id: gpt-6.2-sol
            name: gpt-6.2-sol
            contextWindow: 1050000
            reasoningEfforts:
              off:
              low: low
              high: high
```

以及默认模型条目：

```yaml
- id: agent-default-model
  name: "@deepseek-ai/dsh-agent-default-model"
  config:
    provider: my-router
    model: deepseek-v4.1-flash-1017
```

要点：

- 只重写 `llm-pi-ai` 条目里 `models:` 下的列表，缩进与父级对齐（当前是 10 空格 `- `、12 空格续行）。列表外的配置项一律不动。
- 写哪些模型由 provider 的 `api` 决定：`openai-responses` 时只放 responses 可用且工具通过的模型；若是 `openai-chat` 则放 chat 侧。
- `contextWindow` 写路由器的真实值；`reasoningEfforts` 按 `thinkingLevels` 生成：`none` 映射为 `off`（值留空），`thinkingCanDisable` 为真时也补 `off`，其余档位键和值同名。必需至少有一个非 `off` 档位，否则省略该字段。其它未验证字段不要臆造。
- `dsh-agent-default-model` 的 `model` 若不在新列表里，自动改成第一个模型，避免默认指向已下线模型。
- 其它 patch 条目（`ui-*`、`ui-theme` 等）保持原样，写回时保留顺序。
- 写入前有 `.bak-<时间戳>` 备份；写回是逐行替换，不经过 YAML 序列化，避免打乱注释与 `!!js` 表达式。

## 探测结果的含义

`probe` 对每个模型发 5 个小请求：

| 探测 | 端点 | 决定 |
| --- | --- | --- |
| chat | `/v1/chat/completions` | 能否用于 OpenCode Chat 表、WorkBuddy |
| chat_tools | 同上 + OpenAI 工具 | 工具调用是否可用 |
| responses | `/v1/responses` | 能否用于 Codex、OpenCode Responses 表 |
| responses_tools | 同上 + 函数工具 | Responses 协议下工具调用是否可用（决定 `tool_call`） |
| anthropic | `/v1/messages` | 能否用于 Claude Code |
| anthropic_tools | `/v1/messages` + Anthropic 工具 | Claude Code 是否真的可用（工具必带） |

常见失败与含义：

- `'type' is a required property - 'tools.0'`：路由器把 Anthropic 工具转上游时漏字段，该模型不能进 Claude Code。
- `Role must be in ["user","assistant","system","function","plugin"]`：Responses 请求被上游按 chat 解析，说明该模型没有真正的 responses 支持。
- `503 ... This service has been disabled`：上游对某协议关闭，只保留通过的协议即可。
- `chat_tools` 失败但 `chat` 成功：可以给 OpenCode/WorkBuddy 用，但别开工具，或直接排除。
