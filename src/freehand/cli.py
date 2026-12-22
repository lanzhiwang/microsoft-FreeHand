"""Command line entry point: the interactive session, headless runs and the subcommands."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from freehand import __version__
from freehand.runtime import agent as runtime
from freehand.runtime import auth, providers

PROMPT = Path(__file__).resolve().parent / "prompt.md"
DIST = "freehand-ai"  # the distribution name; the command and the package are called freehand
SOURCE = "git+https://github.com/microsoft/FreeHand"  # where install.sh builds it from; not on PyPI yet
CHECK_MODEL = "gpt-6.1-sol"  # live checks use this model by default, not the benchmark model (gpt-6-astra)
# `freehand login <service>` saves an API key under the variable the provider reads it from.
KEY_SERVICES = {
    "openai": ("OpenAI", providers.RESPONSES, "OPENAI_API_KEY"),
    "anthropic": ("Anthropic", providers.ANTHROPIC, "ANTHROPIC_API_KEY"),
    "openrouter": ("OpenRouter", providers.CHAT, "OPENROUTER_API_KEY"),
    "gemini": ("Google Gemini", providers.CHAT, "GEMINI_API_KEY"),
    "deepseek": ("DeepSeek", providers.CHAT, "DEEPSEEK_API_KEY"),
    "kimi": ("Moonshot Kimi", providers.CHAT, "MOONSHOT_API_KEY"),
    "kimi-cn": ("Moonshot Kimi (CN)", providers.CHAT, "MOONSHOT_API_KEY"),
    "qwen": ("Alibaba Qwen", providers.CHAT, "DASHSCOPE_API_KEY"),
    "qwen-cn": ("Alibaba Qwen (CN)", providers.CHAT, "DASHSCOPE_API_KEY"),
    "zai": ("Z.ai GLM", providers.CHAT, "ZAI_API_KEY"),
    "zhipu": ("Zhipu GLM (CN)", providers.CHAT, "ZHIPU_API_KEY"),
    "minimax": ("MiniMax", providers.CHAT, "MINIMAX_API_KEY"),
    "minimax-cn": ("MiniMax (CN)", providers.CHAT, "MINIMAX_API_KEY"),
    "xai": ("xAI", providers.CHAT, "XAI_API_KEY"),
    "groq": ("Groq", providers.CHAT, "GROQ_API_KEY"),
    "mistral": ("Mistral", providers.CHAT, "MISTRAL_API_KEY"),
}
UNTRUSTED_HEADLESS = (
    "This folder is not trusted, so its AGENTS.md and project skills are left out. To load them, "
    "run `freehand` here once and trust the folder."
)
CHECK_TASK = (
    "This is a connectivity check of the Freehand harness. Call the bash tool with command "
    "'echo freehand-check && cat check_token.txt' right now, then reply with its output."
)


def reasoning_round_trip(token: str, model: str, api_base: str) -> tuple[bool, str]:
    """Two direct calls: one that needs some reasoning, then one that sends its encrypted reasoning back."""
    import urllib.request

    def call(items: list[dict[str, Any]]) -> dict[str, Any]:
        body = {
            "model": model,
            "instructions": "You are a careful assistant.",
            "store": False,
            "stream": True,
            "reasoning": {"effort": "high"},
            "include": ["reasoning.encrypted_content"],
            "input": items,
        }
        req = urllib.request.Request(
            f"{api_base.rstrip('/')}/responses",
            data=json.dumps(body).encode(),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            return runtime.read_stream(resp)

    def user(text: str) -> dict[str, Any]:
        return {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": text}],
        }

    items = [
        user(
            "A train leaves at 09:47 and arrives at 14:12; a second leg takes 2h55m after a 38-minute wait. "
            "At what time does the trip end? Answer with the time only."
        )
    ]
    first = call(items)
    kept = [
        {k: it[k] for k in ("type", "id", "summary", "encrypted_content") if k in it}
        for it in first.get("output", [])
        if it.get("type") == "reasoning" and it.get("encrypted_content")
    ]
    if not kept:
        return False, "no encrypted reasoning item was returned"
    answer = [
        {"type": "message", "role": "assistant", "content": it.get("content", [])}
        for it in first["output"]
        if it.get("type") == "message"
    ]
    second = call(
        items + kept + answer + [user("Add 1 hour 5 minutes to that. Time only.")]
    )
    return (
        second.get("status") == "completed",
        f"{len(kept)} item(s) returned and accepted on the next request",
    )


def plan_line() -> str:
    return f"Using ChatGPT plan · Manage usage: {auth.USAGE_URL}"


def read_secret(prompt: str) -> str:
    """A key typed without echo, or the first line of a pipe; never an argument, which the shell would record."""
    if sys.stdin.isatty():
        import getpass

        return getpass.getpass(prompt).strip()
    return sys.stdin.readline().strip()


def key_target(args: argparse.Namespace) -> tuple[str, str | None, str] | None:
    """What `login`/`logout` act on when it is an API key: (label, provider or None, variable name)."""
    if args.key_env:
        return args.key_env, None, args.key_env
    return KEY_SERVICES.get(args.service)


def save_key(
    label: str,
    provider: str | None,
    name: str,
    key: str,
    default: bool = False,
    service: str | None = None,
) -> tuple[list[str], bool]:
    """Save an API key under *name* in auth.json (nowhere else) and, when it is the only credential there is or
    *default* is set, make its provider (and service preset) the one new sessions use. Returns what to tell the
    person, and whether another provider/service is still the default."""
    from freehand import session

    store = auth.Store()
    others = store.has_login() or any(
        providers.api_key(v[2]) for v in KEY_SERVICES.values()
    )
    store.set_api_key(name, key)
    said = [
        f"Saved in {store.path} (only your account can read it). It is used when "
        f"{name} is not set in the environment."
    ]
    if provider is None:
        return (
            said + [f'Name it in the settings that use it: "api_key_env": "{name}".'],
            False,
        )
    preset = session.SERVICES.get(service or "") or {}
    extra = {
        k: preset[k]
        for k in ("api_base", "api_key_env", "model")
        if k in preset and provider == providers.CHAT
    }
    settings = session.load_settings()
    current = settings.get("provider") or providers.RESPONSES
    same_service = current == provider and all(
        settings.get(k) == v for k, v in extra.items() if k != "model"
    )
    if default or (
        not same_service and not others
    ):  # the only credential there is: use it
        dropped = session.set_default_provider(provider, extra)
        said.append(
            f"New sessions use {label}"
            + (
                f" (removed the previous provider's {', '.join(dropped)} from "
                f"{session.settings_path()})."
                if dropped
                else "."
            )
        )
        return said, False
    return said, not same_service


def login_key(
    args: argparse.Namespace, label: str, provider: str | None, name: str
) -> int:
    try:
        key = read_secret(f"{label} API key (not shown): ")
    except (EOFError, KeyboardInterrupt):
        print()
        return 1
    if not key:
        print("No key given; nothing was saved.", file=sys.stderr)
        return 1
    said, other_default = save_key(
        label, provider, name, key, default=args.default, service=args.service
    )
    print("\n".join(said))
    if other_default:
        from freehand import session

        preset = session.SERVICES.get(args.service or "") or {}
        flags = f"--provider {provider}" + (
            f" --api-base {preset['api_base']} --api-key-env {name}"
            if preset.get("api_base")
            else ""
        )
        print(
            f"Use it with `freehand {flags}`, or make it the default: `freehand login {args.service} --default`."
        )
    return 0


def remote_sign_in(port: int = auth.DEFAULT_PORT) -> str | None:
    """On a machine reached over SSH, or in a container, the browser that signs in is on another computer, and the
    sign-in ends at 127.0.0.1 on this one, which that browser cannot reach. What to do about it, or None here.
    """
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return (
            f"This is a remote machine: the sign-in ends at 127.0.0.1:{port} here. Forward that port from "
            f"your own computer first (ssh -L {port}:127.0.0.1:{port} <this host>), then open the link there."
        )
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return (
            f"This is a container: the sign-in ends at 127.0.0.1:{port} inside it, which your browser cannot "
            "reach. Sign in on your own machine instead (see docs/container.md), or publish the port."
        )
    return None


def cmd_login(args: argparse.Namespace) -> int:
    target = key_target(args)
    if target:
        return login_key(args, *target)
    store = auth.Store()
    hint = remote_sign_in(args.port)
    if hint:
        print(hint, file=sys.stderr)
    try:
        acct, first = auth.login(
            store,
            new_account=args.new_account,
            port=args.port,
            open_browser=(lambda url: None) if args.no_browser or hint else None,
        )
    except auth.AuthError as exc:
        print(f"Sign-in failed: {exc}", file=sys.stderr)
        return 1
    print(f"Signed in with ChatGPT as {acct.get('email') or acct['subject']}.")
    if not acct.get("plan_usage"):
        print(
            "Plan usage was not granted, so Freehand cannot use your ChatGPT plan with this sign-in. Run "
            "`freehand login` again and allow it, or use your own API key (`freehand login openai`)."
        )
        return 1
    if first:
        print(
            "\nYou're using your ChatGPT plan\n"
            "Freehand's requests count toward your ChatGPT plan usage. You can cap Freehand's weekly share or check "
            f"your usage at {auth.USAGE_URL}\n"
        )
    print(plan_line())
    if args.default:
        from freehand import session

        session.set_default_provider(providers.RESPONSES)
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    store = auth.Store()
    target = key_target(args)
    if target:
        print(
            f"Removed the saved {target[0]} API key."
            if store.set_api_key(target[2], None)
            else f"No {target[0]} API key is saved."
        )
        return 0
    if not store.active() or not store.active().get("refresh_token"):
        print("Not signed in.")
        return 0
    if auth.logout(store):
        print("Signed out; the refresh token was revoked.")
    else:
        print(
            "Signed out locally, but revocation could not be confirmed. To be sure, disconnect Freehand in ChatGPT "
            "Settings > Security and login > Sign in with ChatGPT."
        )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Every credential Freehand could use, without showing any of them."""
    import os

    from freehand import session

    store = auth.Store()
    acct = store.active()
    signed_in = bool(acct and acct.get("refresh_token"))
    if signed_in:
        print(f"Signed in with ChatGPT as {acct.get('email') or acct['subject']}")
        if acct.get("plan_usage"):
            print(plan_line())
        else:
            print(
                "Plan usage is not enabled for this sign-in; run `freehand login` again and allow it."
            )
        left = float(acct.get("expires_at") or 0) - time.time()
        print(
            f"Access token: {'valid for %d min' % (left // 60) if left > 0 else 'expired'} (refreshed automatically)"
        )
    else:
        print("Not signed in with ChatGPT (`freehand login`).")
    saved = store.api_keys()
    names = sorted({v[2] for v in KEY_SERVICES.values()} | set(saved))
    found = [
        (n, "environment" if os.environ.get(n) else "saved")
        for n in names
        if os.environ.get(n) or n in saved
    ]
    for name, where in found:
        print(f"API key {name}: {where}")
    if not found:
        print(
            "No API keys (`freehand login openai`, `freehand login anthropic`, or the environment)."
        )
    settings = session.load_settings()
    print(
        f"Provider of new sessions: {settings.get('provider') or providers.RESPONSES}"
        + (" (through the gateway in config.json)" if session.gateway() else "")
    )
    print(f"Credentials: {store.path}")
    return 0 if signed_in or found else 1


