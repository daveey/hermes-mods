#!/usr/bin/env python3
"""pool_llm: fleet-wide Multi-Model Auto-Failover Router (v2) over Hermes subscription pools & metered Gemini.

Routes LLM requests across Hermes subscription pools (``anthropic``, ``openai-codex``, ``xai-oauth``)
plus metered ``gemini`` (Flash/Pro/Carbon) with:
- Dynamic live headroom scoring from ``llm_pacing.json`` (``(1 - used_7d) * (1 - used_5h)``) + live circuit breaker.
- Transparent automatic failover on 429 / quota exhaustion / transient 5xx across providers within a tier.
- Automatic safety-refusal reroute when OpenAI Codex returns ``content_policy_blocked`` -> Anthropic / Gemini.
- 20% reserved interactive headroom floor + automatic background/cron/self-work shedding below 30%.
- Enforced 4-tier routing (``fast`` mandatory for cron/triage/summaries, ``standard`` for routine coding,
  ``deep`` restricted to interactive/architecture/security/escalation, ``carbon`` for long-context/fallback)
  and <=10% daily token ceiling for Hermes self-work.
- Hard daily & monthly USD spend caps checked BEFORE calling metered Gemini.

Must run inside the Hermes runtime (it imports ``agent.*``) for live credential pools. From a shell or a
foreign venv use the launcher ``bin/hermes-pool-llm``.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import sys
import threading
import time
from types import SimpleNamespace as NS
from typing import Any, Callable, Optional


def _load_sibling(name: str):
    if __package__:
        import importlib
        return importlib.import_module(f".{name}", __package__)
    import importlib.util
    key = f"pool_llm_{name}"
    existing = sys.modules.get(key)
    if existing is None or getattr(existing, "_hermes_loading", False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            existing = sys.modules.get(key)
            if existing is None or getattr(existing, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, Path(__file__).resolve().with_name(f"{name}.py"))
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
                existing = mod
    return existing


def _load_router_v2():
    return _load_sibling("router_v2")


r2 = _load_router_v2()
# Process-wide Prometheus registry; see telemetry.py for the series and counting semantics.
telemetry = _load_sibling("telemetry")

PoolExhausted = r2.PoolExhausted
HeadroomReserved = r2.HeadroomReserved
SpendCapExceeded = r2.SpendCapExceeded
SelfWorkCeilingExceeded = r2.SelfWorkCeilingExceeded
ContentPolicyBlocked = r2.ContentPolicyBlocked

PROVIDERS = {
    "anthropic": "anthropic",
    "claude": "anthropic",
    "openai": "openai-codex",
    "gpt": "openai-codex",
    "codex": "openai-codex",
    "openai-codex": "openai-codex",
    "xai": "xai-oauth",
    "xai-oauth": "xai-oauth",
    "grok": "xai-oauth",
    "gemini": "gemini",
    "google": "gemini",
    "google-gemini": "gemini",
    "auto": "auto",
}
TIERS = ("deep", "standard", "fast", "carbon")
# Fallback when the managed routing registry is off; the registry, when on, is the source of truth.
DEFAULT_MODELS = {
    ("anthropic", "deep"): "claude-opus-5-5",
    ("anthropic", "standard"): "claude-sonnet-5-5",
    ("anthropic", "fast"): "claude-haiku-5-5",
    ("openai-codex", "deep"): "gpt-6-astra",
    ("openai-codex", "standard"): "gpt-6.1-sol",
    ("openai-codex", "fast"): "gpt-6-luna",
    ("xai-oauth", "deep"): "grok-4.7",
    ("xai-oauth", "standard"): "grok-4.6",
    ("gemini", "deep"): "gemini-4-carbon",
    ("gemini", "standard"): "gemini-3.1-pro-preview",
    ("gemini", "fast"): "gemini-3.8-flash",
    ("gemini", "carbon"): "gemini-4-carbon",
}

AUTH_TEXT = r2.AUTH_TEXT
QUOTA_TEXT = r2.QUOTA_TEXT
ROTATE_STATUS = set(r2.ROTATE_STATUS)
CC_PREFIX = "You are Claude Code, Anthropic's official CLI for Claude."
MCP_PREFIX = "mcp__"

_HOME_STATES_LOCK = threading.Lock()
_HOME_STATES: dict[str, tuple[Any, Any, Any]] = {}


def _router_state():
    """Per-HERMES_HOME (CircuitBreaker, SpendTracker, TokenLedger) so isolated test homes never leak."""
    home = r2.hermes_home()
    key = str(home)
    with _HOME_STATES_LOCK:
        state = _HOME_STATES.get(key)
        if state is None:
            state = (r2.CircuitBreaker(), r2.SpendTracker(home), r2.TokenLedger(home))
            _HOME_STATES[key] = state
        return state


def canonical_provider(provider: str) -> str:
    p = (provider or "").strip().lower()
    if p not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}; use one of {sorted(set(PROVIDERS))}")
    return PROVIDERS[p]


def error_status(exc: BaseException) -> Optional[int]:
    return r2.error_status(exc)


def is_auth_error(exc: BaseException) -> bool:
    return r2.is_auth_error(exc)


def is_quota_error(exc: BaseException) -> bool:
    return r2.is_quota_error(exc)


def is_policy_block_error(exc: BaseException) -> bool:
    return r2.is_policy_block_error(exc)


def is_transient_5xx_error(exc: BaseException) -> bool:
    return r2.is_transient_5xx_error(exc)


def _select_entry(pool: Any, model: Optional[str], tried: list[str], pacing_entry: Any = None):
    """Select an unvisited pool entry, respecting model-scoped selection and headroom hints."""
    entries_list = list(pool.entries()) if hasattr(pool, "entries") else []
    if pacing_entry is not None and pacing_entry.account_scores and not pacing_entry.stale and entries_list:
        ordered = r2.order_entries_by_headroom(entries_list, pacing_entry)
        # Prefer pool.select(model=...) first if its choice isn't known 100%-used when others have headroom.
        selected = pool.select(model=model) if model else pool.select()
        if selected is None or getattr(selected, "id", None) in tried:
            return None
        sel_label = str(getattr(selected, "label", "") or "")
        sel_score = pacing_entry.account_scores.get(r2.account_id_hash(sel_label)) if sel_label else None
        if sel_score is not None and sel_score <= 0.0:
            # Look for an entry with positive headroom that isn't marked exhausted/dead/cooled.
            for cand in ordered:
                cid = getattr(cand, "id", None)
                if cid in tried:
                    continue
                if getattr(cand, "last_status", None) in ("exhausted", "dead"):
                    continue
                clabel = str(getattr(cand, "label", "") or "")
                cscore = pacing_entry.account_scores.get(r2.account_id_hash(clabel), 0.0) if clabel else 0.0
                if cscore > 0.0:
                    return cand
        return selected
    entry = pool.select(model=model) if model else pool.select()
    if entry is None or getattr(entry, "id", None) in tried:
        return None
    return entry


def with_rotation(
    call: Callable[[Any], Any],
    pool: Any,
    *,
    model: Optional[str] = None,
    max_tries: Optional[int] = None,
    on_attempt: Optional[Callable[[Any], None]] = None,
    provider: Optional[str] = None,
    allow_5xx_retry: bool = False,
    reroute_on_policy_block: bool = False,
    pacing_entry: Any = None,
) -> Any:
    """Rotate on quota or unrecovered auth failure, visiting each account at most once.

    Auth failures first resync/refresh the issuing credential via the pool's locked
    recovery API and retry once with a newly built client. No daemon restart needed.
    When ``reroute_on_policy_block`` is True, a safety/cybersecurity filter block raises
    ``ContentPolicyBlocked`` immediately without exhausting sibling accounts.
    """
    tries = max_tries or max(1, len(list(pool.entries())))
    last: Optional[BaseException] = None
    tried: list[str] = []
    for _ in range(tries):
        entry = _select_entry(pool, model, tried, pacing_entry=pacing_entry)
        if entry is None:
            break
        tried.append(getattr(entry, "id", "?"))
        for attempt in range(2):
            if on_attempt:
                on_attempt(entry)
            try:
                # One metric observation per real upstream attempt (429s and auth retries included).
                return telemetry.timed_attempt(provider, call, entry)
            except Exception as exc:  # noqa: BLE001 - classified below
                if reroute_on_policy_block and is_policy_block_error(exc):
                    raise ContentPolicyBlocked(
                        str(exc),
                        provider=provider or "",
                        model=model or "",
                        status_code=error_status(exc),
                    ) from exc
                auth = is_auth_error(exc)
                quota = is_quota_error(exc)
                transient = allow_5xx_retry and is_transient_5xx_error(exc)
                if not auth and not quota and not transient:
                    raise
                last = exc
                if auth and attempt == 0:
                    try:
                        refreshed = pool.try_refresh_matching(credential_id=entry.id)
                    except Exception:  # failed refresh must not strand other accounts
                        refreshed = None
                    if refreshed is not None and refreshed.id == entry.id:
                        entry = refreshed
                        continue
                if transient and not quota and not auth:
                    if attempt == 0:
                        continue
                    # Move to next account without permanently poisoning healthy OAuth quota.
                    break
                # Auth is account-wide, even if the upstream used status 400 for
                # invalid_grant. Use the pool's 401 cooldown, not a quota cooldown.
                status = error_status(exc)
                pool.mark_exhausted_and_rotate(
                    status_code=401 if auth else status if isinstance(status, int) else 429,
                    credential_id=getattr(entry, "id", None),
                    model=model,
                    error_context={"reason": "auth" if auth else "quota", "message": str(exc)[:300]},
                )
                break
    labels = ", ".join(tried) or "none available"
    raise PoolExhausted(
        f"every pooled account refused (tried: {labels}); last error: {last}",
        status_code=error_status(last) or 429 if last and is_transient_5xx_error(last) else 429,
    ) from last


# ---------------------------------------------------------------------------------------------- runtime pieces --
def _managed_config_safe() -> Optional[dict]:
    try:
        from agent.model_routing_managed import managed_config
        return managed_config()
    except Exception:
        return None


def managed_routes() -> Optional[dict]:
    """Ordered subscription models by (provider, tier), or None when the registry is off."""
    try:
        try:
            from agent.model_routing import eligible_routes
        except ImportError:
            from agent.class_routing.selection import eligible_routes
        from agent.model_routing_managed import managed_config
        cfg = managed_config()
    except Exception:
        return None
    if not cfg:
        return None
    policy = cfg["model_routing"]
    out: dict = {}
    for level in policy.get("routes", {}):
        for route in eligible_routes(policy, level):
            if route.get("billing") == "subscription":
                models = out.setdefault((route["provider"], level), [])
                if route["model"] not in models:
                    models.append(route["model"])
    return out


def managed_pins() -> Optional[dict]:
    """First subscription model per (provider, tier), preserving the legacy shape."""
    routes = managed_routes()
    return None if routes is None else {key: models[0] for key, models in routes.items()}


def resolve_model(provider: str, model: Optional[str] = None, tier: Optional[str] = None) -> str:
    provider = canonical_provider(provider)
    if model and (model == "auto" or str(model).startswith("class:")):
        return str(model)
    if provider == "auto":
        t = (tier or "standard").strip().lower()
        return f"class:{t}" if not model else model
    routes = managed_routes()
    if routes is None:
        routes = {key: [value] for key, value in DEFAULT_MODELS.items()}
        managed = False
    else:
        managed = True
    allowed = sorted({m for (p, _), models in routes.items() if p == provider for m in models})
    if provider == "gemini":
        gemini_defaults = {m for (p, _), m in DEFAULT_MODELS.items() if p == "gemini"}
        allowed = sorted(set(allowed) | gemini_defaults | {"gemini-3.8-flash", "gemini-3.1-pro-preview", "gemini-4-carbon"})
    if model:
        if managed and provider != "gemini" and model not in allowed:
            raise ValueError(
                f"{model!r} is not a subscription model the pool serves for {provider}; "
                f"use one of {allowed} (or --tier {'/'.join(TIERS)})"
            )
        return model
    tier = tier or "standard"
    if (provider, tier) not in routes:
        if (provider, tier) in DEFAULT_MODELS:
            return DEFAULT_MODELS[(provider, tier)]
        raise ValueError(f"no {tier} model for {provider}; choose from {allowed}")
    return routes[(provider, tier)][0]


class _EnvKeyPool:
    """Minimal Pool-compatible wrapper around a Google/Gemini API key from .env/os.environ."""

    def __init__(self, key: str, label: str = "GEMINI_API_KEY", base_url: Optional[str] = None):
        self._entries = [NS(id="env-gemini", label=label, runtime_api_key=key, runtime_base_url=base_url)]
        self._exhausted: set[str] = set()

    def entries(self):
        return list(self._entries)

    def has_credentials(self) -> bool:
        return bool(self._entries)

    def select(self, *, model: Optional[str] = None):
        for e in self._entries:
            if e.id not in self._exhausted:
                return e
        return None

    def mark_exhausted_and_rotate(self, *, credential_id=None, **_):
        if credential_id:
            self._exhausted.add(credential_id)
        return self.select()

    def try_refresh_matching(self, **_):
        return None


def _gemini_env_key() -> tuple[str, str]:
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(name, "").strip()
        if val:
            return val, name
        try:
            from hermes_cli.config import get_env_value
            val = (get_env_value(name) or "").strip()
            if val:
                return val, name
        except Exception:
            pass
    return "", ""


def load_pool(provider: str):
    canon = canonical_provider(provider)
    if canon == "gemini":
        try:
            from agent.credential_pool import load_pool as _load
            pool = _load("gemini")
            if pool.has_credentials():
                return pool
        except Exception:
            pass
        key, label = _gemini_env_key()
        if key:
            return _EnvKeyPool(key, label=label)
        raise PoolExhausted("no gemini accounts or API keys in the Hermes pool")
    from agent.credential_pool import load_pool as _load
    pool = _load(canon)
    if not pool.has_credentials():
        raise PoolExhausted(f"no {provider} accounts in the Hermes pool (hermes auth list)")
    return pool


def entry_label(entry: Any) -> str:
    return str(getattr(entry, "label", "") or getattr(entry, "id", "?"))


def anthropic_client(entry: Any):
    from agent.anthropic_adapter import build_anthropic_client
    return build_anthropic_client(entry.runtime_api_key, getattr(entry, "runtime_base_url", None))


def codex_client(entry: Any):
    token = entry.runtime_api_key
    try:
        from agent.auxiliary_client import _codex_cloudflare_headers, _create_openai_client
        from hermes_cli.auth_codex import _codex_pool_route_base_url
        base = _codex_pool_route_base_url(getattr(entry, "runtime_base_url", None))
        return _create_openai_client(
            api_key=token,
            base_url=base,
            default_headers=_codex_cloudflare_headers(token, base_url=base),
        )
    except ImportError:
        from openai import OpenAI
        return OpenAI(api_key=token, base_url="https://chatgpt.com/backend-api/codex")


def xai_client(entry: Any):
    token = getattr(entry, "runtime_api_key", None) or getattr(entry, "access_token", "")
    base = getattr(entry, "runtime_base_url", None) or getattr(entry, "base_url", None) or "https://api.x.ai/v1"
    try:
        from agent.auxiliary_client import _create_openai_client
        from tools.xai_http import hermes_xai_default_headers
        return _create_openai_client(api_key=token, base_url=base, default_headers=hermes_xai_default_headers())
    except ImportError:
        from openai import OpenAI
        return OpenAI(api_key=token, base_url=base)


def gemini_client(entry: Any):
    key = getattr(entry, "runtime_api_key", None) or getattr(entry, "access_token", "") or ""
    base = getattr(entry, "runtime_base_url", None) or getattr(entry, "base_url", None)
    try:
        # Newer Hermes ships Google as a provider plugin; discovery installs its
        # import namespace. Keep the legacy import for older runtimes.
        from providers import get_provider_profile
        profile = get_provider_profile("gemini")
        client = profile.create_client(api_key=key, base_url=base, auxiliary_chain=True) if profile else None
    except ImportError:
        client = None
    if client is None:
        try:
            from agent.gemini_native_adapter import GeminiNativeClient
            client = GeminiNativeClient(api_key=key, base_url=base)
        except ImportError:
            from openai import OpenAI
            return OpenAI(api_key=key, base_url=base or "https://generativelanguage.googleapis.com/v1beta/openai/")
    return _meter_gemini_native_client(client)


def _meter_gemini_native_client(client: Any):
    """Observe native JSON before Google normalizes away modelVersion/usageMetadata.

    The unary adapter's _generate seam returns one actual HTTP response per hop.
    Meter there, including continuation hops and envelopes whose translation raises
    (e.g. prompt blocks), rather than counting its lossy chat envelope as well.
    This is instance-local: no global adapter patch or cross-request metadata.
    """
    generate = getattr(client, "_generate", None)
    if not callable(generate) or getattr(client, "_pool_records_raw_usage", False):
        return client

    def metered_generate(*args, **kwargs):
        raw = generate(*args, **kwargs)
        telemetry.record_response("gemini", raw)
        return raw

    client._generate = metered_generate
    client._pool_records_raw_usage = True
    return client


def oauth_messages_body(body: dict) -> tuple[dict, dict]:
    """Anthropic Messages body -> what a Claude Max OAuth token accepts: Claude Code system prefix first, tool
    names on the ``mcp__`` wire form (plain names bill as a third-party app). Returns (body, wire->original)."""
    b = json.loads(json.dumps(body))
    names: dict[str, str] = {}

    def wire(name: str) -> str:
        w = name if name.startswith(MCP_PREFIX) else MCP_PREFIX + name
        names[w] = name
        return w

    system = b.get("system")
    if isinstance(system, str):
        system = [{"type": "text", "text": system}] if system else []
    system = system if isinstance(system, list) else []
    if not (system and isinstance(system[0], dict) and system[0].get("text") == CC_PREFIX):
        system = [{"type": "text", "text": CC_PREFIX}] + system
    b["system"] = system
    for tool in b.get("tools") or []:
        if isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool.get("type") in (None, "custom"):
            tool["name"] = wire(tool["name"])
    for msg in b.get("messages") or []:
        for block in msg.get("content") if isinstance(msg.get("content"), list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                block["name"] = wire(block["name"])
    tc = b.get("tool_choice")
    if isinstance(tc, dict) and tc.get("type") == "tool" and isinstance(tc.get("name"), str):
        tc["name"] = wire(tc["name"])
    b.pop("stream", None)
    b.pop("hermes_routing", None)
    return b, names


def restore_tool_names(resp: dict, names: dict) -> dict:
    for block in resp.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in names:
            block["name"] = names[block["name"]]
    return resp


CODEX_DROP = (
    "max_output_tokens",
    "temperature",
    "top_p",
    "max_tokens",
    "metadata",
    "client_metadata",
    "user",
    "service_tier",
    "hermes_routing",
)


def codex_responses_body(body: dict) -> dict:
    b = {k: v for k, v in body.items() if k not in CODEX_DROP}
    b["store"] = False
    b.setdefault("instructions", "")
    b.pop("stream", None)
    if isinstance(b.get("input"), str):
        b["input"] = [{"role": "user", "content": b["input"]}]
    return b


def _pacing_entry_for(provider: str) -> Any:
    try:
        cfg = r2.load_router_config()
        snap = r2.read_pacing_snapshot(stale_seconds=cfg.pacing_stale_seconds)
        return snap.get(provider)
    except Exception:
        return None


def anthropic_messages(
    body: dict,
    *,
    pool=None,
    route: Optional[dict] = None,
    allow_5xx_retry: bool = False,
    reroute_on_policy_block: bool = False,
) -> dict:
    pool = pool or load_pool("anthropic")
    wire_body, names = oauth_messages_body(body)

    def call(entry):
        if route is not None:
            route.update(provider="anthropic", model=body.get("model"), account=entry_label(entry))
        resp = anthropic_client(entry).messages.create(**wire_body)
        dumped = resp.model_dump(exclude_none=True)
        telemetry.record_response("anthropic", dumped)
        return restore_tool_names(dumped, names)

    # Scope selection to the requested model: an unscoped select treats ANY model's cooldown as blocking.
    return with_rotation(
        call,
        pool,
        model=body.get("model"),
        provider="anthropic",
        allow_5xx_retry=allow_5xx_retry,
        reroute_on_policy_block=reroute_on_policy_block,
        pacing_entry=_pacing_entry_for("anthropic"),
    )


def _responses_call(
    provider: str,
    client_fn: Callable[[Any], Any],
    body: dict,
    *,
    pool=None,
    route: Optional[dict] = None,
    allow_5xx_retry: bool = False,
    reroute_on_policy_block: bool = True,
) -> dict:
    pool = pool or load_pool(provider)
    wire_body = codex_responses_body(body)

    def call(entry):
        if route is not None:
            route.update(provider=provider, model=body.get("model"), account=entry_label(entry))
        stream_fn = client_fn(entry).responses.stream
        call_body = wire_body
        try:
            import inspect
            sig = inspect.signature(stream_fn)
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                allowed = set(sig.parameters.keys())
                call_body = {k: v for k, v in wire_body.items() if k in allowed}
        except (TypeError, ValueError):
            pass
        dumped = None
        try:
            with stream_fn(**call_body) as stream:
                # get_final_response() only retains response.completed in the SDK;
                # incomplete/failed terminal envelopes otherwise become RuntimeError
                # and their real usage is lost. Capture them through the public events.
                if hasattr(stream, "__iter__"):
                    for event in stream:
                        if getattr(event, "type", None) in (
                            "response.completed", "response.incomplete", "response.failed"
                        ):
                            dumped = _ns_to_dict(event.response)
                inc = (dumped or {}).get("incomplete_details")
                blocked = ((dumped or {}).get("status") == "incomplete"
                           and isinstance(inc, dict) and inc.get("reason") == "content_filter")
                # Preserve SDK errors for failed/non-policy incomplete responses.
                # Policy blocks must reach the router's existing reroute path instead.
                if not blocked:
                    final = stream.get_final_response()
                    dumped = _ns_to_dict(final)
        finally:
            # Also retain a received terminal envelope if finalization/close fails.
            # A completed event and its SDK final object are one observation, not two.
            if dumped is not None:
                telemetry.record_response(provider, dumped)
        assert isinstance(dumped, dict)
        # Some safety blocks return a completed/incomplete envelope with incomplete_details.reason == "content_filter".
        inc = dumped.get("incomplete_details")
        if dumped.get("status") == "incomplete" and isinstance(inc, dict) and inc.get("reason") == "content_filter":
            raise ContentPolicyBlocked(
                f"{provider} blocked request (content_filter)",
                provider=provider,
                model=str(body.get("model") or ""),
                status_code=400,
            )
        return dumped

    return with_rotation(
        call,
        pool,
        model=body.get("model"),
        provider=provider,
        allow_5xx_retry=allow_5xx_retry,
        reroute_on_policy_block=reroute_on_policy_block,
        pacing_entry=_pacing_entry_for(provider),
    )


def codex_responses(
    body: dict,
    *,
    pool=None,
    route: Optional[dict] = None,
    allow_5xx_retry: bool = False,
    reroute_on_policy_block: bool = True,
) -> dict:
    return _responses_call(
        "openai-codex",
        codex_client,
        body,
        pool=pool,
        route=route,
        allow_5xx_retry=allow_5xx_retry,
        reroute_on_policy_block=reroute_on_policy_block,
    )


def xai_responses(
    body: dict,
    *,
    pool=None,
    route: Optional[dict] = None,
    allow_5xx_retry: bool = False,
    reroute_on_policy_block: bool = True,
) -> dict:
    return _responses_call(
        "xai-oauth",
        xai_client,
        body,
        pool=pool,
        route=route,
        allow_5xx_retry=allow_5xx_retry,
        reroute_on_policy_block=reroute_on_policy_block,
    )


def _ns_to_dict(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _ns_to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_ns_to_dict(x) for x in obj]
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    if isinstance(obj, NS):
        return {k: _ns_to_dict(v) for k, v in vars(obj).items() if v is not None}
    if hasattr(obj, "__dict__") and not isinstance(obj, type):
        return {k: _ns_to_dict(v) for k, v in vars(obj).items() if not k.startswith("_") and v is not None}
    return obj


def _gemini_messages_normalize(messages: list) -> list[dict]:
    out = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        item = dict(m)
        if item.get("role") == "developer":
            item["role"] = "system"
        out.append(item)
    return out


def gemini_chat(
    body: dict,
    *,
    pool=None,
    route: Optional[dict] = None,
    allow_5xx_retry: bool = True,
    reroute_on_policy_block: bool = False,
) -> dict:
    """Call metered Gemini via GeminiNativeClient with hard daily/monthly USD spend cap enforced BEFORE Google."""
    cfg = r2.load_router_config()
    _, spend_tracker, _ = _router_state()
    model = r2.bare_gemini_model(str(body.get("model") or "gemini-3.8-flash"))
    messages = _gemini_messages_normalize(body.get("messages") or [])
    max_tokens = int(body.get("max_tokens") or body.get("max_completion_tokens") or 4096)
    est_prompt = r2.estimate_messages_tokens(messages)
    res_id = secrets.token_hex(8)
    spend_tracker.check_and_reserve(
        res_id,
        model,
        est_prompt,
        max_tokens,
        daily_cap_usd=cfg.gemini_daily_cap_usd,
        monthly_cap_usd=cfg.gemini_monthly_cap_usd,
    )
    try:
        pool = pool or load_pool("gemini")
        call_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "stream": False,
        }
        for key in ("tools", "tool_choice", "temperature", "top_p", "stop", "response_format"):
            if key in body and body[key] is not None:
                call_kwargs[key] = body[key]

        def call(entry):
            if route is not None:
                route.update(provider="gemini", model=model, account=entry_label(entry))
            client = gemini_client(entry)
            resp = client.chat.completions.create(**call_kwargs)
            dumped = _ns_to_dict(resp)
            if not getattr(client, "_pool_records_raw_usage", False):
                telemetry.record_response("gemini", dumped)
            return dumped

        out = with_rotation(
            call,
            pool,
            model=model,
            provider="gemini",
            allow_5xx_retry=allow_5xx_retry,
            reroute_on_policy_block=reroute_on_policy_block,
        )
        usage = out.get("usage") or {}
        prompt_toks = int(usage.get("prompt_tokens") or 0)
        comp_toks = int(usage.get("completion_tokens") or 0)
        cached_toks = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        usd = spend_tracker.commit(
            res_id,
            model,
            prompt_tokens=prompt_toks,
            output_tokens=comp_toks,
            cached_tokens=cached_toks,
        )
        if route is not None:
            route["spend_usd"] = usd
        return out
    except BaseException:
        spend_tracker.release(res_id)
        raise


# -------------------------------------------------------------------------------- wire translators --
def _chat_to_anthropic(messages: list, max_tokens: int, model: str) -> dict:
    system = "\n\n".join(
        m["content"] for m in messages if m.get("role") in ("system", "developer") and isinstance(m.get("content"), str)
    )
    rest = [{"role": m["role"], "content": m["content"]} for m in messages if m.get("role") in ("user", "assistant")]
    body = {"model": model, "max_tokens": max_tokens, "messages": rest}
    if system:
        body["system"] = system
    return body


def _chat_to_responses(messages: list, model: str) -> dict:
    system = "\n\n".join(
        m["content"] for m in messages if m.get("role") in ("system", "developer") and isinstance(m.get("content"), str)
    )
    rest = [{"role": m["role"], "content": m["content"]} for m in messages if m.get("role") in ("user", "assistant")]
    return {"model": model, "input": rest, "instructions": system}


def _chat_tools_to_anthropic(body: dict, model: str) -> dict:
    """Translate the non-streaming OpenAI function-tool protocol without losing history."""
    messages = body.get("messages") or []
    out = _chat_to_anthropic([], body.get("max_tokens") or body.get("max_completion_tokens") or 4096, model)
    if "thinking" in body:
        out["thinking"] = body["thinking"]
    system = []
    for msg in messages:
        role, content = msg.get("role"), msg.get("content")
        if role in ("system", "developer"):
            if not isinstance(content, str):
                raise ValueError("tool chat system/developer content must be text")
            system.append(content)
            continue
        if role == "tool":
            if not isinstance(content, str):
                raise ValueError("tool result content must be text")
            block = {"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": content}
            previous = out["messages"][-1] if out["messages"] else None
            if (
                previous
                and previous["role"] == "user"
                and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in previous["content"])
            ):
                previous["content"].append(block)
            else:
                out["messages"].append({"role": "user", "content": [block]})
            continue
        if role not in ("user", "assistant"):
            raise ValueError(f"unsupported tool chat role: {role!r}")
        if content is None:
            blocks = []
        elif isinstance(content, str):
            blocks = [{"type": "text", "text": content}] if content else []
        elif isinstance(content, list) and all(isinstance(b, dict) and b.get("type") == "text" for b in content):
            blocks = [dict(b) for b in content]
        else:
            raise ValueError("tool chat content supports text only")
        for call in msg.get("tool_calls") or []:
            if role != "assistant" or call.get("type") != "function":
                raise ValueError("only assistant function tool_calls are supported")
            function = call["function"]
            arguments = json.loads(function["arguments"])
            if not isinstance(arguments, dict):
                raise ValueError("function arguments must encode a JSON object")
            blocks.append({"type": "tool_use", "id": call["id"], "name": function["name"], "input": arguments})
        if not blocks:
            raise ValueError("tool chat messages need text or tool_calls")
        out["messages"].append({"role": role, "content": blocks})
    if system:
        out["system"] = "\n\n".join(system)
    if "tools" in body:
        tools = []
        for tool in body["tools"] or []:
            if tool.get("type") != "function":
                raise ValueError("only function tools are supported")
            function = tool["function"]
            tools.append(
                {
                    "name": function["name"],
                    "description": function.get("description", ""),
                    "input_schema": function.get("parameters", {"type": "object", "properties": {}}),
                }
            )
        if tools:
            out["tools"] = tools
    choice = body.get("tool_choice")
    if choice is not None:
        if isinstance(choice, str) and choice in ("auto", "none", "required"):
            out["tool_choice"] = {"type": "any" if choice == "required" else choice}
        elif isinstance(choice, dict) and choice.get("type") == "function":
            out["tool_choice"] = {"type": "tool", "name": choice["function"]["name"]}
        else:
            raise ValueError("unsupported tool_choice")
    if "parallel_tool_calls" in body and choice != "none":
        out.setdefault("tool_choice", {"type": "auto"})["disable_parallel_tool_use"] = not body["parallel_tool_calls"]
    return out


def _anthropic_tool_chat_reply(resp: dict, model: str) -> dict:
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    calls = [
        {"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
        for b in resp.get("content", [])
        if b.get("type") == "tool_use"
    ]
    message: dict[str, Any] = {"role": "assistant", "content": text or None}
    if calls:
        message["tool_calls"] = calls
    usage = resp.get("usage") or {}
    prompt = sum(usage.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    completion = usage.get("output_tokens", 0)
    chat_usage: dict[str, Any] = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}
    output_details = usage.get("output_tokens_details") or {}
    if "thinking_tokens" in output_details:
        chat_usage["completion_tokens_details"] = {"reasoning_tokens": output_details["thinking_tokens"]}
    stop_reason = resp.get("stop_reason")
    if not isinstance(stop_reason, str):
        stop_reason = ""
    finish = {"tool_use": "tool_calls", "max_tokens": "length", "end_turn": "stop",
              "stop_sequence": "stop", "refusal": "content_filter"}.get(stop_reason)
    return {
        "id": resp.get("id", "pool-chat"),
        "object": "chat.completion",
        "model": resp.get("model", model),
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        "usage": chat_usage,
    }


def _chat_tools_to_responses(body: dict, model: str) -> dict:
    messages = body.get("messages") or []
    instructions: list[str] = []
    inp: list[dict[str, Any]] = []
    for msg in messages:
        role, content = msg.get("role"), msg.get("content")
        if role in ("system", "developer"):
            if isinstance(content, str) and content:
                instructions.append(content)
            continue
        if role == "tool":
            inp.append(
                {
                    "type": "function_call_output",
                    "call_id": str(msg.get("tool_call_id") or ""),
                    "output": content if isinstance(content, str) else json.dumps(content, default=str),
                }
            )
            continue
        if isinstance(content, list):
            text = "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
        else:
            text = content if isinstance(content, str) else ""
        if text:
            inp.append({"role": role, "content": text})
        for call in msg.get("tool_calls") or []:
            fn = call.get("function") or {}
            inp.append(
                {
                    "type": "function_call",
                    "call_id": str(call.get("id") or ""),
                    "name": str(fn.get("name") or ""),
                    "arguments": str(fn.get("arguments") or "{}"),
                }
            )
    out: dict[str, Any] = {"model": model, "input": inp, "instructions": "\n\n".join(instructions)}
    if body.get("tools"):
        r_tools = []
        for tool in body["tools"]:
            if tool.get("type") != "function":
                raise ValueError("only function tools are supported")
            fn = tool["function"]
            r_tools.append(
                {
                    "type": "function",
                    "name": fn["name"],
                    "description": fn.get("description", ""),
                    "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
                }
            )
        if r_tools:
            out["tools"] = r_tools
    choice = body.get("tool_choice")
    if isinstance(choice, str):
        out["tool_choice"] = choice
    elif isinstance(choice, dict) and choice.get("type") == "function":
        out["tool_choice"] = {"type": "function", "name": choice["function"]["name"]}
    return out


def _responses_to_chat_reply(resp: dict, model: str) -> dict:
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    for item in resp.get("output") or []:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        if itype == "message":
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "output_text":
                    texts.append(str(c.get("text") or ""))
        elif itype == "function_call":
            calls.append(
                {
                    "id": str(item.get("call_id") or item.get("id") or f"call_{len(calls) + 1}"),
                    "type": "function",
                    "function": {"name": str(item.get("name") or ""), "arguments": str(item.get("arguments") or "{}")},
                }
            )
    text = "".join(texts)
    message: dict[str, Any] = {"role": "assistant", "content": text or None}
    if calls:
        message["tool_calls"] = calls
    usage = resp.get("usage") or {}
    inp_toks = int(usage.get("input_tokens") or 0)
    out_toks = int(usage.get("output_tokens") or 0)
    tot_toks = int(usage.get("total_tokens") or (inp_toks + out_toks))
    finish = "tool_calls" if calls else ("length" if resp.get("status") == "incomplete" else "stop")
    return {
        "id": resp.get("id", "pool-chat"),
        "object": "chat.completion",
        "model": resp.get("model", model),
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        "usage": {"prompt_tokens": inp_toks, "completion_tokens": out_toks, "total_tokens": tot_toks},
    }


def _responses_to_chat_body(body: dict, target_model: str) -> dict:
    messages: list[dict[str, Any]] = []
    instr = body.get("instructions")
    if isinstance(instr, str) and instr.strip():
        messages.append({"role": "system", "content": instr})
    raw_input = body.get("input")
    if isinstance(raw_input, str):
        messages.append({"role": "user", "content": raw_input})
    elif isinstance(raw_input, list):
        pending_calls: list[dict[str, Any]] = []

        def flush_calls() -> None:
            if pending_calls:
                messages.append({"role": "assistant", "content": None, "tool_calls": list(pending_calls)})
                pending_calls.clear()

        for item in raw_input:
            if isinstance(item, str):
                flush_calls()
                messages.append({"role": "user", "content": item})
                continue
            if not isinstance(item, dict):
                continue
            itype = item.get("type")
            if itype == "function_call":
                pending_calls.append(
                    {
                        "id": str(item.get("call_id") or item.get("id") or f"call_{len(pending_calls) + 1}"),
                        "type": "function",
                        "function": {"name": str(item.get("name") or ""), "arguments": str(item.get("arguments") or "{}")},
                    }
                )
            elif itype == "function_call_output":
                flush_calls()
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(item.get("call_id") or ""),
                        "content": str(item.get("output") or ""),
                    }
                )
            else:
                flush_calls()
                role = item.get("role") or "user"
                content = item.get("content")
                if isinstance(content, list):
                    content = "".join(
                        str(c.get("text") or "")
                        for c in content
                        if isinstance(c, dict) and c.get("type") in ("input_text", "output_text", "text")
                    )
                messages.append({"role": role, "content": content or ""})
        flush_calls()
    out: dict[str, Any] = {
        "model": target_model,
        "messages": messages,
        "max_tokens": body.get("max_output_tokens") or body.get("max_tokens") or 4096,
    }
    if body.get("tools"):
        chat_tools = []
        for t in body["tools"]:
            if not isinstance(t, dict):
                continue
            if t.get("type") == "function" and "function" in t:
                chat_tools.append(t)
            elif t.get("type") == "function" and "name" in t:
                chat_tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": t["name"],
                            "description": t.get("description", ""),
                            "parameters": t.get("parameters", {"type": "object", "properties": {}}),
                        },
                    }
                )
        if chat_tools:
            out["tools"] = chat_tools
    if "tool_choice" in body:
        tc = body["tool_choice"]
        if isinstance(tc, str):
            out["tool_choice"] = tc
        elif isinstance(tc, dict) and tc.get("type") == "function":
            name = tc.get("name") or (tc.get("function") or {}).get("name")
            if name:
                out["tool_choice"] = {"type": "function", "function": {"name": name}}
    return out


def _chat_reply_to_responses(chat_reply: dict, model: str) -> dict:
    choice = (chat_reply.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    output: list[dict[str, Any]] = []
    text = msg.get("content")
    if isinstance(text, str) and text:
        output.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        output.append(
            {
                "type": "function_call",
                "call_id": tc.get("id") or "call_1",
                "name": fn.get("name") or "",
                "arguments": fn.get("arguments") or "{}",
            }
        )
    usage = chat_reply.get("usage") or {}
    finish = choice.get("finish_reason")
    if not isinstance(finish, str):
        finish = ""
    status = {"stop": "completed", "tool_calls": "completed",
              "length": "incomplete", "content_filter": "incomplete"}.get(finish, "failed")
    terminal_details: dict[str, Any] = {}
    if status == "incomplete":
        terminal_details["incomplete_details"] = chat_reply.get("incomplete_details") or {
            "reason": "max_output_tokens" if finish == "length" else "content_filter",
        }
    elif status == "failed":
        terminal_details["error"] = chat_reply.get("error") or {
            "code": "invalid_finish_reason",
            "message": "Upstream chat reply did not provide a supported completion reason.",
        }
    return {
        "id": chat_reply.get("id", "resp_pool"),
        "object": "response",
        "status": status,
        **terminal_details,
        "model": chat_reply.get("model", model),
        "output": output,
        "usage": {
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
        },
    }


def _anthropic_to_chat_body(body: dict, target_model: str) -> dict:
    messages: list[dict[str, Any]] = []
    sys_val = body.get("system")
    if isinstance(sys_val, str) and sys_val:
        messages.append({"role": "system", "content": sys_val})
    elif isinstance(sys_val, list):
        sys_txt = "\n\n".join(b.get("text", "") for b in sys_val if isinstance(b, dict) and b.get("type") == "text")
        if sys_txt:
            messages.append({"role": "system", "content": sys_txt})
    for msg in body.get("messages") or []:
        role = msg.get("role") or "user"
        content = msg.get("content")
        if isinstance(content, str):
            messages.append({"role": role, "content": content})
            continue
        if not isinstance(content, list):
            continue
        texts: list[str] = []
        calls: list[dict[str, Any]] = []
        tool_results: list[dict[str, Any]] = []
        for blk in content:
            if not isinstance(blk, dict):
                continue
            btype = blk.get("type")
            if btype == "text":
                texts.append(str(blk.get("text") or ""))
            elif btype == "tool_use":
                calls.append(
                    {
                        "id": str(blk.get("id") or f"call_{len(calls) + 1}"),
                        "type": "function",
                        "function": {"name": str(blk.get("name") or ""), "arguments": json.dumps(blk.get("input") or {})},
                    }
                )
            elif btype == "tool_result":
                rc = blk.get("content")
                if isinstance(rc, list):
                    rc = "\n".join(str(x.get("text") or "") for x in rc if isinstance(x, dict))
                tool_results.append({"role": "tool", "tool_call_id": str(blk.get("tool_use_id") or ""), "content": str(rc or "")})
        if tool_results:
            messages.extend(tool_results)
        if texts or calls:
            entry: dict[str, Any] = {"role": role, "content": "".join(texts) or None}
            if calls:
                entry["tool_calls"] = calls
            messages.append(entry)
    out: dict[str, Any] = {
        "model": target_model,
        "messages": messages,
        "max_tokens": body.get("max_tokens") or 4096,
    }
    if body.get("tools"):
        out["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
                },
            }
            for t in body["tools"]
            if isinstance(t, dict) and t.get("name")
        ]
    tc = body.get("tool_choice")
    if isinstance(tc, dict):
        tt = tc.get("type")
        if tt in ("auto", "none"):
            out["tool_choice"] = tt
        elif tt == "any":
            out["tool_choice"] = "required"
        elif tt == "tool" and tc.get("name"):
            out["tool_choice"] = {"type": "function", "function": {"name": tc["name"]}}
    return out


def _chat_reply_to_anthropic(chat_reply: dict, model: str) -> dict:
    choice = (chat_reply.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content: list[dict[str, Any]] = []
    if msg.get("content"):
        content.append({"type": "text", "text": str(msg["content"])})
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            parsed_args = json.loads(fn.get("arguments") or "{}")
            if not isinstance(parsed_args, dict):
                parsed_args = {"value": parsed_args}
        except ValueError:
            parsed_args = {}
        content.append(
            {
                "type": "tool_use",
                "id": tc.get("id") or "call_1",
                "name": fn.get("name") or "",
                "input": parsed_args,
            }
        )
    usage = chat_reply.get("usage") or {}
    stop_reason = {"tool_calls": "tool_use", "length": "max_tokens"}.get(choice.get("finish_reason"), "end_turn")
    return {
        "id": chat_reply.get("id", "msg_pool"),
        "type": "message",
        "role": "assistant",
        "model": chat_reply.get("model", model),
        "content": content,
        "stop_reason": stop_reason,
        "usage": {
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
        },
    }


def _chat_reply_to_anthropic_events(chat_reply: dict, model: str) -> list[dict]:
    msg = _chat_reply_to_anthropic(chat_reply, model)
    events: list[dict] = [
        {
            "type": "message_start",
            "message": {
                "id": msg["id"],
                "type": "message",
                "role": "assistant",
                "model": msg["model"],
                "content": [],
                "stop_reason": None,
                "usage": {"input_tokens": msg["usage"]["input_tokens"], "output_tokens": 0},
            },
        }
    ]
    for idx, blk in enumerate(msg.get("content") or []):
        if blk.get("type") == "text":
            events.append({"type": "content_block_start", "index": idx, "content_block": {"type": "text", "text": ""}})
            events.append(
                {
                    "type": "content_block_delta",
                    "index": idx,
                    "delta": {"type": "text_delta", "text": blk.get("text", "")},
                }
            )
            events.append({"type": "content_block_stop", "index": idx})
        elif blk.get("type") == "tool_use":
            events.append(
                {
                    "type": "content_block_start",
                    "index": idx,
                    "content_block": {"type": "tool_use", "id": blk["id"], "name": blk["name"], "input": {}},
                }
            )
            events.append(
                {
                    "type": "content_block_delta",
                    "index": idx,
                    "delta": {"type": "input_json_delta", "partial_json": json.dumps(blk.get("input") or {})},
                }
            )
            events.append({"type": "content_block_stop", "index": idx})
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": msg["stop_reason"], "stop_sequence": None},
            "usage": {"output_tokens": msg["usage"]["output_tokens"]},
        }
    )
    events.append({"type": "message_stop"})
    return events


# ------------------------------------------------------------------------------ unified v2 router --
def _usage_total(usage: Optional[dict], fallback_tokens: int) -> int:
    if not isinstance(usage, dict):
        return fallback_tokens
    tot = usage.get("total_tokens")
    if isinstance(tot, int) and tot > 0:
        return tot
    inp = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
    out = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
    return (inp + out) if (inp + out) > 0 else fallback_tokens


def _extract_anthropic_usage(resp: dict) -> dict[str, int]:
    u = resp.get("usage") or {}
    inp = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    out = int(u.get("output_tokens") or 0)
    return {"prompt_tokens": inp, "completion_tokens": out, "total_tokens": inp + out}


def _extract_responses_usage(resp: dict) -> dict[str, int]:
    u = resp.get("usage") or {}
    inp = int(u.get("input_tokens") or 0)
    out = int(u.get("output_tokens") or 0)
    tot = int(u.get("total_tokens") or (inp + out))
    return {"prompt_tokens": inp, "completion_tokens": out, "total_tokens": tot}


def _live_pool_availability(providers: Any) -> dict[str, float]:
    """Query pool availability when configured without breaking offline unit tests that mock callers."""
    avail: dict[str, float] = {}
    has_auth_file = (r2.hermes_home() / "auth.json").is_file()
    for prov in sorted({str(p) for p in providers if p and p != "gemini"}):
        try:
            pool = load_pool(prov)
        except PoolExhausted:
            if has_auth_file:
                avail[prov] = 0.0
            continue
        except Exception:
            continue
        try:
            if not pool.has_credentials():
                if has_auth_file:
                    avail[prov] = 0.0
                continue
            entries = list(pool.entries())
            if entries:
                usable = sum(1 for e in entries if getattr(e, "last_status", None) not in ("exhausted", "dead"))
                avail[prov] = round(usable / len(entries), 4)
        except Exception:
            pass
    return avail


def _run_routed(
    *,
    tier: Optional[str],
    model: Optional[str],
    provider: Optional[str],
    ctx: Any,
    est_prompt_tokens: int,
    auto_failover: bool,
    needs_tools: bool = False,
    min_context_tokens: int = 0,
    reroute_on_policy_block: Optional[bool] = None,
    out_route: Optional[dict] = None,
    invoke: Callable[[Any, dict], tuple[Any, dict]],
) -> tuple[Any, dict]:
    cfg = r2.load_router_config()
    breaker, _, token_ledger = _router_state()
    policy_reroute = cfg.reroute_on_policy_block if reroute_on_policy_block is None else bool(reroute_on_policy_block)
    pacing = r2.read_pacing_snapshot(stale_seconds=cfg.pacing_stale_seconds)
    managed_cfg = _managed_config_safe()

    effective_tier, effective_model, enforced_from, tier_reason = r2.enforce_tier_policy(
        tier, model, ctx, cfg
    )
    if enforced_from is not None and not auto_failover:
        auto_failover = True

    res_id = secrets.token_hex(8)
    token_ledger.check_and_reserve(
        res_id,
        ctx,
        est_prompt_tokens,
        max_self_work_share=cfg.self_work_max_share,
    )

    preferred_prov = None
    if provider and provider != "auto":
        preferred_prov = canonical_provider(provider)

    def build_candidates(excluded_provs: set[str], cross_provider: bool) -> list[Any]:
        if not cross_provider and effective_model:
            prov = preferred_prov or r2.infer_model_provider(effective_model) or "anthropic"
            specs = [
                r2.RouteSpec(
                    prov,
                    effective_model,
                    "metered" if prov == "gemini" else "subscription",
                    context_tokens=1_000_000 if prov in ("anthropic", "gemini") else 272_000,
                )
            ]
        elif not cross_provider and preferred_prov:
            all_specs = r2.build_tier_candidates(effective_tier, managed_cfg, include_gemini=(preferred_prov == "gemini"))
            specs = [s for s in all_specs if s.provider == preferred_prov]
            if not specs:
                fallback_m = DEFAULT_MODELS.get((preferred_prov, effective_tier))
                if fallback_m:
                    specs = [r2.RouteSpec(preferred_prov, fallback_m, "metered" if preferred_prov == "gemini" else "subscription")]
        else:
            specs = r2.build_tier_candidates(effective_tier, managed_cfg, include_gemini=True)
        avail = _live_pool_availability(s.provider for s in specs)
        return r2.score_candidates(
            specs,
            tier=effective_tier,
            ctx=ctx,
            cfg=cfg,
            pacing=pacing,
            breaker=breaker,
            pool_availability=avail,
            excluded_providers=excluded_provs,
            preferred_provider=preferred_prov,
            min_context_tokens=min_context_tokens,
            needs_tools=needs_tools,
        )

    excluded_provs: set[str] = set()
    cross = auto_failover
    tried_models: list[str] = []
    tried_details: list[str] = []
    rerouted_from: Optional[str] = None
    reroute_reason: Optional[str] = None
    spend_cap_exc: Optional[Exception] = None
    last_exc: Optional[BaseException] = None
    any_shed = False
    shed_reason = "background_shed_low_headroom"

    try:
        while True:
            scored = build_candidates(excluded_provs, cross)
            for item in scored:
                if not item.eligible and (
                    item.skip_reason.startswith("background_shed_")
                    or item.skip_reason.startswith("reserved_interactive_floor_")
                ):
                    any_shed = True
                    shed_reason = item.skip_reason
            eligible = [item for item in scored if item.eligible]
            if not eligible:
                break

            made_progress = False
            for item in eligible:
                spec = item.route
                if spec.model in tried_models and spec.provider in excluded_provs:
                    continue
                attempt_route: dict[str, Any] = {
                    "provider": spec.provider,
                    "model": spec.model,
                    "tier": effective_tier,
                    "workload": ctx.workload,
                }
                try:
                    result, usage = invoke(spec, attempt_route)
                    breaker.record_success(spec.provider, spec.model)
                    toks = _usage_total(usage, est_prompt_tokens)
                    token_ledger.commit(res_id, ctx=ctx, tier=effective_tier, provider=spec.provider, total_tokens=toks)
                    attempt_route["tier"] = effective_tier
                    attempt_route["workload"] = ctx.workload
                    attempt_route["fallback_from"] = tried_models[0] if tried_models else None
                    if enforced_from is not None:
                        attempt_route["tier_enforced_from"] = enforced_from
                        attempt_route["tier_enforcement_reason"] = tier_reason
                    if rerouted_from is not None:
                        attempt_route["rerouted_from"] = rerouted_from
                        attempt_route["reroute_reason"] = reroute_reason
                    return result, attempt_route
                except ContentPolicyBlocked as exc:
                    last_exc = exc
                    rerouted_from = rerouted_from or f"{spec.provider}/{spec.model}"
                    reroute_reason = "content_policy_blocked"
                    tried_models.append(spec.model)
                    tried_details.append(f"{spec.provider}/{spec.model}:content_policy_blocked")
                    excluded_provs.add(spec.provider)
                    if not policy_reroute:
                        raise
                    # Expand across remaining providers (Anthropic -> Gemini) on safety refusal.
                    cross = True
                    made_progress = True
                    break
                except SpendCapExceeded as exc:
                    last_exc = exc
                    spend_cap_exc = exc
                    tried_models.append(spec.model)
                    tried_details.append(f"{spec.provider}/{spec.model}:spend_cap")
                    excluded_provs.add("gemini")
                    if not cross:
                        raise
                    made_progress = True
                    break
                except PoolExhausted as exc:
                    last_exc = exc
                    is_spend_wall = r2.is_provider_spend_cap_error(exc)
                    breaker.record_failure(
                        spec.provider,
                        "spend_cap" if is_spend_wall else "quota",
                        model=None if is_spend_wall else spec.model,
                        retry_after=r2.extract_retry_after(exc),
                        message=str(exc),
                    )
                    tried_models.append(spec.model)
                    tried_details.append(f"{spec.provider}/{spec.model}:{'spend_cap' if is_spend_wall else exc.reason}")
                    if is_spend_wall:
                        excluded_provs.add(spec.provider)
                        if not cross:
                            raise
                        made_progress = True
                        break
                    if not cross and spec.provider == "anthropic":
                        # Same-provider tier fallback (e.g., Fable -> Opus) stays within provider.
                        continue
                    if not cross:
                        raise
                    # In cross-provider failover, move to remaining providers cleanly.
                    if all(c.route.provider != spec.provider or c.route.model in tried_models for c in eligible):
                        excluded_provs.add(spec.provider)
                    continue
                except Exception as exc:
                    if is_policy_block_error(exc):
                        last_exc = exc
                        rerouted_from = rerouted_from or f"{spec.provider}/{spec.model}"
                        reroute_reason = "content_policy_blocked"
                        tried_models.append(spec.model)
                        tried_details.append(f"{spec.provider}/{spec.model}:content_policy_blocked")
                        excluded_provs.add(spec.provider)
                        if not policy_reroute:
                            raise
                        cross = True
                        made_progress = True
                        break
                    transient = is_transient_5xx_error(exc)
                    auth = is_auth_error(exc)
                    quota = is_quota_error(exc)
                    if transient or auth or quota:
                        last_exc = exc
                        is_spend_wall = r2.is_provider_spend_cap_error(exc)
                        kind = "spend_cap" if is_spend_wall else ("5xx" if transient and not quota else ("auth" if auth else "quota"))
                        breaker.record_failure(
                            spec.provider,
                            kind,
                            model=None if is_spend_wall else spec.model,
                            retry_after=r2.extract_retry_after(exc),
                            message=str(exc),
                        )
                        tried_models.append(spec.model)
                        tried_details.append(f"{spec.provider}/{spec.model}:{kind}")
                        if not cross:
                            raise
                        excluded_provs.add(spec.provider)
                        made_progress = True
                        break
                    raise
            if not made_progress:
                break

        if spend_cap_exc is not None and not any(d.endswith(":quota") for d in tried_details):
            raise spend_cap_exc
        if any_shed and not tried_models:
            raise HeadroomReserved(
                f"workload {ctx.workload!r} shed: subscription pool headroom below floor ({shed_reason})",
                reason=shed_reason,
            )
        if spend_cap_exc is not None:
            raise spend_cap_exc
        if reroute_reason == "content_policy_blocked" and not [d for d in tried_details if not d.endswith(":content_policy_blocked")]:
            raise ContentPolicyBlocked(
                f"safety/content policy blocked across tried routes ({', '.join(tried_details)}): {last_exc}",
                provider=rerouted_from or "",
                model=effective_model or "",
            ) from last_exc
        detail = ", ".join(tried_models) or "none available"
        raise PoolExhausted(f"every route refused (tried: {detail}); {last_exc}") from last_exc
    except BaseException as exc:
        token_ledger.release(res_id)
        if out_route is not None:
            out_route.setdefault("tier", effective_tier)
            out_route.setdefault("workload", ctx.workload)
            if tried_models:
                out_route["tried"] = list(tried_models)
            if getattr(exc, "reason", None):
                out_route["reason"] = exc.reason
        raise


def _invoke_chat_payload(spec: Any, chat_body: dict, route: dict, *, allow_5xx: bool, policy_reroute: bool) -> tuple[dict, dict]:
    prov, model = spec.provider, spec.model
    route.setdefault("provider", prov)
    route.setdefault("model", model)
    has_tools = bool(chat_body.get("tools")) or any(
        isinstance(m, dict) and (m.get("role") == "tool" or m.get("tool_calls"))
        for m in (chat_body.get("messages") or [])
    )
    if prov == "anthropic":
        if has_tools:
            anth_body = _chat_tools_to_anthropic(chat_body, model)
        else:
            anth_body = _chat_to_anthropic(
                chat_body.get("messages") or [],
                int(chat_body.get("max_tokens") or chat_body.get("max_completion_tokens") or 4096),
                model,
            )
            if "thinking" in chat_body:
                anth_body["thinking"] = chat_body["thinking"]
        resp = anthropic_messages(
            anth_body,
            route=route,
            allow_5xx_retry=allow_5xx,
            reroute_on_policy_block=policy_reroute,
        )
        chat_reply = _anthropic_tool_chat_reply(resp, model)
        chat_reply["_anthropic_stop_reason"] = resp.get("stop_reason")
        return chat_reply, chat_reply.get("usage") or {}
    if prov in ("openai-codex", "xai-oauth"):
        fn = codex_responses if prov == "openai-codex" else xai_responses
        if has_tools:
            resp_body = _chat_tools_to_responses(chat_body, model)
        else:
            resp_body = _chat_to_responses(chat_body.get("messages") or [], model)
        resp = fn(
            resp_body,
            route=route,
            allow_5xx_retry=allow_5xx,
            reroute_on_policy_block=policy_reroute,
        )
        chat_reply = _responses_to_chat_reply(resp, model)
        return chat_reply, chat_reply.get("usage") or {}
    if prov == "gemini":
        g_body = dict(chat_body, model=model)
        chat_reply = gemini_chat(
            g_body,
            route=route,
            allow_5xx_retry=allow_5xx,
            reroute_on_policy_block=policy_reroute,
        )
        return chat_reply, chat_reply.get("usage") or {}
    raise ValueError(f"unsupported provider {prov!r}")


def complete(
    messages: list,
    *,
    provider: str = "anthropic",
    model: Optional[str] = None,
    tier: Optional[str] = None,
    max_tokens: int = 4096,
    thinking: Optional[dict] = None,
    workload: Optional[str] = None,
    source: Optional[str] = None,
    interactive: Optional[bool] = None,
    deep_reason: Optional[str] = None,
    escalated: bool = False,
    auto_failover: Optional[bool] = None,
    reroute_on_policy_block: Optional[bool] = None,
) -> dict:
    """One chat turn on the pool / v2 router. Returns {text, provider, model, route, ...}."""
    canon_prov = canonical_provider(provider)
    if model and (str(model) == "auto" or str(model).startswith("class:")):
        canon_prov = "auto"
    ctx = r2.classify_workload(
        workload=workload,
        source=source,
        interactive=interactive,
        deep_reason=deep_reason,
        escalated=escalated,
    )
    cfg = r2.load_router_config()
    policy_reroute = cfg.reroute_on_policy_block if reroute_on_policy_block is None else bool(reroute_on_policy_block)
    is_auto = bool(auto_failover) if auto_failover is not None else (canon_prov == "auto")
    effective_tier, effective_model, enforced_from, _ = r2.enforce_tier_policy(
        tier, model, ctx, cfg
    )

    # Preserve legacy single-provider behavior when invoked directly without v2 triggers and without workload restrictions.
    pacing = r2.read_pacing_snapshot(stale_seconds=cfg.pacing_stale_seconds)
    has_pacing = bool(pacing.get(canon_prov) and not pacing[canon_prov].stale) if canon_prov != "auto" else False
    need_v2_loop = (
        is_auto
        or canon_prov in ("xai-oauth", "gemini")
        or enforced_from is not None
        or ctx.is_self_work
        or not ctx.is_interactive
        or has_pacing
        or canon_prov == "openai-codex"
    )
    if not need_v2_loop:
        resolved = resolve_model(canon_prov, effective_model, effective_tier)
        models = [resolved] if effective_model else (managed_routes() or {}).get((canon_prov, effective_tier), [resolved])
        failed: list[str] = []
        for candidate in models:
            route: dict = {}
            try:
                if canon_prov == "anthropic":
                    body = _chat_to_anthropic(messages, max_tokens, candidate)
                    if thinking is not None:
                        body["thinking"] = thinking
                    resp = anthropic_messages(body, route=route)
                    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
                else:
                    resp = codex_responses(_chat_to_responses(messages, candidate), route=route)
                    text = "".join(
                        c.get("text", "")
                        for it in resp.get("output", [])
                        if it.get("type") == "message"
                        for c in it.get("content", [])
                        if c.get("type") == "output_text"
                    )
            except PoolExhausted as exc:
                failed.append(candidate)
                if len(failed) == len(models):
                    raise PoolExhausted(f"every subscription model refused (tried: {', '.join(failed)}); {exc}") from exc
                continue
            result: dict[str, Any] = {
                "text": text,
                "provider": canon_prov,
                "model": candidate,
                "route": route,
                "fallback_from": failed[0] if failed else None,
            }
            if canon_prov == "anthropic":
                result["stop_reason"] = resp.get("stop_reason")
            return result
        raise PoolExhausted(f"no subscription models available for {canon_prov}/{effective_tier}")

    est_tokens = r2.estimate_messages_tokens(messages)
    chat_body: dict[str, Any] = {"messages": messages, "max_tokens": max_tokens}
    if thinking is not None:
        chat_body["thinking"] = thinking

    def invoke(spec: Any, route: dict) -> tuple[dict, dict]:
        allow_5xx = is_auto or (enforced_from is not None)
        if spec.provider == "anthropic":
            body = _chat_to_anthropic(messages, max_tokens, spec.model)
            if thinking is not None:
                body["thinking"] = thinking
            resp = anthropic_messages(
                body,
                route=route,
                allow_5xx_retry=allow_5xx,
                reroute_on_policy_block=policy_reroute,
            )
            txt = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
            usage = _extract_anthropic_usage(resp)
            out = {"text": txt, "provider": "anthropic", "model": spec.model, "stop_reason": resp.get("stop_reason"), "usage": usage}
            return out, usage
        if spec.provider in ("openai-codex", "xai-oauth"):
            fn = codex_responses if spec.provider == "openai-codex" else xai_responses
            resp = fn(
                _chat_to_responses(messages, spec.model),
                route=route,
                allow_5xx_retry=allow_5xx,
                reroute_on_policy_block=policy_reroute,
            )
            txt = "".join(
                c.get("text", "")
                for it in resp.get("output", [])
                if it.get("type") == "message"
                for c in it.get("content", [])
                if c.get("type") == "output_text"
            )
            usage = _extract_responses_usage(resp)
            out = {"text": txt, "provider": spec.provider, "model": spec.model, "usage": usage}
            return out, usage
        if spec.provider == "gemini":
            g_resp = gemini_chat(
                dict(chat_body, model=spec.model),
                route=route,
                allow_5xx_retry=True,
                reroute_on_policy_block=policy_reroute,
            )
            msg = ((g_resp.get("choices") or [{}])[0]).get("message") or {}
            txt = str(msg.get("content") or "")
            usage = g_resp.get("usage") or {}
            out = {"text": txt, "provider": "gemini", "model": spec.model, "usage": usage}
            return out, usage
        raise ValueError(f"unsupported provider {spec.provider!r}")

    target_tier = tier
    if not target_tier and (not effective_model or str(effective_model).startswith("class:") or effective_model == "auto"):
        target_tier = "standard" if not str(effective_model or "").startswith("class:") else str(effective_model)[6:]
    concrete_model = None if (not model or str(model).startswith("class:") or model == "auto") else model

    res, route_meta = _run_routed(
        tier=target_tier,
        model=concrete_model,
        provider=canon_prov,
        ctx=ctx,
        est_prompt_tokens=est_tokens,
        auto_failover=is_auto,
        reroute_on_policy_block=policy_reroute,
        invoke=invoke,
    )
    res["route"] = route_meta
    res["fallback_from"] = route_meta.get("fallback_from")
    res["tier"] = route_meta.get("tier")
    if route_meta.get("rerouted_from"):
        res["rerouted_from"] = route_meta["rerouted_from"]
        res["reroute_reason"] = route_meta["reroute_reason"]
    if route_meta.get("tier_enforced_from"):
        res["tier_enforced_from"] = route_meta["tier_enforced_from"]
        res["tier_enforcement_reason"] = route_meta["tier_enforcement_reason"]
    return res


class _Completions:
    def __init__(self, provider, model, tier):
        self._p, self._m, self._t = provider, model, tier

    def create(self, *, messages, model=None, max_tokens=None, max_completion_tokens=None, **extra):
        r = complete(
            messages,
            provider=self._p,
            model=model or self._m,
            tier=self._t,
            max_tokens=max_tokens or max_completion_tokens or 4096,
            workload=extra.get("workload"),
            source=extra.get("source"),
            interactive=extra.get("interactive"),
            deep_reason=extra.get("deep_reason"),
            auto_failover=extra.get("auto_failover"),
        )
        return NS(
            model=r["model"],
            route=r["route"],
            choices=[NS(index=0, finish_reason="stop", message=NS(role="assistant", content=r["text"]))],
        )


def client(provider: str = "anthropic", *, model: Optional[str] = None, tier: Optional[str] = None):
    """OpenAI-shaped client (``.chat.completions.create(messages=...)``) on the pool for ``provider``."""
    return NS(chat=NS(completions=_Completions(canonical_provider(provider), model, tier)))


# ------------------------------------------------------------------------------------------------------ serve --
def _auto_failover_flag(headers: Optional[Any] = None, body: Optional[dict] = None) -> bool:
    if isinstance(body, dict):
        model = str(body.get("model") or "").strip().lower()
        if model == "auto" or model.startswith("class:"):
            return True
        if body.get("auto_failover") is True:
            return True
        hr = body.get("hermes_routing")
        if isinstance(hr, dict) and hr.get("auto_failover") is True:
            return True
    if headers is not None and hasattr(headers, "get"):
        val = str(headers.get("X-Hermes-Auto-Failover") or headers.get("x-hermes-auto-failover") or "").strip().lower()
        if val in ("1", "true", "yes"):
            return True
    return False


def _policy_reroute_flag(headers: Optional[Any] = None, body: Optional[dict] = None) -> Optional[bool]:
    if headers is not None and hasattr(headers, "get"):
        val = str(headers.get("X-Hermes-No-Reroute") or headers.get("x-hermes-no-reroute") or "").strip().lower()
        if val in ("1", "true", "yes"):
            return False
    if isinstance(body, dict) and body.get("reroute_on_policy_block") is False:
        return False
    return None


def _response_format_instruction(response_format: Any) -> Optional[str]:
    """Prompt fallback for subscription APIs, independent of model/SDK capabilities.

    This conveys the schema; it is not constrained decoding or output validation.
    Gemini also keeps its native response_format passthrough.
    """
    if response_format is None:
        return None
    if not isinstance(response_format, dict):
        raise ValueError("response_format must be an object")
    kind = response_format.get("type")
    if kind == "text":
        return None
    instruction = "Return only valid JSON, with no markdown fences or surrounding commentary."
    if kind == "json_object":
        return instruction + " The response must be a JSON object."
    if kind != "json_schema":
        raise ValueError("response_format.type must be text, json_object or json_schema")
    spec = response_format.get("json_schema")
    if not isinstance(spec, dict) or not isinstance(spec.get("schema"), dict):
        raise ValueError("response_format.json_schema.schema must be an object")
    schema = json.dumps(spec["schema"], sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return instruction + " The response must conform to this JSON Schema:\n" + schema


def _chat_completions(body: dict, route: dict, *, headers: Optional[Any] = None) -> dict:
    raw_model = body.get("model")
    messages = body.get("messages") or []
    if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
        raise ValueError("messages must be a list of objects")
    instruction = _response_format_instruction(body.get("response_format"))
    if instruction:
        # Copy once at the boundary so legacy, routed/failover and tool paths all
        # see the same constraint without mutating the caller's conversation.
        messages = [*messages, {"role": "system", "content": instruction}]
        body = dict(body, messages=messages)

    ctx = r2.classify_workload(headers=headers, body=body)
    cfg = r2.load_router_config()
    is_class_or_auto = bool(raw_model and (str(raw_model) == "auto" or str(raw_model).startswith("class:")))
    auto_failover = _auto_failover_flag(headers, body)
    policy_reroute = _policy_reroute_flag(headers, body)
    tool_request = "tools" in body or "tool_choice" in body or any(
        m.get("role") == "tool" or m.get("tool_calls") for m in messages
    )

    # Preserve legacy explicit-model contracts (e.g. test_chat_tools.py and test_tier_fallback.py)
    if not is_class_or_auto and not auto_failover:
        model = raw_model or resolve_model("openai-codex")
        prov = r2.infer_model_provider(model) or ("anthropic" if str(model).startswith("claude") else "openai-codex")
        _, _, enforced_from, _ = r2.enforce_tier_policy(None, model, ctx, cfg)
        if enforced_from is None and ctx.is_interactive and not ctx.is_self_work:
            if tool_request:
                if prov == "openai-codex":
                    raise ValueError("tools are not supported on this route")
                if prov == "anthropic":
                    model = resolve_model("anthropic", model)
                    try:
                        translated = _chat_tools_to_anthropic(body, model)
                    except (KeyError, TypeError, AttributeError) as exc:
                        raise ValueError(f"invalid function tool request: {exc}") from exc
                    return _anthropic_tool_chat_reply(
                        anthropic_messages(translated, route=route),
                        model,
                    )
                if prov == "gemini":
                    return gemini_chat(dict(body, model=model), route=route)
            else:
                if prov in ("anthropic", "openai-codex") and not _pacing_entry_for(prov):
                    r = complete(
                        messages,
                        provider=prov,
                        model=model,
                        max_tokens=body.get("max_tokens") or body.get("max_completion_tokens") or 4096,
                    )
                    route.update(r["route"])
                    reply = {
                        "id": "pool-chat",
                        "object": "chat.completion",
                        "model": r["model"],
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": r["text"]}}],
                        "usage": r.get("usage") or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    }
                    return reply

    if tool_request:
        # Validate tool chat structure cleanly when Anthropic/tools are translated.
        for tool in body.get("tools") or []:
            if tool.get("type") != "function":
                raise ValueError("only function tools are supported")
        # Validate messages early for invalid shapes.
        _chat_tools_to_anthropic(body, "validation-check")

    est_tokens = r2.estimate_messages_tokens(messages)
    min_ctx = est_tokens if est_tokens > 250_000 else 0
    requested_tier = str(raw_model)[6:] if str(raw_model or "").startswith("class:") else None
    concrete_model = None if (not raw_model or is_class_or_auto) else str(raw_model)
    preferred_provider = r2.infer_model_provider(concrete_model) if concrete_model else "auto"

    clean_body = {k: v for k, v in body.items() if k != "hermes_routing"}
    reply, route_meta = _run_routed(
        tier=requested_tier,
        model=concrete_model,
        provider=preferred_provider or "auto",
        ctx=ctx,
        est_prompt_tokens=est_tokens,
        auto_failover=is_class_or_auto or auto_failover,
        needs_tools=tool_request,
        min_context_tokens=min_ctx,
        reroute_on_policy_block=policy_reroute,
        out_route=route,
        invoke=lambda spec, r_info: _invoke_chat_payload(
            spec,
            clean_body,
            r_info,
            allow_5xx=is_class_or_auto or auto_failover,
            policy_reroute=cfg.reroute_on_policy_block if policy_reroute is None else policy_reroute,
        ),
    )
    reply.pop("_anthropic_stop_reason", None)
    route.update(route_meta)
    return reply


def _response_terminal(resp: dict) -> dict:
    """Fail closed when a buffered Responses reply lacks a supported terminal status."""
    terminal = dict(resp)
    if terminal.get("status") not in ("completed", "incomplete", "failed"):
        terminal["status"] = "failed"
        terminal["error"] = {
            "code": "invalid_response_status",
            "message": "Upstream response did not provide a supported terminal status.",
        }
    elif terminal["status"] == "failed" and not terminal.get("error"):
        terminal["error"] = {"code": "server_error", "message": "Upstream response failed."}
    return terminal


def _responses_to_sse_events(resp: dict) -> list[dict]:
    """Convert a buffered Responses object without promoting incomplete/failed replies."""
    resp = _response_terminal(resp)
    events: list[dict] = []
    seq = 0

    def emit(ev: dict) -> None:
        nonlocal seq
        ev["sequence_number"] = seq
        seq += 1
        events.append(ev)

    in_progress = {**resp, "status": "in_progress", "output": []}
    emit({"type": "response.created", "response": in_progress})
    emit({"type": "response.in_progress", "response": in_progress})

    for output_index, item in enumerate(resp.get("output") or []):
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        item_id = item.get("id") or f"item_{output_index}"
        if item_type == "message":
            emit({
                "type": "response.output_item.added",
                "output_index": output_index,
                "item": {**item, "id": item_id, "status": "in_progress", "content": []},
            })
            for content_index, part in enumerate(item.get("content") or []):
                if isinstance(part, dict) and part.get("type") == "output_text":
                    text = str(part.get("text") or "")
                    emit({
                        "type": "response.content_part.added",
                        "item_id": item_id,
                        "output_index": output_index,
                        "content_index": content_index,
                        "part": {"type": "output_text", "text": "", "annotations": []},
                    })
                    if text:
                        emit({
                            "type": "response.output_text.delta",
                            "item_id": item_id,
                            "output_index": output_index,
                            "content_index": content_index,
                            "delta": text,
                        })
                    emit({
                        "type": "response.output_text.done",
                        "item_id": item_id,
                        "output_index": output_index,
                        "content_index": content_index,
                        "text": text,
                    })
                    emit({
                        "type": "response.content_part.done",
                        "item_id": item_id,
                        "output_index": output_index,
                        "content_index": content_index,
                        "part": part,
                    })
            emit({
                "type": "response.output_item.done",
                "output_index": output_index,
                "item": {**item, "id": item_id, "status": item.get("status") or "completed"},
            })
        elif item_type == "function_call":
            args = str(item.get("arguments") or "")
            emit({
                "type": "response.output_item.added",
                "output_index": output_index,
                "item": {**item, "id": item_id, "status": "in_progress", "arguments": ""},
            })
            if args:
                emit({
                    "type": "response.function_call_arguments.delta",
                    "item_id": item_id,
                    "output_index": output_index,
                    "delta": args,
                })
            emit({
                "type": "response.function_call_arguments.done",
                "item_id": item_id,
                "output_index": output_index,
                "arguments": args,
            })
            emit({
                "type": "response.output_item.done",
                "output_index": output_index,
                "item": {**item, "id": item_id, "status": item.get("status") or "completed"},
            })
        else:
            emit({
                "type": "response.output_item.added",
                "output_index": output_index,
                "item": item,
            })
            emit({
                "type": "response.output_item.done",
                "output_index": output_index,
                "item": item,
            })

    emit({"type": "response." + resp["status"], "response": resp})
    return events


def _responses_routed(body: dict, route: dict, *, headers: Optional[Any] = None) -> dict:
    raw_model = body.get("model")
    ctx = r2.classify_workload(headers=headers, body=body)
    cfg = r2.load_router_config()
    is_class_or_auto = bool(raw_model and (str(raw_model) == "auto" or str(raw_model).startswith("class:")))
    auto_failover = _auto_failover_flag(headers, body)
    policy_reroute = _policy_reroute_flag(headers, body)
    _, _, enforced_from, _ = r2.enforce_tier_policy(
        str(raw_model)[6:] if str(raw_model or "").startswith("class:") else None,
        None if is_class_or_auto else raw_model,
        ctx,
        cfg,
    )
    if not is_class_or_auto and not auto_failover and enforced_from is None:
        resolve_model("openai-codex", raw_model)
        try:
            return codex_responses(
                body,
                route=route,
                reroute_on_policy_block=cfg.reroute_on_policy_block if policy_reroute is None else policy_reroute,
            )
        except ContentPolicyBlocked:
            if policy_reroute is False or not cfg.reroute_on_policy_block:
                raise
            # Codex cybersecurity / safety refusal -> transparently reroute to Anthropic or Gemini!
            reroute_from = f"openai-codex/{raw_model}"
            tier = r2.infer_model_tier(raw_model)
            chat_equiv = _responses_to_chat_body(body, str(raw_model or ""))
            managed_cfg = _managed_config_safe()
            pacing = r2.read_pacing_snapshot(stale_seconds=cfg.pacing_stale_seconds)
            breaker, _, _ = _router_state()
            specs = r2.build_tier_candidates(tier, managed_cfg, include_gemini=True)
            scored = r2.score_candidates(
                specs,
                tier=tier,
                ctx=ctx,
                cfg=cfg,
                pacing=pacing,
                breaker=breaker,
                pool_availability=_live_pool_availability(s.provider for s in specs),
                excluded_providers={"openai-codex"},
            )
            for item in scored:
                if not item.eligible:
                    continue
                spec = item.route
                try:
                    sub_route: dict = {
                        "provider": spec.provider,
                        "model": spec.model,
                        "tier": tier,
                        "workload": ctx.workload,
                    }
                    chat_reply, _ = _invoke_chat_payload(
                        spec,
                        dict(chat_equiv, model=spec.model),
                        sub_route,
                        allow_5xx=True,
                        policy_reroute=True,
                    )
                    sub_route.update(rerouted_from=reroute_from, reroute_reason="content_policy_blocked", tier=tier)
                    route.update(sub_route)
                    return _chat_reply_to_responses(chat_reply, spec.model)
                except (PoolExhausted, SpendCapExceeded, ContentPolicyBlocked):
                    continue
            raise

    est_tokens = r2.estimate_messages_tokens(input_data=body.get("input"), system=body.get("instructions"))
    requested_tier = str(raw_model)[6:] if str(raw_model or "").startswith("class:") else None
    concrete_model = None if (not raw_model or is_class_or_auto) else str(raw_model)

    def invoke(spec: Any, r_info: dict) -> tuple[dict, dict]:
        if spec.provider in ("openai-codex", "xai-oauth"):
            fn = codex_responses if spec.provider == "openai-codex" else xai_responses
            resp = fn(
                dict(body, model=spec.model),
                route=r_info,
                allow_5xx_retry=True,
                reroute_on_policy_block=True,
            )
            return resp, _extract_responses_usage(resp)
        chat_equiv = _responses_to_chat_body(body, spec.model)
        chat_reply, usage = _invoke_chat_payload(
            spec,
            chat_equiv,
            r_info,
            allow_5xx=True,
            policy_reroute=True,
        )
        return _chat_reply_to_responses(chat_reply, spec.model), usage

    resp, route_meta = _run_routed(
        tier=requested_tier,
        model=concrete_model,
        provider="auto" if is_class_or_auto or auto_failover else (r2.infer_model_provider(concrete_model) or "openai-codex"),
        ctx=ctx,
        est_prompt_tokens=est_tokens,
        auto_failover=True,
        reroute_on_policy_block=policy_reroute,
        out_route=route,
        invoke=invoke,
    )
    route.update(route_meta)
    return resp


def _messages_routed(body: dict, route: dict, *, headers: Optional[Any] = None, pool_for_anthropic=None) -> dict:
    raw_model = body.get("model")
    ctx = r2.classify_workload(headers=headers, body=body)
    cfg = r2.load_router_config()
    is_class_or_auto = bool(raw_model and (str(raw_model) == "auto" or str(raw_model).startswith("class:")))
    auto_failover = _auto_failover_flag(headers, body)
    policy_reroute = _policy_reroute_flag(headers, body)
    _, _, enforced_from, _ = r2.enforce_tier_policy(
        str(raw_model)[6:] if str(raw_model or "").startswith("class:") else None,
        None if is_class_or_auto else raw_model,
        ctx,
        cfg,
    )
    if not is_class_or_auto and not auto_failover and enforced_from is None:
        resolve_model("anthropic", raw_model)
        return anthropic_messages(
            body,
            pool=pool_for_anthropic() if pool_for_anthropic else None,
            route=route,
        )

    est_tokens = r2.estimate_messages_tokens(body.get("messages"), system=body.get("system"))
    requested_tier = str(raw_model)[6:] if str(raw_model or "").startswith("class:") else None
    concrete_model = None if (not raw_model or is_class_or_auto) else str(raw_model)

    def invoke(spec: Any, r_info: dict) -> tuple[dict, dict]:
        if spec.provider == "anthropic":
            resp = anthropic_messages(
                dict(body, model=spec.model),
                pool=pool_for_anthropic() if pool_for_anthropic else None,
                route=r_info,
                allow_5xx_retry=True,
                reroute_on_policy_block=True,
            )
            return resp, _extract_anthropic_usage(resp)
        chat_equiv = _anthropic_to_chat_body(body, spec.model)
        chat_reply, usage = _invoke_chat_payload(
            spec,
            chat_equiv,
            r_info,
            allow_5xx=True,
            policy_reroute=True,
        )
        return _chat_reply_to_anthropic(chat_reply, spec.model), usage

    resp, route_meta = _run_routed(
        tier=requested_tier,
        model=concrete_model,
        provider="auto" if is_class_or_auto or auto_failover else "anthropic",
        ctx=ctx,
        est_prompt_tokens=est_tokens,
        auto_failover=True,
        reroute_on_policy_block=policy_reroute,
        out_route=route,
        invoke=invoke,
    )
    route.update(route_meta)
    return resp


class UpstreamError(Exception):
    """Non-2xx answer from an upstream passthrough; ``status_code`` is passed on to the caller."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


