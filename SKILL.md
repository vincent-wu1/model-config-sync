---
name: model-config-sync
description: 把 MODEL CONFIG LAB 页面里的最新模型列表同步进 OpenCode、Claude Code、Codex、WorkBuddy、msagent、DeepSeek Harness 六套配置。当用户说“同步模型 / 更新模型列表 / 刷新模型配置 / MODEL CONFIG LAB”，或要求把模型写到 opencode.json、~/.codex/config.toml、~/.claude/settings.json、~/.workbuddy/models.json、~/.msagent/config/config.llms.yml、~/.dsh/profiles/desktop/cordis.patch.yml 时使用。
license: MIT
compatibility: opencode
metadata:
  audience: developers
  workflow: model-config
---

# Model Config Sync

把一个模型目录（通常是 MODEL CONFIG LAB 页面背后的 CodeasierRouter）同步到四个编码工具的配置里，重复执行只会刷新模型清单，不会破坏其它配置项。

## 入口配置

| 项 | 值 |
| --- | --- |
| 实验室页面 | 环境变量 `MODEL_ROUTER_PAGE`（可选，仅用于记录目录来源） |
| API 端点 | 环境变量 `MODEL_ROUTER_BASE_URL`，默认 `http://127.0.0.1:19099` |

脚本用环境变量读取默认值，也可以用 `--base-url` / `--page` 单次覆盖。**API Key 不在仓库里**：通过 `CODEASIER_API_KEY` 环境变量或 `--api-key` 传入。

> 页面本身需要登录，脚本不去抓 HTML。它读取的是页面「API 端点」背后的 `/v1/models`——也就是该实验室渲染所用的同一份目录。若端点不可达，先在浏览器打开页面确认端点，或直接用页面生成的配置片段。

## 工作流（三步，必须按顺序）

脚本：`scripts/sync_models.py`（Python 3.9+，仅标准库）。

1. **探测目录**：读 `/v1/models`，并对每个模型实测 chat / responses / anthropic 三种协议以及工具调用是否可用。

```bash
python scripts/sync_models.py probe --api-key "$CODEASIER_API_KEY"
```

产物：`~/.cache/model-config-sync/catalog.json`。探测较慢（每个模型约 5 次小请求），先跟用户说明。

2. **先干跑，再写入**：

```bash
python scripts/sync_models.py apply --targets all --dry-run
python scripts/sync_models.py apply --targets all
```

想固定 OpenCode 默认模型时：

```bash
python scripts/sync_models.py apply --targets opencode --opencode-default-model gpt-6.2-sol
```

想临时改变策略（仅本次生效，永久调整请改脚本顶部常量）：

```bash
python scripts/sync_models.py apply --targets all --protocol-policy responses-first
python scripts/sync_models.py apply --targets workbuddy --workbuddy-policy family
```

`--targets` 支持 `all` 或逗号列表：`opencode,codex,claude,workbuddy,msagent,deepseek`。每次写入前都会生成带时间戳的 `.bak-YYYYMMDD-HHMMSS` 备份。

3. **校验**：

```bash
python scripts/sync_models.py verify
```

期望输出 `OK: all configs match the catalog`，并打印各目标的模型数量。

## 写入内容与保留项

| 目标 | 文件 | 写入 | 保留 |
| --- | --- | --- | --- |
| OpenCode | `~/.config/opencode/opencode.json` | `provider.*.models` 两张表 | `plugins`、`mcp`、`permission`、`model` 默认值、已有 `options` |
| Codex | `~/.codex/config.toml` + `~/.codex/models.json` | `model`、`model_provider`、`model_catalog_json`、provider 段、模型目录 | 其余所有 TOML 表（plugins、mcp、hooks、projects…） |
| Claude Code | `~/.claude/settings.json` | `env.ANTHROPIC_DEFAULT_*`、`modelPicker` | `hooks`、`statusLine`、`theme`、Key、`MAX_THINKING_TOKENS` 之外的 env |
| WorkBuddy | `~/.workbuddy/models.json` | 整个数组（该文件就是模型列表） | —（先备份） |
| msagent | `~/.msagent/config/config.llms.yml` | 整个 `llms` 列表 | —（先备份，保留 version 与 default 指向） |
| DeepSeek Harness | `~/.dsh/profiles/desktop/cordis.patch.yml` | `dsh-llm-pi-ai` 条目的 `models` 列表、`dsh-agent-default-model` 的 `model` | 其它 patch 条目、provider 的 `api`/`baseURL`/`apiKeyEnv`、`contextWindow` 之外的字段 |

详细字段与已知坑见 `references/targets.md`，改动某个目标前读一次。

## 分配规则（已固化，由探测结果决定，不要手工猜）

### 固化策略