def cmd_models(args: argparse.Namespace) -> int:
    """The models of the provider new sessions use (or --provider), with whatever credential a session would."""
    from freehand import session

    if getattr(args, "sync", False):
        try:
            count = session.sync_catalog(url=args.catalog_url or None)
        except Exception as exc:  # noqa: BLE001
            print(f"Could not sync model catalog: {exc}", file=sys.stderr)
            return 1
        if count:
            print(f"Synced {count} model entries into {auth.home() / 'models.json'}.")
        else:
            print(
                "Catalog sync is disabled (`model_catalog_url` is empty/null) or returned no entries."
            )
        return 0
    settings, gw = session.load_settings(), None if args.provider else session.gateway()
    name = args.provider or settings.get("provider") or providers.RESPONSES
    prov = providers.get(name)
    mine = (
        settings.get("provider") or providers.RESPONSES
    ) == name  # api_base and the key variable are its own
    base = str(
        (gw or {}).get("api_base")
        or (mine and settings.get("api_base"))
        or prov.api_base
    )
    env = str(
        (gw or {}).get("api_key_env")
        or (mine and settings.get("api_key_env"))
        or prov.api_key_env
    )
    if not base:
        print(
            'This provider has no address of its own: set "api_base" in config.json.',
            file=sys.stderr,
        )
        return 1
    try:
        if name == providers.RESPONSES and not gw and auth.Store().has_login():
            token = auth.Store().access_token()
            models = auth.list_models(token, base)
            session.refresh_models(token, base)
        else:
            key = providers.api_key(env)
            if not key and base.rstrip("/") == prov.api_base.rstrip("/"):
                print(
                    session.credentials_problem({"provider": name}) or f"Set {env}.",
                    file=sys.stderr,
                )
                return 1
            if name == providers.ANTHROPIC:
                models = [
                    {"slug": m["slug"], "name": m.get("display_name") or m["slug"]}
                    for m in session.refresh_models(key, base, name)
                ]
            else:
                models = auth.list_models(key, base)
    except (
        Exception
    ) as exc:  # noqa: BLE001  (a sign-in problem, the network, a service without a model list)
        print(f"Could not list models: {exc}", file=sys.stderr)
        return 1
    for m in models:
        print(m["slug"] if m["name"] == m["slug"] else f"{m['slug']}  ({m['name']})")
    return 0


def _tool_outputs(items: list[dict[str, Any]], prov_name: str) -> list[str]:
    if prov_name == providers.RESPONSES:
        return [
            str(i.get("output") or "")
            for i in items
            if i.get("type") == "function_call_output"
        ]
    if prov_name == providers.ANTHROPIC:
        return [
            str(b.get("content") or "")
            for i in items
            if i.get("role") == "user" and isinstance(i.get("content"), list)
            for b in i["content"]
            if isinstance(b, dict) and b.get("type") == "tool_result"
        ]
    return [str(i.get("content") or "") for i in items if i.get("role") == "tool"]


def cmd_check(args: argparse.Namespace) -> int:
    """Live check of a provider or the ChatGPT sign-in: model list, then a tiny agent run that streams, calls bash,
    carries reasoning and harness status messages across requests, and finishes."""
    from freehand import session as sess

    ok = True

    def report(passed: bool, text: str) -> None:
        nonlocal ok
        ok = ok and passed
        print(f"  {'✓' if passed else '✗'} {text}")

    preset = sess.SERVICES.get(getattr(args, "service", None) or "") or {}
    model_arg = getattr(args, "model", None) or getattr(args, "session_model", None)
    overrides = {
        k: v
        for k, v in (
            ("provider", getattr(args, "provider", None) or preset.get("provider")),
            ("api_base", getattr(args, "api_base", None) or preset.get("api_base")),
            (
                "api_key_env",
                getattr(args, "api_key_env", None) or preset.get("api_key_env"),
            ),
            ("model", model_arg or preset.get("model")),
        )
        if v
    }
    cfg = sess.new_config(Path.cwd(), interactive=False, overrides=overrides)
    prov_name = str(cfg.get("provider") or providers.RESPONSES)
    store = auth.Store()
    acct = store.active()
    use_chatgpt = (
        prov_name == providers.RESPONSES
        and str(cfg.get("api_base") or "").rstrip("/")
        == runtime.DEFAULT_CONFIG["api_base"].rstrip("/")
        and bool(acct and acct.get("refresh_token"))
        and not overrides.get("api_key_env")
    )
    if use_chatgpt:
        assert acct is not None
        print(
            f"Freehand {__version__} check: Sign in with ChatGPT as {acct.get('email') or acct['subject']}"
        )
        print(f"  {plan_line()}")
        print("  This sends a few small requests on your ChatGPT plan.")
        try:
            token = store.access_token()
            models = auth.list_models(token, runtime.DEFAULT_CONFIG["api_base"])
        except Exception as exc:  # noqa: BLE001
            report(False, f"listing models failed: {exc}")
            return 1
        slugs = [m["slug"] for m in models]
        report(
            bool(slugs),
            f"{len(slugs)} models available: {', '.join(slugs[:12]) or 'none'}",
        )
        model = model_arg or (
            CHECK_MODEL if CHECK_MODEL in slugs else (slugs[0] if slugs else None)
        )
        if not model:
            return 1
        run_cfg: dict[str, Any] = {
            "model": model,
            "reasoning_effort": args.effort,
            "auth": "chatgpt",
            "max_turns": 6,
        }
    else:
        problem = sess.credentials_problem(cfg)
        if problem:
            print(problem, file=sys.stderr)
            return 1
        base = str(cfg.get("api_base") or "")
        env = str(cfg.get("api_key_env") or "")
        key = providers.api_key(env)
        print(f"Freehand {__version__} check: {prov_name} at {base}")
        slugs = []
        try:
            listed = sess.refresh_models(key or "", base, prov_name)
            slugs = [str(m.get("slug")) for m in listed if m.get("slug")]
            report(
                bool(slugs),
                f"{len(slugs)} models listed (sample: {', '.join(slugs[:6]) or 'none'})",
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  · model list skipped ({exc})")
        model = str(cfg.get("model") or (slugs[0] if slugs else ""))
        if not model:
            print(
                "Pass --model MODEL (none configured and model list returned none).",
                file=sys.stderr,
            )
            return 1
        run_cfg = {
            **cfg,
            "model": model,
            "reasoning_effort": args.effort,
            "max_turns": 6,
        }

    print(f"  model for the run: {model} (reasoning effort {args.effort})")
    events: Counter[str] = Counter()
    with tempfile.TemporaryDirectory(prefix="freehand-check-") as td:
        sdir, work = Path(td) / "session", Path(td) / "work"
        sdir.mkdir()
        work.mkdir()
        (work / "check_token.txt").write_text("ok\n", encoding="utf-8")
        shutil.copyfile(PROMPT, sdir / "prompt.md")
        (sdir / "task.md").write_text(
            sess.context_block(work, project=False) + CHECK_TASK + "\n",
            encoding="utf-8",
        )
        (sdir / "config.json").write_text(
            json.dumps({**run_cfg, "workdir": str(work)}), encoding="utf-8"
        )
        agent = runtime.Agent(sdir)
        agent.log_to_stderr = False
        agent.stream_listener = lambda kind, data: events.update([kind])
        rc = agent.run()
        meta = json.loads((sdir / ".state" / "meta.json").read_text(encoding="utf-8"))
        items = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))[
            "items"
        ]

    done = meta["status"] == "done"
    report(
        done,
        f"agent run: status {meta['status']} after {meta['model_calls']} model calls"
        + ("" if done else f" — {str(meta.get('finish_summary'))[:600]}"),
    )
    report(
        events["response.completed"] >= 1 and events["response.output_item.done"] >= 1,
        f"streaming: {events['response.completed']} completed responses, {sum(events.values())} events",
    )
    outputs = _tool_outputs(items, prov_name)
    report(
        any("freehand-check" in o for o in outputs),
        "function tool call (bash) accepted and executed",
    )
    if use_chatgpt:
        try:
            passed, detail = reasoning_round_trip(
                store.access_token(), model, runtime.DEFAULT_CONFIG["api_base"]
            )
        except Exception as exc:  # noqa: BLE001
            passed, detail = False, f"failed: {exc}"
        report(passed, f"encrypted reasoning round trip: {detail}")
        developer = [i for i in items if i.get("role") == "developer"]
        report(
            bool(developer) and done and meta["model_calls"] >= 2,
            f"developer-role status messages accepted ({len(developer)} in the transcript)",
        )
    else:
        report(
            done and meta["model_calls"] >= 2,
            f"multi-turn tool + status round trip accepted ({meta['model_calls']} model calls)",
        )
    print(
        f"  tokens: input {meta['input_tokens']:,} (cached {meta['cached_tokens']:,}), output {meta['output_tokens']:,}"
    )
    print("All checks passed." if ok and rc == 0 else "Some checks failed.")
    return 0 if ok and rc == 0 else 1


def ask_trust(cwd: Path) -> bool | None:
    """The first time in a folder: whether the person trusts what is in it. None when they backed out."""
    from freehand import session, style, tui

    palette = style.PALETTES[style.detect(session.load_settings().get("theme"))]
    rows = [
        ("Yes, I trust this folder", "its AGENTS.md and project skills are loaded"),
        ("No", "its AGENTS.md and project skills are left out"),
    ]
    pick = tui.select(
        "Do you trust the files in this folder?",
        rows,
        style=style.pt_style(palette),
        filterable=False,
        subtitle=f"{session.project_key(cwd)}\n Either way, commands run with your permissions: Freehand "
        "has no sandbox. Use a container for code you do not trust.",
    )
    if pick is None:
        return None
    session.set_trust(cwd, pick == 0)
    return pick == 0


def run_print(
    task: str,
    cwd: Path,
    overrides: dict[str, Any],
    as_json: bool = False,
    *,
    cont: bool = False,
    resume: str | None = None,
) -> int:
    """Headless: one task, activity on stderr, the model's final reply on stdout. With *cont* or *resume* the
    task is the next message of an earlier session; `-` reads the task from standard input.
    """
    from rich.console import Console

    from freehand import session, ui

    if task.strip() == "-":
        task = sys.stdin.read()
    if not task.strip():
        print(
            "No task: give it after -p, or use `-p -` and write it to standard input.",
            file=sys.stderr,
        )
        return 2
    d: Path | None = None
    if resume:
        d = session.find(resume)
        if d is None:
            print(
                f"No single session matches {resume!r} (see `freehand sessions --all`).",
                file=sys.stderr,
            )
            return 2
    elif cont or resume is not None:
        found = session.for_cwd(cwd, interactive_only=False)
        if found:
            d = found[0]["path"]
        else:
            print(
                "No earlier session in this directory; starting a new one.",
                file=sys.stderr,
            )
    console = Console(stderr=True, highlight=False)
    json_out = sys.stdout if as_json else None
    if d is not None:
        bound = [k for k in ("provider", "api_base", "api_key_env") if k in overrides]
        if bound:  # a session keeps the API it was started with
            flags = ", ".join("--" + k.replace("_", "-") for k in bound)
            print(f"Ignored for a resumed session: {flags}.", file=sys.stderr)
        rc, summary = ui.run_headless(
            d,
            console=console,
            json_out=json_out,
            message=task.strip(),
            overrides={k: v for k, v in overrides.items() if k not in bound},
        )
    else:
        trusted = session.trust(cwd) is True
        if not trusted and (
            session.project_files(cwd)
            or session.skills(cwd) != session.skills(cwd, project=False)
        ):
            # Nobody is asked here, so without this line the project's instructions would just quietly be missing.
            print(UNTRUSTED_HEADLESS, file=sys.stderr)
        d = session.create(cwd, interactive=False, overrides=overrides)
        agent = runtime.Agent(d)
        agent.load_config()
        problem = session.credentials_problem(agent.cfg)
        if problem:  # before any request: the service would only answer 401
            from freehand.runtime import calltrace

            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(calltrace.trace_dir(d), ignore_errors=True)
            print(problem, file=sys.stderr)
            if as_json:  # a script reading the events still gets its result line
                print(
                    json.dumps(
                        {"type": "result", "status": "error", "summary": problem}
                    ),
                    flush=True,
                )
            return 2
        (d / "task.md").write_text(
            session.context_block(cwd, project=trusted) + task.strip() + "\n",
            encoding="utf-8",
        )
        rc, summary = ui.run_headless(d, console=console, json_out=json_out)
    if summary:
        # the answer is what stdout is for: `x=$(freehand -p ...)` must not take an error for one
        print(summary, file=sys.stdout if rc == 0 else sys.stderr)
    return rc


