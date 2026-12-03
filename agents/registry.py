"""Agent ids, providers, model validation, credentials and readiness (contract section 1).

``list_agents()`` is the function the workbench calls; ``AGENTS`` is the same
static data keyed by id. Credential checks only test presence, never read values
into results.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable

from agents.model_provider import API_PROVIDERS, resolve_model
from agents.base import EFFORTS, CliSession, AgentError

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "puzzlescript-agents:local"
AGY_VOLUME = "puzzlescript-agy-home"
AGENT_IDS = ("codex", "claude-code", "opencode", "opencode-lean", "antigravity", "bare", "lean-loop")
OPENCODE_AGENTS = ("opencode", "opencode-lean")
# Agents that call a model API with a key from .env (OpenRouter, NanoGPT, vast) rather than a login.
API_AGENTS = (*OPENCODE_AGENTS, "bare", "lean-loop")

CODEX_MODELS = ("gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.6-terra", "gpt-6-astra", "gpt-5.5", "gpt-5.3-codex-spark")
CLAUDE_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-1")
# `agy models` needs a login; these are the ids seen on 2026-10-15.
ANTIGRAVITY_MODELS = ("gemini-3.8-flash-high", "gemini-3.8-flash-medium", "gemini-3.8-flash-low")
# Known-good defaults; the workbench supplies the full public catalogs through ``models_hook``.
API_MODELS = ("openrouter/qwen/qwen3.8-27b", "openrouter/deepseek/deepseek-v4.1-flash",
              "nanogpt/deepseek/deepseek-v4.1-flash")

EFFORT_FLAGS = {
    "codex": "-c model_reasoning_effort=<effort>",
    "claude-code": "--effort <effort>",
    "opencode": "--variant <effort> (max -> xhigh)",
    "opencode-lean": "--variant <effort> (max -> xhigh)",
    "antigravity": "--effort <effort>",
    "bare": "reasoning.effort=<effort> (OpenRouter: max -> xhigh)",
    "lean-loop": "reasoning.effort=<effort> (OpenRouter) or chat_template_kwargs.reasoning_effort (vast); max -> xhigh",
}
WEB_TOOLS = {
    "codex": 'web_search="disabled", features.browser_use/computer_use/apps/plugins=false',
    "claude-code": "--disallowedTools WebSearch WebFetch",
    "opencode": "opencode.json permission webfetch/websearch/codesearch = deny",
    "opencode-lean": "opencode.json permission webfetch/websearch/codesearch (and skill/todowrite/task) = deny",
    "antigravity": "global PreToolUse hook denies search_web/read_url_content/browser_* (~/.gemini/config/hooks.json)",
    "bare": "no web tools exist (shell/read_file/write_file/view_image only)",
    "lean-loop": "no web tools exist (read/write/edit/bash and the harness's tools only)",
}

AGENTS: dict[str, dict[str, Any]] = {
    "codex": {"id": "codex", "label": "Codex CLI", "providers": ["openai"], "cli": "codex exec --json",
              "models": [{"id": m, "label": m} for m in CODEX_MODELS]},
    "claude-code": {"id": "claude-code", "label": "Claude Code", "providers": ["anthropic"],
                    "cli": "claude -p --output-format stream-json --verbose",
                    "models": [{"id": m, "label": m} for m in CLAUDE_MODELS]},
    "opencode": {"id": "opencode", "label": "OpenCode", "providers": ["openrouter", "nanogpt", "vast"],
                 "cli": "opencode run --format json", "models": []},
    "opencode-lean": {"id": "opencode-lean", "label": "OpenCode lean", "providers": ["openrouter", "nanogpt", "vast"],
                      "cli": "opencode run --format json; our system prompt in place of OpenCode's, "
                             "no skill / todowrite / task tools", "models": []},
    "antigravity": {"id": "antigravity", "label": "Antigravity (agy)", "providers": ["google"],
                    "cli": "agy -p --output-format stream-json",
                    "models": [{"id": m, "label": m} for m in ANTIGRAVITY_MODELS]},
    "bare": {"id": "bare", "label": "Bare tool loop", "providers": ["openrouter", "nanogpt"],
             "cli": "in-process chat completions + shell/read/write/view_image tools", "models": []},
    "lean-loop": {"id": "lean-loop", "label": "Lean loop (ours)", "providers": ["openrouter", "vast", "anthropic"],
                  "cli": "in-process streamed chat completions + read/write/edit/bash and the harness's tools",
                  "models": []},
}
for _id, _entry in AGENTS.items():
    _entry["efforts"] = list(EFFORTS)
    _entry["effort_flag"] = EFFORT_FLAGS[_id]
    _entry["web_tools"] = WEB_TOOLS[_id]


def resolve_model_for(agent: str, model: str) -> tuple[str, str]:
    """Return (provider, native model id) or raise AgentError if the agent cannot run it."""
    if agent not in AGENTS:
        raise AgentError(f"Unknown agent {agent!r}; use one of {', '.join(AGENT_IDS)}")
    model = str(model or "").strip()
    if not model:
        raise AgentError("A model id is required")
    if agent == "claude-code":
        if not model.startswith("claude-") or "/" in model:
            raise AgentError("claude-code runs Anthropic model ids such as claude-sonnet-5-5")
        return "anthropic", model
    if agent == "antigravity":
        if "/" in model:
            raise AgentError("antigravity runs ids from `agy models`, e.g. gemini-3.8-flash-high")
        return "google", model
    try:
        provider, native = resolve_model(model)
    except ValueError as exc:
        raise AgentError(str(exc)) from None
    if agent == "codex":
        if provider != "openai" or model.startswith("claude-") or "/" in model:
            raise AgentError("codex runs OpenAI model ids such as gpt-5.6-sol (ChatGPT login)")
        return "openai", native
    if provider == "vast" and agent not in (*OPENCODE_AGENTS, "lean-loop"):
        raise AgentError("vast/<served-model-name> (self-hosted vLLM) runs on the opencode and lean-loop agents")
    if provider == "nanogpt" and agent == "lean-loop":
        raise AgentError("lean-loop runs openrouter/<vendor>/<model>, vast/<served-model-name> or anthropic/<model> ids")
    if provider == "anthropic" and agent != "lean-loop":
        raise AgentError("anthropic/<model> (the Claude API directly) runs on the lean-loop agent only")
    if provider not in API_PROVIDERS:
        raise AgentError(f"{agent} runs openrouter/<vendor>/<model> or nanogpt/<model> ids")
    return provider, native


def session_class(agent: str) -> type[CliSession]:
    if agent == "codex":
        from agents.codex import CodexSession as cls
    elif agent == "claude-code":
        from agents.claude_code import ClaudeCodeSession as cls
    elif agent == "opencode":
        from agents.opencode import OpenCodeSession as cls
    elif agent == "opencode-lean":
        from agents.opencode import OpenCodeLeanSession as cls
    elif agent == "antigravity":
        from agents.antigravity import AntigravitySession as cls
    elif agent == "bare":
        from agents.bare import BareSession as cls
    elif agent == "lean-loop":
        from agents.lean_loop import LeanLoopSession as cls
    else:
        raise AgentError(f"Unknown agent {agent!r}")
    return cls


def create_session(agent: str) -> CliSession:
    return session_class(agent)()


def credentials_for(agent: str, models: list[str]) -> list[str]:
    """Credential names a run needs: env var names, ``codex-auth`` or ``agy-volume``."""
    if agent == "codex":
        return ["codex-auth"]
    if agent == "claude-code":
        return ["CLAUDE_CODE_OAUTH_TOKEN"]
    if agent == "antigravity":
        return ["agy-volume"]
    providers = sorted({resolve_model_for(agent, model)[0] for model in models})
    return [API_PROVIDERS[provider]["env_key"] for provider in providers]


def env_values(env_file: Path | None = None) -> dict[str, str]:
    """Non-empty variables from the project .env, overridden by the process environment."""
    values: dict[str, str] = {}
    path = env_file or ROOT / ".env"
    if path.is_file():
        from dotenv import dotenv_values
        values.update({key: str(value).strip() for key, value in dotenv_values(path).items() if value and str(value).strip()})
    values.update({key: value.strip() for key, value in os.environ.items() if value.strip()})
    return values


def codex_auth_path() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"


def codex_auth_ready() -> bool:
    try:
        return bool(json.loads(codex_auth_path().read_text(encoding="utf-8")).get("tokens"))
    except (OSError, ValueError):
        return False


def docker_object_exists(kind: str, name: str) -> bool | None:
    """True/False, or None when Docker is unreachable."""
    try:
        result = subprocess.run(["docker", kind, "inspect", name], stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    stderr = (result.stderr or "").lower()
    if result.returncode and ("cannot connect" in stderr or "error during connect" in stderr):
        return None
    return result.returncode == 0


def missing_credentials(agent: str, *, env: dict[str, str] | None = None, providers: list[str] | None = None,
                        agy_volume: bool | None = None) -> list[str]:
    values = env if env is not None else env_values()
    missing: list[str] = []
    if agent == "codex" and not codex_auth_ready():
        missing.append(f"{codex_auth_path()} with a ChatGPT login (run `codex login`)")
    if agent == "claude-code" and not values.get("CLAUDE_CODE_OAUTH_TOKEN"):
        missing.append("CLAUDE_CODE_OAUTH_TOKEN in .env (create with `claude setup-token`)")
    if agent in API_AGENTS:
        wanted = [API_PROVIDERS[provider] for provider in providers or AGENTS[agent]["providers"]]
        if providers:
            # A run's own providers: each needs its variable; one with a default (the vast.ai endpoint) needs
            # nothing in .env.
            lacking = [d["env_key"] for d in wanted if not (values.get(d["env_key"]) or d.get("default"))]
            if lacking:
                missing.append(" and ".join(f"{key} in .env" for key in lacking))
        elif not any(values.get(d["env_key"]) for d in wanted):
            # The agent in general: ready only with something set; a default alone is not a credential (the
            # vast.ai endpoint default says nothing about a tunnel being up). See ``provider_readiness``.
            keyed = [f"{d['env_key']} in .env" for d in wanted if not d.get("default")]
            missing.append(" or ".join(keyed) + ("; vast/... models need no key, only the tunnel"
                                                  if len(keyed) < len(wanted) else ""))
    if agent == "antigravity" and agy_volume is False:
        missing.append(f"docker volume {AGY_VOLUME} (run `uv run python -m agents.launch login antigravity`)")
    return missing


def provider_readiness(agent: str, env: dict[str, str] | None = None) -> dict[str, bool]:
    """{provider: whether a run of that provider has what it needs from .env} for an API agent (the vast
    endpoint has a default, so it is always True; its tunnel is not checked)."""
    values = env if env is not None else env_values()
    return {provider: not missing_credentials(agent, env=values, providers=[provider])
            for provider in AGENTS[agent]["providers"]} if agent in API_AGENTS else {}


def list_agents(*, models_hook: Callable[[str], list[dict]] | None = None, check_docker: bool = False,
                   env: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """[{id, label, providers, models:[{id,label}], efforts, ready, missing}] (contract section 4); API agents
    also carry ``providers_ready`` ({provider: bool}, see ``provider_readiness``).

    ``models_hook(provider)`` supplies catalog models for opencode/bare (e.g. the
    workbench's OpenRouter/NanoGPT catalogs); otherwise a short default list is used.
    ``check_docker`` also checks the image and the Antigravity volume (slow).
    """
    values = env if env is not None else env_values()
    image = docker_object_exists("image", IMAGE) if check_docker else None
    volume = docker_object_exists("volume", AGY_VOLUME) if check_docker else None
    listing = []
    for agent in AGENT_IDS:
        entry = {key: (list(value) if isinstance(value, list) else value) for key, value in AGENTS[agent].items()}
        if agent in API_AGENTS:
            models: list[dict] = []
            for provider in entry["providers"]:
                if models_hook is not None:
                    models += [{"id": item["id"], "label": item.get("label") or item.get("name") or item["id"]}
                               for item in models_hook(provider)]
            entry["models"] = models or [{"id": m, "label": m} for m in API_MODELS]
            entry["providers_ready"] = provider_readiness(agent, values)
        missing = missing_credentials(agent, env=values, agy_volume=volume)
        if check_docker and image is None:
            missing.append("docker (not reachable)")
        elif check_docker and image is False:
            missing.append(f"docker image {IMAGE} (docker build -t {IMAGE} agents/docker)")
        entry.update(ready=not missing, missing=missing)
        listing.append(entry)
    return listing
