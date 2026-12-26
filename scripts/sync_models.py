#!/usr/bin/env python3
"""Sync the CodeasierRouter model catalog into OpenCode / Codex / Claude Code / WorkBuddy.

Subcommands:
  probe   Read /v1/models and probe protocol + tool support, write catalog.json
  apply   Write one or more tool configs from catalog.json (with backups)
  verify  Check the written configs against catalog.json

Run `python sync_models.py <cmd> --help` for options.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL = os.environ.get("MODEL_ROUTER_BASE_URL", "http://127.0.0.1:19099")
DEFAULT_PAGE = os.environ.get("MODEL_ROUTER_PAGE", "")

# ---------------------------------------------------------------- 固化的分配策略
# 修改这里即可改变技能长期生效的默认策略；命令行参数只用于临时覆盖。
DEFAULT_PROTOCOL_POLICY = "family"
DEFAULT_TOOL_POLICIES = {
    "opencode": "",            # 空 = 跟随 DEFAULT_PROTOCOL_POLICY
    "codex": "",               # 空 = 跟随 DEFAULT_PROTOCOL_POLICY
    "workbuddy": "chat-first",  # 只有 chat 通道，放开给所有 chat 可用模型
    "msagent": "chat-first",    # 同上
}
POLICY_CHOICES = ["family", "responses-first", "chat-first"]

ANTHROPIC_BEHAVES_AS = "claude-sonnet-4-5"
CATALOG_VERSION = 1


# ---------------------------------------------------------------- utilities


def home() -> Path:
    return Path(os.path.expanduser("~"))


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    dst = path.with_name(f"{path.name}.bak-{stamp()}")
    shutil.copy2(path, dst)
    return dst


def post(base: str, path: str, api_key: str, payload: dict, timeout: int = 90) -> tuple[bool, str]:
    url = base.rstrip("/") + path
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {api_key}",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4000).decode("utf-8", "ignore")
            return True, raw
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(400).decode("utf-8", "ignore")
        except Exception:
            detail = ""
        return False, f"HTTP {exc.code} {detail}".strip()
    except Exception as exc:  # network/timeout
        return False, f"{type(exc).__name__}: {exc}"


def normalize_base(url: str) -> str:
    """Accept both http://host:port and http://host:port/v1 and return the former."""
    base = (url or "").strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return base


GPT_PREFIXES = ("gpt", "new-gpt")


def preferred_protocol(model: dict, policy: str) -> str:
    """Wire protocol this model should prefer.

    family          : GPT-family ids -> responses, everything else -> chat
    responses-first : any model that supports responses -> responses
    chat-first      : any model that supports chat -> chat
    """
    if policy == "responses-first":
        return "responses" if model["protocols"]["responses"] else "chat"
    if policy == "chat-first":
        return "chat" if model["protocols"]["chat"] else "responses"
    mid = (model.get("id") or "").lower()
    return "responses" if mid.startswith(GPT_PREFIXES) else "chat"


def policy_for(args, tool: str) -> str:
    """Per-tool policy override, falling back to the global --protocol-policy."""
    return getattr(args, f"{tool}_policy", "") or args.protocol_policy


def resolve_default_effort(levels: list[str]) -> str:
    """Pick a sensible default reasoning effort from the router's thinkingLevels."""
    for lv in ("medium", "high", "low"):
        if lv in levels:
            return lv
    for lv in levels:
        if lv and lv != "none":
            return lv
    return ""


def deepseek_efforts(model: dict) -> dict | None:
    """Build DeepSeek Harness `reasoningEfforts`: level -> wire spelling, off -> null."""
    levels = model.get("thinking_levels") or []
    if not model.get("reasoning") or not levels:
        return None
    out: dict[str, str | None] = {}
    for lv in levels:
        key = "off" if lv == "none" else lv
        out[key] = None if key == "off" else lv
    if model.get("thinking_can_disable") and "off" not in out:
        out["off"] = None
    if not any(k != "off" for k in out):
        return None
    return out


