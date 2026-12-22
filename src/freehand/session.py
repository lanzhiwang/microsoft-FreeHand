"""Sessions on disk, user settings, and the context the first message carries (environment, AGENTS.md).

A session is a runtime directory under $FREEHAND_HOME/sessions/<id>/ with the runtime's usual layout (prompt.md,
config.json, transcript.json, log/, .state/) plus session.json (cwd, created, mode).
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from freehand.runtime import auth, providers
from freehand.runtime.agent import DEFAULT_CONFIG, base_model

PROMPT = Path(__file__).resolve().parent / "prompt.md"
# /Users/huzhi/work/code/py_code/microsoft/FreeHand/src/freehand/session.py
# /Users/huzhi/work/code/py_code/microsoft/FreeHand/src/freehand/prompt.md

DEFAULT_MODEL = "gpt-6.1-sol"
DEFAULT_MODELS = {
    providers.RESPONSES: DEFAULT_MODEL,
    providers.ANTHROPIC: "claude-opus-5-5",
    providers.CHAT: None,
}
DEFAULT_CATALOG_URL = "https://models.dev/api.json"
# Appended to the system prompt in web and desktop sessions only, the interfaces that render Markdown images; the
# terminal interface and headless runs keep prompt.md as the paper gives it.
DISPLAY_NOTE = (
    "\n## Displaying images\n\n"
    "In the web and desktop interfaces, show a local image in your reply with "
    "`![description](path/to/image.png)`.\n"
    "Paths can be absolute or relative to the working directory. Images must be in the working directory, "
    "session directory,\n"
    "or system temporary directory. Adding an image to your transcript lets you inspect it; it does not "
    "display it in your\nreply.\n"
)
"""
## 显示图像
在网页和桌面界面中, 您可以使用 `![描述](图像路径.png)` 在回复中展示本地图像.
路径可以是绝对路径, 也可以是相对于工作目录的相对路径. 图像必须位于工作目录、会话目录
或系统临时目录中. 将图像添加到对话记录中仅供您查看; 它并不会直接显示在您的
回复中.
"""

# Appended to the system prompt in interactive sessions only; headless runs use prompt.md unchanged.
INTERACTIVE_NOTE = (
    "\nThis is an interactive session with a person. A reply without a tool call ends your turn and is "
    "shown to them; their next message continues the session.\n"
)
# 这是一次与人的互动对话. 若回复中不包含工具调用, 则意味着你的回合结束, 该回复会呈现给对方: 对方的下一条消息将继续此对话.

USER_SETTINGS = (
    "model",
    "reasoning_effort",
    "api_base",
    "auth",
    "api_key_env",
    "bash_timeout_s",
    "request_extra",
    "shell_environment_policy",
    "retry_budget_s",
    "request_max_retries",
    "stream_max_retries",
    "unbounded_connection_retries",
    "stream_idle_timeout_ms",
    "compaction",
    "progress_updates",
    "next_question",
    "context_window",
    "max_output_tokens",
    "model_options",
)
RETRY_BUDGET_S = None
PROVIDER_SETTINGS = (
    "model",
    "api_base",
    "auth",
    "api_key_env",
    "request_extra",
    "context_window",
    "max_output_tokens",
    "model_options",
)
PROJECT_FILES = ("AGENTS.md", "CLAUDE.md")  # per directory, the first that exists
# Context windows reported by GET /v1/models on the ChatGPT plan, 2026-10-11; the cache in models.json is preferred.
# Built-in service presets for `freehand login <service>` (label, provider, api_key_env, api_base, default_model).
SERVICES: dict[str, dict[str, Any]] = {
    "openai": {
        "label": "OpenAI",
        "provider": providers.RESPONSES,
        "api_key_env": "OPENAI_API_KEY",
    },
    "anthropic": {
        "label": "Anthropic",
        "provider": providers.ANTHROPIC,
        "api_key_env": "ANTHROPIC_API_KEY",
    },
    "openrouter": {
        "label": "OpenRouter",
        "provider": providers.CHAT,
        "api_key_env": "OPENROUTER_API_KEY",
        "api_base": "https://openrouter.ai/api/v1",
        "model": "anthropic/claude-opus-5.5",
    },
    "gemini": {
        "label": "Google Gemini",
        "provider": providers.CHAT,
        "api_key_env": "GEMINI_API_KEY",
        "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-4-neon",
    },
    "deepseek": {
        "label": "DeepSeek",
        "provider": providers.CHAT,
        "api_key_env": "DEEPSEEK_API_KEY",
        "api_base": "https://api.deepseek.com/v1",
        "model": "deepseek-v4-pro",
    },
    "kimi": {
        "label": "Moonshot Kimi",
        "provider": providers.CHAT,
        "api_key_env": "MOONSHOT_API_KEY",
        "api_base": "https://api.moonshot.ai/v1",
        "model": "kimi-k3.1-pro",
    },
    "kimi-cn": {
        "label": "Moonshot Kimi (CN)",
        "provider": providers.CHAT,
        "api_key_env": "MOONSHOT_API_KEY",
        "api_base": "https://api.moonshot.cn/v1",
        "model": "kimi-k3.1-pro",
    },
    "qwen": {
        "label": "Alibaba Qwen",
        "provider": providers.CHAT,
        "api_key_env": "DASHSCOPE_API_KEY",
        "api_base": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3.8-max",
    },
    "qwen-cn": {
        "label": "Alibaba Qwen (CN)",
        "provider": providers.CHAT,
        "api_key_env": "DASHSCOPE_API_KEY",
        "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3.8-max",
    },
    "zai": {
        "label": "Z.ai GLM",
        "provider": providers.CHAT,
        "api_key_env": "ZAI_API_KEY",
        "api_base": "https://api.z.ai/api/paas/v4",
        "model": "glm-5.3",
    },
    "zhipu": {
        "label": "Zhipu GLM (CN)",
        "provider": providers.CHAT,
        "api_key_env": "ZHIPU_API_KEY",
        "api_base": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-5.3",
    },
    "minimax": {
        "label": "MiniMax",
        "provider": providers.CHAT,
        "api_key_env": "MINIMAX_API_KEY",
        "api_base": "https://api.minimax.io/v1",
        "model": "MiniMax-M3",
    },
    "minimax-cn": {
        "label": "MiniMax (CN)",
        "provider": providers.CHAT,
        "api_key_env": "MINIMAX_API_KEY",
        "api_base": "https://api.minimax.cn/v1",
        "model": "MiniMax-M3",
    },
    "xai": {
        "label": "xAI",
        "provider": providers.CHAT,
        "api_key_env": "XAI_API_KEY",
        "api_base": "https://api.x.ai/v1",
        "model": "grok-4.7",
    },
    "groq": {
        "label": "Groq",
        "provider": providers.CHAT,
        "api_key_env": "GROQ_API_KEY",
        "api_base": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
    },
    "mistral": {
        "label": "Mistral",
        "provider": providers.CHAT,
        "api_key_env": "MISTRAL_API_KEY",
        "api_base": "https://api.mistral.ai/v1",
        "model": "mistral-large-4",
    },
}
# Context windows reported by GET /v1/models on the ChatGPT plan, 2026-10-11; the cache in models.json is preferred.
CONTEXT_WINDOWS = {
    "gpt-6.2-astra": 1050000,
    "gpt-6.2-sol": 1050000,
    "gpt-6.1-terra": 1050000,
    "gpt-6.1-sol": 500000,
    "gpt-6-astra": 272000,
    "gpt-6-sol": 272000,
    "gpt-6-luna": 272000,
    "gpt-5.6-sol": 272000,
    "gpt-5.6-terra": 272000,
    "gpt-5.6-luna": 272000,
    # Anthropic documented model context windows, 2026-11
    "claude-fable-5-2": 1000000,
    "claude-fable-5-1": 1000000,
    "claude-fable-5": 1000000,
    "claude-opus-5-5": 1000000,
    "claude-opus-5": 1000000,
    "claude-opus-4-8": 1000000,
    "claude-opus-4-7": 1000000,
    "claude-opus-4-6": 1000000,
    "claude-sonnet-4-6": 1000000,
    "claude-sonnet-5-5": 1000000,
    "claude-sonnet-5": 1000000,
    "claude-haiku-5-5": 1000000,
    "claude-haiku-4-5": 200000,
    "claude-sonnet-4-5": 200000,
    "claude-opus-4-5": 200000,
    # Mainstream third-party models when GET /models omits a context window.
    "gemini-4-neon": 1048576,
    "gemini-4-hydrogen": 1048576,
    "gemini-4-carbon": 1048576,
    "gemini-4-argon": 1048576,
    "gemini-3.8-flash": 1048576,
    "gemini-3.1-pro-preview": 1048576,
    "gemini-2.5-pro": 1048576,
    "gemini-2.5-flash": 1048576,
    "deepseek-v4-pro": 1048576,
    "deepseek-v4.1-flash": 1048576,
    "deepseek-v4-flash": 1048576,
    "deepseek-chat": 128000,
    "deepseek-reasoner": 128000,
    "kimi-k3.1-pro": 1048576,
    "kimi-k3": 1048576,
    "kimi-k2.7-code": 262144,
    "kimi-k2.6": 262144,
    "qwen4-max": 1000000,
    "qwen3.8-max": 1000000,
    "qwen3.8-flash": 1000000,
    "glm-5.3": 1048576,
    "glm-5.3-flash": 1048576,
    "glm-5": 200000,
    "glm-4.7": 200000,
    "MiniMax-M3": 1000000,
    "MiniMax-M3.1-Flash": 1048576,
    "minimax-m3": 1000000,
    "minimax-m3.1-flash": 1048576,
    "mistral-large-4": 1048576,
    "mistral-large-4-0": 1048576,
    "devstral-2512": 262144,
    "gpt-oss-120b": 131072,
    "grok-4.7": 500000,
    "grok-4.6": 500000,
    "grok-4.5": 500000,
    "grok-4": 256000,
}
MODELS_TTL_S = 24 * 3600


def sessions_dir() -> Path:
    # Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))
    # Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand")) / "sessions"
    return auth.home() / "sessions"


class SettingsError(ValueError):
    """config.json is there but cannot be used; the message says where and why."""


def settings_path() -> Path:
    return auth.home() / "config.json"


def read_settings() -> dict[str, Any]:
    """The person's settings; {} when there is no file. A file that is not a JSON object raises SettingsError, so
    that nothing goes on as if the settings were the defaults (and nothing writes over what is in the file).
    """
    path = settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path} cannot be read ({exc}).") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SettingsError(
            f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno}: {exc.msg}). Fix it, or "
            "move the file away to start from the defaults."
        ) from None
    if not isinstance(data, dict):
        raise SettingsError(
            f"{path} must hold a JSON object ({{...}}), not {type(data).__name__}. Fix it, or move "
            "the file away to start from the defaults."
        )
    from freehand.runtime.compaction import validate

    try:
        validate(data.get("compaction"))
    except ValueError as exc:
        raise SettingsError(f"{path}: {exc}") from None
    return data


def load_settings() -> dict[str, Any]:
    """The settings, or {} when the file cannot be used: the command line refuses to start with such a file
    (cli.main), so this only happens when it breaks while a session is open."""
    try:
        return read_settings()
    except SettingsError:
        return {}


def gateway() -> dict[str, Any] | None:
    """The "gateway" setting: one service that serves GPT through the Responses API and Claude through the Messages
    API with one key (such as LiteLLM), e.g. {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "..."}.
    With it, the model's name picks the API, for new sessions and for /model."""
    gw = load_settings().get("gateway")
    return gw if isinstance(gw, dict) and gw.get("api_base") else None