VALUE_OPTIONS = {
    "-p",
    "--print",
    "--model",
    "--effort",
    "--provider",
    "--api-base",
    "--api-key-env",
}


def first_message(argv: list[str], commands: set[str]) -> tuple[list[str], str | None]:
    """`freehand "fix the failing test"`: a first word that is not a subcommand is treated as the session's first
    message. Returns the arguments without it, and the message."""

    """从命令行参数中分离快捷用法提供的首条消息.

    freehand
    freehand --version
    freehand -p/--print TASK [--json]
    freehand -c/--continue
    freehand --resume [SESSION]
    freehand --fork/--fork-session
    freehand --model MODEL
    freehand --effort {low,medium,high,xhigh,max}
    freehand --provider {openai-responses,anthropic,openai-chat}
    freehand --api-base API_BASE
    freehand --api-key-env API_KEY_ENV
    freehand login [service] [--key-env NAME] [--default] [--new-account] [--port PORT] [--no-browser]
    freehand logout [service] [--key-env NAME]
    freehand status
    freehand models [--provider PROVIDER] [--sync] [--catalog-url URL]
    freehand sessions [action] [id] [--all] [--limit LIMIT] [-o/--output FILE] [--html] [-y/--yes]
    freehand trace [id] [--request NUMBER] [--verify] [-o/--output FILE]
    freehand skills
    freehand mcp
    freehand mcp list
    freehand mcp add NAME [--url URL] [--header NAME=VALUE] [--env NAME=VALUE] [--persistent] -- COMMAND [ARGS...]
    freehand mcp remove NAME
    freehand mcp _daemon NAME
    freehand mcp tools NAME [TOOL] [--json] [--timeout SECONDS]
    freehand mcp call NAME TOOL [ARGUMENTS] [--timeout SECONDS]
    freehand web [--port PORT] [--no-open] [--background] [--daemon] [--json]
    freehand stats [--days DAYS] [--by-model]
    freehand doctor
    freehand gc [--days DAYS] [--dry-run]
    freehand update
    freehand check [service] [--provider PROVIDER] [--api-base URL] [--api-key-env NAME]
                   [--model MODEL] [--effort {low,medium,high}]

    `main()` 传入的可能是 `sys.argv[1:]`, 也可能是调用方提供的参数列表,
    因此可执行文件名已经被移除. 例如, 用户执行 `freehand -p "修复测试"` 时,
    本函数收到的 `argv` 是 `["-p", "修复测试"]`.

    Freehand 还支持 `freehand "修复测试"` 这种快捷用法. 此时, 第一个不以短横线
    开头、也不是子命令的裸参数会被视为会话的首条消息. 函数返回两个值:

    * 移除首条消息后的 `argv`, 供 `argparse` 继续解析其余选项;
    * 被移除的消息, `main()` 随后会把它保存到 `args.first`.

    函数必须保留真正的选项和子命令. 它需要在 `argparse` 之前执行, 是因为首条消息
    没有在 parser 中声明为位置参数, 而 `login` 等子命令仍然必须交给正常的命令分发流程.

    用户能够得到首条消息(即返回值中的第二项不为 `None`, 并最终保存到
    `args.first`)的完整判断条件是: 从左到右扫描参数时, 在首条消息之前只能出现
    选项及其值, 或者 `--resume` 后的 session ID; 遇到的第一个裸参数必须既不是
    顶层子命令, 也不能位于 `--` 之后. 下面的 `MESSAGE` 表示一个参数 token;
    如果消息包含空格, 必须使用 shell 引号把它传成一个 token:

    1. 直接把消息作为第一个裸参数: `freehand MESSAGE`.
       例如: `freehand "修复失败的测试"`.

       - freehand MESSAGE

    2. 在消息前使用不带参数值的全局选项: `freehand OPTION MESSAGE`.
       `OPTION` 可以是 `--json`、`-c`、`--continue`、`--fork` 或
       `--fork-session`, 这些选项可以组合使用.

        - freehand --json MESSAGE
        - freehand -c MESSAGE
        - freehand --continue MESSAGE
        - freehand --fork MESSAGE
        - freehand --fork-session MESSAGE

    3. 在消息前使用需要参数值的全局选项: `freehand OPTION VALUE MESSAGE`.
       `OPTION` 可以是 `--model`、`--effort`、`--provider`、`--api-base`
       或 `--api-key-env`, 这些选项也可以和上面的布尔选项组合使用. 例如:
       `freehand --model MODEL --effort high "修复测试"`.

        - freehand --model MODEL MESSAGE
        - freehand --effort high MESSAGE
        - freehand --provider PROVIDER MESSAGE
        - freehand --api-base URL MESSAGE
        - freehand --api-key-env NAME MESSAGE

    4. 恢复会话时先提供 session ID, 再提供消息: `freehand --resume SESSION MESSAGE`.
       `--resume` 后的第一个裸参数会被当作可选的 session ID, 因此只有第二个裸参数
       才会成为首条消息. 例如: `freehand --resume abc123 "继续修复"`.

    上述选项也可以放在 `MESSAGE` 后面, 例如 `freehand "修复测试" --model MODEL`;
    函数遇到第一个符合条件的裸参数后就立即返回, 后面的选项会留给 `argparse` 解析.
    但 `MESSAGE` 后不能再有其他裸参数, 否则 parser 可能把它们判定为未知参数.

    - 选项放在 MESSAGE 后面的情况, 例如:
    freehand "修复测试" --model MODEL
    freehand "修复测试" --json --model MODEL

    下面几类输入不会得到首条消息:
    - 参数为空
    - 第一个裸参数是已知子命令
    - 首条消息之前出现 --
    - --resume 后只有一个裸参数时, 该参数会被当作 session ID
    - -p/--print 与快捷消息同时使用时, main() 会报错
    - 消息以 - 开头时会被识别为选项
    """

    # `argv` 已经由 shell 切分成参数 token, 因此引号会影响这里收到的列表:
    # `freehand "fix the failing test"` 产生一个 token, 而 `freehand fix the failing test`
    # 产生三个 token, 函数只能把第一个 `fix` 识别为快捷首条消息. 按 token 处理也能
    # 让 `main([...])` 的调用行为与用户从命令行执行程序的行为保持一致.
    i = 0
    while i < len(argv):
        arg = argv[i]

        if arg == "--":
            # `--` 是 argparse 约定的"选项结束标记". 遇到它时保留完整参数列表,
            # 不再提取快捷首条消息, 因为标记后面的内容应由 parser 或具体子命令解释;
            # 如果把下一个参数误认为首条消息, 就会改变 `--` 的标准命令行语义.
            # 只有参数完全等于 `--` 时才会进入这里, `---` 或 `"a -- b"` 都不会进入.
            return argv, None

        if arg.startswith("-"):
            # 以短横线开头的 token 通常是选项. 只有已知需要值的选项才同时跳过下一个
            # token; 布尔开关只前进一个 token. 这样可以避免模型名、任务文本等选项值被
            # 错误地识别为快捷首条消息.
            i += 2 if arg in VALUE_OPTIONS else 1

            # `--resume` 的 session ID 是可选的, 所以它没有放入 `VALUE_OPTIONS`.
            # 如果后面跟着的裸 token 既不是另一个选项, 也不是子命令, 就把它作为
            # session ID 一并跳过; 否则 `--resume login` 中的 `login` 仍需正常分发.
            if (
                arg == "--resume"
                and i < len(argv)
                and not argv[i].startswith("-")
                and argv[i] not in commands
            ):
                # 跳过可选的 session ID
                i += 1  # its optional session ID
            continue

        if arg in commands:
            # 已知的顶层子命令不是首条消息. 返回原始列表, 让 argparse 解析子命令及其
            # 位置参数; 这个判断必须位于下面的通用裸参数判断之前.
            return argv, None

        # 其他裸 token 就是快捷用法中的首条消息. 只移除这个 token, 保留前后可能
        # 存在的选项, 并把消息单独返回给交互式会话使用.
        """
        >>> argv = ["message"]
        >>> i = 0
        >>> argv[:0]
        []
        >>> argv[1:]
        []
        >>> argv[:i] + argv[i + 1 :], argv[i]
        ([], 'message')

        >>> argv = ["--continue", "MESSAGE"]
        >>> i = 1
        >>> argv[:1]
        ['--continue']
        >>> argv[2:]
        []
        >>> argv[:i] + argv[i + 1 :], argv[i]
        (['--continue'], 'MESSAGE')
        >>>

        >>> argv = ["--model", "MODEL", "MESSAGE"]
        >>> i = 2
        >>> argv[:2]
        ['--model', 'MODEL']
        >>> argv[3:]
        []
        >>> argv[:i] + argv[i + 1 :], argv[i]
        (['--model', 'MODEL'], 'MESSAGE')
        >>>

        >>> argv = ["修复测试", "--model", "MODEL"]
        >>> i = 0
        >>> argv[:0]
        []
        >>> argv[1:]
        ['--model', 'MODEL']
        >>> argv[:i] + argv[i + 1 :], argv[i]
        (['--model', 'MODEL'], '修复测试')
        >>>

        >>> argv = ["修复测试", "--json", "--model", "MODEL"]
        >>> i = 0
        >>> argv[:0]
        []
        >>> argv[1:]
        ['--json', '--model', 'MODEL']
        >>> argv[:i] + argv[i + 1 :], argv[i]
        (['--json', '--model', 'MODEL'], '修复测试')
        >>>
        """
        return argv[:i] + argv[i + 1 :], arg

    # 如果所有 token 都是选项、选项值或子命令, 就不存在快捷首条消息. 此时返回
    # 原始列表, 确保 argparse 能够看到并处理所有参数.
    return argv, None