OPENROUTER_EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"


def _openrouter_key() -> str:
    from hermes_cli.config import get_env_value
    return get_env_value("OPENROUTER_API_KEY") or ""


def _http_post(url: str, headers: dict, data: bytes) -> tuple:
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def embeddings(body: dict, *, get_key: Optional[Callable[[], str]] = None, post: Optional[Callable] = None) -> dict:
    """POST /v1/embeddings: passthrough to OpenRouter (the account pool has no embeddings backend)."""
    asked = body.get("model")
    if not asked or "input" not in body:
        raise ValueError("embeddings needs 'model' and 'input'")
    key = (get_key or _openrouter_key)()
    if not key:
        raise UpstreamError(401, "OPENROUTER_API_KEY is not set in Hermes's .env")
    up = dict(body)
    up["model"] = asked if "/" in asked else f"openai/{asked}"
    started = time.monotonic()
    try:
        status, raw = (post or _http_post)(
            OPENROUTER_EMBEDDINGS_URL,
            {"content-type": "application/json", "authorization": f"Bearer {key}"},
            json.dumps(up).encode(),
        )
    except BaseException:
        telemetry.REGISTRY.observe_upstream("openrouter", None, time.monotonic() - started)
        raise
    telemetry.REGISTRY.observe_upstream("openrouter", status, time.monotonic() - started)
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    if not 200 <= status < 300:
        raise UpstreamError(status if 400 <= status < 600 else 502, text.replace(key, "***")[:2000])
    try:
        out = json.loads(text)
    except ValueError:
        raise UpstreamError(502, "non-JSON embeddings response: " + text.replace(key, "***")[:300])
    if not isinstance(out, dict) or not out.get("data"):
        raise UpstreamError(502, "embeddings response has no data: " + text.replace(key, "***")[:500])
    telemetry.record_response("openrouter", out)
    out["model"] = asked
    out.setdefault("object", "list")
    out.setdefault("usage", {"prompt_tokens": 0, "total_tokens": 0})
    return out