def get_json(base: str, path: str, api_key: str, timeout: int = 30) -> dict:
    url = base.rstrip("/") + path
    req = urllib.request.Request(
        url,
        headers={"authorization": f"Bearer {api_key}", "x-api-key": api_key},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------- probe


CHAT_TOOL = {
    "type": "function",
    "function": {
        "name": "ping",
        "description": "Health check tool.",
        "parameters": {"type": "object", "properties": {}},
    },
}

ANTHROPIC_TOOL = {
    "name": "ping",
    "description": "Health check tool.",
    "input_schema": {"type": "object", "properties": {}},
}


def probe_model(base: str, api_key: str, model_id: str, do_probe: bool) -> dict:
    result = {
        "id": model_id,
        "protocols": {"chat": False, "responses": False, "anthropic": False},
        "tools_ok": {"chat": False, "responses": False, "anthropic": False},
        "errors": {},
    }
    if not do_probe:
        result["protocols"] = {"chat": True, "responses": True, "anthropic": True}
        result["tools_ok"] = {"chat": True, "responses": True, "anthropic": True}
        result["probed"] = False
        return result

    ok, detail = post(base, "/v1/chat/completions", api_key,
                      {"model": model_id, "max_tokens": 4,
                       "messages": [{"role": "user", "content": "hi"}]})
    result["protocols"]["chat"] = ok
    if not ok:
        result["errors"]["chat"] = detail

    ok_t, detail_t = post(base, "/v1/chat/completions", api_key,
                          {"model": model_id, "max_tokens": 4, "tools": [CHAT_TOOL],
                           "messages": [{"role": "user", "content": "hi"}]})
    result["tools_ok"]["chat"] = ok_t
    if not ok_t:
        result["errors"]["chat_tools"] = detail_t

    ok, detail = post(base, "/v1/responses", api_key,
                      {"model": model_id, "input": "hi", "max_output_tokens": 16})
    result["protocols"]["responses"] = ok
    if not ok:
        result["errors"]["responses"] = detail

    ok_t, detail_t = post(base, "/v1/responses", api_key,
                          {"model": model_id, "input": "hi", "max_output_tokens": 16,
                           "tools": [{"type": "function", "name": "ping",
                                      "description": "Health check tool.",
                                      "parameters": {"type": "object", "properties": {}}}]})
    result["tools_ok"]["responses"] = ok_t
    if not ok_t:
        result["errors"]["responses_tools"] = detail_t

    ok, detail = post(base, "/v1/messages", api_key,
                      {"model": model_id, "max_tokens": 4,
                       "messages": [{"role": "user", "content": "hi"}]})
    result["protocols"]["anthropic"] = ok
    if not ok:
        result["errors"]["anthropic"] = detail

    ok_t, detail_t = post(base, "/v1/messages", api_key,
                          {"model": model_id, "max_tokens": 4, "tools": [ANTHROPIC_TOOL],
                           "messages": [{"role": "user", "content": "hi"}]})
    result["tools_ok"]["anthropic"] = ok_t
    if not ok_t:
        result["errors"]["anthropic_tools"] = detail_t

    result["probed"] = True
    return result


def cmd_probe(args) -> int:
    base = normalize_base(args.base_url)
    raw = get_json(base, "/v1/models", args.api_key)
    items = raw.get("data") or []
    if not items:
        print("ERROR: /v1/models returned no models", file=sys.stderr)
        return 1

    models = []
    for item in items:
        mid = item["id"]
        caps = item.get("capabilities") or {}
        entry = {
            "id": mid,
            "context": caps.get("contextWindow") or item.get("context_length"),
            "output": caps.get("maxOutput") or item.get("max_completion_tokens"),
            "vision": bool(caps.get("vision")),
            "pdf": bool(caps.get("pdf")),
            "audio": bool(caps.get("audioInput")),
            "video": bool(caps.get("videoInput")),
            "tools": bool(caps.get("tools")),
            "reasoning": bool(caps.get("reasoning")),
            "thinking_levels": caps.get("thinkingLevels") or [],
            "thinking_can_disable": bool(caps.get("thinkingCanDisable")),
        }
        if args.exclude and mid in args.exclude:
            continue
        print(f"probing {mid} ...", flush=True)
        entry.update(probe_model(base, args.api_key, mid, not args.no_probe))
        models.append(entry)

    catalog = {
        "version": CATALOG_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "base_url": normalize_base(args.base_url),
        "page": args.page,
        "models": models,
    }
    out = Path(args.out)
    write_json(out, catalog)

    print(f"\nwrote {len(models)} models -> {out}")
    print(f"{'model':<28} {'chat':<5} {'resp':<5} {'anth':<5} {'tools':<6} ctx")
    for m in models:
        p = m["protocols"]
        t = "ok" if m["tools_ok"]["chat"] and m["tools_ok"]["anthropic"] else \
            ("chat" if m["tools_ok"]["chat"] else ("anth" if m["tools_ok"]["anthropic"] else "FAIL"))
        print(f"{m['id']:<28} {str(p['chat']):<5} {str(p['responses']):<5} "
              f"{str(p['anthropic']):<5} {t:<6} {m['context']}")
    return 0


# ---------------------------------------------------------------- apply: OpenCode


def variant_block(levels: list[str]) -> dict:
    return {lvl: {"reasoningEffort": lvl} for lvl in levels}


def opencode_model(existing: dict | None, model: dict, tools_ok: bool = True) -> dict:
    inputs = ["text"]
    if model["vision"]:
        inputs.append("image")
    if model["audio"]:
        inputs.append("audio")
    if model["video"]:
        inputs.append("video")
    if model["pdf"]:
        inputs.append("pdf")
    entry = {
        "name": (existing or {}).get("name", model["id"]),
        "limit": {"context": model["context"], "output": model["output"]},
        "modalities": {"input": inputs, "output": ["text"]},
        "reasoning": model["reasoning"],
        "tool_call": bool(model["tools"]) and tools_ok,
    }
    if model["reasoning"] and model["thinking_levels"]:
        entry["variants"] = variant_block(model["thinking_levels"])
    return entry


def apply_opencode(catalog: dict, args) -> list[str]:
    path = Path(args.opencode_config).expanduser()
    cfg = read_json(path) if path.exists() else {"$schema": "https://opencode.ai/config.json"}
    providers = cfg.setdefault("provider", {})

    def provider(name: str, npm: str) -> dict:
        block = providers.setdefault(name, {"npm": npm})
        block.setdefault("npm", npm)
        options = block.setdefault("options", {})
        options.setdefault("apiKey", args.api_key)
        options["baseURL"] = catalog["base_url"].rstrip("/") + "/v1"
        block.setdefault("models", {})
        return block

    chat = provider(args.opencode_chat_provider, "@ai-sdk/openai-compatible")
    resp = provider(args.opencode_resp_provider, "@ai-sdk/openai")

    old_chat = dict(chat.get("models") or {})
    old_resp = dict(resp.get("models") or {})
    new_chat, new_resp = {}, {}

    for model in catalog["models"]:
        mid = model["id"]
        existing = old_resp.get(mid) or old_chat.get(mid)
        tools_ok = model.get("tools_ok") or {}
        proto = preferred_protocol(model, policy_for(args, "opencode"))
        if proto == "responses" and model["protocols"]["responses"]:
            new_resp[mid] = opencode_model(existing, model, tools_ok.get("responses", True))
        elif proto == "chat" and model["protocols"]["chat"]:
            new_chat[mid] = opencode_model(existing, model, tools_ok.get("chat", True))
        elif model["protocols"]["responses"]:
            new_resp[mid] = opencode_model(existing, model, tools_ok.get("responses", True))
        elif model["protocols"]["chat"]:
            new_chat[mid] = opencode_model(existing, model, tools_ok.get("chat", True))

    chat["models"] = new_chat
    resp["models"] = new_resp

    valid = set(new_chat) | set(new_resp)
    requested = (args.opencode_default_model or "").strip()
    current = cfg.get("model") or ""
    current_id = current.split("/", 1)[1] if "/" in current else ""

    target = ""
    if requested and requested in valid:
        target = requested
    elif current_id in valid:
        target = current_id
    else:
        target = next(iter(new_resp), "") or next(iter(new_chat), "")

    if target:
        prefix = args.opencode_chat_provider if target in new_chat else args.opencode_resp_provider
        cfg["model"] = f"{prefix}/{target}"

    bak = None if args.dry_run else backup(path)
    if not args.dry_run:
        write_json(path, cfg)
    lines = [
        f"OpenCode: {path}",
        f"  chat provider  {args.opencode_chat_provider}: {len(new_chat)} models",
        f"  resp provider  {args.opencode_resp_provider}: {len(new_resp)} models",
        f"  default model  {cfg.get('model')}",
    ]
    if requested and requested not in valid:
        lines.append(f"  ! requested default '{requested}' is not available; kept the previous one")
    if bak:
        lines.append(f"  backup         {bak.name}")
    return lines


# ---------------------------------------------------------------- apply: Codex


def codex_catalog_entry(model: dict, priority: int) -> dict:
    modalities = ["text"] + (["image"] if model["vision"] else [])
    levels = [{"effort": lvl, "description": f"{lvl} reasoning"} for lvl in model["thinking_levels"]]
    return {
        "slug": model["id"],
        "display_name": model["id"],
        "description": f"CodeasierRouter model: {model['id']}",
        "default_reasoning_level": "medium" if model["reasoning"] else None,
        "supported_reasoning_levels": levels if model["reasoning"] else [],
        "shell_type": "shell_command",
        "visibility": "list",
        "supported_in_api": True,
        "priority": priority,
        "additional_speed_tiers": [],
        "service_tiers": [],
        "default_service_tier": None,
        "availability_nux": None,
        "upgrade": None,
        "base_instructions": (
            "You are Codex, a coding agent. Help the user modify, understand, test, "
            "and improve code in the current workspace."
        ),
        "model_messages": None,
        "supports_reasoning_summaries": False,
        "default_reasoning_summary": "none",
        "support_verbosity": False,
        "default_verbosity": None,
        "apply_patch_tool_type": "freeform",
        "web_search_tool_type": "text",
        "truncation_policy": {"mode": "tokens", "limit": 10000},
        "supports_parallel_tool_calls": bool(model["tools"]),
        "supports_image_detail_original": model["vision"],
        "context_window": model["context"],
        "max_context_window": model["context"],
        "auto_compact_token_limit": None,
        "effective_context_window_percent": 95,
        "experimental_supported_tools": [],
        "input_modalities": modalities,
        "supports_search_tool": False,
        "tool_mode": None,
    }


def set_toml_key(text: str, key: str, value: str) -> str:
    """Replace a top-level `key = ...` line, or prepend it before the first table."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith(f"{key} ") or line.strip().startswith(f"{key}="):
            lines[i] = f"{key} = {value}"
            return "\n".join(lines) + "\n"
        if line.lstrip().startswith("[") and not line.lstrip().startswith("[["):
            lines.insert(i, f"{key} = {value}")
            return "\n".join(lines) + "\n"
    lines.insert(0, f"{key} = {value}")
    return "\n".join(lines) + "\n"


def upsert_provider_section(text: str, name: str, base_url: str, api_key: str) -> str:
    marker = f"[model_providers.{name}]"
    block = [
        marker,
        f'name = "{name}"',
        f'base_url = "{base_url.rstrip("/")}/v1"',
        'wire_api = "responses"',
        "requires_openai_auth = false",
        f'experimental_bearer_token = "{api_key}"',
        f'http_headers = {{ "x-api-key" = "{api_key}" }}',
    ]
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == marker), None)
    if start is not None:
        end = start + 1
        while end < len(lines) and not lines[end].lstrip().startswith("["):
            end += 1
        lines[start:end] = block
        return "\n".join(lines) + "\n"
    return text.rstrip("\n") + "\n\n" + "\n".join(block) + "\n"


def apply_codex(catalog: dict, args) -> list[str]:
    cfg_path = Path(args.codex_config).expanduser()
    text = cfg_path.read_text(encoding="utf-8-sig") if cfg_path.exists() else ""
    models = [m for m in catalog["models"]
              if m["protocols"]["responses"]
              and preferred_protocol(m, policy_for(args, "codex")) == "responses"]

    catalog_path = Path(args.codex_catalog).expanduser()
    entries = [codex_catalog_entry(m, i) for i, m in enumerate(models)]

    default = args.codex_model
    if not default:
        current = ""
        for line in text.splitlines():
            if line.strip().startswith("model ="):
                current = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
        default = current if any(m["id"] == current for m in models) else (models[0]["id"] if models else "")

    new_text = text
    new_text = set_toml_key(new_text, "model", f'"{default}"')
    new_text = set_toml_key(new_text, "model_provider", f'"{args.codex_provider}"')
    new_text = set_toml_key(new_text, "model_catalog_json",
                            "'" + str(catalog_path).replace("\\", "/") + "'")
    new_text = upsert_provider_section(new_text, args.codex_provider,
                                       catalog["base_url"], args.api_key)

    bak = None
    if not args.dry_run:
        bak = backup(cfg_path)
        cfg_path.write_text(new_text, encoding="utf-8")
        write_json(catalog_path, {"models": entries})

    return [
        f"Codex: {cfg_path}",
        f"  provider       {args.codex_provider} -> {catalog['base_url']}/v1",
        f"  default model  {default}",
        f"  catalog        {catalog_path} ({len(entries)} models)",
        *([f"  backup         {bak.name}"] if bak else []),
    ]


# ---------------------------------------------------------------- apply: Claude Code


TIERS = [
    ("FABLE", 0),
    ("OPUS", 1),
    ("SONNET", 2),
    ("HAIKU", 3),
]


def choose_tiers(models: list[dict], env: dict) -> dict[str, dict]:
    """Keep existing tier targets when still valid, then fill by capability."""
    usable = [m for m in models if m["tools_ok"]["anthropic"]]
    by_id = {m["id"]: m for m in usable}
    chosen: dict[str, dict] = {}
    used: set[str] = set()

    for tier, _ in TIERS:
        current = env.get(f"ANTHROPIC_DEFAULT_{tier}_MODEL", "")
        base = current.split("[")[0].strip()
        if base in by_id and base not in used:
            chosen[tier] = by_id[base]
            used.add(base)

    ranked = sorted(usable, key=lambda m: (-(m["context"] or 0), -(m["output"] or 0), m["id"]))
    for tier, _ in TIERS:
        if tier in chosen:
            continue
        for model in ranked:
            if model["id"] not in used:
                chosen[tier] = model
                used.add(model["id"])
                break

    return chosen


def claude_capabilities(model: dict) -> str:
    caps = ["thinking"]
    if not model["thinking_can_disable"]:
        caps.append("rejects_disabled_thinking")
    return ",".join(caps)


def context_suffix(model: dict) -> str:
    """Only ask for the 1M-context alias when the model actually has ~1M context."""
    return "[1m]" if (model["context"] or 0) >= 1_000_000 else ""


def apply_claude(catalog: dict, args) -> list[str]:
    path = Path(args.claude_settings).expanduser()
    cfg = read_json(path) if path.exists() else {}
    env = cfg.setdefault("env", {})
    env.setdefault("ANTHROPIC_API_KEY", args.api_key)
    env.setdefault("ANTHROPIC_AUTH_TOKEN", args.api_key)
    env["ANTHROPIC_BASE_URL"] = catalog["base_url"].rstrip("/")

    tiers = choose_tiers(catalog["models"], env)
    for tier, _ in TIERS:
        model = tiers.get(tier)
        if not model:
            continue
        env[f"ANTHROPIC_DEFAULT_{tier}_MODEL"] = f"{model['id']}{context_suffix(model)}"
        env[f"ANTHROPIC_DEFAULT_{tier}_MODEL_NAME"] = model["id"]
        env[f"ANTHROPIC_DEFAULT_{tier}_MODEL_SUPPORTED_CAPABILITIES"] = claude_capabilities(model)

    first = tiers.get("FABLE")
    if first:
        env["ANTHROPIC_MODEL"] = f"{first['id']}{context_suffix(first)}"

    picker_models = [m for m in catalog["models"] if m["tools_ok"]["anthropic"]]
    existing_rows = {
        row.get("label") or row.get("model", "").split("[")[0]: row
        for row in (cfg.get("modelPicker", {}).get("options") or [])
    }
    rows = []
    for model in picker_models:
        prev = existing_rows.get(model["id"], {})
        rows.append({
            "model": f"{model['id']}{context_suffix(model)}",
            "label": model["id"],
            "description": f"{model['context']:,} ctx / {model['output']:,} out",
            "behavesAs": prev.get("behavesAs", ANTHROPIC_BEHAVES_AS),
        })
    cfg.setdefault("modelPicker", {})["replaceBuiltInOptions"] = True
    cfg["modelPicker"]["options"] = rows

    needs_thinking = any(not m["thinking_can_disable"] for m in tiers.values())
    if needs_thinking and "MAX_THINKING_TOKENS" not in env:
        env["MAX_THINKING_TOKENS"] = "2048"

    bak = None
    if not args.dry_run:
        bak = backup(path)
        write_json(path, cfg)

    return [
        f"Claude Code: {path}",
        "  tiers          " + ", ".join(f"{t}={tiers[t]['id']}" for t, _ in TIERS if t in tiers),
        f"  picker rows    {len(rows)}",
        f"  thinking       {'MAX_THINKING_TOKENS=' + env['MAX_THINKING_TOKENS'] if needs_thinking else 'model default'}",
        *([f"  backup         {bak.name}"] if bak else []),
    ]


# ---------------------------------------------------------------- apply: WorkBuddy


def apply_workbuddy(catalog: dict, args) -> list[str]:
    path = Path(args.workbuddy_models).expanduser()
    models = [m for m in catalog["models"]
              if m["protocols"]["chat"]
              and preferred_protocol(m, policy_for(args, "workbuddy")) == "chat"]
    entries = []
    for model in models:
        entries.append({
            "id": model["id"],
            "name": model["id"],
            "vendor": "Custom",
            "url": catalog["base_url"].rstrip("/") + "/v1",
            "apiKey": args.api_key,
            "supportsToolCall": bool(model["tools"]) and model["tools_ok"]["chat"],
            "supportsImages": model["vision"],
            "supportsReasoning": model["reasoning"],
            "useCustomProtocol": False,
            "onlyReasoning": bool(model["reasoning"]) and not model["thinking_can_disable"],
            "reasoning": {
                "supportedEfforts": model["thinking_levels"] or [],
                "canDisableThinking": model["thinking_can_disable"],
            },
            "maxInputTokens": model["context"],
            "maxOutputTokens": model["output"],
        })
    bak = None
    if not args.dry_run:
        bak = backup(path)
        write_json(path, entries)
    return [
        f"WorkBuddy: {path}",
        f"  models         {len(entries)}",
        *([f"  backup         {bak.name}"] if bak else []),
    ]


# ---------------------------------------------------------------- apply: msagent


MSAGENT_FIELDS = [
    ("provider", "openai"),
    ("max_tokens", "0"),
    ("temperature", "0.7"),
    ("streaming", "true"),
    ("request_timeout_seconds", "300.0"),
]


def read_msagent_defaults(path: Path) -> tuple[str, str]:
    """Return (version, default model) from an existing config.llms.yml."""
    version, default_model = "26.1.3", ""
    if not path.exists():
        return version, default_model
    current_alias = ""
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if line.startswith("- "):
            current_alias = ""
            line = line[2:]
        if line.startswith("version:"):
            version = line.split(":", 1)[1].strip().strip("'\"") or version
        elif line.startswith("alias:"):
            current_alias = line.split(":", 1)[1].strip().strip("'\"")
        elif line.startswith("model:") and current_alias in ("default", ""):
            default_model = line.split(":", 1)[1].strip().strip("'\"")
    return version, default_model


def msagent_yaml(entries: list[dict]) -> str:
    lines = ["llms:"]
    for entry in entries:
        lines.append(f"- version: {entry['version']}")
        for key in ("provider", "alias", "model", "api_key_env", "base_url",
                    "max_tokens", "temperature", "streaming",
                    "request_timeout_seconds", "context_window"):
            lines.append(f"  {key}: {entry[key]}")
        params = entry.get("params")
        if params:
            lines.append("  params:")
            for key, value in params.items():
                lines.append(f"    {key}: {value}")
    return "\n".join(lines) + "\n"


def apply_msagent(catalog: dict, args) -> list[str]:
    path = Path(args.msagent_config).expanduser()
    models = [m for m in catalog["models"]
              if m["protocols"]["chat"]
              and preferred_protocol(m, policy_for(args, "msagent")) == "chat"]
    version, current_default = read_msagent_defaults(path)
    ids = [m["id"] for m in models]

    default_id = args.msagent_default_model or current_default
    if default_id not in ids:
        default_id = ids[0]

    base_url = catalog["base_url"].rstrip("/") + "/v1"

    def entry(model: dict, alias: str) -> dict:
        item = {
            "version": version,
            "provider": "openai",
            "alias": alias,
            "model": model["id"],
            "api_key_env": args.msagent_key_env,
            "base_url": base_url,
            "max_tokens": "0",
            "temperature": "0.7",
            "streaming": "true",
            "request_timeout_seconds": "300.0",
            "context_window": model["context"],
        }
        effort = resolve_default_effort(model["thinking_levels"]) if model["reasoning"] else ""
        if effort:
            item["params"] = {"reasoning_effort": effort}
        return item

    default_model = next(m for m in models if m["id"] == default_id)
    entries = [entry(default_model, "default")]
    entries += [entry(m, m["id"]) for m in models]

    text = msagent_yaml(entries)
    bak = None
    if not args.dry_run:
        bak = backup(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    env_note = args.msagent_key_env
    return [
        f"msagent: {path}",
        f"  models         {len(entries)} (default={default_id})",
        f"  key env        {env_note} (must be set in the environment)",
        *([f"  backup         {bak.name}"] if bak else []),
    ]


# ---------------------------------------------------------------- apply: DeepSeek Harness


def _entry_bounds(lines: list[str], marker: str) -> tuple[int, int] | None:
    """Return [start, end) of the top-level YAML patch entry mentioning marker."""
    for i, line in enumerate(lines):
        if marker in line:
            start = None
            for back in range(i, -1, -1):
                if lines[back].startswith("- id:"):
                    start = back
                    break
            if start is None:
                return None
            end = len(lines)
            for j in range(start + 1, len(lines)):
                if lines[j].startswith("- id:"):
                    end = j
                    break
            return start, end
    return None


def apply_deepseek(catalog: dict, args) -> list[str]:
    path = Path(args.deepseek_patch).expanduser()
    lines = path.read_text(encoding="utf-8-sig").splitlines()

    bounds = _entry_bounds(lines, "dsh-llm-pi-ai")
    if bounds is None:
        raise SystemExit(f"deepseek harness entry 'dsh-llm-pi-ai' not found in {path}")
    start, end = bounds

    api = "openai-responses"
    for i in range(start, end):
        if lines[i].strip().startswith("api:"):
            api = lines[i].split(":", 1)[1].strip()
            break
    proto = "responses" if "responses" in api.lower() else "chat"

    models_idx = next((i for i in range(start, end) if lines[i].strip() == "models:"), None)
    if models_idx is None:
        raise SystemExit(f"'{path}' 的 llm-pi-ai 条目里没有 models: 节点")

    indent = len(lines[models_idx]) - len(lines[models_idx].lstrip())
    item = " " * (indent + 2)

    block_end = models_idx + 1
    while block_end < end:
        line = lines[block_end]
        if line.strip() and (len(line) - len(line.lstrip())) <= indent:
            break
        block_end += 1

    models = [m for m in catalog["models"]
              if m["protocols"][proto]
              and (m.get("tools_ok") or {}).get(proto, True)]

    block: list[str] = []
    for m in models:
        block.append(f"{item}- id: {m['id']}")
        block.append(f"{item}  name: {m['id']}")
        block.append(f"{item}  contextWindow: {m['context']}")
        efforts = deepseek_efforts(m)
        if efforts:
            block.append(f"{item}  reasoningEfforts:")
            for level, wire in efforts.items():
                block.append(f"{item}    {level}: {wire}" if wire else f"{item}    {level}:")

    new_lines = lines[:models_idx + 1] + block + lines[block_end:]
    model_ids = {m["id"] for m in models}

    default_model = ""
    dbounds = _entry_bounds(new_lines, "dsh-agent-default-model")
    if dbounds is not None:
        dstart, dend = dbounds
        for i in range(dstart, dend):
            if new_lines[i].strip().startswith("model:"):
                current = new_lines[i].split(":", 1)[1].strip().strip("'\"")
                if current in model_ids:
                    default_model = current
                elif models:
                    default_model = models[0]["id"]
                    prefix = new_lines[i].split("model:")[0]
                    new_lines[i] = f"{prefix}model: {default_model}"
                break

    bak = None
    if not args.dry_run:
        bak = backup(path)
        path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    return [
        f"DeepSeek Harness: {path}",
        f"  provider api   {api} -> {len(models)} models, default={default_model or '-'}",
        *([f"  backup         {bak.name}"] if bak else []),
    ]


# ---------------------------------------------------------------- verify


def cmd_apply(args) -> int:
    catalog = read_json(Path(args.catalog))
    targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    if "all" in targets:
        targets = ["opencode", "codex", "claude", "workbuddy", "msagent", "deepseek"]

    report = []
    if "opencode" in targets:
        report += apply_opencode(catalog, args)
    if "codex" in targets:
        report += apply_codex(catalog, args)
    if "claude" in targets:
        report += apply_claude(catalog, args)
    if "workbuddy" in targets:
        report += apply_workbuddy(catalog, args)
    if "msagent" in targets:
        report += apply_msagent(catalog, args)
    if "deepseek" in targets:
        report += apply_deepseek(catalog, args)

    print(("DRY RUN - nothing written\n" if args.dry_run else "") + "\n".join(report))
    return 0


def expected_for(catalog: dict, protocol: str, policy: str) -> set[str]:
    out = set()
    for m in catalog["models"]:
        if not m["protocols"][protocol]:
            continue
        if preferred_protocol(m, policy) == protocol:
            out.add(m["id"])
    return out


def cmd_verify(args) -> int:
    catalog = read_json(Path(args.catalog))
    ids = {m["id"] for m in catalog["models"]}
    problems = []

    oc = Path(args.opencode_config).expanduser()
    if oc.exists():
        cfg = read_json(oc)
        got = set()
        for block in (cfg.get("provider") or {}).values():
            got |= set((block.get("models") or {}).keys())
        expected = {m["id"] for m in catalog["models"]
                    if m["protocols"]["chat"] or m["protocols"]["responses"]}
        missing = expected - got
        extra = got - expected
        if missing:
            problems.append(f"opencode missing: {sorted(missing)}")
        if extra:
            problems.append(f"opencode unknown: {sorted(extra)}")
        print(f"opencode  {len(got)} models, default={cfg.get('model')}")
    else:
        problems.append(f"opencode config not found: {oc}")

    cc = Path(args.codex_catalog).expanduser()
    if cc.exists():
        entries = read_json(cc).get("models") or []
        print(f"codex     {len(entries)} catalog entries")
        expected = {m["id"] for m in catalog["models"] if m["protocols"]["responses"]
                    and preferred_protocol(m, policy_for(args, "codex")) == "responses"}
        if {e["slug"] for e in entries} != expected:
            problems.append("codex catalog does not match responses-capable set")
    else:
        problems.append(f"codex catalog not found: {cc}")

    cs = Path(args.claude_settings).expanduser()
    if cs.exists():
        cfg = read_json(cs)
        rows = (cfg.get("modelPicker") or {}).get("options") or []
        print(f"claude    {len(rows)} picker rows")
        for row in rows:
            if row["model"].split("[")[0] not in ids:
                problems.append(f"claude picker unknown model: {row['model']}")
    else:
        problems.append(f"claude settings not found: {cs}")

    wb = Path(args.workbuddy_models).expanduser()
    if wb.exists():
        entries = read_json(wb)
        print(f"workbuddy {len(entries)} models")
        got = {e["id"] for e in entries}
        expected = expected_for(catalog, "chat", policy_for(args, "workbuddy"))
        unknown = sorted(got - ids)
        missing = sorted(expected - got)
        extra = sorted(got - expected)
        if unknown:
            problems.append(f"workbuddy unknown models: {unknown}")
        if missing:
            problems.append(f"workbuddy missing models: {missing}")
        if extra:
            problems.append(f"workbuddy unexpected models: {extra}")
    else:
        problems.append(f"workbuddy models not found: {wb}")

    ms = Path(args.msagent_config).expanduser()
    if ms.exists():
        aliases, ms_models = [], []
        item_starts = 0
        for raw in ms.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if line.startswith("- version:"):
                item_starts += 1
            elif line.startswith("alias:"):
                aliases.append(line.split(":", 1)[1].strip().strip("'\""))
            elif line.startswith("model:"):
                ms_models.append(line.split(":", 1)[1].strip().strip("'\""))
        print(f"msagent   {len(aliases)} llm entries")
        if item_starts != len(aliases):
            problems.append("msagent YAML list structure is broken (entries not '-' prefixed)")
        chat_ok = expected_for(catalog, "chat", policy_for(args, "msagent"))
        unknown = sorted(set(ms_models) - chat_ok)
        if unknown:
            problems.append(f"msagent unknown/non-chat models: {unknown}")
        if len(set(aliases)) != len(aliases):
            problems.append("msagent duplicate aliases")
        missing = chat_ok - set(ms_models)
        if missing:
            problems.append(f"msagent missing models: {sorted(missing)}")
    else:
        problems.append(f"msagent config not found: {ms}")

    ds = Path(args.deepseek_patch).expanduser()
    if ds.exists():
        lines = ds.read_text(encoding="utf-8-sig").splitlines()
        bounds = _entry_bounds(lines, "dsh-llm-pi-ai")
        if bounds is None:
            problems.append(f"deepseek harness entry not found: {ds}")
        else:
            start, end = bounds
            api = "openai-responses"
            for i in range(start, end):
                if lines[i].strip().startswith("api:"):
                    api = lines[i].split(":", 1)[1].strip()
                    break
            proto = "responses" if "responses" in api.lower() else "chat"
            got = set()
            inside = False
            for i in range(start, end):
                if lines[i].strip() == "models:":
                    inside = True
                    continue
                if inside and lines[i].strip().startswith("- id:"):
                    got.add(lines[i].split("- id:", 1)[1].strip())
            expected = {m["id"] for m in catalog["models"] if m["protocols"][proto]}
            print(f"deepseek  {len(got)} models (api={api})")
            if got != expected:
                problems.append(f"deepseek models mismatch: missing={sorted(expected - got)} extra={sorted(got - expected)}")
    else:
        problems.append(f"deepseek harness patch not found: {ds}")

    if problems:
        print("\nPROBLEMS:")
        for p in problems:
            print(" -", p)
        return 1
    print("\nOK: all configs match the catalog")
    return 0


# ---------------------------------------------------------------- cli


def add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--api-key", default=os.environ.get("CODEASIER_API_KEY", ""),
                   help="router API key (or $CODEASIER_API_KEY)")
    p.add_argument("--base-url", default=DEFAULT_BASE_URL,
                   help=f"router base URL (default: {DEFAULT_BASE_URL})")
    p.add_argument("--dry-run", action="store_true", help="report changes without writing")


def add_policy_args(p: argparse.ArgumentParser) -> None:
    choices = POLICY_CHOICES
    p.add_argument("--protocol-policy", choices=choices, default=DEFAULT_PROTOCOL_POLICY,
                   help=f"global default (fixed default: {DEFAULT_PROTOCOL_POLICY})")
    p.add_argument("--opencode-policy", choices=choices, default=DEFAULT_TOOL_POLICIES["opencode"],
                   help="per-tool override for OpenCode (empty = follow global)")
    p.add_argument("--codex-policy", choices=choices, default=DEFAULT_TOOL_POLICIES["codex"],
                   help="per-tool override for Codex (empty = follow global)")
    p.add_argument("--workbuddy-policy", choices=choices, default=DEFAULT_TOOL_POLICIES["workbuddy"],
                   help=f"per-tool override for WorkBuddy (fixed default: {DEFAULT_TOOL_POLICIES['workbuddy']})")
    p.add_argument("--msagent-policy", choices=choices, default=DEFAULT_TOOL_POLICIES["msagent"],
                   help=f"per-tool override for msagent (fixed default: {DEFAULT_TOOL_POLICIES['msagent']})")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="read /v1/models and probe protocol support")
    add_common(p)
    p.add_argument("--out", default=str(home() / ".cache" / "model-config-sync" / "catalog.json"))
    p.add_argument("--page", default=DEFAULT_PAGE,
                   help=f"Feishu/Miaoda link the catalog came from (default: {DEFAULT_PAGE})")
    p.add_argument("--no-probe", action="store_true", help="skip protocol probing (assume all supported)")
    p.add_argument("--exclude", action="append", default=[], help="model id to skip (repeatable)")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("apply", help="write tool configs from a catalog")
    add_common(p)
    p.add_argument("--catalog", default=str(home() / ".cache" / "model-config-sync" / "catalog.json"))
    p.add_argument("--targets", default="all", help="all or comma list: opencode,codex,claude,workbuddy")

    p.add_argument("--opencode-config", default=str(home() / ".config" / "opencode" / "opencode.json"))
    p.add_argument("--opencode-chat-provider", default="CodeasierRouterOpenAIChat")
    p.add_argument("--opencode-resp-provider", default="CodeasierRouterOpenAIResponses")
    p.add_argument("--opencode-default-model", default="",
                   help="model id to use as the OpenCode default (kept if omitted)")
    add_policy_args(p)

    p.add_argument("--codex-config", default=str(home() / ".codex" / "config.toml"))
    p.add_argument("--codex-catalog", default=str(home() / ".codex" / "models.json"))
    p.add_argument("--codex-provider", default="CodeasierRouter")
    p.add_argument("--codex-model", default="", help="override default Codex model")

    p.add_argument("--claude-settings", default=str(home() / ".claude" / "settings.json"))
    p.add_argument("--workbuddy-models", default=str(home() / ".workbuddy" / "models.json"))
    p.add_argument("--msagent-config", default=str(home() / ".msagent" / "config" / "config.llms.yml"))
    p.add_argument("--msagent-key-env", default="CODEASIER_API_KEY",
                   help="env var name msagent reads the API key from")
    p.add_argument("--msagent-default-model", default="",
                   help="model id for the 'default' alias (kept if still valid)")
    p.add_argument("--deepseek-patch",
                   default=str(home() / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"),
                   help="DeepSeek Harness cordis patch file")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("verify", help="check written configs against a catalog")
    p.add_argument("--catalog", default=str(home() / ".cache" / "model-config-sync" / "catalog.json"))
    p.add_argument("--opencode-config", default=str(home() / ".config" / "opencode" / "opencode.json"))
    p.add_argument("--codex-catalog", default=str(home() / ".codex" / "models.json"))
    p.add_argument("--claude-settings", default=str(home() / ".claude" / "settings.json"))
    p.add_argument("--workbuddy-models", default=str(home() / ".workbuddy" / "models.json"))
    p.add_argument("--msagent-config", default=str(home() / ".msagent" / "config" / "config.llms.yml"))
    p.add_argument("--deepseek-patch",
                   default=str(home() / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"))
    add_policy_args(p)
    p.set_defaults(func=cmd_verify)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    if hasattr(args, "api_key") and not args.api_key:
        print("ERROR: provide --api-key or set CODEASIER_API_KEY", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