def parse(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """`mcp add NAME -- COMMAND ...`: before Python 3.12 argparse rejects what follows `--` once options came before
    it, so the server's command is taken off first and handed over as it is."""

    """
    freehand
    freehand --version
    freehand -p/--print TASK [--json]
    freehand -c/--continue
    freehand --resume [SESSION]
    freehand --fork/--fork-session
    freehand --model MODEL
    freehand --effort {low,medium,high,xhigh,max}
    freehand --provider {openai-responses,anthropic,openai-chat}
    freehand --api-base API_BASE
    freehand --api-key-env API_KEY_ENV
    freehand login [service] [--key-env NAME] [--default] [--new-account] [--port PORT] [--no-browser]
    freehand logout [service] [--key-env NAME]
    freehand status
    freehand models [--provider PROVIDER] [--sync] [--catalog-url URL]
    freehand sessions [action] [id] [--all] [--limit LIMIT] [-o/--output FILE] [--html] [-y/--yes]
    freehand trace [id] [--request NUMBER] [--verify] [-o/--output FILE]
    freehand skills
    freehand mcp
    freehand mcp list
    freehand mcp add NAME [--url URL] [--header NAME=VALUE] [--env NAME=VALUE] [--persistent] -- COMMAND [ARGS...]
    freehand mcp remove NAME
    freehand mcp _daemon NAME
    freehand mcp tools NAME [TOOL] [--json] [--timeout SECONDS]
    freehand mcp call NAME TOOL [ARGUMENTS] [--timeout SECONDS]
    freehand web [--port PORT] [--no-open] [--background] [--daemon] [--json]
    freehand stats [--days DAYS] [--by-model]
    freehand doctor
    freehand gc [--days DAYS] [--dry-run]
    freehand update
    freehand check [service] [--provider PROVIDER] [--api-base URL] [--api-key-env NAME]
                   [--model MODEL] [--effort {low,medium,high}]

    """

    cut = argv.index("--") if "--" in argv else -1
    if cut > 0 and "mcp" in argv[:cut]:
        args = parser.parse_args(argv[:cut])
        if getattr(args, "action", None) == "add":
            args.argv = argv[cut + 1 :]
            return args
    return parser.parse_args(argv)


def pick_session(cwd: Path, wanted: str | None, latest: bool) -> Path | None:
    from freehand import session

    if wanted:
        root = session.sessions_dir()
        matches = (
            sorted(
                d for d in root.iterdir() if d.is_dir() and d.name.startswith(wanted)
            )
            if root.is_dir()
            else []
        )
        if len(matches) != 1:
            print(
                (
                    f"No single session matches {wanted!r}."
                    if not matches
                    else f"{wanted!r} is ambiguous."
                ),
                file=sys.stderr,
            )
            return None
        return matches[0]
    found = session.for_cwd(cwd)
    if not found:
        print(
            "No earlier session in this directory; starting a new one.", file=sys.stderr
        )
        return None
    if latest:
        return found[0]["path"]
    from freehand import style, tui, ui

    palette = style.PALETTES[style.detect(session.load_settings().get("theme"))]
    pick = tui.select(
        "Resume a session",
        ui.session_rows(found),
        style=style.pt_style(palette),
        subtitle="Esc starts a new session",
    )
    return found[pick]["path"] if pick is not None else None


def run_interactive(
    cwd: Path, args: argparse.Namespace, overrides: dict[str, Any]
) -> int:
    """根据命令行场景创建或恢复会话, 并启动交互式 UI.

    `freehand` 不带 `-p` 时会进入这个函数. 它可能创建当前目录的新会话,
    也可能根据 `-c` 或 `--resume` 找到已有会话; 如果用户指定 `--fork`,
    则在已有会话的副本上继续. 这里把一次命令行启动转换成 `ui.Interactive`
    所需的会话目录和临时配置, 最后由 `app.run()` 接管终端交互.
    """

    # 交互式 UI 需要从终端读取按键和输入. 脚本、管道或 CI 通常没有 TTY,
    # 继续启动 UI 会导致无法正常交互, 因此提示这类调用改用 `freehand -p`.
    if not sys.stdin.isatty():
        print(
            'The interactive session needs a terminal; use `freehand -p "<task>"` for scripts.',
            file=sys.stderr,
        )
        return 2

    # 只有确认当前进程拥有终端后才加载交互式模块, 避免非交互调用在无用的 UI
    # 初始化上浪费时间, 也让本函数的失败路径保持简单.
    from freehand import session, ui

    # 没有 `-c` 或 `--resume` 时, d 保持为 None, 表示用户要开始一个新会话.
    # `-c` 会让 pick_session 选择当前目录最近的会话; `--resume ID` 会按 ID
    # 前缀查找会话; 单独使用 `--resume` 时 args.resume 是空字符串, 转换为 None
    # 后会进入选择列表. 找不到可恢复的会话时, pick_session 也会返回 None.
    d = (
        pick_session(cwd, args.resume or None, args.cont)
        if (args.cont or args.resume is not None)
        else None
    )

    # 这里记录的是"实际找到并准备恢复的会话", 而不是用户是否写过 --resume.
    # 如果没有找到旧会话, 后面会按新建会话处理, 不能错误地套用恢复会话的规则.
    resumed = d is not None

    # `--fork` 只对已找到的旧会话有意义. 复制后继续工作可以保留原会话的
    # transcript 和状态不变, 适合用户想尝试另一条修改路径、又不想覆盖原对话的场景.
    if d is not None and getattr(
        args, "fork", False
    ):  # --fork: go on in a copy; the session picked stays as it was
        before = d.name
        d = session.fork(d)
        print(f"Forked {before} into {d.name}.", file=sys.stderr)

    if d is None:
        # 新目录或没有找到目标会话时, 先检查该目录是否已经做过信任选择.
        # `None` 表示从未选择过, 此时通过 ask_trust 让用户决定是否加载项目的
        # AGENTS.md 和 skills; 用户按 Esc 取消时返回 None, 命令应立即结束,
        # 避免在用户尚未作出选择时创建会话.
        if session.trust(cwd) is None and ask_trust(cwd) is None:
            return 0

        # interactive=True 让新会话按交互模式初始化; overrides 只作用于本次会话,
        # 例如命令行指定的模型或 provider, 不会在这里悄悄改写全局默认配置.
        d = session.create(cwd, interactive=True, overrides=overrides)

    # `first` 是 `freehand "首条消息"` 这种快捷写法提取出的消息; 使用 getattr
    # 是为了兼容直接构造 Namespace 或旧调用方没有 first 字段的情况. 对恢复的
    # 会话, overrides 仍会传入 UI, 后面再按会话兼容性细分处理.
    app = ui.Interactive(
        d, cwd, first=getattr(args, "first", None), overrides=overrides
    )

    if resumed:
        # 已有会话的 transcript 使用创建它时的 provider 格式. 恢复时如果允许
        # provider、api_base 或 api_key_env 改变, 旧 transcript 可能无法继续发送,
        # 所以这些绑定会话的连接参数必须忽略, 并明确告知用户.
        bound = [k for k in ("provider", "api_base", "api_key_env") if k in overrides]
        if bound:  # the transcript is in the session's provider format
            print(
                f"Ignored for a resumed session: {', '.join('--' + k.replace('_', '-') for k in bound)}.",
                file=sys.stderr,
            )

        # 模型和推理强度不会改变旧会话的 provider 格式, 可以作为本次恢复操作的
        # 临时配置使用. 直接更新 agent.cfg 而不写回 settings, 避免一次恢复命令
        # 意外改变以后新会话的默认值.
        for (
            key,
            value,
        ) in (
            overrides.items()
        ):  # model and effort apply to it, without becoming defaults
            if key not in bound:
                app.agent.cfg[key] = value

    # UI 负责读取输入、显示模型输出并保存会话状态; 返回值直接作为 CLI 的退出码,
    # 这样 Ctrl-C、正常退出或 UI 报错都能传回调用 shell.
    return app.run()


def cmd_sessions(args: argparse.Namespace) -> int:
    from freehand import session

    if args.action in ("rm", "export"):
        d = session.find(args.id) if args.id else None
        if d is None:
            print(
                f"No single session matches {args.id!r} (see `freehand sessions`).",
                file=sys.stderr,
            )
            return 1
        if args.action == "export":
            from freehand import export

            html = args.html or bool(
                args.output and args.output.lower().endswith((".html", ".htm"))
            )
            text = export.export_html(d) if html else session.export_markdown(d)
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                print(f"Exported to {args.output}")
            else:
                print(text)
            return 0
        if (
            not args.yes
            and input(
                f"Delete session {d.name} ({session.info(d).get('title') or 'untitled'})? [y/N] "
            ).lower()
            != "y"
        ):
            return 1
        import shutil
        from freehand.runtime import calltrace

        shutil.rmtree(d)
        shutil.rmtree(calltrace.trace_dir(d), ignore_errors=True)
        print(f"Deleted {d.name}")
        return 0
    rows = session.all_sessions()
    if not args.all:
        rows = [r for r in rows if r.get("cwd") == str(Path.cwd())]
    for r in rows[: args.limit]:
        m = r.get("meta") or {}
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["updated"]))
        where = f"  {r.get('cwd')}" if args.all else ""
        print(
            f"{r['id']}  {when}  {m.get('model_calls', 0):>4} calls  {m.get('input_tokens', 0) / 1e6:>6.2f}M in  "
            f"{(r.get('title') or '(untitled)')[:60]}{where}"
        )
    if not rows:
        print("No sessions here yet." if not args.all else "No sessions yet.")
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    """What every model call of a session was sent and got back, from its log/trace (see runtime/calltrace.py)."""
    import json
    from freehand import session
    from freehand.runtime import calltrace

    if args.id:
        d = session.find(args.id)
    else:
        here = session.for_cwd(Path.cwd(), interactive_only=False)
        d = Path(here[0]["path"]) if here else None
    if d is None:
        print(
            (
                f"No single session matches {args.id!r} (see `freehand sessions`)."
                if args.id
                else "No session here yet (pass a session ID)."
            ),
            file=sys.stderr,
        )
        return 1
    r = calltrace.Reader(calltrace.trace_dir(d))
    if not r.requests:
        print(
            f"{d.name} has no call trace: sessions record one from this version of Freehand on.",
            file=sys.stderr,
        )
        return 1
    if args.request is not None:
        if args.request not in r.requests:
            print(
                f"No request {args.request}; this session has 1 to {max(r.requests)}.",
                file=sys.stderr,
            )
            return 1
        text = json.dumps(r.body(args.request), indent=1, ensure_ascii=False) + "\n"
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
            print(
                f"Request {args.request} written to {args.output}"
                + (
                    ""
                    if r.check(args.request)
                    else " (it does NOT match the recorded hash)"
                )
            )
        else:
            sys.stdout.write(text)
        return 0
    if args.verify:
        bad = [n for n in r.requests if not r.check(n)]
        print(
            f"{len(r.requests) - len(bad)} of {len(r.requests)} requests rebuild exactly as sent"
            + (f"; these do not: {', '.join(map(str, bad))}" if bad else "")
        )
        return 1 if bad else 0
    edits: dict[int, list[dict]] = {}
    for ev in r.edits:
        edits.setdefault(ev["turn"], []).append(ev)
    size = sum(f.stat().st_size for f in calltrace.trace_dir(d).iterdir()) / 1e6
    failed = sum(1 for rs in r.responses.values() for x in rs if not x.get("ok"))
    print(
        f"{d.name} · {len(r.requests)} requests ({failed} failed) · {sum(map(len, edits.values()))} context edits · "
        f"trace {size:.1f} MB"
    )
    print(f"{'#':>4}  {'turn':>4}  {'items':>5}  {'new':>4}  outcome")
    for n, rec in r.requests.items():
        for ev in edits.pop(
            rec["turn"] - 1, []
        ):  # an edit recorded in turn t is first sent with turn t + 1
            print(
                f"      edit ({ev['when']}): {len(ev['removed'])} items removed, {len(ev['added'])} written, "
                f"{len(ev['after'])} in the transcript after it"
            )
        outs = r.responses.get(n) or [{}]
        o = outs[-1]
        u = o.get("usage") or {}
        what = (
            f"ok · {u.get('input_tokens', 0):,} in, {u.get('output_tokens', 0):,} out"
            if o.get("ok")
            else (
                f"failed: {o.get('status') or o.get('error_type') or 'no answer'}"
                if o
                else "no outcome (cut short)"
            )
        )
        print(
            f"{n:>4}  {rec['turn']:>4}  {rec['items']:>5}  {len(rec['add']):>4}  {what}"
        )
    print(
        "freehand trace ID --request N prints a request exactly as sent; --verify checks them all."
    )
    return 0