def gateway_route(model: str, gw: dict[str, Any]) -> dict[str, Any]:
    """Provider settings for *model* through the gateway: Claude models (a name containing "claude-") take the
    Messages API at the base without /v1 (the SDK adds it), or at gw["anthropic_api_base"]; Gemini models (a name
    containing "gemini-") Chat Completions at the base, since some gateways serve them only there; the rest the
    Responses API. gw["accounts"] (prefix -> account) goes along: the runtime pins those models to that account.
    """
    base = str(gw["api_base"]).rstrip("/")
    route = {
        "api_key_env": gw.get("api_key_env"),
        "auth": "api_key",
        "accounts": gw.get("accounts"),
    }
    if "claude-" in model:
        return {
            "provider": providers.ANTHROPIC,
            **route,
            "api_base": gw.get("anthropic_api_base")
            or (base[:-3] if base.endswith("/v1") else base),
        }
    if "gemini-" in model:
        return {"provider": providers.CHAT, "api_base": base, **route}
    return {"provider": providers.RESPONSES, "api_base": base, **route}


@contextlib.contextmanager
def _settings_lock() -> Iterator[None]:
    """Serialize config.json / models.json read-modify-write across concurrent CLI and Web processes."""
    home = auth.home()
    home.mkdir(parents=True, exist_ok=True)
    with open(home / "config.lock", "a+") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_UN)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(
        json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def write_settings(data: dict[str, Any]) -> None:
    """Through a temporary file, so that an interrupted write leaves the old settings."""
    _atomic_write_json(settings_path(), data)


CONNECTION_SETTINGS = ("provider", "gateway", "reasoning_effort", *PROVIDER_SETTINGS)


def sync_connection(data: dict[str, Any]) -> None:
    """Keep the active profile in step with older CLI and Advanced settings writers."""
    cid = data.get("active_connection")
    profiles = data.get("connections", {})
    if cid and isinstance(profiles, dict) and isinstance(profiles.get(cid), dict):
        profiles[cid]["config"] = {k: data[k] for k in CONNECTION_SETTINGS if k in data}


def model_changes(config: dict[str, Any], model: str) -> dict[str, Any]:
    """Only explicitly configured per-model options override connection defaults."""
    options = config.get("model_options") or {}
    if not options:
        window = (config.get("model_defaults") or {}).get("context_window")
        return {"context_window": window or context_window(model)}
    defaults = config.get("model_defaults") or {}
    changed = {
        k: defaults.get(k)
        for k in ("context_window", "max_output_tokens", "request_extra")
    }
    changed["reasoning_effort"] = defaults.get(
        "reasoning_effort", DEFAULT_CONFIG["reasoning_effort"]
    )
    changed.update(
        {k: v for k, v in (options.get(model) or {}).items() if v is not None}
    )
    if not changed.get("context_window"):
        changed["context_window"] = context_window(model)
    return changed


def save_setting(key: str, value: Any) -> None:
    """Set one key. Raises SettingsError rather than replace a file it could not read."""
    with _settings_lock():
        data = read_settings()
        data[key] = value
        sync_connection(data)
        write_settings(data)


def save_session_setting(config: dict[str, Any], key: str, value: Any) -> None:
    """A model selected in an older connection must not overwrite a different new-session default."""
    with _settings_lock():
        data = read_settings()
        if (
            data.get("active_connection")
            and config.get("connection_id") != data["active_connection"]
        ):
            return
        if config.get("gateway") != data.get("gateway"):
            return
        if not config.get("gateway"):
            from freehand.connections import identity

            if identity(config) != identity(data):
                return
        data[key] = value
        sync_connection(data)
        write_settings(data)


def set_default_provider(name: str, extra: dict[str, Any] | None = None) -> list[str]:
    """Make *name* the provider of new sessions (with optional preset keys like api_base / api_key_env / model).
    Prior connections are retained as profiles; removed active keys are returned for the CLI notice.
    """
    from freehand import connections

    with _settings_lock():
        data = read_settings()
        updated, dropped = connections.switch_provider(data, name, extra or {})
        write_settings(updated)
        return dropped


def credentials_problem(cfg: dict[str, Any]) -> str | None:
    """Why a session with this config has nothing to sign its requests with, in words for the person. None when it
    has, and for any service but the two public ones: a gateway or a local server may need no key at all.
    """
    name = str(cfg.get("provider") or providers.RESPONSES)
    prov = providers.get(name)
    mode = str(cfg.get("auth") or "auto")
    env = str(cfg.get("api_key_env") or prov.api_key_env)
    if mode == "none" or name == providers.CHAT:
        return None
    if str(cfg.get("api_base") or prov.api_base).rstrip("/") != prov.api_base.rstrip(
        "/"
    ):
        return None
    if (
        name == providers.RESPONSES
        and mode in ("auto", "chatgpt")
        and auth.Store().has_login()
    ):
        return None  # (only OpenAI's own address gets the sign-in: agent.plan_signs)
    if mode in ("auto", "api_key") and providers.api_key(env):
        return None
    if name == providers.ANTHROPIC:
        return (
            f"No Anthropic API key. Save one with `freehand login anthropic`, or set {env}.\n"
            "(Claude subscriptions cannot be used; Claude models need an API key.)"
        )
    if mode == "chatgpt":
        return "Not signed in with ChatGPT. Run `freehand login`."
    return (
        "Not signed in. One of these sets Freehand up:\n"
        "  freehand login             sign in with ChatGPT (uses your Plus or Pro plan)\n"
        f"  freehand login openai      save an OpenAI API key (or set {env})\n"
        "  freehand login anthropic   save an Anthropic API key and use Claude models"
    )


def models_cache() -> dict[str, Any]:
    try:
        data = json.loads((auth.home() / "models.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def refresh_models(
    token: str, api_base: str, provider: str = providers.RESPONSES
) -> list[dict[str, Any]]:
    """Fetch the model list with its metadata (context windows) and cache it in $FREEHAND_HOME/models.json."""
    if provider == providers.ANTHROPIC:
        client = providers.anthropic_client(token, api_base, max_retries=1)
        models = [
            {
                "slug": m.id,
                "display_name": m.display_name,
                "context_window": m.max_input_tokens,
                "visibility": "list",
            }
            for m in client.models.list()
        ]
    else:
        data = auth.get_json(f"{api_base.rstrip('/')}/models", token)
        models = data.get("models") or [
            {
                "slug": m.get("id"),
                "display_name": m.get("name") or m.get("display_name"),
                "context_window": (
                    m.get("context_window")
                    or m.get("context_length")
                    or m.get("max_model_len")
                    or m.get("input_token_limit")
                    or (m.get("top_provider") or {}).get("context_length")
                ),
            }
            for m in data.get("data") or []
            if isinstance(m, dict)
        ]
    with _settings_lock():
        known = (
            models_cache().get("models") or {}
        )  # one cache for every provider: keep the others' entries
        for m in models:
            if not m.get("slug"):
                continue
            prev = (
                known.get(m["slug"]) if isinstance(known.get(m["slug"]), dict) else {}
            )
            merged = {
                **prev,
                **{
                    k: m.get(k)
                    for k in (
                        "display_name",
                        "context_window",
                        "visibility",
                        "input_modalities",
                    )
                    if m.get(k) is not None
                },
            }
            known[m["slug"]] = merged
        cache = {"fetched": time.time(), "models": known}
        _atomic_write_json(auth.home() / "models.json", cache)
    return models


def sync_catalog(url: str | None = None, timeout: float = 15.0) -> int:
    """Sync model context windows and per-token pricing from an external JSON catalog (default: models.dev/api.json)
    into models.json. Returns how many model entries were updated; returns 0 if catalog sync is disabled.
    """
    settings = load_settings()
    target = (
        url
        if url is not None
        else settings.get("model_catalog_url", DEFAULT_CATALOG_URL)
    )
    if not target:
        return 0
    raw = auth.get_json(str(target), timeout=timeout)
    if not isinstance(raw, dict):
        return 0
    updates: dict[str, dict[str, Any]] = {}
    for prov in raw.values():
        models = prov.get("models") if isinstance(prov, dict) else None
        if not isinstance(models, dict):
            continue
        for slug, info in models.items():
            if not isinstance(info, dict):
                continue
            entry: dict[str, Any] = {}
            if info.get("name"):
                entry["display_name"] = str(info["name"])
            ctx = (
                (info.get("limit") or {}).get("context")
                if isinstance(info.get("limit"), dict)
                else None
            )
            if isinstance(ctx, (int, float)) and ctx > 0:
                entry["context_window"] = int(ctx)
            cost = info.get("cost") if isinstance(info.get("cost"), dict) else None
            if (
                cost
                and isinstance(cost.get("input"), (int, float))
                and isinstance(cost.get("output"), (int, float))
            ):
                inp = float(cost["input"]) / 1e6
                out = float(cost["output"]) / 1e6
                cr = (
                    float(
                        cost.get("cache_read")
                        if isinstance(cost.get("cache_read"), (int, float))
                        else 0.0
                    )
                    / 1e6
                )
                cw_raw = cost.get("cache_write")
                cw = float(cw_raw) / 1e6 if isinstance(cw_raw, (int, float)) else inp
                entry["pricing"] = {
                    "input": inp,
                    "cached_input": cr,
                    "cache_write": cw,
                    "output": out,
                }
            if entry:
                for key in dict.fromkeys((str(slug), str(slug).rsplit("/", 1)[-1])):
                    updates[key] = entry
    if not updates:
        return 0
    with _settings_lock():
        cache = models_cache()
        known = cache.get("models") if isinstance(cache.get("models"), dict) else {}
        for slug, entry in updates.items():
            prev = known.get(slug) if isinstance(known.get(slug), dict) else {}
            known[slug] = {**prev, **entry}
        _atomic_write_json(
            auth.home() / "models.json",
            {"fetched": time.time(), "catalog_synced": time.time(), "models": known},
        )
    return len(updates)


def models_stale() -> bool:
    return time.time() - float(models_cache().get("fetched") or 0) > MODELS_TTL_S


def context_window(model: str) -> int | None:
    cached = (models_cache().get("models") or {}).get(model) or {}
    bm = base_model(model)
    return (
        cached.get("context_window")
        or CONTEXT_WINDOWS.get(model)
        or CONTEXT_WINDOWS.get(bm)
        or CONTEXT_WINDOWS.get(bm.lower())
    )


def new_config(
    cwd: Path, *, interactive: bool, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The config.json a session started in *cwd* now would get: the settings, the gateway's route, the overrides."""
    settings = load_settings()
    gw = settings.get("gateway")
    gw = gw if isinstance(gw, dict) and gw.get("api_base") else None
    if (overrides or {}).get("provider"):
        gw = None
    route = None
    if gw:
        model = str(
            (overrides or {}).get("model") or settings.get("model") or DEFAULT_MODEL
        )
        route = {"model": model, **gateway_route(model, gw)}
    name = (
        (route or {}).get("provider")
        or (overrides or {}).get("provider")
        or settings.get("provider")
        or providers.RESPONSES
    )
    prov = providers.get(name)
    config: dict[str, Any] = {
        "provider": name,
        "model": DEFAULT_MODELS.get(name),
        "reasoning_effort": DEFAULT_CONFIG["reasoning_effort"],
        "workdir": str(cwd),
        "auth": "auto",
        "api_key_env": prov.api_key_env,
        "retry_budget_s": RETRY_BUDGET_S,
    }
    if prov.api_base:
        config["api_base"] = prov.api_base
    same = bool(route) or (settings.get("provider") or providers.RESPONSES) == name
    config.update(
        {
            k: v
            for k, v in settings.items()
            if k in USER_SETTINGS and (same or k not in PROVIDER_SETTINGS)
        }
    )
    config.update(route or {})
    if interactive:
        config.update(
            max_turns=None, reasoning_summary="auto"
        )  # no turn cap: the person can interrupt any time
        # Someone is watching: tell them what is happening unless they said no. Headless runs keep the runtime's off.
        config.setdefault("progress_updates", True)
    config["gateway"] = gw
    config["connection_id"] = settings.get("active_connection") or "current"
    config["model_defaults"] = {
        k: (overrides or {}).get(k, config.get(k))
        for k in (
            "reasoning_effort",
            "context_window",
            "max_output_tokens",
            "request_extra",
        )
    }
    model = str((overrides or {}).get("model") or config.get("model") or "")
    config.update(model_changes(config, model))
    config.update(overrides or {})
    config.setdefault(
        "context_window",
        context_window(str(config["model"])) if config.get("model") else None,
    )
    return config


# session.create(cwd, interactive=True, overrides=overrides)
def create(
    cwd: Path | None,
    *,
    interactive: bool,
    overrides: dict[str, Any] | None = None,
    project: bool = True,
    worktree: dict[str, Any] | None = None,
    web: bool = False,
) -> Path:
    """创建一个可供运行时使用的会话目录, 并返回该目录的路径.

    用户执行 `freehand` 开始新会话、使用 Web 界面打开会话, 或从已有会话分叉时,
    都需要先调用这个函数准备运行时文件. 函数本身不向终端打印模型回复; 它写入的
    `prompt.md`、`config.json` 和 `session.json` 会被后续的 Agent 或 UI 读取,
    用户看到的模型输出由后续运行流程触发.

    参数说明:

    * `cwd`: 用户工作目录. 通常是当前项目的 `Path`, 例如 `Path.cwd()`; 传入 `None`
      表示会话不属于用户项目, 函数会在 `$FREEHAND_HOME/workspaces/<session-id>` 创建隔离目录,
      并自动把 `project` 设为 `False`. 这种场景适合没有项目目录的后台任务或隔离会话.

    * `interactive`: 是否按交互式会话初始化, 只能是 `True` 或 `False`. `True` 会把
      `INTERACTIVE_NOTE` 写入会话的 `prompt.md`, 并让 `new_config()` 使用交互式配置;
      `False` 用于 headless 任务, 不追加交互说明. 这个参数独立于 `web`.

    create() 的 interactive 参数表示"这个会话是否需要和用户进行交互式、多轮对话", 它和使用的界面类型不是同一个概念.

    当 interactive=True 时, create() 会:
    - 在 prompt.md 中追加 INTERACTIVE_NOTE
    - 调用 new_config(..., interactive=True, ...)
    - 让配置使用交互式模式, 例如不限制模型轮数, 并默认启用进度更新
    - 让后续 Agent 等待用户的下一条消息继续对话

    当 interactive=False 时, create() 会:
    - 不追加 INTERACTIVE_NOTE
    - 按 headless 模式生成配置
    - 适合一次性任务、脚本或 CI 调用
    - 任务完成后通常直接结束, 不等待用户继续输入

    在实际代码中, 主要有以下几种情况.

    1. 用户直接运行 freehand, 进入终端交互模式
    命令行没有使用 -p, 并且需要创建新会话时, run_interactive() 会调用:
    d = session.create(cwd, interactive=True, overrides=overrides)
    例如:
    freehand
    或者:
    freehand "修复失败的测试"
    这里的会话需要接收用户的后续输入, 因此使用: interactive=True
    如果用户使用 --resume 恢复已有会话, 通常不会重新调用 create(); 如果使用 --fork, 则会复制旧会话继续运行.

    2. 用户使用 freehand -p 执行一次性任务
    在 headless 模式下, 如果没有找到可以继续使用的旧会话, run_print() 会创建:
    d = session.create(cwd, interactive=False, overrides=overrides)
    例如:
    freehand -p "运行测试并修复失败"
    或者:
    echo "检查项目中的类型错误" | freehand -p -
    这种调用面向脚本、管道和 CI. 用户已经通过命令参数提供了任务, 程序执行任务并输出结果, 不需要启动交互式终端, 所以设置为:
    interactive=False
    这里的 False 只表示会话运行模式是 headless, 并不代表模型不能调用工具; 模型仍然可以执行 bash 等工具, 只是不会等待用户在同一个终端中继续输入.

    3. Web 或桌面界面创建新会话
    Web 服务创建会话时使用:
    session.create(cwd, interactive=True, web=True)
    Web 界面是交互式的, 用户可以发送多条消息, 所以 interactive=True. 同时由于 Web 界面支持显示本地图片, 还传入:
    web=True
    这两个参数分别控制不同的事情:
    interactive=True  # 是否是多轮交互会话
    web=True          # 是否追加 Web 图片展示说明
    如果是 Web 中的工作树会话, 代码同样使用:
    session.create(
        target,
        interactive=True,
        worktree={...},
        web=True,
    )
    因此, Web 会话最终会同时追加:
    INTERACTIVE_NOTE
    DISPLAY_NOTE

    4. 终端 UI 中执行 /new 创建新会话
    用户在交互式终端中输入:
    /new
    UI 会创建一个新的交互式会话:
    session.create(
        self.cwd,
        interactive=True,
        overrides={**self.overrides, **self.permissions()},
    )
    虽然这是一个"新会话", 但它仍然运行在终端交互界面中, 因此必须设置为 True. 创建完成后, UI 会清除当前输入并开始新的交互流程.

    5. 从已有对话分支或回溯
    控制层在从已有会话创建分支时使用:
    d = session.create(
        self.cwd,
        interactive=True,
        project=session.project_path(session.info(self.dir)) is not None,
    )
    这种分支仍然会被用户继续操作, 所以使用 interactive=True. 之后代码会复制原会话的:
    - config.json
    - prompt.md
    - snapshots.json
    - journal.jsonl
    - 图片
    - 文件快照
    然后从分支点继续对话.

    6. 用户登录或切换凭据后重新创建当前会话
    当当前会话的凭据不可用, 但用户登录了新的服务后, UI 中的 adopt_credentials() 可能会创建一个新的会话:
    d = session.create(
        self.cwd,
        interactive=True,
        overrides=self.permissions(),
    )
    这个场景仍然属于终端交互会话, 只是重新按照当前可用的 provider 和凭据创建配置, 所以使用 True.

    7. 使用 session.fork() 分叉会话时
    session.fork() 内部不会固定写死 interactive=True, 而是读取原会话的设置:
    new = create(
        Path(src.get("cwd") or Path.cwd()),
        interactive=bool(src.get("interactive", True)),
        project=project_path(src) is not None,
    )
    这意味着:
    - 原会话是交互式会话: 分支也是 interactive=True
    - 原会话是 headless 会话: 分支也是 interactive=False
    - 旧会话没有 interactive 字段时, 默认按 True 处理, 兼容较早版本创建的会话
    这样设计是为了保持分支会话的运行模式与原会话一致, 而不是因为所有分支都天然是交互式的.

    可以用下面的表概括:
    ┌─────────────────────────────────────┬─────────────┬──────────────────────────────────────┐
    │              使用场景                │ interactive │                 原因                 │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ freehand 创建终端会话                 │ True       │  用户会继续输入多轮消息               │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ freehand "任务" 创建终端会话           │ True        │  首条消息后仍进入交互 UI              │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ freehand -p TASK 新建 headless 会话   │ False      │  脚本执行一次任务后结束               │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ freehand -p - 从 stdin 读取任务       │   False     │  面向管道和自动化调用                 │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ Web 新建会话                         │  True.      │  Web 用户可以持续对话                 │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ Web 工作树会话                        │  True       │  工作树只是工作目录不同, 交互方式不变    │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ 终端 /new                           │  True       │  仍由交互式 UI 管理                   │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ 交互会话分支                          │  True.      │  分支后继续和用户交互                 │
    ├─────────────────────────────────────┼─────────────┼──────────────────────────────────────┤
    │ headless 会话分支                     │  False.    │  保持原会话的 headless 模式           │
    └─────────────────────────────────────┴─────────────┴──────────────────────────────────────┘

    因此, 判断标准是: 调用方是否准备让用户继续在同一个会话中输入消息. 准备继续交互时设置 True; 只执行一次任务并返回结果时设置 False.

    * `overrides`: 本次会话的临时配置覆盖字典, 可以是 `None` 或 `dict[str, Any]`.
      常见键包括 `model`、`reasoning_effort`、`provider`、`api_base` 和 `api_key_env`;
      它们会传给 `new_config()` 并写入当前会话的 `config.json`, 不直接修改全局设置.

    * `project`: 是否把会话当作项目会话, 默认是 `True`. 为 `True` 时会根据项目的信任
      状态决定 `project_instructions`, 允许后续上下文加载项目的 `AGENTS.md` 和 skills;
      为 `False` 时强制关闭项目指令. 当 `cwd` 为 `None` 时, 函数会强制使用 `False`.

    * `worktree`: 工作树元数据, 可以是 `None` 或包含 `project`、`branch`、`base` 等字段的字典,
      例如 `{"project": "/repo", "branch": "feature", "base": "main"}`. 普通项目会话传
      `None`; 工作树会话传入它, 以便使用原项目路径判断信任状态, 并把分支信息写入 `session.json`.

    create() 的 worktree 参数表示: 当前 Freehand 会话是否运行在一个由 Freehand 为项目创建的独立 Git worktree 中.
    它和普通会话的区别是: session.create(cwd, interactive=True), 表示直接在 cwd 中运行;
    session.create(
        target,
        interactive=True,
        worktree={
            "project": cwd,
            "branch": "fh/task",
            "base": "main",
        },
        web=True,
    )
    表示:
    - 原项目目录是 cwd
    - 实际会话工作目录是新建的 target
    - target 是 Git 的 linked worktree
    - 会话运行在指定的新分支上
    - 后续可以把这个分支合并回原项目

    需要注意, create() 本身不会执行 git worktree add. 它只负责接收已经创建好的 worktree 路径和元数据, 写入会话配置. 真正创建 Git worktree 的函数是 gitflow.new_worktree().

    什么场景下 worktree 不是 None
    生产代码中, 主要是在 Web 界面创建"独立分支会话"时传入非 None 的 worktree.
    在 server.py (/Users/huzhi/work/code/py_code/microsoft/FreeHand/src/freehand/server.py) 中, Web 服务的会话创建接口接收:
    def create(self, cwd: Path | None, worktree: Any = None) -> Controller:
    当请求中带有 worktree 信息, 并且 cwd 不为空时, 代码进入:
    if worktree and cwd is not None:
    然后调用:
    target = gitflow.new_worktree(cwd, worktree.get("branch"), base)
    Git worktree 创建成功后, 再调用:
    d = session.create(
        target,
        interactive=True,
        worktree={
            "project": cwd,
            "branch": worktree["branch"],
            "base": base,
        },
        web=True,
    )
    因此, 用户通过 Web 或桌面界面请求"在新分支中开始一个会话"时, worktree 才会被设置成字典, 而不是 None.
    请求数据大致是:
    {
        "cwd": "/path/to/project",
        "worktree": {
            "branch": "fh/task",
            "base": "main"
        }
    }
    服务端会把它转换为传给 session.create() 的内部元数据:
    {
        "project": Path("/path/to/project"),
        "branch": "fh/task",
        "base": "main",
    }
    其中:
    - project: 原始项目目录
    - branch: 新 worktree 要创建的分支
    - base: 新分支的起点, 可为空

    * `web`: 是否为 Web 或桌面界面准备提示词, 只能是 `True` 或 `False`, 默认是 `False`.
      为 `True` 时会把 `DISPLAY_NOTE` 追加到 `prompt.md`, 告诉模型当前界面支持本地图片展示;
      为 `False` 时保持终端和 headless 会话的基础提示词. 它可以和 `interactive` 独立组合.

    Freehand 主要支持三类使用界面:

    ┌──────────────────┬─────────────────────────────────────┬──────────────────────────────────────────────────────────────────────┐
    │     界面类型      │              使用方式                 │                                 特点                                 │
    ├──────────────────┼─────────────────────────────────────┼──────────────────────────────────────────────────────────────────────┤
    │ 终端交互界面       │ freehand                             │ 在当前终端中进行多轮对话, 支持工具调用、继续会话、/new、/resume 等   │
    ├──────────────────┼─────────────────────────────────────┼──────────────────────────────────────────────────────────────────────┤
    │ 无交互命令行界面    │ freehand -p "任务" 或 freehand -p -  │ 面向脚本、管道和 CI, 执行一次任务后输出结果; --json 可输出 JSON 事件 │
    ├──────────────────┼─────────────────────────────────────┼──────────────────────────────────────────────────────────────────────┤
    │ Web / 桌面界面    │ freehand web, 或桌面 Electron 应用    │ 在浏览器或桌面窗口中进行多轮对话, 支持本地图片展示                   │
    └──────────────────┴─────────────────────────────────────┴──────────────────────────────────────────────────────────────────────┘

    终端交互界面由 run_interactive() 启动. 例如: freehand
    也可以把第一条消息直接放在命令后: freehand "修复失败的测试"

    无交互界面由 run_print() 处理: freehand -p "运行测试并修复错误"
    从标准输入读取任务: echo "检查项目中的类型错误" | freehand -p -
    脚本需要逐行读取事件时, 可以使用: freehand -p "运行测试" --json

    Web 界面通过以下命令启动: freehand web
    它会在本机启动服务并打开浏览器. 也可以指定端口或禁止自动打开浏览器: freehand web --port 8080 --no-open
    桌面应用使用 Electron 作为外壳, 实际复用 Freehand 的本地 Web 界面. 项目说明中也明确了 desktop/ 是围绕 Web 界面的 Electron shell.

    需要注意, interactive=True 表示"会话支持用户继续输入并进行多轮对话", 不只代表终端界面. 终端交互、Web 界面和桌面界面都属于交互式会话; freehand -p 才是 headless、无交互模式.

    返回值是新建会话目录的 `Path`. 调用方拿到该路径后, 才会继续启动 Agent 或 UI;
    因此创建文件本身不会立即触发模型请求或用户可见的模型回复.
    """

    # 会话 ID 同时包含时间和随机后缀: 时间便于用户在 sessions 列表中判断先后,
    # 随机后缀避免同一秒内启动多个 Freehand 进程时发生目录名冲突.
    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]

    # 每个会话拥有独立目录, 运行时随后会在这里保存 prompt、配置、transcript、日志和状态.
    d = sessions_dir() / sid
    # Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand")) / "sessions" / sid

    d.mkdir(parents=True)

    if cwd is None:
        # 没有关联用户工作目录的会话使用独立 workspace, 例如后台或隔离会话.
        # 这类会话不能加载项目指令, 也不能让清理会话时误删用户正在使用的项目文件,
        # 所以必须同时关闭 project, 并在 Freehand home 下创建专用工作目录.
        project = False
        # Outside the session: trashing its conversation must not remove files a branch still works on.
        cwd = (auth.home() / "workspaces" / sid).resolve()
        # Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand")) / "workspaces" / sid
        cwd.mkdir(parents=True)

    # prompt.md 是模型收到的基础提示. Web 会话额外获得图片展示说明, 交互式会话
    # 额外获得"回复后等待用户下一条消息"的说明; headless 会话则保持原始 prompt.
    prompt = PROMPT.read_text(encoding="utf-8")
    """
    在 session.py 中, PROMPT 变量定义为:
    PROMPT = Path(__file__).resolve().parent / "prompt.md"
    因此, PROMPT 本身不是提示词文本, 而是一个 Path 对象.
    在当前源码目录中:
    PROMPT == Path(
        "/Users/huzhi/work/code/py_code/microsoft/FreeHand/src/freehand/prompt.md"
    )
    安装到其他环境后, 路径前缀会随安装位置变化, 但它始终指向 freehand 包目录下的 prompt.md 文件.

    $ ls /Users/huzhi/work/code/py_code/microsoft/FreeHand/src/freehand/prompt.md
    /Users/huzhi/work/code/py_code/microsoft/FreeHand/src/freehand/prompt.md
    $
    """

    prompt += DISPLAY_NOTE if web else ""

    (d / "prompt.md").write_text(
        prompt + (INTERACTIVE_NOTE if interactive else ""), encoding="utf-8"
    )
    """
    d 是当前会话目录. 例如:
    Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand")) / "sessions" / sid
    ~/.freehand/sessions/20261219-143012-a1b2c3/
    因此: d / "prompt.md"
    表示当前会话自己的提示词文件: ~/.freehand/sessions/20261219-143012-a1b2c3/prompt.md
    write_text() 把组合后的文本写入当前会话目录的 prompt.md
    """

    # new_config 合并用户设置和本次命令行 overrides. interactive 会影响后续输出方式,
    # 例如交互式运行不限制模型轮数并默认显示进度; overrides 只针对当前新会话生效.
    config = new_config(cwd, interactive=interactive, overrides=overrides)

    # Decided once, when the session starts: a folder the person has not said they trust keeps its AGENTS.md and
    # project skills out of the context, wherever the session was started from.
    # a worktree of a project (its own branch and folder) is trusted as the project's main folder is
    # 项目信任在会话创建时固定下来: 用户没有信任目录时, AGENTS.md 和项目 skills
    # 不会进入模型上下文, 避免模型在用户明确同意前读取项目指令.
    # worktree 的信任判断使用原项目路径, 而不是 worktree 的临时工作目录.
    trusted_in = Path(worktree["project"]) if worktree else cwd
    config.setdefault(
        "project_instructions", trust(trusted_in) is True if project else False
    )
    if not project:
        # 隔离会话明确禁用项目指令, 并把模型的工作目录绑定到专用 workspace,
        # 这样后续 bash 工具和上下文构造不会意外回到调用者的项目目录.
        config.update(workdir=str(cwd), project_instructions=False)
    # 先把完整配置写入会话目录, Agent 启动时才能使用与本次会话一致的 provider、模型、
    # 工作目录和输出策略, 而不会重新按当前全局设置推断一遍.
    (d / "config.json").write_text(
        json.dumps(config, indent=1) + "\n", encoding="utf-8"
    )

    # session.json 是 CLI、Web 和 sessions 列表识别会话的元数据. 记录 cwd、项目路径和
    # interactive 模式, 后续恢复时才能知道会话属于哪个目录以及应使用哪种交互方式.
    info = {
        "id": sid,
        "cwd": str(cwd),
        "project": str(cwd) if project else None,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "interactive": interactive,
    }
    if worktree and project:
        # 分支会话还要保存原项目、分支和基线信息, 便于 UI 或后续操作说明当前工作区来源.
        info.update(
            project=str(worktree["project"]),
            worktree={k: str(worktree.get(k) or "") for k in ("branch", "base")},
        )
    (d / "session.json").write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
    # 返回会话目录而不直接启动 Agent, 使调用方可以在首次模型请求前补充 task.md、
    # 绑定 UI 或执行凭据检查; 完成这些准备后才会产生用户可见的模型输出.
    return d


def project_path(info: dict[str, Any]) -> str | None:
    """The selected folder, not the working directory; older sessions were always started in a project."""
    return info.get("project", info.get("cwd"))


def info(d: Path) -> dict[str, Any]:
    try:
        data = json.loads((d / "session.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        meta = {}
    data["turns"] = meta.get("turn", 0)
    data["updated"] = (
        (d / ".state" / "meta.json").stat().st_mtime
        if meta
        else (d / "session.json").stat().st_mtime
    )
    # when the person last sent a message: what lists are ordered by, so a session does not move while it works
    try:
        records = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        data["asked"] = float(records[-1]["time"]) if records else 0.0
        data["has_messages"] = bool(records)
    except (FileNotFoundError, ValueError, KeyError, TypeError, IndexError):
        data["asked"], data["has_messages"] = 0.0, False
    data["asked"] = data["asked"] or data["updated"]
    data["title"] = data.get("title") or first_user_text(d)
    data["path"] = d
    data["meta"] = meta
    return data


def first_user_text(d: Path) -> str:
    """The person's first words in the session, without the context block that precedes them."""
    try:
        items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["items"]
    except (FileNotFoundError, ValueError, KeyError):
        return ""
    for it in items:
        if it.get("role") == "user":
            content = it.get("content") or []
            # Chat Completions keeps a message without images as a bare string, the other APIs as a list of parts
            text = (
                content
                if isinstance(content, str)
                else "".join(c.get("text", "") for c in content if isinstance(c, dict))
            )
            return (
                clip_title(text.rsplit("</context>", 1)[-1].strip().splitlines()[0])
                if text.strip()
                else ""
            )
    return ""


def clip_title(line: str, limit: int = 80) -> str:
    """A first line too long to be a title, ended at a word with an ellipsis: cut mid-word, it reads as a fault."""
    if len(line) <= limit:
        return line
    cut = line[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:  # text without spaces (Chinese, a path) is cut where it is
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def all_sessions() -> list[dict[str, Any]]:
    """Every session the person has sent a message in, or that has run a model call; the one they wrote to last
    first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [
        info(d) for d in root.iterdir() if d.is_dir() and (d / "session.json").exists()
    ]
    return sorted(
        (s for s in found if s.get("turns") or s.get("has_messages")),
        key=lambda s: s["asked"],
        reverse=True,
    )


def find(prefix: str) -> Path | None:
    root = sessions_dir()
    matches = (
        [d for d in root.iterdir() if d.is_dir() and d.name.startswith(prefix)]
        if root.is_dir()
        else []
    )
    return matches[0] if len(matches) == 1 else None


def fork(
    d: Path,
    items: list[dict[str, Any]] | None = None,
    messages: list[dict[str, Any]] | None = None,
    rewind_users: int | None = None,
) -> Path:
    """A new session in *d*'s folder holding its conversation: the transcript (or *items*, the part of it kept),
    the journal it is shown from (with a rewind of every message from number *rewind_users* on), the message
    records (or *messages*), the images and the file snapshots; titled "… (branch)". *d* is left as it is, and so
    are the files in the folder: both sessions work on them. (/fork in the terminal, `--resume ID --fork`.)
    """
    import shutil

    from freehand.runtime.agent import Agent

    if items is None:
        try:
            items = json.loads((d / "transcript.json").read_text(encoding="utf-8"))[
                "items"
            ]
        except (FileNotFoundError, ValueError, KeyError):
            items = []
    src = info(d)
    new = create(
        Path(src.get("cwd") or Path.cwd()),
        interactive=bool(src.get("interactive", True)),
        project=project_path(src) is not None,
    )
    for name in ("config.json", "prompt.md", "snapshots.json"):
        if (d / name).exists():
            shutil.copy2(d / name, new / name)
    for name in ("images", "snapshots.git"):
        if (d / name).is_dir():
            shutil.copytree(d / name, new / name)
    (new / "log").mkdir(exist_ok=True)
    if (d / "log" / "journal.jsonl").exists():
        shutil.copy2(d / "log" / "journal.jsonl", new / "log" / "journal.jsonl")
    meta = {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        pass
    if (
        rewind_users is not None
    ):  # what came after, taken back as a rewind takes it back
        with open(new / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "ts": round(time.time(), 3),
                        "turn": meta.get("turn", 0),
                        "kind": "rewind",
                        "users": rewind_users,
                    }
                )
                + "\n"
            )
    if messages is None:
        try:
            messages = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            messages = []
    (new / "messages.json").write_text(
        json.dumps(messages, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (new / ".state").mkdir(exist_ok=True)
    meta = {**meta, "status": "idle", "finish_summary": None}
    (new / ".state" / "meta.json").write_text(
        json.dumps(meta, indent=1) + "\n", encoding="utf-8"
    )
    copy = Agent(new)  # writes the transcript with its hash and last good copy
    copy.log_to_stderr = False
    copy.start()
    copy.items = list(items)
    copy.save_transcript()
    copy.save_meta()
    title = src.get("title") or "Untitled"
    set_title(new, title if title.endswith("(branch)") else f"{title} (branch)")
    return new


def trash(d: Path) -> Path:
    """Take a session out of every list by moving it to trash/ under Freehand's home (as the web's delete does):
    not deleted, so a mistake can be undone by moving it back. Refused while a turn runs in it elsewhere.
    """
    import fcntl
    import shutil

    lock = d / ".state" / "session.lock"
    if lock.exists():
        with open(lock, "a+") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(
                    "the model is working in that session in another Freehand; stop it there "
                    "first"
                ) from None
            fcntl.flock(f, fcntl.LOCK_UN)
    target = auth.home() / "trash" / d.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = target.with_name(f"{d.name}-{int(time.time())}")
    shutil.move(str(d), str(target))
    return target


def set_title(d: Path, title: str) -> None:
    path = d / "session.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["title"] = title
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


TITLE_PROMPT = (
    "You name conversations. Given the start of one, reply with a title for it and nothing else: at most "
    "six words, in the language the person writes in, without quotes, Markdown or a full stop. Do not "
    "call a tool."
)


def auto_titles() -> bool:
    return load_settings().get("session_titles", "auto") != "off"


def auto_title(d: Path) -> str | None:
    """Name a session after its first exchange, with one small call to its own model, and keep the name. Nothing is
    done when the person named it already, or when the call fails: the first line of their message stays the name.
    The model of the session never sees this call, and its tokens are not in the session's cost.
    """
    import tempfile

    from freehand import export
    from freehand.runtime.agent import Agent

    if json.loads((d / "session.json").read_text(encoding="utf-8")).get("title"):
        return None
    entries = list(export.timeline(d))
    asked = next(
        (e["text"] for e in entries if e["kind"] == "user" and not e.get("queued")), ""
    ).strip()
    said = next((e["text"] for e in entries if e["kind"] == "assistant"), "").strip()
    if not asked:
        return None
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="freehand-title-") as td:
        h = Path(td) / "title"
        h.mkdir()
        cfg.update(
            {
                "workdir": td,
                "reasoning_effort": "low",
                "max_turns": 1,
                "status_line": False,
                "progress_updates": False,
            }
        )
        (h / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        (h / "prompt.md").write_text(TITLE_PROMPT, encoding="utf-8")
        agent = Agent(h)
        agent.log_to_stderr = False
        try:
            agent.start()
            text = f"The person wrote:\n{asked[:2000]}" + (
                f"\n\nThe reply began:\n{said[:1000]}" if said else ""
            )
            agent.items = [agent.provider.user([{"type": "input_text", "text": text}])]
            _, calls, reply = agent.provider.digest(agent.call_model(), False)
        except (
            Exception
        ):  # noqa: BLE001  -- a name is a nicety: any failure leaves the session as it was
            return None
    title = clean_title(reply)
    if (
        not title
        or calls
        or json.loads((d / "session.json").read_text(encoding="utf-8")).get("title")
    ):
        return None  # named by the person meanwhile: theirs stays
    set_title(d, title)
    return title


def clean_title(reply: str) -> str:
    line = next((x for x in (reply or "").strip().splitlines() if x.strip()), "")
    for _ in range(2):  # **Title: "x"**: the wrapping, the label, the wrapping again
        line = line.strip().lstrip("#").strip().strip("*_`\"'“”‘’「」『』").strip()
        line = re.sub(r"^(title|标题)\s*[:：]\s*", "", line, flags=re.I)
    return line.rstrip(".。!！").strip()[:80]


def export_markdown(d: Path, max_output_lines: int = 60) -> str:
    """The whole session as Markdown, from its journal: every message, command, output, patch and context edit,
    including what the model later removed from its own context."""
    s = info(d)
    meta = s.get("meta") or {}
    cfg: dict[str, Any] = {}
    try:
        cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        pass
    out = [
        f"# {s.get('title') or d.name}",
        "",
        f"Freehand session `{d.name}` · {s.get('cwd')} · {cfg.get('provider', 'openai-responses')} "
        f"{cfg.get('model')} · started {s.get('created')}",
        "",
    ]
    fence = "````"
    from freehand import export

    known = export._known_calls(d)
    try:
        lines = (d / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        kind = ev.get("kind")
        if kind == "user" and not ev.get("context_only"):
            text = export.user_text(str(ev.get("text", "")))
            out += [
                "## You"
                + (" (queued while the model worked)" if ev.get("queued") else ""),
                "",
                text,
                "",
            ]
        elif kind == "user":
            out += [
                "## You (shared)",
                "",
                f"{fence}text",
                str(ev.get("text", "")),
                fence,
                "",
            ]
        elif kind == "assistant" and ev.get("text"):
            out += ["## Model", "", str(ev["text"]), ""]
        elif kind == "tool_call":
            args = export._args(str(ev.get("args") or ""), known)
            if ev.get("tool") == "bash":
                out += [f"{fence}console", f"$ {args.get('command', '')}"]
            elif ev.get("tool") == "apply_patch":
                out += [f"{fence}diff", str(args.get("patch", "")).strip(), fence, ""]
            elif ev.get("tool") == "finish":
                out += [f"**Finished:** {args.get('summary', '')}", ""]
            else:
                out += [f"`{ev.get('tool')}` {json.dumps(args)}", ""]
        elif kind == "tool_result" and ev.get("tool") == "bash":
            text = ""
            try:
                text = (
                    Path(str(ev.get("output")))
                    .read_text(encoding="utf-8", errors="replace")
                    .split("\n", 1)[-1]
                )
            except (OSError, ValueError):
                pass
            body = text.rstrip("\n").splitlines()
            if len(body) > max_output_lines:
                body = (
                    body[: max_output_lines // 2]
                    + [f"… {len(body) - max_output_lines} lines …"]
                    + body[-max_output_lines // 2 :]
                )
            status = (
                "killed (timeout)"
                if ev.get("killed")
                else f"exit {ev.get('exit_code')}"
            )
            out += [*body, f"[{status}, {ev.get('duration_s')}s]", fence, ""]
        elif kind == "transcript_edit" and ev.get("viewed"):
            from freehand.ui import viewed_note

            out += [f"> ◉ The model viewed {viewed_note(ev['viewed'])}", ""]
        elif kind == "transcript_edit":
            who = (
                "You edited"
                if ev.get("when") == "between turns"
                else "The model edited"
            )
            from freehand.ui import edit_note

            note = edit_note(
                {**ev, "before": ev.get("items_before"), "after": ev.get("items_after")}
            )
            out += [f"> ↺ {who} the context: {note}", ""]
        elif kind == "interrupt":
            out += ["> ⏹ interrupted", ""]
    m = meta
    if m:
        cached = (
            100 * m.get("cached_tokens", 0) / m["input_tokens"]
            if m.get("input_tokens")
            else 0
        )
        out += [
            "---",
            "",
            f"{m.get('model_calls', 0)} model calls · {m.get('tool_calls', 0)} tool calls · input "
            f"{m.get('input_tokens', 0):,} tokens ({cached:.0f}% cached) · output {m.get('output_tokens', 0):,} · "
            + (
                f"${m.get('cost_usd', 0):.2f} at API prices"
                if m.get("cost_known", True)
                else "cost unknown"
            ),
            "",
        ]
    return "\n".join(out)


def for_cwd(cwd: Path, interactive_only: bool = True) -> list[dict[str, Any]]:
    """Sessions started in *cwd* (the interactive ones, unless told otherwise), most recently used first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [info(d) for d in root.iterdir() if d.is_dir()]
    return sorted(
        (
            s
            for s in found
            if s.get("cwd") == str(cwd)
            and (s.get("turns") or s.get("has_messages"))
            and (s.get("interactive") or not interactive_only)
        ),
        key=lambda s: s["asked"],
        reverse=True,
    )


# ---- context for the first message ------------------------------------------------------------------------------- #
# Git run by Freehand itself in a folder nobody has looked at yet: a repository's own .git/config can name a command
# (core.fsmonitor) that `git ls-files` or `git status` would run, so opening a folder would run code from it.
GIT = ("git", "-c", "core.fsmonitor=false")


def git_root(cwd: Path) -> Path | None:
    try:
        out = subprocess.run(
            [*GIT, "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (
        Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None
    )


def project_key(cwd: Path) -> str:
    """What a trust decision is recorded for: the repository a folder is in, or the folder itself."""
    return str(git_root(cwd.resolve()) or cwd.resolve())


def trust(cwd: Path) -> bool | None:
    """True or False once the person has said whether they trust this folder (`projects` in config.json), else None."""
    projects = load_settings().get("projects")
    level = projects.get(project_key(cwd)) if isinstance(projects, dict) else None
    # a value edited by hand into something else is asked about again, rather than stopping every session
    return (
        {"trusted": True, "untrusted": False}.get(level)
        if isinstance(level, str)
        else None
    )


def set_trust(cwd: Path, trusted: bool) -> None:
    with _settings_lock():
        data = read_settings()
        projects = (
            dict(data["projects"]) if isinstance(data.get("projects"), dict) else {}
        )
        projects[project_key(cwd)] = "trusted" if trusted else "untrusted"
        data["projects"] = projects
        write_settings(data)


def project_files(cwd: Path) -> list[Path]:
    """AGENTS.md (or CLAUDE.md) from the repository root down to cwd, outermost first."""
    cwd = cwd.resolve()
    root = git_root(cwd) or cwd
    dirs = [cwd] + [p for p in cwd.parents if root == p or root in p.parents]
    found = []
    for d in reversed(dirs):
        for name in PROJECT_FILES:
            if (d / name).is_file():
                found.append(d / name)
                break
    return found


def environment(cwd: Path) -> str:
    system = platform.system()
    os_name = (
        f"macOS {platform.mac_ver()[0]}"
        if system == "Darwin"
        else f"{system} {platform.release()}"
    )
    shell = Path(os.environ.get("SHELL") or "sh").name
    lines = [
        f"cwd: {cwd}",
        f"os: {os_name} ({platform.machine()})",
        f"shell: {shell} (commands run in bash -lc)",
        f"date: {time.strftime('%Y-%m-%d')}",
    ]
    root = git_root(cwd)
    if root:
        lines.append(f"git repository: {root}")
    return "\n".join(lines)


def user_file() -> Path | None:
    """The person's own instructions for every session: AGENTS.md in $FREEHAND_HOME."""
    f = auth.home() / "AGENTS.md"
    return f if f.is_file() else None


def front_matter(text: str) -> dict[str, str]:
    """The `key: value` lines between the two `---` lines that open a SKILL.md; a value may be quoted, or run over
    indented lines after `>` or `|`. Nothing else of YAML is read: a skill needs its name and description only.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if key and line[:1] in (" ", "\t"):
            out[key] = (out[key] + " " + line.strip()).strip()
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or name.lstrip().startswith("#"):
            continue
        key, value = name.strip(), value.strip()
        out[key] = "" if value in (">", "|", ">-", "|-") else value.strip("\"'")
    return out


def skill_dirs(cwd: Path, project: bool = True) -> list[Path]:
    """Where skills are looked for: the person's own, then (in a folder they trust) the repository's and cwd's."""
    dirs = [auth.home() / "skills"]
    if project:
        cwd = cwd.resolve()
        for base in dict.fromkeys([git_root(cwd) or cwd, cwd]):
            dirs += [base / ".agents" / "skills", base / ".freehand" / "skills"]
    return dirs


def skills(cwd: Path, project: bool = True) -> list[dict[str, str]]:
    """Skills as the Agent Skills format has them: a directory with a SKILL.md that opens with a name and a
    description. One entry per name; a later directory (the project's) replaces an earlier one (the person's).
    """
    found: dict[str, dict[str, str]] = {}
    for root in skill_dirs(cwd, project):
        for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
            try:
                meta = front_matter(
                    f.read_text(encoding="utf-8", errors="replace")[:8000]
                )
            except OSError:
                continue
            name = meta.get("name") or f.parent.name
            found[name] = {
                "name": name,
                "description": " ".join((meta.get("description") or "").split())[:500],
                "path": str(f),
            }
    return list(found.values())


def context_block(cwd: Path, max_chars: int = 40000, project: bool = True) -> str:
    """Environment and instructions, sent once at the start of a session as part of the first message: the person's
    own AGENTS.md, the project's, where the skills are, and which MCP servers there are. *project* is False in a
    folder the person does not trust, whose AGENTS.md and skills are then left out.
    Nothing is added for what is not there, so a session without these files starts as it always did.
    """
    parts = [f"<environment>\n{environment(cwd)}\n</environment>"]
    mine = user_file()
    for f, tag in ([(mine, "user_instructions")] if mine else []) + [
        (f, "project_instructions") for f in (project_files(cwd) if project else [])
    ]:
        text = f.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…[truncated; full file: {f}]"
        parts.append(f'<{tag} path="{f}">\n{text.strip()}\n</{tag}>')
    listed = skills(cwd, project)
    if listed:
        rows = "\n".join(
            f"- {s['name']}: {s['description']} ({s['path']})" for s in listed
        )
        parts.append(
            "<skills>\nInstructions the person keeps for particular kinds of task, one file each. Read a "
            f"file when your task matches its description.\n{rows}\n</skills>"
        )
    from freehand import mcp

    names = list(mcp.servers(load_settings()))
    if names:
        parts.append(mcp.note(names, own_command() + " mcp"))
    return "<context>\n" + "\n".join(parts) + "\n</context>\n\n"


def own_command() -> str:
    """How a command the model runs reaches this Freehand: `freehand` when that name on PATH is this installation,
    else this interpreter (a source checkout, or a PATH without the installation's directory).
    """
    import shlex
    import shutil
    import sys

    found = shutil.which("freehand")
    if found and Path(found).resolve().parent == Path(sys.executable).parent:
        return "freehand"
    return f"{shlex.quote(sys.executable)} -m freehand"