def serve_token() -> str:
    """Load/create this home's private persistent HTTP credential, without following links."""
    home = r2.hermes_home()
    directory = home / "pool-llm"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(dfd)
        if info.st_uid != os.getuid():
            raise ValueError("serve token directory must be owned by the current uid")
        os.fchmod(dfd, 0o700)
        import fcntl
        fcntl.flock(dfd, fcntl.LOCK_EX)
        try:
            fd = os.open("serve.token", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(secrets.token_urlsafe(32))
                stream.flush()
                os.fsync(stream.fileno())
        info = os.lstat("serve.token", dir_fd=dfd)

        def validate(value):
            if not stat.S_ISREG(value.st_mode) or value.st_uid != os.getuid() or value.st_mode & 0o077:
                raise ValueError(
                    "serve token must be a regular file owned by the current uid with no group/other permissions"
                )

        validate(info)
        fd = os.open("serve.token", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        with os.fdopen(fd, "r", encoding="ascii") as stream:
            opened = os.fstat(stream.fileno())
            validate(opened)
            if (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino):
                raise ValueError("serve token changed while opening")
            token = stream.read(4097)
        if not token or len(token) > 4096 or re.fullmatch(r"[A-Za-z0-9_-]+", token) is None:
            raise ValueError(
                "serve token has invalid contents; if first creation was interrupted and the file is empty, "
                "remove pool-llm/serve.token and rerun hermes-pool-llm env; otherwise use a private token_urlsafe token"
            )
        return token
    except (OSError, UnicodeError) as exc:
        raise ValueError("cannot safely read/create serve token; check pool-llm/serve.token ownership and permissions") from exc
    finally:
        os.close(dfd)


def _router_status() -> dict[str, Any]:
    cfg = r2.load_router_config()
    breaker, spend_tracker, token_ledger = _router_state()
    avail = _live_pool_availability(r2.SUBSCRIPTION_PROVIDERS)
    return r2.router_status_snapshot(
        home=r2.hermes_home(),
        cfg=cfg,
        breaker=breaker,
        spend_tracker=spend_tracker,
        token_ledger=token_ledger,
        pool_availability=avail,
    )


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    token = serve_token().encode("ascii")
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import ipaddress
    pools: dict = {}
    lock = threading.Lock()

    def pool_for(p):
        with lock:
            if p not in pools:
                pools[p] = load_pool(p)
            return pools[p]

    class H(BaseHTTPRequestHandler):
        _route: Optional[dict] = None
        _uncounted = False

        def send_response(self, code, message=None):
            # Single choke point for every response (JSON, SSE, send_error): count each exactly once.
            if not self._uncounted:
                route = self._route or {}
                telemetry.REGISTRY.observe_http(route.get("provider"), code)
            super().send_response(code, message)

        def parse_request(self):
            self._route = None
            self._uncounted = False
            if not super().parse_request():
                return False
            address, bound_port = self.server.server_address[:2]
            authority = f"[{address}]:{bound_port}" if ":" in address else f"{address}:{bound_port}"
            if (
                not ipaddress.ip_address(address).is_loopback
                or self.headers.get_all("Host", []) != [authority]
                or self.headers.get_all("Origin") is not None
            ):
                self.close_connection = True
                self._send(403, {"error": {"type": "permission_error", "message": "local non-browser requests only"}})
                return False
            if self.command == "GET" and self.path.split("?")[0] == "/metrics":
                # Only unauthenticated route. The loopback/Host/Origin checks above still apply;
                # The payload holds bounded aggregate labels only (no accounts or prompts).
                return True
            presented = list(self.headers.get_all("x-api-key", []))
            for value in self.headers.get_all("Authorization", []):
                parts = value.split()
                presented.append(parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else "")
            if not presented or not all(hmac.compare_digest(value.encode("utf-8"), token) for value in presented):
                self.close_connection = True
                self._send(
                    401,
                    {
                        "error": {
                            "type": "authentication_error",
                            "message": "Invalid or missing pool token; use hermes-pool-llm env to configure the client",
                        }
                    },
                )
                return False
            return True

        def log_message(self, fmt, *args):
            sys.stderr.write("pool-llm: HTTP request handled\n")

        def _send(self, code, payload, route=None, extra_headers=None):
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            if route:
                self.send_header("x-hermes-pool-route", json.dumps(route))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, str(v))
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _emit_sse(self, events_iter, route):
            def send_event(payload):
                data = f"event: {payload['type']}\ndata: {json.dumps(payload)}\n\n".encode()
                self.wfile.write(data)
                self.wfile.flush()

            self.close_connection = True
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("x-hermes-pool-route", json.dumps(route))
            self.send_header("connection", "close")
            self.end_headers()
            for ev in events_iter:
                send_event(ev)

        def _stream_messages(self, body, route):
            raw_model = body.get("model")
            is_class_or_auto = bool(raw_model and (str(raw_model) == "auto" or str(raw_model).startswith("class:")))
            auto_failover = _auto_failover_flag(self.headers, body)
            ctx = r2.classify_workload(headers=self.headers, body=body)
            cfg = r2.load_router_config()
            _, _, enforced_from, _ = r2.enforce_tier_policy(
                str(raw_model)[6:] if str(raw_model or "").startswith("class:") else None,
                None if is_class_or_auto else raw_model,
                ctx,
                cfg,
            )

            # Direct Anthropic stream when explicit claude-* model and no failover/enforced downgrade.
            if not is_class_or_auto and not auto_failover and enforced_from is None:
                pool = pool_for("anthropic")
                wire_body, names = oauth_messages_body(body)
                wire_body["stream"] = True

                def open_stream(entry):
                    cli = anthropic_client(entry)
                    stream = None
                    meter = telemetry.StreamUsage("anthropic")
                    try:
                        stream = cli.messages.create(**wire_body)
                        events = iter(stream)
                        try:
                            first = next(events)
                        except StopIteration as exc:
                            raise UpstreamError(502, "upstream stream ended before its first event") from exc
                        meter.feed(first.model_dump(mode="json", exclude_unset=True))
                        route.update(provider="anthropic", model=body.get("model"), account=entry_label(entry))
                        return cli, stream, events, first, meter
                    except Exception:
                        meter.finish()
                        if stream is not None:
                            try:
                                stream.close()
                            except Exception:
                                pass
                        try:
                            cli.close()
                        except Exception:
                            pass
                        raise

                cli, stream, events, first, meter = with_rotation(open_stream, pool, model=body.get("model"), provider="anthropic")

                def send_event(payload):
                    if payload.get("type") == "content_block_start":
                        restore_tool_names({"content": [payload.get("content_block")]}, names)
                    data = f"event: {payload['type']}\ndata: {json.dumps(payload)}\n\n".encode()
                    self.wfile.write(data)
                    self.wfile.flush()

                try:
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("x-hermes-pool-route", json.dumps(route))
                    self.send_header("connection", "close")
                    self.end_headers()
                    try:
                        send_event(first.model_dump(mode="json", exclude_unset=True))
                        for event in events:
                            payload = event.model_dump(mode="json", exclude_unset=True)
                            meter.feed(payload)
                            send_event(payload)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    except Exception as exc:
                        try:
                            send_event({"type": "error", "error": {"type": "api_error", "message": str(exc)[:2000]}})
                        except OSError:
                            pass
                finally:
                    meter.finish()
                    try:
                        stream.close()
                    except Exception:
                        pass
                    try:
                        cli.close()
                    except Exception:
                        pass
                return

            # Routed stream: try Anthropic live SSE first if selected, or translate failed-over response to SSE.
            non_stream_body = dict(body)
            non_stream_body.pop("stream", None)
            msg_reply = _messages_routed(non_stream_body, route, headers=self.headers, pool_for_anthropic=lambda: pool_for("anthropic"))
            chat_equiv = {
                "id": msg_reply.get("id", "msg_pool"),
                "model": msg_reply.get("model", raw_model or ""),
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": {"tool_use": "tool_calls", "max_tokens": "length"}.get(
                            msg_reply.get("stop_reason"), "stop"
                        ),
                        "message": {
                            "role": "assistant",
                            "content": "".join(
                                b.get("text", "") for b in msg_reply.get("content") or [] if b.get("type") == "text"
                            )
                            or None,
                            "tool_calls": [
                                {
                                    "id": b["id"],
                                    "type": "function",
                                    "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {})},
                                }
                                for b in msg_reply.get("content") or []
                                if b.get("type") == "tool_use"
                            ]
                            or None,
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": int((msg_reply.get("usage") or {}).get("input_tokens") or 0),
                    "completion_tokens": int((msg_reply.get("usage") or {}).get("output_tokens") or 0),
                },
            }
            events_list = _chat_reply_to_anthropic_events(chat_equiv, msg_reply.get("model", ""))
            try:
                self._emit_sse(iter(events_list), route)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_metrics(self):
            data = telemetry.REGISTRY.render().encode()
            self._uncounted = True
            self.send_response(200)
            self.send_header("content-type", telemetry.CONTENT_TYPE)
            self.send_header("content-length", str(len(data)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.split("?")[0] == "/metrics":
                return self._send_metrics()
            path = self.path.split("?")[0].rstrip("/")
            if path in ("", "/health"):
                return self._send(200, {"ok": True})
            if path == "/v1/usage/minutes":
                return self._send(200, telemetry.REGISTRY.export_minutes())
            if path in ("/status", "/v1/router/status"):
                return self._send(200, _router_status())
            self._send(404, {"error": {"type": "not_found", "message": self.path}})

        def do_POST(self):
            with telemetry.caller_attribution(self.headers):
                return self._post_attributed()

        def _post_attributed(self):
            route: dict = {}
            self._route = route
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                path = self.path.split("?")[0].rstrip("/")
                if body.get("stream") and not (path.endswith("/messages") or path.endswith("/responses")):
                    raise ValueError("stream=true is supported only on /v1/messages and /v1/responses; call this route without streaming")
                if path.endswith("/messages"):
                    raw_model = body.get("model")
                    if not (raw_model and (str(raw_model) == "auto" or str(raw_model).startswith("class:"))) and not _auto_failover_flag(self.headers, body):
                        resolve_model("anthropic", raw_model)
                    if body.get("stream"):
                        return self._stream_messages(body, route)
                    out = _messages_routed(body, route, headers=self.headers, pool_for_anthropic=lambda: pool_for("anthropic"))
                elif path.endswith("/responses"):
                    if body.get("stream"):
                        non_stream_body = dict(body)
                        non_stream_body.pop("stream", None)
                        resp = _responses_routed(non_stream_body, route, headers=self.headers)
                        try:
                            self._emit_sse(iter(_responses_to_sse_events(resp)), route)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        return
                    out = _response_terminal(_responses_routed(body, route, headers=self.headers))
                elif path.endswith("/embeddings"):
                    out = embeddings(body)
                elif path.endswith("/chat/completions"):
                    out = _chat_completions(body, route, headers=self.headers)
                else:
                    return self._send(404, {"error": {"type": "not_found", "message": path}})
                self._send(200, out, route)
            except ValueError as exc:
                self._send(400, {"type": "error", "error": {"type": "invalid_request_error", "message": str(exc)}})
            except ContentPolicyBlocked as exc:
                self._send(400, {"type": "error", "error": {"type": "content_policy_blocked", "message": str(exc)}}, route)
            except PoolExhausted as exc:
                extra = {"Retry-After": str(int(exc.retry_after))} if getattr(exc, "retry_after", None) else None
                self._send(
                    429,
                    {"type": "error", "error": {"type": "rate_limit_error", "code": exc.reason, "message": str(exc)}},
                    route,
                    extra_headers=extra,
                )
            except Exception as exc:  # noqa: BLE001 - upstream error, pass status through
                if is_policy_block_error(exc):
                    return self._send(400, {"type": "error", "error": {"type": "content_policy_blocked", "message": str(exc)[:2000]}}, route)
                status = getattr(exc, "status_code", None)
                self._send(
                    status if isinstance(status, int) and 400 <= status < 600 else 502,
                    {"type": "error", "error": {"type": "api_error", "message": str(exc)[:2000]}},
                    route,
                )

    srv = ThreadingHTTPServer((host, port), H)
    print(
        f"hermes-pool-llm v2 serving on http://{host}:{port} (ANTHROPIC_BASE_URL=http://{host}:{port} "
        f"OPENAI_BASE_URL=http://{host}:{port}/v1)",
        file=sys.stderr,
        flush=True,
    )
    srv.serve_forever()


# -------------------------------------------------------------------------------------------------------- CLI --
def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(prog="hermes-pool-llm", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask", help="one call on the pool / v2 auto-failover router")
    a.add_argument("prompt", help="prompt text, or - for stdin")
    a.add_argument("--provider", default="anthropic")
    a.add_argument("--model")
    a.add_argument("--tier", choices=TIERS)
    a.add_argument("--workload", help="interactive | product | background | cron | triage | summary | self_work")
    a.add_argument("--deep-reason", help="interactive | architecture | security | escalation")
    a.add_argument("--system", default="")
    a.add_argument("--max-tokens", type=int, default=4096)
    a.add_argument("--json", action="store_true", help="print result metadata (including Anthropic stop_reason)")
    sub.add_parser("models", help="models the v2 router serves (subscription pools + metered Gemini fallback)")
    sub.add_parser("check", help="one ping per pool; exit 0 when primary pools answer")
    st = sub.add_parser("status", help="print live pool headroom, circuit breakers, Gemini USD spend, and token ledger")
    st.add_argument("--json", action="store_true")
    s = sub.add_parser("serve", help="local Anthropic/OpenAI-compatible v2 router endpoint")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    e = sub.add_parser("env", help="print shell exports for authenticated local SDK clients (contains the token)")
    e.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)

    if args.cmd in ("env", "serve"):
        try:
            if args.cmd == "serve":
                serve(args.host, args.port)
            else:
                if not 1 <= args.port <= 65535:
                    raise ValueError("port must be between 1 and 65535")
                token = serve_token()
                base = f"http://127.0.0.1:{args.port}"
                print("unset ANTHROPIC_AUTH_TOKEN")
                for name, value in (
                    ("ANTHROPIC_BASE_URL", base),
                    ("ANTHROPIC_API_KEY", token),
                    ("OPENAI_BASE_URL", base + "/v1"),
                    ("OPENAI_API_KEY", token),
                ):
                    print(f"export {name}={shlex.quote(value)}")
        except (ValueError, OSError) as exc:
            print(f"hermes-pool-llm: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "status":
        snap = _router_status()
        if args.json:
            print(json.dumps(snap, indent=2, sort_keys=True))
        else:
            print(f"pool-llm {snap['version']} status:")
            for p, info in snap["pools"].items():
                hr = "unknown" if info["headroom_pct"] is None else f"{info['headroom_pct']:.1f}%"
                flags = []
                if info["interactive_only"]:
                    flags.append("interactive-only")
                elif info["background_shed"]:
                    flags.append("bg-shed")
                if info["at_reserve"]:
                    flags.append("at-reserve")
                flag_txt = f" [{', '.join(flags)}]" if flags else ""
                print(f"  {p:13} headroom={hr:8} state={info['pace_state']}{flag_txt}")
            gs = snap["gemini_spend"]
            print(
                f"  gemini-spend  day=${gs['spent_today_usd']:.4f}/${gs['daily_cap_usd']:.2f}  "
                f"month=${gs['spent_month_usd']:.4f}/${gs['monthly_cap_usd']:.2f}"
            )
            tl = snap["token_ledger"]
            print(
                f"  self-work     {tl['self_work_tokens']}/{tl['total_tokens']} tokens "
                f"({tl['self_work_share']*100:.1f}% / cap {tl['self_work_cap_share']*100:.0f}%)"
            )
        return 0

    if args.cmd == "models":
        routes = managed_routes()
        if routes is None:
            routes = {key: [value] for key, value in DEFAULT_MODELS.items()}
        for (p, t), models in sorted(routes.items()):
            for m in models:
                print(f"{p:13} {t:9} {m}")
        return 0

    if args.cmd == "check":
        ok = True
        for p in ("anthropic", "openai-codex"):
            try:
                r = complete([{"role": "user", "content": "Reply with exactly: pong"}], provider=p, tier="fast", max_tokens=20)
                print(f"{p}: ok ({r['model']} via {r['route'].get('account')}): {r['text'].strip()[:40]}")
            except Exception as exc:  # noqa: BLE001
                ok = False
                print(f"{p}: FAILED {type(exc).__name__}: {str(exc)[:300]}")
        return 0 if ok else 1

    prompt = sys.stdin.read() if args.prompt == "-" else args.prompt
    msgs = ([{"role": "system", "content": args.system}] if args.system else []) + [{"role": "user", "content": prompt}]
    try:
        r = complete(
            msgs,
            provider=args.provider,
            model=args.model,
            tier=args.tier,
            max_tokens=args.max_tokens,
            workload=args.workload,
            deep_reason=args.deep_reason,
        )
    except (ValueError, PoolExhausted, ContentPolicyBlocked) as exc:
        print(f"hermes-pool-llm: {exc}", file=sys.stderr)
        return 2
    if r.get("fallback_from"):
        print(f"hermes-pool-llm: {r['fallback_from']} refused (pool exhausted); served by {r['model']}", file=sys.stderr)
    print(json.dumps(r) if args.json else r["text"])
    stop_reason = r.get("stop_reason")
    if r["provider"] == "anthropic" and (
        stop_reason == "refusal" or (stop_reason == "max_tokens" and not r["text"].strip())
    ):
        print(f"hermes-pool-llm: completion failed (stop_reason={stop_reason})", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