策略写死在 `scripts/sync_models.py` 顶部的常量里，不传参数就是下表行为：

| 项 | 固化值 | 位置 |
| --- | --- | --- |
| 全局策略 | `family` | `DEFAULT_PROTOCOL_POLICY` |
| OpenCode | 跟随全局 → `family` | `DEFAULT_TOOL_POLICIES["opencode"] = ""` |
| Codex | 跟随全局 → `family` | `DEFAULT_TOOL_POLICIES["codex"] = ""` |
| WorkBuddy | `chat-first` | `DEFAULT_TOOL_POLICIES["workbuddy"]` |
| msagent | `chat-first` | `DEFAULT_TOOL_POLICIES["msagent"]` |

含义：OpenCode / Codex 里 GPT 家族走 Responses、其余走 Chat；WorkBuddy / msagent 因为只有 chat 通道，放开给所有 chat 可用模型（含 GPT）。

命令行参数（`--protocol-policy`、`--*-policy`）只用于临时覆盖，不要为了日常同步去传。要永久调整就改常量，并同步更新本节表格。

### 策略取值

| 策略 | 规则 |
| --- | --- |
| `family` | 模型 id 以 `gpt` / `new-gpt` 开头 → Responses，其余 → Chat |
| `responses-first` | 能走 responses 就走 responses |
| `chat-first` | 能走 chat 就走 chat |

### 各目标落地规则

- **OpenCode**：按策略分表；偏好协议不支持时自动回退到另一张表。`tool_call` 按实际使用的协议标记。默认模型保持现有选择并自动纠正 provider 前缀；可用 `--opencode-default-model <model-id>` 指定。
- **Codex**：只收录「策略偏好 Responses 且支持 responses」的模型（Codex 只有 Responses 传输）。
- **Claude Code**：只收录 `anthropic = true` 且 **anthropic 协议下 tool 调用可用** 的模型，写入 `modelPicker`；与协议策略无关。四个档位优先沿用现有映射，失效才按上下文/输出能力补齐。
- **WorkBuddy / msagent**：按各自策略筛选，且只保留 chat 能力可用的模型。msagent 额外保留一条 `alias: default`，优先沿用原 default 指向的模型，失效则取第一个；Key 通过 `api_key_env` 引用，默认 `CODEASIER_API_KEY`（可用 `--msagent-key-env` 改名）。有推理档位的模型会写 `params.reasoning_effort`（默认取 `medium` → `high` → `low` 中第一个可用档）。
- **DeepSeek Harness**：按 provider 的 `api` 字段决定协议（含 `responses` → Responses，否则 Chat），只写入该协议可用且工具调用通过的模型；`dsh-agent-default-model` 指向的模型失效时自动改成列表第一个。每个模型按 `thinkingLevels` 写 `reasoningEfforts`（`none` 映射为 `off`，`thinkingCanDisable` 时补 `off`）。不改 `api`、`baseURL`、`apiKeyEnv` 和其它 patch 条目。

模型带 `[1m]` 后缀仅当其上下文 ≥ 1,000,000，避免给 500k 模型强行套长上下文别名。

## 验证失败时

- **probe 大面积 False**：端点或 Key 不对；用 `curl "$BASE/v1/models" -H "Authorization: Bearer $KEY"` 先确认可达。
- **Claude picker 为空**：没有模型同时通过 anthropic 协议和工具探测，说明路由器上游异常，不要把不通过的模型硬塞进去。
- **配置被应用覆盖回旧值**：WorkBuddy / Codex / Claude Code 运行中可能回写配置。先退出应用再 apply，之后重启应用。
- **Codex 报 504 且响应是「HIS Proxy / SWG」HTML 页面**：Codex 的 HTTP 客户端会走 Windows 系统代理，内网路由器被代理拦截。把端点加入 `NO_PROXY`（用户级即可）：
  ```powershell
  [Environment]::SetEnvironmentVariable('NO_PROXY','127.0.0.1,localhost,::1,<router-host>','User')
  ```
  用 `RUST_LOG=reqwest=debug codex exec "hi"` 可确认是 `proxy(...) intercepts` 还是直连。
- **端点返回 401 `API key required for remote API access`**：该网关只认 `x-api-key` 头。脚本已同时发送 `Authorization` 与 `x-api-key`；Codex 侧靠 provider 段的 `http_headers` 补 `x-api-key`。
- **需要回滚**：把同名 `.bak-<时间戳>` 覆盖回去即可。

## 明确不做

- 不修改 `opencode.jsonc` 里其它 provider（`my-zhipu`、`my-bailian` 等）。
- 不改 Codex 的 `plugins`、`mcp_servers`、`hooks`、`projects`。
- 不写入未通过探测的模型（例如 anthropic 工具调用报 400 的模型）。
