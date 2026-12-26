# model-config-sync

OpenCode skill that syncs a model catalog from a **MODEL CONFIG LAB** page's router into six
coding tools at once: OpenCode, Codex, Claude Code, WorkBuddy, msagent and DeepSeek Harness.

把模型实验室里的最新模型列表同步进六个编码工具的配置，重复执行只刷新模型清单，不动其它配置项。

## 它做什么

1. `probe`：读取路由器的 `/v1/models`，并逐个模型实测 **chat / responses / anthropic** 三种协议以及各自的工具调用能力
2. `apply`：按实测结果把模型写进各工具配置，写入前自动备份
3. `verify`：对照目录校验五套配置，报告缺失、多余或不匹配

分配策略（已固化为脚本常量，也可用命令临时覆盖）：

| 工具 | 策略 | 结果 |
| --- | --- | --- |
| OpenCode | `family` | GPT 家族 → Responses provider，其余 → Chat provider |
| Codex | `family` | 仅 GPT 家族（Codex 只有 Responses 传输） |
| Claude Code | 不适用 | 只收录 anthropic 协议 + 工具调用都通过的模型 |
| WorkBuddy | `chat-first` | 全部 chat 可用模型（含 GPT，走 chat 兼容） |
| msagent | `chat-first` | 同上，另加一条 `default` 别名 |
| DeepSeek Harness | 按 provider `api` | 只收录该协议（responses/chat）可用且工具通过的模型 |

## 安装

```bash
git clone https://github.com/vincent-wu1/model-config-sync.git \
  ~/.config/opencode/skills/model-config-sync
```

重启 OpenCode 后生效。也可以只把 `scripts/sync_models.py` 当独立脚本用。

## 用法

```bash
export MODEL_ROUTER_BASE_URL="http://127.0.0.1:19099"   # 路由器地址（不带 /v1 也可以）
export CODEASIER_API_KEY="<your-key>"                   # 只从环境变量读取，不要写进配置

python scripts/sync_models.py probe                      # 探测，产物 ~/.cache/model-config-sync/catalog.json
python scripts/sync_models.py apply --targets all --dry-run
python scripts/sync_models.py apply --targets all
python scripts/sync_models.py verify
```

`--targets` 支持 `all` 或逗号列表：`opencode,codex,claude,workbuddy,msagent`。

## 各工具写入内容

| 工具 | 文件 |
| --- | --- |
| OpenCode | `~/.config/opencode/opencode.json`（两个 provider 的 `models`） |
| Codex | `~/.codex/config.toml` + `~/.codex/models.json` |
| Claude Code | `~/.claude/settings.json`（`ANTHROPIC_DEFAULT_*` 与 `modelPicker`） |
| WorkBuddy | `~/.workbuddy/models.json` |
| msagent | `~/.msagent/config/config.llms.yml` |
| DeepSeek Harness | `~/.dsh/profiles/desktop/cordis.patch.yml` |

每个文件写入前都会生成 `.bak-YYYYMMDD-HHMMSS` 备份，回滚只需覆盖回去。

## 设计要点

- **能力靠探测，不靠名字**：一个模型能不能用于某工具，由实测请求决定，而不是看模型名或厂商宣传。工具调用能力也单独探测（例如 Anthropic 协议下 tools 转换有问题的模型会被 Claude Code 排除）。
- **思考强度随目录写入**：OpenCode 用 `variants`，Codex 用 `supported_reasoning_levels`，WorkBuddy 用 `reasoning.supportedEfforts`，msagent 用 `params.reasoning_effort`，DeepSeek Harness 用 `reasoningEfforts`（`none` 映射为 `off`）。
- **协议归属可固化也可覆盖**：`DEFAULT_PROTOCOL_POLICY` 与 `DEFAULT_TOOL_POLICIES` 是长期策略；`--protocol-policy` / `--*-policy` 只用于单次覆盖。
- **默认模型不会被默默改坏**：默认模型失效时自动回退，并纠正 provider 前缀。
- **仓库不含任何密钥 / 内网地址**：Key 通过 `CODEASIER_API_KEY` 传入，端点通过 `MODEL_ROUTER_BASE_URL` 传入。

## 已知坑

- **Codex 走系统代理**：内网端点需要加入 `NO_PROXY`，否则可能被企业代理拦成 504。用 `RUST_LOG=reqwest=debug codex exec "hi"` 可看到是否被代理拦截。
- **网关只认 `x-api-key`**：脚本已同时发送 `Authorization` 与 `x-api-key`；Codex 侧靠 provider 段的 `http_headers` 补上。
- **Claude Code 的 `[1m]` 后缀**：仅当模型上下文 ≥ 1M 时添加。
- **始终思考的模型**：`claude -p` 下需要 `MAX_THINKING_TOKENS`，否则会因“不支持关闭思考”报 400。

## 许可

MIT