def cmd_skills(args: argparse.Namespace) -> int:
    """The skills a session started here would be told about, and where they are looked for."""
    from freehand import session

    cwd = Path.cwd()
    trusted = session.trust(cwd) is True
    found = session.skills(cwd, project=trusted)
    for s in found:
        print(f"{s['name']}  {s['description'][:100]}\n    {s['path']}")
    if not found:
        print(
            "No skills. A skill is a directory with a SKILL.md that opens with `name:` and `description:`, in:"
        )
        for d in session.skill_dirs(cwd, project=trusted):
            print(f"  {d}")
    if not trusted:
        print("This folder is not trusted, so its own skills are left out.")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    """The person's MCP servers: list, add, remove; and what the model runs from bash: tools, call."""
    import re

    from freehand import mcp, session

    settings = session.read_settings()
    raw = (
        settings.get("mcp_servers")
        if isinstance(settings.get("mcp_servers"), dict)
        else {}
    )
    known = mcp.servers(settings)
    action = args.action or "list"
    if action == "list":
        for name, spec in known.items():
            tag = " (persistent)" if spec.get("persistent") else ""
            print(f"{name}  {mcp.describe(spec)}{tag}")
        if not known:
            print(
                "No MCP servers. Add one with `freehand mcp add NAME -- COMMAND [ARGS...]` or "
                "`freehand mcp add NAME --url URL`."
            )
        return 0
    if action == "add":
        pairs = {}
        for kind, items in (("env", args.env), ("headers", args.header)):
            bad = [i for i in items if "=" not in i]
            if bad:
                print(f"{bad[0]!r} is not NAME=VALUE.", file=sys.stderr)
                return 2
            pairs[kind] = dict(i.split("=", 1) for i in items)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.server):
            print(
                "A server's name is letters, digits, `_`, `.` and `-`.", file=sys.stderr
            )
            return 2
        if bool(args.url) == bool(args.argv):
            print(
                "Give either --url URL or, after `--`, the command that starts the server.",
                file=sys.stderr,
            )
            return 2
        spec = (
            {
                "url": args.url,
                **({"headers": pairs["headers"]} if pairs["headers"] else {}),
            }
            if args.url
            else {
                "command": args.argv[0],
                "args": args.argv[1:],
                **({"env": pairs["env"]} if pairs["env"] else {}),
                **({"persistent": True} if getattr(args, "persistent", False) else {}),
            }
        )
        session.save_setting("mcp_servers", {**raw, args.server: spec})
        print(
            f"Added {args.server}: {mcp.describe(spec)}\nNew sessions are told about it; "
            f"`freehand mcp tools {args.server}` checks that it answers."
        )
        return 0
    if action == "remove":
        if args.server not in raw:
            print(f"No MCP server is called {args.server!r}.", file=sys.stderr)
            return 1
        session.save_setting(
            "mcp_servers", {k: v for k, v in raw.items() if k != args.server}
        )
        print(f"Removed {args.server}.")
        return 0
    spec = known.get(args.server)
    if spec is None:
        print(
            f"No MCP server is called {args.server!r}"
            + (
                f"; there are: {', '.join(known)}."
                if known
                else "; none is set up (`freehand mcp add`)."
            ),
            file=sys.stderr,
        )
        return 2
    if action == "_daemon":
        return mcp.serve_daemon(args.server, spec)
    try:
        if action == "call":
            text = sys.stdin.read() if args.arguments == "-" else args.arguments
            try:
                arguments = json.loads(text or "{}")
            except ValueError as exc:
                print(f"The arguments are not valid JSON ({exc}).", file=sys.stderr)
                return 2
            if not isinstance(arguments, dict):
                print(
                    'The arguments must be a JSON object, e.g. \'{"path": "README.md"}\'.',
                    file=sys.stderr,
                )
                return 2
        with mcp.open_client(args.server, spec, timeout=args.timeout) as client:
            if action == "call":
                result = client.call(args.tool, arguments)
                print(mcp.result_text(result))
                return 1 if result.get("isError") else 0
            tools = client.tools()
            if args.json:
                print(json.dumps(tools, ensure_ascii=False, indent=1))
            elif args.tool:
                tool = next((t for t in tools if t["name"] == args.tool), None)
                if tool is None:
                    print(
                        f"{args.server} has no tool {args.tool!r}; it has: {', '.join(t['name'] for t in tools)}.",
                        file=sys.stderr,
                    )
                    return 1
                print(
                    f"{tool['name']}\n{str(tool.get('description') or '').strip()}\n\nInput schema:\n"
                    + json.dumps(
                        tool.get("inputSchema") or {}, ensure_ascii=False, indent=1
                    )
                )
            else:
                for t in tools:
                    first = (
                        str(t.get("description") or "").strip().splitlines() or [""]
                    )[0]
                    print(f"{t['name']}  {first[:160]}")
                if not tools:
                    print(f"{args.server} offers no tools.")
    except mcp.McpError as exc:
        print(f"{args.server}: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    """The interface in a browser window (or, with --json, for the desktop app that starts this)."""
    from freehand import daemon, server

    if args.daemon:
        return daemon.serve(Path.cwd())
    if args.background:
        try:
            print(json.dumps(daemon.ensure(Path.cwd())), flush=True)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0
    try:
        httpd, hub = server.make_server(Path.cwd(), args.port)
    except OSError as exc:
        print(f"Could not listen on 127.0.0.1:{args.port} ({exc}).", file=sys.stderr)
        return 1
    url = server.address(httpd, hub)
    if args.json:  # one line for the program that started us
        print(json.dumps({"url": url, "version": __version__}), flush=True)
    else:
        print(
            f"Freehand {__version__} is at {url}\n"
            "It answers this machine only, and only someone with this address. Ctrl-C stops it.",
            flush=True,
        )
        if not args.no_open:
            import webbrowser

            webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for c in list(
            hub.controllers.values()
        ):  # stop what is running so every transcript is left closed
            c.interrupt()
        for c in list(hub.controllers.values()):
            if c.worker:
                c.worker.join(15)
        httpd.server_close()
    return 0


def _dir_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024  # type: ignore[assignment]
    return f"{n} B"


def cmd_doctor(args: argparse.Namespace) -> int:
    """Offline environment and security self-check: zero API calls, zero cost."""
    import os as _os
    import stat

    from freehand import session

    ok = True

    def row(passed: bool | None, label: str, detail: str) -> None:
        nonlocal ok
        if passed is False:
            ok = False
        mark = "✓" if passed is True else "!" if passed is None else "✗"
        print(f"  {mark} {label:<16} {detail}")

    print(
        f"Freehand {__version__} doctor ({sys.platform}, Python {sys.version.split()[0]})"
    )
    # 1. Git (needed for /undo snapshots and @file indexing)
    git_bin = shutil.which("git")
    if git_bin:
        ver = subprocess.run(
            [git_bin, "--version"], capture_output=True, text=True, timeout=5
        ).stdout.strip()
        row(True, "git", ver)
    else:
        row(None, "git", "not found (/undo snapshots disabled)")
    # 2. Shell
    shell_bin = shutil.which("bash") or shutil.which("sh")
    row(bool(shell_bin), "shell", shell_bin or "neither bash nor sh found on PATH")
    # 3. Credentials & private file permissions
    cfg = session.new_config(Path.cwd(), interactive=True)
    prob = session.credentials_problem(cfg)
    row(
        prob is None,
        "credentials",
        (
            "configured"
            if prob is None
            else "not configured — run `freehand login` or set an API key"
        ),
    )
    home = auth.home()
    for fname in ("auth.json", "web.json"):
        fp = home / fname
        if fp.exists():
            mode = stat.S_IMODE(fp.stat().st_mode)
            safe = (mode & 0o077) == 0
            row(
                safe,
                fname,
                f"mode {oct(mode)}"
                + ("" if safe else f" (too open; run `chmod 600 {fp}`)"),
            )
    # 4. Proxy & tools
    proxies = [
        f"{k}={_os.environ[k]}"
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY")
        if _os.environ.get(k)
    ]
    row(True, "proxy", ", ".join(proxies) if proxies else "none")
    editor = _os.environ.get("VISUAL") or _os.environ.get("EDITOR") or "unset"
    clip = (
        "osascript"
        if sys.platform == "darwin"
        else shutil.which("wl-paste") or shutil.which("xclip") or "none"
    )
    row(
        True,
        "tools",
        f"editor={editor}, clipboard={clip}, node={'yes' if shutil.which('node') else 'no'}",
    )
    # 5. Disk usage under ~/.freehand
    sizes = {
        name: _dir_bytes(home / name)
        for name in ("sessions", "trace", "snapshots", "trash", "web.log")
    }
    total = sum(sizes.values())
    parts = ", ".join(f"{k} {_fmt_bytes(v)}" for k, v in sizes.items() if v)
    detail = f"{_fmt_bytes(total)} ({parts})" if parts else "0 B (empty)"
    row(
        None if total > 1_000_000_000 else True,
        "disk",
        detail + (" — run `freehand gc`" if total > 1e9 else ""),
    )
    return 0 if ok else 1


def cmd_gc(args: argparse.Namespace) -> int:
    """Reclaim disk space under ~/.freehand (old trash, orphan traces, stale snapshots, rotated logs, old outputs)."""
    from freehand import session

    home = auth.home()
    cutoff = time.time() - max(0.0, float(args.days)) * 86400.0
    dry = bool(args.dry_run)
    freed = 0
    actions: list[str] = []

    def remove(path: Path, label: str) -> None:
        nonlocal freed
        size = _dir_bytes(path)
        freed += size
        actions.append(
            f"  {'would remove' if dry else 'removed'} {label} ({_fmt_bytes(size)})"
        )
        if not dry:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)

    # 1. Trash entries older than --days
    trash = home / "trash"
    if trash.is_dir():
        for entry in sorted(trash.iterdir()):
            try:
                if entry.stat().st_mtime < cutoff:
                    remove(entry, f"trash/{entry.name}")
            except OSError:
                pass
    # 2. Orphaned traces (session deleted)
    sess_dir = session.sessions_dir()
    known_ids = (
        {d.name for d in sess_dir.iterdir() if d.is_dir()}
        if sess_dir.is_dir()
        else set()
    )
    trace_root = home / "trace"
    if trace_root.is_dir():
        for entry in sorted(trace_root.iterdir()):
            if entry.is_dir() and entry.name not in known_ids:
                remove(entry, f"trace/{entry.name} (orphaned)")
    # 3. Large tool outputs in sessions older than --days
    if sess_dir.is_dir():
        for entry in sorted(sess_dir.iterdir()):
            out_dir = entry / "log" / "outputs"
            if not out_dir.is_dir():
                continue
            try:
                mtime = (
                    (entry / ".state" / "meta.json").stat().st_mtime
                    if (entry / ".state" / "meta.json").exists()
                    else entry.stat().st_mtime
                )
            except OSError:
                continue
            if mtime < cutoff and any(out_dir.iterdir()):
                remove(out_dir, f"sessions/{entry.name}/log/outputs")
    # 4. Stale snapshot repos (workdir gone) + git gc --auto on active ones
    snaps = home / "snapshots"
    if snaps.is_dir():
        for repo in sorted(snaps.iterdir()):
            if not repo.is_dir():
                continue
            wf = repo / "workdir"
            if wf.is_file():
                target = Path(wf.read_text(encoding="utf-8", errors="replace").strip())
                if not target.exists():
                    remove(repo, f"snapshots/{repo.name} (missing workdir)")
                    continue
            if not dry and shutil.which("git") and (repo / "HEAD").exists():
                subprocess.run(
                    ["git", f"--git-dir={repo}", "gc", "--auto", "--quiet"],
                    capture_output=True,
                    timeout=60,
                )
    # 5. Rotated web.log.*
    for old_log in sorted(home.glob("web.log.*")):
        remove(old_log, old_log.name)

    if actions:
        print("\n".join(actions))
        print(f"{'Would free' if dry else 'Freed'} {_fmt_bytes(freed)}.")
    else:
        print(f"Nothing to clean (threshold: {args.days:g} days).")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    from freehand import stats

    by = stats.collect(args.days)
    print(
        f"Token use in the last {args.days:g} days (Freehand sessions; Codex and Claude Code from their local logs)"
    )
    for line in stats.report(by, args.by_model):
        print(line)
    if not by:
        print("Nothing recorded in this period.")
    return 0


def update_command(prefix: Path, package_file: Path) -> list[str] | None:
    """How to upgrade this installation, judged by what installed it; None for a source checkout."""
    if "site-packages" not in package_file.resolve().parts:
        return None
    if (prefix / "uv-receipt.toml").exists():
        return ["uv", "tool", "upgrade", DIST]
    if (prefix / "pipx_metadata.json").exists():
        return ["pipx", "upgrade", DIST]
    # pip keeps an installation from a Git URL whose version has not changed, which is most new commits
    return [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--upgrade",
        "--force-reinstall",
        SOURCE,
    ]


def cmd_update(args: argparse.Namespace) -> int:
    import freehand

    cmd = update_command(Path(sys.prefix), Path(freehand.__file__))
    if cmd is None:
        print(
            f"Freehand {__version__} runs from a source checkout at {Path(freehand.__file__).resolve().parents[2]}; "
            "update it with git pull."
        )
        return 0
    if not shutil.which(cmd[0]) and not Path(cmd[0]).is_absolute():
        print(
            f"Freehand was installed with {cmd[0]}, which is not on PATH. Run: {' '.join(cmd)}",
            file=sys.stderr,
        )
        return 1
    print(f"Freehand {__version__}: {' '.join(cmd)}")
    return subprocess.call(cmd)


def main(argv: list[str] | None = None) -> int:
    # main 同时服务于真实命令行入口和测试/其他 Python 代码的直接调用, 因此允许调用方显式传入 argv.
    # 直接执行 `freehand` 时 argv=None, 必须从 sys.argv 中去掉程序路径; 传入列表时则复制一份以避免修改调用方数据.
    raw = sys.argv[1:] if argv is None else list(argv)
    # 场景一: 直接执行 `freehand -p "修复测试"` 时, argv=None, sys.argv 可能是
    # ["/usr/local/bin/freehand", "-p", "修复测试"], 因此 raw 是 ["-p", "修复测试"].
    # 场景二: 测试或其他代码调用 main(["--version"]) 时, argv 是 ["--version"]; 此时
    # sys.argv 仍是启动 Python 程序时的完整参数列表, 但 raw 使用调用方传入的 ["--version"].

    # Windows 尚未提供 Freehand 所需的 POSIX bash, 因此在真正执行命令前提前给出 WSL2 指引.
    # help/version 仍允许通过, 方便用户查看用法或版本, 而不会因为平台限制挡住这两个只读操作.
    if sys.platform == "win32" and not any(
        a in ("-h", "--help", "--version") for a in raw
    ):
        print(
            "Freehand does not run natively on Windows yet (it requires POSIX bash).\n"
            "Run Freehand inside WSL2 instead:\n"
            "  1. PowerShell: wsl --install\n"
            "  2. Inside WSL2: "
            "curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh",
            file=sys.stderr,
        )
        return 2

    """
    freehand
    freehand --version
    freehand -p/--print TASK [--json]
    freehand -c/--continue
    freehand --resume [SESSION]
    freehand --fork/--fork-session
    freehand --model MODEL
    freehand --effort {low,medium,high,xhigh,max}
    freehand --provider {openai-responses,anthropic,openai-chat}
    freehand --api-base API_BASE
    freehand --api-key-env API_KEY_ENV
    freehand login [service] [--key-env NAME] [--default] [--new-account] [--port PORT] [--no-browser]
    freehand logout [service] [--key-env NAME]
    freehand status
    freehand models [--provider PROVIDER] [--sync] [--catalog-url URL]
    freehand sessions [action] [id] [--all] [--limit LIMIT] [-o/--output FILE] [--html] [-y/--yes]
    freehand trace [id] [--request NUMBER] [--verify] [-o/--output FILE]
    freehand skills
    freehand mcp
    freehand mcp list
    freehand mcp add NAME [--url URL] [--header NAME=VALUE] [--env NAME=VALUE] [--persistent] -- COMMAND [ARGS...]
    freehand mcp remove NAME
    freehand mcp _daemon NAME
    freehand mcp tools NAME [TOOL] [--json] [--timeout SECONDS]
    freehand mcp call NAME TOOL [ARGUMENTS] [--timeout SECONDS]
    freehand web [--port PORT] [--no-open] [--background] [--daemon] [--json]
    freehand stats [--days DAYS] [--by-model]
    freehand doctor
    freehand gc [--days DAYS] [--dry-run]
    freehand update
    freehand check [service] [--provider PROVIDER] [--api-base URL] [--api-key-env NAME]
                   [--model MODEL] [--effort {low,medium,high}]
    """
    # 这段字符串集中记录支持的命令形态, 便于维护者在构建 argparse 配置时对照完整的 CLI 设计.
    # 它是函数体中的普通字符串表达式, 不会显示给用户, 也不会参与参数解析; 真正的帮助文本由 argparse 生成.

    # freehand
    parser = argparse.ArgumentParser(
        prog="freehand",
        description="An agent harness that leaves the decisions to the model. "
        "Run without a command for an interactive session in the current directory.",
    )
    # 先创建一个顶层 parser, 接收全局选项和后续的子命令; 所有子 parser 最终都会共享这套入口.
    # 不带子命令时 parser 仍能成功解析, 后面的分支会把它解释为当前目录的交互式会话.
    # `prog` 指定命令行程序的显示名称; 例如执行 `freehand --help` 时, 帮助信息会以 `usage: freehand ...` 开头.
    # freehand 本身也可以不带任何子命令, 用于启动当前目录的交互式会话.

    # 版本参数使用 argparse 的内置 version action, 因此不进入后续业务分发, 打印后直接以成功状态退出.
    # 这种设计适合脚本通过 `freehand --version` 检测安装版本, 也避免无意义地初始化会话或读取配置.
    # freehand --version
    parser.add_argument(
        "--version", action="version", version=f"freehand {__version__}"
    )
    # `action="version"` 表示传入 `--version` 时打印版本并立即退出; `version` 指定要打印的文本,
    # 这里的 f-string 会将 `__version__` 插入其中, 例如输出 `freehand 0.1.0`.

    # 全局选项必须在子命令之前注册, 因为它们既适用于交互式会话, 也适用于 `-p/--print` 的无交互运行.
    # 例如 `--model` 和 `--provider` 会影响后面创建的会话, 而 `--json` 控制脚本化输出格式.
    # freehand -p/--print TASK [--json]
    parser.add_argument(
        "-p",
        "--print",
        dest="task",
        metavar="TASK",
        help="run TASK without the interactive UI; "
        "activity goes to stderr, the final summary to stdout. `-p -` reads TASK from standard input",
    )
    # `dest="task"` 将 `-p/--print` 的值保存到 `args.task`, 供后续执行无交互任务时读取.
    # `metavar="TASK"` 只设置帮助信息中的值占位符, 例如显示 `-p TASK`, 不改变 `args.task`.
    # -p/--print 需要一个任务值:
    # freehand -p "修复测试"
    # 也可以使用: freehand -p -
    # 此时任务内容从标准输入读取.

    parser.add_argument(
        "--json",
        action="store_true",
        help="with -p: print one JSON event per line on stdout "
        "(text, tool_start, tool_end, context_edit, ..., then result)",
    )
    # `store_true` 是布尔开关; 指定 `--json` 时 args.json 为 True, 否则为 False.

    # freehand -c/--continue
    parser.add_argument(
        "-c",
        "--continue",
        dest="cont",
        action="store_true",
        help="continue the most recent session in this directory (with -p: TASK is its next message)",
    )
    # `dest="cont"` 指定解析结果的属性名; 使用 `-c/--continue` 后通过 `args.cont` 判断是否继续会话.
    # `store_true` 让 `-c/--continue` 成为布尔开关; 未指定时为 False, 指定时 args.cont 为 True.

    # freehand --resume [SESSION]
    parser.add_argument(
        "--resume",
        nargs="?",
        const="",
        metavar="SESSION",
        help="resume a session by ID (prefix), or pick one from this directory",
    )
    # `nargs="?"` 表示 `--resume` 后面的 SESSION 可有可无; 省略时使用 `const=""`, 最多接收一个值.
    # `const=""` 表示只写 `--resume` 而不提供 SESSION 时, 使用空字符串作为参数值.
    # 与 `default` 的区别: `default` 处理整个选项缺失, `const` 处理选项出现但省略其值.
    # `metavar="SESSION"` 将 `--resume` 的可选值显示为 `SESSION`, 例如帮助中显示 `--resume [SESSION]`.
    # --resume 是可选参数值, 可以单独使用, 也可以带会话 ID:
    # freehand --resume
    # freehand --resume SESSION_ID

    # freehand --fork/--fork-session
    parser.add_argument(
        "--fork",
        "--fork-session",
        dest="fork",
        action="store_true",
        help="with --resume or -c: go on in a copy of the session, leaving it as it was",
    )
    # `dest="fork"` 将 `--fork/--fork-session` 的布尔结果保存到 `args.fork`, 供后续判断是否复制会话.
    # `store_true` 让 `--fork/--fork-session` 成为布尔开关; 指定后 args.fork 为 True, 表示复制会话再继续.

    # freehand --model MODEL
    parser.add_argument("--model", dest="session_model", help="model for this session")
    # `dest="session_model"` 将 `--model` 的值保存到 `args.session_model`, 作为本次会话的模型名.

    # freehand --effort {low,medium,high,xhigh,max}
    parser.add_argument(
        "--effort",
        dest="session_effort",
        choices=["low", "medium", "high", "xhigh", "max"],
        help="reasoning effort for this session",
    )
    # `dest="session_effort"` 将 `--effort` 的值保存到 `args.session_effort`, 作为本次会话的推理强度.

    # freehand --provider {openai-responses,anthropic,openai-chat}
    parser.add_argument(
        "--provider",
        choices=["openai-responses", "anthropic", "openai-chat"],
        help="the model API: OpenAI Responses (default; ChatGPT sign-in or OPENAI_API_KEY), Anthropic "
        "(ANTHROPIC_API_KEY) or any OpenAI-compatible Chat Completions service (needs --api-base)",
    )

    # freehand --api-base API_BASE
    parser.add_argument(
        "--api-base",
        help="API base URL, e.g. https://openrouter.ai/api/v1 for --provider openai-chat",
    )

    # freehand --api-key-env API_KEY_ENV
    parser.add_argument(
        "--api-key-env", help="environment variable that holds the API key"
    )

    # 子命令把一个入口拆成 login、models、mcp 等相互独立的参数空间, 避免所有选项混在同一层.
    # dest="command" 让后续逻辑知道用户选择了哪条路径; 没有子命令时它保持 None, 表示进入会话模式.
    sub = parser.add_subparsers(dest="command")
    # `dest="command"` 将子命令名保存到 `args.command`, 例如执行 `freehand login` 时值为 `"login"`.

    # 每个 sub.add_parser 都只负责声明语法和默认值, 真正执行哪个函数由末尾的 set_defaults(func=...) 决定.
    # 这样解析逻辑与业务逻辑分离, 新增子命令时可以只扩展对应的 parser 和 handler.
    # freehand login [service] [--key-env NAME] [--default] [--new-account] [--port PORT] [--no-browser]
    p = sub.add_parser(
        "login",
        help="Continue with ChatGPT (your ChatGPT plan), or save an API key: "
        "`login openai`, `login anthropic`",
    )

    p.add_argument(
        "service",
        nargs="?",
        default="chatgpt",
        choices=["chatgpt", *KEY_SERVICES],
        help="chatgpt (the default) signs in through the browser; openai and anthropic ask for an API key",
    )
    # `nargs="?"` 表示登录服务参数可省略或只接收一个值; 省略时使用默认服务 `chatgpt`.
    # `default="chatgpt"` 表示 `login` 未指定 service 时, args.service 默认为 `"chatgpt"`.
    # login service 中的 service 都是可选的. 省略时默认为 chatgpt.

    p.add_argument(
        "--key-env",
        metavar="NAME",
        help="save a key under this variable's name instead, for a gateway "
        'or another service that config.json names with "api_key_env"',
    )
    # `metavar="NAME"` 将 `--key-env` 的值显示为 `NAME`, 表示这里应填写环境变量名称.

    p.add_argument(
        "--default", action="store_true", help="make this the provider of new sessions"
    )
    # `store_true` 让 `--default` 成为布尔开关; 指定后 args.default 为 True, 将当前服务设为默认服务.

    p.add_argument(
        "--new-account", action="store_true", help="register another ChatGPT account"
    )
    # `store_true` 让 `--new-account` 成为布尔开关; 指定后 args.new_account 为 True, 注册另一个账户.

    p.add_argument(
        "--port",
        type=int,
        default=auth.DEFAULT_PORT,
        help="local callback port (default 1455)",
    )
    # `default=auth.DEFAULT_PORT` 表示 `login` 未指定 `--port` 时, 使用认证模块定义的回调端口.

    p.add_argument(
        "--no-browser",
        action="store_true",
        help="print the sign-in link instead of opening a browser",
    )
    # `store_true` 让 `--no-browser` 成为布尔开关; 指定后 args.no_browser 为 True, 不自动打开浏览器.

    p.set_defaults(func=cmd_login)
    # `set_defaults(func=cmd_login)` 为 `login` 子命令绑定处理函数; 解析后 `main` 会调用 `cmd_login(args)`.

    # freehand logout [service] [--key-env NAME]
    p = sub.add_parser(
        "logout",
        help="revoke and remove the ChatGPT sign-in, or remove a saved API key",
    )

    p.add_argument(
        "service", nargs="?", default="chatgpt", choices=["chatgpt", *KEY_SERVICES]
    )
    # `nargs="?"` 表示退出登录的服务参数可省略或只接收一个值; 省略时默认处理 `chatgpt`.
    # `default="chatgpt"` 表示 `logout` 未指定 service 时, args.service 默认为 `"chatgpt"`.
    # logout service 中的 service 都是可选的. 省略时默认为 chatgpt.

    p.add_argument(
        "--key-env",
        metavar="NAME",
        help="remove the key saved under this variable's name",
    )
    # `metavar="NAME"` 将 `logout --key-env` 的值显示为 `NAME`, 表示要移除的环境变量名称.

    p.set_defaults(func=cmd_logout)
    # `set_defaults(func=cmd_logout)` 为 `logout` 子命令绑定处理函数; 解析后通过 `args.func(args)` 执行退出逻辑.

    # freehand status
    sub.add_parser(
        "status", help="show the sign-in and which API keys are there"
    ).set_defaults(func=cmd_status)
    # `set_defaults(func=cmd_status)` 为 `status` 子命令绑定处理函数, 负责显示登录状态和 API 密钥状态.

    # freehand models [--provider PROVIDER] [--sync] [--catalog-url URL]
    p = sub.add_parser(
        "models", help="list the models you can use, or sync pricing/context windows"
    )

    p.add_argument(
        "--provider",
        choices=["openai-responses", "anthropic", "openai-chat"],
        help="default: the provider of new sessions",
    )

    p.add_argument(
        "--sync",
        action="store_true",
        help="refresh models.json context windows and pricing from the model catalog (models.dev)",
    )
    # `store_true` 让 `--sync` 成为布尔开关; 指定后 args.sync 为 True, 执行模型目录同步.

    p.add_argument("--catalog-url", help="override the catalog JSON URL for --sync")

    p.set_defaults(func=cmd_models)
    # `set_defaults(func=cmd_models)` 为 `models` 子命令绑定处理函数, 负责列出或同步模型信息.

    # freehand sessions [action] [id] [--all] [--limit LIMIT] [-o/--output FILE] [--html] [-y/--yes]
    p = sub.add_parser("sessions", help="list, export or delete sessions")

    p.add_argument(
        "action", nargs="?", choices=["list", "export", "rm"], default="list"
    )
    # `nargs="?"` 表示 sessions 的操作参数可省略或只接收一个值; 省略时默认执行 `list`.
    # `default="list"` 表示 `sessions` 未指定 action 时, args.action 默认为 `"list"`.
    # sessions action id 中的两个位置参数都是可选的:
    # - action 可选值为 list、export、rm, 默认为 list
    # - id 是会话 ID 或其前缀

    p.add_argument("id", nargs="?", help="session ID (a unique prefix is enough)")
    # `nargs="?"` 表示会话 ID 可省略或只接收一个值; 省略时命令使用当前目录中的默认会话范围.

    p.add_argument(
        "--all", action="store_true", help="list sessions from every directory"
    )
    # `store_true` 让 `--all` 成为布尔开关; 指定后 args.all 为 True, 列出所有目录中的会话.

    p.add_argument("--limit", type=int, default=30)
    # `default=30` 表示 `sessions` 未指定 `--limit` 时, 最多显示 30 条会话.

    p.add_argument(
        "-o",
        "--output",
        help="export: write to this file instead of stdout (.html for a web page)",
    )

    p.add_argument(
        "--html",
        action="store_true",
        help="export: a self-contained web page instead of Markdown",
    )
    # `store_true` 让 `--html` 成为布尔开关; 指定后 args.html 为 True, 导出自包含 HTML 页面.

    p.add_argument("-y", "--yes", action="store_true", help="rm: do not ask")
    # `store_true` 让 `-y/--yes` 成为布尔开关; 指定后 args.yes 为 True, 删除会话时跳过确认.

    p.set_defaults(func=cmd_sessions)
    # `set_defaults(func=cmd_sessions)` 为 `sessions` 子命令绑定处理函数, 负责列出、导出或删除会话.

    # freehand trace [id] [--request NUMBER] [--verify] [-o/--output FILE]
    p = sub.add_parser(
        "trace", help="what each model call of a session was sent and got back"
    )

    p.add_argument(
        "id",
        nargs="?",
        help="session ID (a unique prefix; default: the latest session here)",
    )
    # `nargs="?"` 表示 trace 的会话 ID 可省略或只接收一个值; 省略时使用当前目录的最新会话.
    # trace id 中的 id 是可选的. 省略时使用当前目录中的最新会话.

    p.add_argument(
        "--request", type=int, help="print request N exactly as it was sent (JSON)"
    )

    p.add_argument(
        "--verify",
        action="store_true",
        help="rebuild every request and check it against its hash",
    )
    # `store_true` 让 `--verify` 成为布尔开关; 指定后 args.verify 为 True, 校验所有请求的哈希值.

    p.add_argument(
        "-o", "--output", help="--request: write to this file instead of stdout"
    )

    p.set_defaults(func=cmd_trace)
    # `set_defaults(func=cmd_trace)` 为 `trace` 子命令绑定处理函数, 负责查看或校验模型调用记录.

    # freehand skills
    sub.add_parser(
        "skills", help="list the skills a session here is told about"
    ).set_defaults(func=cmd_skills)
    # `set_defaults(func=cmd_skills)` 为 `skills` 子命令绑定处理函数, 负责列出当前目录可用的技能.

    # freehand mcp
    p = sub.add_parser(
        "mcp",
        help="MCP servers: list, add, remove; `tools` and `call` reach one from a command",
    )

    p.set_defaults(func=cmd_mcp)
    # `set_defaults(func=cmd_mcp)` 为 `mcp` 子命令绑定处理函数, 负责列出、添加、调用或移除 MCP 服务.

    m = p.add_subparsers(dest="action")
    # `dest="action"` 将 MCP 子命令名保存到 `args.action`, 例如 `freehand mcp tools` 的值为 `"tools"`.

    # freehand mcp list
    m.add_parser("list", help="the servers in config.json")

    # freehand mcp add NAME [--url URL] [--header NAME=VALUE] [--env NAME=VALUE] [--persistent] -- COMMAND [ARGS...]
    a = m.add_parser(
        "add",
        help="add a server: `add NAME -- COMMAND [ARGS...]` or `add NAME --url URL`",
    )

    a.add_argument("server", metavar="NAME")
    # `metavar="NAME"` 只改变帮助信息中位置参数的占位符, 表示这里应填写 MCP 服务器名称.

    a.add_argument("--url", help="a server reached over HTTP")

    a.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a header for --url; ${VAR} is taken from the environment at each call",
    )
    # `append` 每遇到一个 `--header` 就追加一个值, 多个参数会组成列表, 而不是互相覆盖.
    # `default=[]` 表示没有传入 `--header` 时, args.header 使用空列表.
    # `metavar="NAME=VALUE"` 提示 `--header` 的格式, 例如 `Authorization=Bearer token`.

    a.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a variable for the server's process; ${VAR} is taken from the environment at each call",
    )
    # `append` 每遇到一个 `--env` 就追加一个值; 例如两次传参会得到 ["A=1", "B=2"].
    # `default=[]` 表示没有传入 `--env` 时, args.env 使用空列表.
    # `metavar="NAME=VALUE"` 提示 `--env` 的格式, 例如 `DEBUG=1`.

    a.add_argument(
        "--persistent",
        action="store_true",
        help="keep a stdio server running in the background across calls (idle timeout 5 min)",
    )
    # `store_true` 让 `--persistent` 成为布尔开关; 指定后 args.persistent 为 True, 保持服务进程运行.

    a.add_argument(
        "argv",
        nargs="*",
        metavar="COMMAND",
        help="after `--`: the command that starts the server",
    )
    # `nargs="*"` 表示启动命令参数可以有零个或多个, 解析结果 `args.argv` 始终是列表.
    # `metavar="COMMAND"` 将服务器启动命令显示为 `COMMAND`, 例如帮助中提示 `COMMAND [COMMAND ...]`.
    # mcp add 中的 argv 可以有零个或多个值, 但命令需要放在 -- 后面, 例如:
    # freehand mcp add demo -- python server.py --port 8000
    # 这里的 argv 实际上是: ["python", "server.py", "--port", "8000"]

    # freehand mcp remove NAME
    m.add_parser("remove", help="remove a server").add_argument(
        "server", metavar="NAME"
    )
    # `metavar="NAME"` 只改变 `mcp remove` 帮助信息中位置参数的占位符, 表示要移除的服务器名称.

    # freehand mcp _daemon NAME
    d_mcp = m.add_parser("_daemon", help=argparse.SUPPRESS)
    # `help=argparse.SUPPRESS` 会从 `freehand mcp --help` 中隐藏 `_daemon` 子命令, 但仍允许程序内部使用它.
    # freehand mcp _daemon server 是内部隐藏命令, 主要由程序启动后台 MCP 服务使用, 通常不会出现在帮助信息中.

    d_mcp.add_argument("server", metavar="NAME")
    # `metavar="NAME"` 将隐藏的 `mcp _daemon` 位置参数显示为服务器名称占位符.

    # freehand mcp tools NAME [TOOL] [--json] [--timeout SECONDS]
    t = m.add_parser(
        "tools",
        help="a server's tools; with a tool's name, its description and input schema",
    )

    t.add_argument("server", metavar="NAME")
    # `metavar="NAME"` 将 `mcp tools` 的位置参数显示为服务器名称占位符.

    t.add_argument("tool", nargs="?")
    # `nargs="?"` 表示 `mcp tools` 的工具名可省略或只接收一个值; 省略时列出服务器的全部工具.
    # mcp tools 中的 tool 是可选的:
    # freehand mcp tools SERVER
    # freehand mcp tools SERVER TOOL
    # 省略 tool 时列出所有工具.

    t.add_argument(
        "--json", action="store_true", help="every tool with its schema, as JSON"
    )
    # `store_true` 让 `--json` 成为布尔开关; 指定后 args.json 为 True, 以 JSON 输出工具信息.

    # freehand mcp call NAME TOOL [ARGUMENTS] [--timeout SECONDS]
    c = m.add_parser(
        "call",
        help='call a tool: `call NAME TOOL \'{"key": "value"}\'` (`-` reads the JSON from stdin)',
    )

    c.add_argument("server", metavar="NAME")
    # `metavar="NAME"` 将 `mcp call` 的位置参数显示为服务器名称占位符.

    c.add_argument("tool")

    c.add_argument("arguments", nargs="?", default="{}")
    # `default="{}"` 表示 `mcp call` 未提供 arguments 时, 使用表示空 JSON 对象的字符串.
    # `nargs="?"` 表示工具参数 JSON 可省略或只接收一个值; 省略时使用空对象 `{}`.
    # mcp call 中的 arguments 是可选的, 省略时默认为字符串 "{}", 表示空 JSON 对象:
    # freehand mcp call SERVER TOOL
    # freehand mcp call SERVER TOOL '{"path": "README.md"}'

    for x in (t, c):
        x.add_argument(
            "--timeout",
            type=float,
            default=120.0,
            help="seconds to wait for the server (default 120)",
        )
    # `default=120.0` 表示 `mcp tools` 和 `mcp call` 未指定 `--timeout` 时等待 120 秒.

    # freehand web [--port PORT] [--no-open] [--background] [--daemon] [--json]
    p = sub.add_parser(
        "web", help="the interface in a browser window, served to this machine only"
    )

    p.add_argument(
        "--port", type=int, default=0, help="port on 127.0.0.1 (default: any free one)"
    )
    # `default=0` 表示 `web` 未指定 `--port` 时, 让操作系统自动选择一个空闲端口.

    p.add_argument(
        "--no-open",
        action="store_true",
        help="print the address instead of opening a browser",
    )
    # `store_true` 让 `--no-open` 成为布尔开关; 指定后 args.no_open 为 True, 不自动打开浏览器.

    p.add_argument(
        "--background",
        action="store_true",
        help="for the desktop app: use the server running in the background, or start one that outlives "
        "the app, and print its address as one JSON line",
    )
    # `store_true` 让 `--background` 成为布尔开关; 指定后 args.background 为 True, 使用后台服务器.

    p.add_argument(
        "--daemon", action="store_true", help=argparse.SUPPRESS
    )  # the background server itself
    # `help=argparse.SUPPRESS` 会从 `freehand web --help` 中隐藏 `--daemon`, 但程序仍可通过该选项启动后台服务.
    # `store_true` 让隐藏参数 `--daemon` 成为布尔开关; 指定后 args.daemon 为 True, 启动后台服务进程.

    p.add_argument(
        "--json",
        action="store_true",
        help="print the address as one JSON line and open nothing "
        "(what the desktop app uses)",
    )
    # `store_true` 让 `--json` 成为布尔开关; 指定后 args.json 为 True, 以一行 JSON 输出地址.

    p.set_defaults(func=cmd_web)
    # `set_defaults(func=cmd_web)` 为 `web` 子命令绑定处理函数, 负责启动或连接浏览器界面服务.

    # freehand stats [--days DAYS] [--by-model]
    p = sub.add_parser(
        "stats",
        help="token use: Freehand, and Codex and Claude Code from their local logs",
    )

    p.add_argument("--days", type=float, default=7, help="period in days (default 7)")
    # `default=7` 表示 `stats` 未指定 `--days` 时, 统计最近 7 天的数据.

    p.add_argument("--by-model", action="store_true", help="one row per tool and model")
    # `store_true` 让 `--by-model` 成为布尔开关; 指定后 args.by_model 为 True, 按工具和模型分别统计.

    p.set_defaults(func=cmd_stats)
    # `set_defaults(func=cmd_stats)` 为 `stats` 子命令绑定处理函数, 负责统计令牌使用量.

    # freehand doctor
    sub.add_parser(
        "doctor", help="offline environment and security self-check (no API calls)"
    ).set_defaults(func=cmd_doctor)
    # `set_defaults(func=cmd_doctor)` 为 `doctor` 子命令绑定处理函数, 负责执行离线环境自检.

    # freehand gc [--days DAYS] [--dry-run]
    p = sub.add_parser(
        "gc",
        help="reclaim disk space under ~/.freehand (old trash, orphan traces, snapshots)",
    )

    p.add_argument(
        "--days",
        type=float,
        default=30,
        help="clean trash and outputs older than this many days (default 30)",
    )
    # `default=30` 表示 `gc` 未指定 `--days` 时, 清理超过 30 天的旧数据.

    p.add_argument(
        "--dry-run",
        action="store_true",
        help="show what would be removed without deleting anything",
    )
    # `store_true` 让 `--dry-run` 成为布尔开关; 指定后 args.dry_run 为 True, 只显示清理计划而不删除.

    p.set_defaults(func=cmd_gc)
    # `set_defaults(func=cmd_gc)` 为 `gc` 子命令绑定处理函数, 负责清理 Freehand 产生的旧文件和数据.

    # freehand update
    sub.add_parser(
        "update",
        help="upgrade Freehand with the tool that installed it (uv, pipx or pip)",
    ).set_defaults(func=cmd_update)
    # `set_defaults(func=cmd_update)` 为 `update` 子命令绑定处理函数, 负责使用安装工具升级 Freehand.

    # freehand check [service] [--provider PROVIDER] [--api-base URL] [--api-key-env NAME]
    #                [--model MODEL] [--effort {low,medium,high}]
    p = sub.add_parser(
        "check", help="live check of a provider or sign-in with a tiny agent run"
    )

    p.add_argument(
        "service",
        nargs="?",
        choices=[*KEY_SERVICES],
        help="service preset (e.g. gemini, deepseek)",
    )
    # `nargs="?"` 表示 check 的服务参数可省略或只接收一个值; 省略时使用默认配置的服务.
    # check service 中的 service 是可选的. 省略时使用当前配置; 如果指定, 则可以使用服务预设, 例如 gemini 或 deepseek.

    p.add_argument(
        "--provider",
        default=argparse.SUPPRESS,
        choices=["openai-responses", "anthropic", "openai-chat"],
    )
    # `default=argparse.SUPPRESS` 表示省略 `--provider` 时不创建 args.provider 属性, 以保留"未覆盖"的状态.
    # 这样 cmd_check 可以区分"未提供 provider"和"明确提供 provider"的两种情况.

    p.add_argument("--api-base", default=argparse.SUPPRESS, help="API base URL")
    # `default=argparse.SUPPRESS` 表示省略 `--api-base` 时不创建 args.api_base 属性, 以保留"未覆盖"的状态.
    # 因此 cmd_check 可以判断调用方是否明确指定了 API 地址.

    p.add_argument(
        "--api-key-env",
        default=argparse.SUPPRESS,
        help="environment variable holding the API key",
    )
    # `default=argparse.SUPPRESS` 表示省略 `--api-key-env` 时不创建 args.api_key_env 属性.
    # 因此 cmd_check 可以判断调用方是否明确指定了 API 密钥环境变量.

    p.add_argument(
        "--model",
        help=f"model slug (default: preset model, or {CHECK_MODEL} on ChatGPT)",
    )

    p.add_argument(
        "--effort",
        default="low",
        choices=["low", "medium", "high"],
        help="reasoning effort (default low)",
    )
    # `default="low"` 表示 `check` 未指定 `--effort` 时, 使用低推理强度.

    p.set_defaults(func=cmd_check)
    # `set_defaults(func=cmd_check)` 为 `check` 子命令绑定处理函数, 负责执行服务连接和代理运行检查.

    # first_message 需要先判断某个裸单词是不是子命令; 例如 `freehand login` 的 login 不能被当成任务文本.
    # 从 choices 取键名比手写列表更可靠, 新增 sub.add_parser 后会自动进入识别集合.
    commands = set(sub.choices)
    # `sub.choices` 的类型是 dict[str, argparse.ArgumentParser], 值类似
    # {"login": <ArgumentParser>, "logout": <ArgumentParser>, "mcp": <ArgumentParser>}, 保存顶层子命令及其解析器.
    # `commands` 的类型是 set[str], 值是所有顶层子命令名称的集合, 例如 `{"login", "logout", "mcp", ...}`.

    # 在 argparse 之前先处理快捷用法 `freehand "fix the failing test"`: 把首个裸单词移到 first,
    # 让它不会被误认为未知位置参数; 带 `-p`、子命令或 `--` 的输入则原样交给 argparse.
    rest, first = first_message(sys.argv[1:] if argv is None else list(argv), commands)
    # rest 是移除首条消息后的 `argv`, 供 `argparse` 继续解析其余选项;
    # first 被移除的消息, `main()` 随后会把它保存到 `args.first`.

    # parse 封装了 parser.parse_args, 并额外处理 `mcp add NAME -- COMMAND ...` 的尾部命令参数.
    # 统一在这里解析后, 后续代码只需要读取 Namespace, 不必关心参数来自 sys.argv 还是函数调用.
    args = parse(parser, rest)

    # first_message 的结果不是 argparse 自动生成的字段, 所以在解析完成后显式挂到 Namespace 上,
    # 让交互式 UI 和其他调用方可以统一从 args.first 读取首条消息.
    args.first = first
    # 同时使用裸任务文本和 `-p/--print TASK` 会产生两个任务来源; 提前报错可以避免执行歧义.
    if first is not None and args.task is not None:
        parser.error(f"give the task once: after -p, or as {first!r} without -p")

    from freehand import session

    # 除 web 外的命令都依赖配置; 在发起网络请求、创建会话或执行子命令前先校验配置, 错误可以尽早返回.
    # web 是恢复入口, 即使 config.json 损坏也应能打开浏览器面板, 因此特意跳过这一步.
    try:
        if (
            args.command != "web"
        ):  # The browser's recovery panel must open even with a broken config.
            session.read_settings()
    except (
        session.SettingsError
    ) as exc:  # going on would mean the defaults, and writing over the file
        # 配置错误属于用户输入问题, 用 stderr 和非零状态报告, 便于 shell 脚本和用户分别处理.
        print(exc, file=sys.stderr)
        return 2

    if args.command:
        # 子命令都通过 set_defaults 写入 func, 因此这里无需再维护 command 到函数的 if/elif 映射表.
        # int() 统一处理 handler 的返回值, 确保 main 始终向进程返回整数退出状态.
        return int(args.func(args))

    # 没有 command 时, 程序进入会话模式; 这些全局选项要整理成 overrides 传给 session/UI, 而不是写回默认配置.
    # 过滤空值可以区分"这次没有覆盖"与"这次明确指定了有效值", 避免无意中改变持久化设置.
    cwd = Path.cwd()
    """
    >>> from pathlib import Path
    >>> cwd = Path.cwd()
    >>> cwd
    PosixPath('/Users/huzhi/work/code/py_code/microsoft/FreeHand')
    >>>
    """

    overrides = {
        k: v
        for k, v in (
            ("model", args.session_model),
            ("reasoning_effort", args.session_effort),
            ("provider", args.provider),
            ("api_base", args.api_base),
            ("api_key_env", args.api_key_env),
        )
        if v
    }

    # OpenAI 兼容 Chat Completions 服务无法仅凭 provider 名称工作, 还必须知道地址和模型.
    # 在创建会话前验证这两个依赖, 能把配置错误变成清晰的命令行提示, 而不是稍后的网络失败.
    if args.provider == "openai-chat" and not (args.api_base and args.session_model):
        print(
            "--provider openai-chat needs --api-base and --model (for example --api-base https://openrouter.ai/api/v1 "
            "--model <model id> --api-key-env OPENROUTER_API_KEY).",
            file=sys.stderr,
        )
        return 2

    if args.task is not None:
        # `-p/--print` 面向脚本和 CI: 任务只执行一次, 结果可写入 stdout, 活动信息由 run_print 管理.
        # cont/resume 仍沿用同一套 overrides, 让脚本也能继续或恢复已有会话.
        return run_print(
            args.task, cwd, overrides, args.json, cont=args.cont, resume=args.resume
        )

    # 没有任务文本时保留交互式 UI, 适合用户在终端中逐轮对话; args.first 会成为可选的首条消息.
    return run_interactive(cwd, args, overrides)


if __name__ == "__main__":
    sys.exit(main())
