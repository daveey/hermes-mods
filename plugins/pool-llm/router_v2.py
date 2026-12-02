"""v2 Multi-Model Auto-Failover Router engine for pool-llm.

Provides:
- Dynamic live headroom scoring across subscription pools (Anthropic, OpenAI Codex,
  xAI OAuth) from ``llm_pacing.json`` + live circuit-breaker / pool state, ignoring
  static route weights.
- 20% reserved interactive headroom floor exclusively for interactive user chats and
  human-created cards, with automatic background/cron/self-work shedding below 30%.
- 4-tier routing policy enforcement (``fast`` mandatory for cron/triage/summaries,
  ``standard`` for routine coding, ``deep`` restricted to interactive/architecture/
  security/escalation, ``carbon`` for long-context or fallback) and hard <=10% daily
  token ceiling for Hermes self-work.
- Metered Gemini fallback (Flash/Pro/Carbon) with hard daily & monthly USD spend caps
  enforced BEFORE calling Google.
- Error classification for automatic cross-provider failover (429/quota/5xx) and
  cybersecurity/safety refusal rerouting (``content_policy_blocked``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Iterable, Optional

SUBSCRIPTION_PROVIDERS = ("anthropic", "openai-codex", "xai-oauth")
METERED_PROVIDERS = ("gemini",)
ALL_PROVIDERS = (*SUBSCRIPTION_PROVIDERS, *METERED_PROVIDERS)
TIERS = ("fast", "standard", "deep", "carbon")
ROUTING_TIERS = ("fast", "standard", "deep")

INTERACTIVE_FLOOR = 0.20
BACKGROUND_SHED_THRESHOLD = 0.30
SELF_WORK_MAX_SHARE = 0.10
DEFAULT_GEMINI_DAILY_CAP_USD = 3.00
DEFAULT_GEMINI_MONTHLY_CAP_USD = 90.00
DEFAULT_PACING_STALE_SECONDS = 1800.0

DEEP_ALLOWED_REASONS = frozenset({"interactive", "architecture", "security", "escalation"})
FAST_ONLY_WORKLOADS = frozenset({"cron", "triage", "summary", "heartbeat", "title_generation", "classifier"})
BACKGROUND_SHED_WORKLOADS = frozenset({"background", "self_work", *FAST_ONLY_WORKLOADS})

# Error classification signatures (kept aligned with core's error_classifier).
AUTH_TEXT = re.compile(
    r"token has been revoked|invalid_grant|invalid api key|invalid_api_key|token expired|token revoked"
    r"|failed to extract accountid from token",
    re.I,
)
QUOTA_TEXT = re.compile(
    r"credit balance is too low|no credits remaining|insufficient_quota|insufficient credits"
    r"|rate.?limit|usage limit|quota|too many requests|extra usage|resource.?exhausted"
    r"|personal-team-blocked:spending-limit|spending limit|budget limit exceeded",
    re.I,
)
PROVIDER_SPEND_CAP_TEXT = re.compile(
    r"monthly spending cap|exceeded its.*spending cap|personal-team-blocked:spending-limit"
    r"|spending limit|budget limit exceeded",
    re.I,
)
TRANSIENT_TEXT = re.compile(
    r"overloaded|server_overload|temporarily unavailable|at capacity|over capacity"
    r"|upstream connect error|timed out|timeout|connection reset|connection refused"
    r"|server disconnected|unexpected eof|bad gateway|service unavailable|internal server error",
    re.I,
)
POLICY_BLOCK_TEXT = re.compile(
    r"flagged for possible cybersecurity risk|trusted access for cyber"
    r"|violates our usage policies|violates openai's usage policies"
    r"|your request was flagged by|prompt was flagged by our safety"
    r"|responses cannot be generated due to safety|content_policy_blocked"
    r"|content_filter|responsibleaipolicyviolation|gemini_prompt_blocked"
    r"|cybersecurity_risk|data_inspection_failed|promptFeedback.*blockReason",
    re.I,
)
POLICY_BLOCK_CODES = frozenset({
    "content_policy_blocked",
    "content_filter",
    "cybersecurity_risk",
    "responsibleaipolicyviolation",
    "gemini_prompt_blocked",
    "policy_violation",
})
ROTATE_STATUS = frozenset({402, 429, 529})
TRANSIENT_STATUS = frozenset({408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529})
TRANSIENT_5XX_STATUS = frozenset({500, 502, 503, 504, 520, 521, 522, 523, 524, 529})


class PoolExhausted(RuntimeError):
    """Every account/route refused the call for quota/rate, policy, cap, or auth reasons."""

    def __init__(self, message: str, *, status_code: int = 429, reason: str = "pool_exhausted",
                 retry_after: Optional[float] = None):
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason
        self.retry_after = retry_after


class HeadroomReserved(PoolExhausted):
    """Non-interactive workload shed to preserve the reserved interactive headroom floor."""

    def __init__(self, message: str, *, reason: str = "background_shed_low_headroom",
                 retry_after: Optional[float] = 300.0):
        super().__init__(message, status_code=429, reason=reason, retry_after=retry_after)


class SpendCapExceeded(PoolExhausted):
    """Metered Gemini USD daily or monthly spend cap reached before calling Google."""

    def __init__(self, message: str, *, spent_usd: float, cap_usd: float, period: str = "daily"):
        super().__init__(message, status_code=429, reason=f"gemini_{period}_spend_cap_exceeded")
        self.spent_usd = spent_usd
        self.cap_usd = cap_usd
        self.period = period


class SelfWorkCeilingExceeded(PoolExhausted):
    """Hermes self-work exceeded its <=10% daily token budget."""

    def __init__(self, message: str, *, self_work_tokens: int, total_tokens: int, cap_share: float):
        super().__init__(message, status_code=429, reason="self_work_daily_ceiling_exceeded")
        self.self_work_tokens = self_work_tokens
        self.total_tokens = total_tokens
        self.cap_share = cap_share


class ContentPolicyBlocked(RuntimeError):
    """Provider safety/cybersecurity filter rejected the prompt."""

    def __init__(self, message: str, *, provider: str = "", model: str = "", status_code: Optional[int] = 400):
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.status_code = status_code


@dataclass(frozen=True)
class RouteSpec:
    provider: str
    model: str
    billing: str = "subscription"  # "subscription" | "metered"
    context_tokens: int = 272_000
    tools: bool = True
    vision: bool = True
    streaming: bool = True


DEFAULT_TIER_ROUTES: dict[str, tuple[RouteSpec, ...]] = {
    "fast": (
        RouteSpec("anthropic", "claude-haiku-5-5", "subscription", 1_000_000),
        RouteSpec("openai-codex", "gpt-6-luna", "subscription", 272_000),
        RouteSpec("gemini", "gemini-3.8-flash", "metered", 1_048_576),
    ),
    "standard": (
        RouteSpec("anthropic", "claude-sonnet-5-5", "subscription", 1_000_000),
        RouteSpec("openai-codex", "gpt-6.1-sol", "subscription", 272_000),
        RouteSpec("xai-oauth", "grok-4.6", "subscription", 500_000),
        RouteSpec("gemini", "gemini-3.1-pro-preview", "metered", 1_048_576),
    ),
    "deep": (
        RouteSpec("anthropic", "claude-opus-5-5", "subscription", 1_000_000),
        RouteSpec("anthropic", "claude-fable-5-2", "subscription", 1_000_000),
        RouteSpec("openai-codex", "gpt-6-astra", "subscription", 272_000),
        RouteSpec("xai-oauth", "grok-4.7", "subscription", 500_000),
        RouteSpec("gemini", "gemini-4-carbon", "metered", 1_048_576),
        RouteSpec("gemini", "gemini-3.1-pro-preview", "metered", 1_048_576),
    ),
    "carbon": (
        RouteSpec("gemini", "gemini-4-carbon", "metered", 1_048_576),
        RouteSpec("gemini", "gemini-3.1-pro-preview", "metered", 1_048_576),
    ),
}

# USD per 1M tokens: (input, output, cached_read, threshold_tokens, input_above, output_above, cached_above)
GEMINI_PRICING_PER_M: dict[str, tuple[float, ...]] = {
    "gemini-3.8-flash": (0.75, 3.75, 0.075),
    "gemini-3.7-flash": (0.75, 3.75, 0.075),
    "gemini-3.6-flash": (1.50, 7.50, 0.15),
    "gemini-3.5-flash": (1.50, 9.00, 0.15),
    "gemini-3.5-flash-lite": (0.30, 2.50, 0.03),
    "gemini-3.1-flash-lite": (0.25, 1.50, 0.025),
    "gemini-3.1-flash-lite-preview": (0.25, 1.50, 0.025),
    "gemini-3-flash-preview": (0.50, 3.00, 0.05),
    "gemini-2.5-flash": (0.15, 0.60, 0.015),
    "gemini-2.0-flash": (0.10, 0.40, 0.01),
    "gemini-3.1-pro": (2.00, 12.00, 0.20, 200_000, 4.00, 18.00, 0.40),
    "gemini-3.1-pro-preview": (2.00, 12.00, 0.20, 200_000, 4.00, 18.00, 0.40),
    "gemini-3-pro-preview": (2.00, 12.00, 0.20),
    "gemini-2.5-pro": (1.25, 10.00, 0.125, 200_000, 2.50, 15.00, 0.25),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-4-argon": (2.00, 10.00, 0.10),
    "gemini-4-carbon": (2.00, 10.00, 0.10),
}
GEMINI_CARBON_POST_INTRO_DATE = "2026-12-01"
GEMINI_CARBON_POST_INTRO_RATES = (4.00, 20.00, 0.20)
GEMINI_DEFAULT_RATES = (2.00, 12.00, 0.20)


def bare_gemini_model(model: str) -> str:
    name = (model or "").strip()
    for prefix in ("google/", "gemini/"):
        if name.lower().startswith(prefix):
            return name[len(prefix):].strip() or name
    return name


def gemini_rates_for(model: str, *, utc_day: Optional[str] = None) -> tuple[float, ...]:
    bare = bare_gemini_model(model).lower()
    if bare == "gemini-4-carbon":
        day = utc_day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if day >= GEMINI_CARBON_POST_INTRO_DATE:
            return GEMINI_CARBON_POST_INTRO_RATES
    if bare in GEMINI_PRICING_PER_M:
        return GEMINI_PRICING_PER_M[bare]
    if "flash" in bare:
        return GEMINI_PRICING_PER_M["gemini-3.8-flash"]
    if "pro" in bare:
        return GEMINI_PRICING_PER_M["gemini-3.1-pro-preview"]
    return GEMINI_DEFAULT_RATES


def compute_gemini_cost_usd(
    model: str,
    *,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    utc_day: Optional[str] = None,
) -> float:
    rates = gemini_rates_for(model, utc_day=utc_day)
    p = max(0, int(prompt_tokens or 0))
    o = max(0, int(output_tokens or 0))
    c = min(p, max(0, int(cached_tokens or 0)))
    uncached = max(0, p - c)
    if len(rates) >= 7 and p > rates[3]:
        inp_rate, out_rate, cache_rate = rates[4], rates[5], rates[6]
    else:
        inp_rate, out_rate, cache_rate = rates[0], rates[1], rates[2]
    cost = (uncached * inp_rate + o * out_rate + c * cache_rate) / 1_000_000.0
    return round(cost, 8)


def estimate_messages_tokens(messages: Any = None, *, input_data: Any = None, system: Any = None) -> int:
    chars = 0
    if isinstance(system, str):
        chars += len(system)
    elif isinstance(system, list):
        chars += sum(len(str(item.get("text", ""))) if isinstance(item, dict) else len(str(item)) for item in system)
    for seq in (messages, input_data):
        if isinstance(seq, str):
            chars += len(seq)
        elif isinstance(seq, list):
            for item in seq:
                if isinstance(item, str):
                    chars += len(item)
                elif isinstance(item, dict):
                    chars += len(json.dumps(item, default=str))
    return max(16, chars // 4)


def estimate_gemini_precall_usd(model: str, est_prompt_tokens: int, max_tokens: int = 4096) -> float:
    # Reserve input cost + a modest bounded expected output slice (not full 65k maxOutputTokens)
    # so normal calls aren't blocked when meaningful cap remains, while huge prompts still check before send.
    expected_out = min(max(256, int(max_tokens or 1024)), 2048)
    return compute_gemini_cost_usd(model, prompt_tokens=est_prompt_tokens, output_tokens=expected_out)


def infer_model_provider(model: Optional[str]) -> Optional[str]:
    if not isinstance(model, str):
        return None
    m = model.strip().lower()
    if not m or m == "auto" or m.startswith("class:"):
        return None
    if m.startswith(("claude", "anthropic/")):
        return "anthropic"
    if m.startswith(("gpt-", "o1", "o3", "o4", "codex", "openai/")):
        return "openai-codex"
    if m.startswith(("grok-", "xai/", "x-ai/")):
        return "xai-oauth"
    if m.startswith(("gemini-", "google/", "gemini/")):
        return "gemini"
    return None


def infer_model_tier(model: Optional[str]) -> str:
    if not isinstance(model, str):
        return "standard"
    m = model.strip().lower()
    if m.startswith("class:"):
        tier = m[6:]
        return tier if tier in TIERS else "standard"
    if m in ("gemini-4-carbon", "google/gemini-4-carbon", "gemini/gemini-4-carbon"):
        return "carbon"
    if any(tok in m for tok in ("haiku", "luna", "flash", "nano", "mini")):
        return "fast"
    if any(tok in m for tok in ("opus", "fable", "mythos", "astra", "grok-4.7", "argon")):
        return "deep"
    return "standard"


def account_id_hash(label: Any) -> str:
    return hashlib.sha256(str(label).encode("utf-8")).hexdigest()[:16]


def hermes_home(explicit: Optional[Path] = None) -> Path:
    if explicit is not None:
        return Path(explicit)
    env = os.environ.get("HERMES_HOME")
    return Path(env) if env else (Path.home() / ".hermes")


@dataclass(frozen=True)
class RouterConfig:
    interactive_floor: float = INTERACTIVE_FLOOR
    background_shed_threshold: float = BACKGROUND_SHED_THRESHOLD
    self_work_max_share: float = SELF_WORK_MAX_SHARE
    gemini_daily_cap_usd: float = DEFAULT_GEMINI_DAILY_CAP_USD
    gemini_monthly_cap_usd: float = DEFAULT_GEMINI_MONTHLY_CAP_USD
    gemini_fallback_enabled: bool = True
    reroute_on_policy_block: bool = True
    pacing_stale_seconds: float = DEFAULT_PACING_STALE_SECONDS
    enforce_tier_policy: bool = True


def _env_float(name: str, default: float, *, minimum: float = 0.0, maximum: Optional[float] = None) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    if not math.isfinite(val):
        return default
    val = max(minimum, val)
    if maximum is not None:
        val = min(maximum, val)
    return val


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def load_router_config(config_dict: Optional[dict] = None) -> RouterConfig:
    section: dict[str, Any] = {}
    if isinstance(config_dict, dict) and isinstance(config_dict.get("pool_llm"), dict):
        section = config_dict["pool_llm"]
    else:
        try:
            cfg_path = hermes_home() / "config.yaml"
            if cfg_path.is_file():
                raw_text = cfg_path.read_text(encoding="utf-8")
                try:
                    import yaml
                    loaded = yaml.safe_load(raw_text) or {}
                except ImportError:
                    from ruamel.yaml import YAML
                    loaded = YAML(typ="safe").load(raw_text) or {}
                if isinstance(loaded, dict) and isinstance(loaded.get("pool_llm"), dict):
                    section = loaded["pool_llm"]
        except Exception:
            pass

    def num(key: str, env_name: str, default: float, *, minimum: float = 0.0, maximum: Optional[float] = None) -> float:
        base = default
        if key in section:
            try:
                cand = float(section[key])
                if math.isfinite(cand):
                    base = max(minimum, min(maximum, cand) if maximum is not None else cand)
            except (TypeError, ValueError):
                pass
        return _env_float(env_name, base, minimum=minimum, maximum=maximum)

    def flag(key: str, env_name: str, default: bool) -> bool:
        base = bool(section[key]) if isinstance(section.get(key), bool) else default
        return _env_bool(env_name, base)

    return RouterConfig(
        interactive_floor=num("interactive_floor", "HERMES_POOL_INTERACTIVE_FLOOR", INTERACTIVE_FLOOR, maximum=0.95),
        background_shed_threshold=num(
            "background_shed_threshold", "HERMES_POOL_BG_SHED_THRESHOLD", BACKGROUND_SHED_THRESHOLD, maximum=0.95
        ),
        self_work_max_share=num("self_work_max_share", "HERMES_POOL_SELF_WORK_MAX_SHARE", SELF_WORK_MAX_SHARE, maximum=1.0),
        gemini_daily_cap_usd=num("gemini_daily_cap_usd", "HERMES_POOL_GEMINI_DAILY_CAP_USD", DEFAULT_GEMINI_DAILY_CAP_USD),
        gemini_monthly_cap_usd=num(
            "gemini_monthly_cap_usd", "HERMES_POOL_GEMINI_MONTHLY_CAP_USD", DEFAULT_GEMINI_MONTHLY_CAP_USD
        ),
        gemini_fallback_enabled=flag("gemini_fallback_enabled", "HERMES_POOL_GEMINI_FALLBACK", True),
        reroute_on_policy_block=flag("reroute_on_policy_block", "HERMES_POOL_POLICY_REROUTE", True),
        pacing_stale_seconds=num("pacing_stale_seconds", "HERMES_POOL_PACING_STALE_SECONDS", DEFAULT_PACING_STALE_SECONDS),
        enforce_tier_policy=flag("enforce_tier_policy", "HERMES_POOL_ENFORCE_TIERS", True),
    )


# ---------------------------------------------------------------------------- error classifiers --
def error_status(exc: BaseException) -> Optional[int]:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    resp = getattr(exc, "response", None)
    if resp is not None:
        code = getattr(resp, "status_code", None)
        if isinstance(code, int):
            return code
    return None


def _error_blob(exc: BaseException) -> str:
    parts = [str(exc)]
    for attr in ("code", "type", "param"):
        val = getattr(exc, attr, None)
        if val:
            parts.append(str(val))
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        parts.append(json.dumps(body, default=str))
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        parts.append(json.dumps(details, default=str))
    return " ".join(parts)


def is_policy_block_error(exc: BaseException) -> bool:
    code = str(getattr(exc, "code", "") or "").strip().lower()
    if code in POLICY_BLOCK_CODES:
        return True
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        for k in ("code", "type"):
            if str(err.get(k) or "").strip().lower() in POLICY_BLOCK_CODES:
                return True
    return bool(POLICY_BLOCK_TEXT.search(_error_blob(exc)))


def is_auth_error(exc: BaseException) -> bool:
    if is_policy_block_error(exc):
        return False
    return error_status(exc) == 401 or bool(AUTH_TEXT.search(str(exc)))


def is_quota_error(exc: BaseException) -> bool:
    if is_policy_block_error(exc):
        return False
    status = error_status(exc)
    if isinstance(status, int) and status in ROTATE_STATUS:
        return True
    return bool(QUOTA_TEXT.search(_error_blob(exc)))


def is_provider_spend_cap_error(exc: BaseException) -> bool:
    """True when upstream reports a project/org-wide spending cap (e.g. Google monthly spend cap)."""
    cur: Optional[BaseException] = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if PROVIDER_SPEND_CAP_TEXT.search(_error_blob(cur)):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def is_transient_5xx_error(exc: BaseException) -> bool:
    if is_policy_block_error(exc):
        return False
    status = error_status(exc)
    if isinstance(status, int) and status in TRANSIENT_5XX_STATUS:
        return True
    name = type(exc).__name__
    if name in ("TimeoutError", "ReadTimeout", "ConnectTimeout", "ConnectError", "ConnectionError",
                "APITimeoutError", "APIConnectionError", "RemoteProtocolError"):
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return bool(TRANSIENT_TEXT.search(str(exc)))


def extract_retry_after(exc: BaseException) -> Optional[float]:
    val = getattr(exc, "retry_after", None)
    if isinstance(val, (int, float)) and math.isfinite(val) and val > 0:
        return float(val)
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers and hasattr(headers, "get"):
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw is not None:
            try:
                parsed = float(raw)
                if math.isfinite(parsed) and parsed > 0:
                    return parsed
            except (TypeError, ValueError):
                pass
    return None


# -------------------------------------------------------------------- workload & tier policy --
@dataclass(frozen=True)
class WorkloadContext:
    workload: str = "interactive"
    source: str = ""
    deep_reason: str = ""
    human_created: bool = False
    escalated: bool = False

    @property
    def is_interactive(self) -> bool:
        return self.workload == "interactive" or self.human_created

    @property
    def is_self_work(self) -> bool:
        return self.workload == "self_work"

    @property
    def requires_fast_tier(self) -> bool:
        return self.workload in FAST_ONLY_WORKLOADS

    @property
    def is_background_sheddable(self) -> bool:
        return not self.is_interactive and self.workload in BACKGROUND_SHED_WORKLOADS

    @property
    def deep_allowed(self) -> bool:
        return (
            self.is_interactive
            or self.escalated
            or self.deep_reason in DEEP_ALLOWED_REASONS
        )


def _norm_token(val: Any) -> str:
    return str(val or "").strip().lower().replace("-", "_")


def classify_workload(
    *,
    workload: Optional[str] = None,
    source: Optional[str] = None,
    interactive: Optional[bool] = None,
    deep_reason: Optional[str] = None,
    escalated: bool = False,
    headers: Optional[Any] = None,
    body: Optional[dict] = None,
    env: Optional[dict[str, str]] = None,
) -> WorkloadContext:
    hdrs: dict[str, str] = {}
    if headers is not None and hasattr(headers, "items"):
        for k, v in headers.items():
            hdrs[str(k).lower()] = str(v)

    meta: dict[str, Any] = {}
    if isinstance(body, dict):
        if isinstance(body.get("hermes_routing"), dict):
            meta.update(body["hermes_routing"])
        if isinstance(body.get("metadata"), dict):
            meta.update(body["metadata"])

    env_map = os.environ if env is None else env

    w_raw = _norm_token(
        workload
        or hdrs.get("x-hermes-workload")
        or meta.get("workload")
        or hdrs.get("x-hermes-task-type")
        or meta.get("task_type")
    )
    src_raw = _norm_token(
        source
        or hdrs.get("x-hermes-source")
        or meta.get("source")
        or hdrs.get("x-hermes-lane")
        or meta.get("lane")
    )
    reason_raw = _norm_token(
        deep_reason
        or hdrs.get("x-hermes-deep-reason")
        or meta.get("deep_reason")
    )
    esc = bool(
        escalated
        or meta.get("escalated")
        or hdrs.get("x-hermes-escalated") in ("1", "true", "yes")
    )
    creator = _norm_token(
        hdrs.get("x-hermes-task-creator")
        or meta.get("created_by")
        or env_map.get("HERMES_TASK_CREATOR")
    )
    human_hdr = hdrs.get("x-hermes-interactive") or hdrs.get("x-hermes-human-created")
    human_flag = (
        interactive is True
        or (human_hdr is not None and human_hdr.strip().lower() in ("1", "true", "yes"))
        or bool(meta.get("human_created"))
        or bool(meta.get("interactive"))
        or creator in ("user", "human", "owner")
        or env_map.get("HERMES_HUMAN_CREATED") == "1"
    )
    if interactive is False and not human_flag:
        human_flag = False

    if w_raw:
        normalized = _normalize_workload_name(w_raw)
    elif human_flag:
        normalized = "interactive"
    elif src_raw:
        normalized = _normalize_workload_name(src_raw)
    elif env_map.get("HERMES_POOL_WORKLOAD"):
        normalized = _normalize_workload_name(_norm_token(env_map.get("HERMES_POOL_WORKLOAD")))
    elif env_map.get("HERMES_SELF_WORK") == "1" or _norm_token(env_map.get("HERMES_KANBAN_LANE")) == "hermes":
        normalized = "self_work"
    elif env_map.get("HERMES_CRON_JOB") or env_map.get("HERMES_CRON_JOB_ID"):
        normalized = "cron"
    elif env_map.get("HERMES_KANBAN_TASK"):
        normalized = "product"
    else:
        normalized = "interactive" if interactive is not False else "background"

    if normalized == "interactive":
        human_flag = True

    return WorkloadContext(
        workload=normalized,
        source=src_raw,
        deep_reason=reason_raw,
        human_created=human_flag,
        escalated=esc,
    )


def _normalize_workload_name(raw: str) -> str:
    if raw in ("interactive", "desktop", "tui", "cli", "chat", "user", "human", "human_card", "owner"):
        return "interactive"
    if raw in ("self_work", "self_heal", "hermes", "hermes_maintenance", "maintenance", "auto_replan"):
        return "self_work"
    if raw in FAST_ONLY_WORKLOADS:
        return raw
    if raw in ("product", "babybear", "coglet", "askeve", "research", "games", "worker", "coding"):
        return "product"
    if raw in ("background", "bg", "batch", "eval", "subagent"):
        return "background"
    return "background"


def enforce_tier_policy(
    requested_tier: Optional[str],
    requested_model: Optional[str],
    ctx: WorkloadContext,
    cfg: RouterConfig,
) -> tuple[str, Optional[str], Optional[str], Optional[str]]:
    """Return ``(effective_tier, effective_model, enforced_from, reason)``."""
    tier = (requested_tier or "").strip().lower()
    if not tier:
        tier = infer_model_tier(requested_model) if requested_model else "standard"
    if tier not in TIERS:
        tier = "standard"

    if not cfg.enforce_tier_policy:
        return tier, requested_model, None, None

    if ctx.requires_fast_tier and tier != "fast":
        return "fast", None, tier, "cron_triage_summary_fast_only"

    if tier == "deep" and not ctx.deep_allowed:
        return "standard", None, "deep", "deep_restricted_to_interactive_arch_security_escalation"

    return tier, requested_model, None, None


# ------------------------------------------------------------------- live pacing & headroom --
@dataclass(frozen=True)
class PoolHeadroom:
    provider: str
    headroom: Optional[float]          # None when pacing data absent/stale
    account_scores: dict[str, float]   # sha256_16 -> (1 - used_7d) * (1 - used_5h)
    at_reserve: bool = False
    pace_state: str = "unknown"
    read_at: Optional[float] = None
    stale: bool = False
    account_count: int = 0


def read_pacing_snapshot(
    home: Optional[Path] = None,
    *,
    now: Optional[float] = None,
    stale_seconds: float = DEFAULT_PACING_STALE_SECONDS,
) -> dict[str, PoolHeadroom]:
    """Read live per-account & per-pool headroom from ``<HERMES_HOME>/llm_pacing.json``."""
    cur_now = time.time() if now is None else float(now)
    path = hermes_home(home) / "llm_pacing.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}

    v2 = raw.get("v2") if isinstance(raw.get("v2"), dict) else {}
    v2_pools = v2.get("pools") if isinstance(v2.get("pools"), dict) else {}
    out: dict[str, PoolHeadroom] = {}

    for provider in SUBSCRIPTION_PROVIDERS:
        v2_entry = v2_pools.get(provider) if isinstance(v2_pools.get(provider), dict) else {}
        legacy_entry = raw.get(provider) if isinstance(raw.get(provider), dict) else {}
        pace_dict = legacy_entry.get("pace") if isinstance(legacy_entry.get("pace"), dict) else {}
        pace_state = str(pace_dict.get("state") or "unknown").lower()

        read_at_raw = v2_entry.get("read_at")
        if not isinstance(read_at_raw, (int, float)):
            read_at_raw = legacy_entry.get("read_at")
        read_at = float(read_at_raw) if isinstance(read_at_raw, (int, float)) and math.isfinite(read_at_raw) else None
        stale = read_at is None or (cur_now - read_at > stale_seconds)

        acct_windows: dict[str, dict[str, float]] = {}
        for row in v2_entry.get("accounts") or ():
            if not isinstance(row, dict):
                continue
            aid = str(row.get("id") or "").strip()
            kind = str(row.get("kind") or "").strip()
            used = row.get("used")
            if not aid or kind not in ("five_hour", "seven_day") or not isinstance(used, (int, float)):
                continue
            if not math.isfinite(used):
                continue
            acct_windows.setdefault(aid, {})[kind] = max(0.0, min(100.0, float(used)))

        # Fallback to legacy samples if v2.pools[provider].accounts is missing.
        if not acct_windows and isinstance(legacy_entry.get("samples"), list):
            latest_ts_by_acct: dict[tuple[str, str], tuple[float, float]] = {}
            for sample in legacy_entry["samples"]:
                if not isinstance(sample, (list, tuple)) or len(sample) < 4:
                    continue
                try:
                    ts, label, kind, used = float(sample[0]), str(sample[1]), str(sample[2]), float(sample[3])
                except (TypeError, ValueError):
                    continue
                if kind not in ("five_hour", "seven_day") or not math.isfinite(used):
                    continue
                aid = account_id_hash(label)
                prev = latest_ts_by_acct.get((aid, kind))
                if prev is None or ts >= prev[0]:
                    latest_ts_by_acct[(aid, kind)] = (ts, max(0.0, min(100.0, used)))
            for (aid, kind), (_, used) in latest_ts_by_acct.items():
                acct_windows.setdefault(aid, {})[kind] = used

        account_scores: dict[str, float] = {}
        for aid, windows in acct_windows.items():
            u7 = windows.get("seven_day", 0.0)
            u5 = windows.get("five_hour", 0.0)
            account_scores[aid] = round((1.0 - u7 / 100.0) * (1.0 - u5 / 100.0), 6)

        at_reserve = bool(v2_entry.get("at_reserve")) or pace_state == "held"
        if account_scores and not stale:
            pool_hr = sum(account_scores.values()) / len(account_scores)
            if at_reserve:
                pool_hr = min(pool_hr, INTERACTIVE_FLOOR)
        elif not stale and at_reserve:
            pool_hr = 0.0
        else:
            pool_hr = None

        out[provider] = PoolHeadroom(
            provider=provider,
            headroom=pool_hr,
            account_scores=account_scores,
            at_reserve=at_reserve,
            pace_state=pace_state,
            read_at=read_at,
            stale=stale,
            account_count=len(account_scores),
        )
    return out


# -------------------------------------------------------------------------- circuit breaker --
@dataclass
class _BreakerEntry:
    consecutive_5xx: int = 0
    open_until: float = 0.0
    reason: str = ""
    last_error: str = ""
    opened_count: int = 0


class CircuitBreaker:
    """Thread-safe provider / (provider, model) circuit breaker for 429 & transient 5xx."""

    def __init__(self, *, clock: Callable[[], float] = time.time):
        self._lock = threading.Lock()
        self._clock = clock
        self._states: dict[tuple[str, str], _BreakerEntry] = {}

    def record_success(self, provider: str, model: Optional[str] = None) -> None:
        with self._lock:
            self._states.pop((provider, ""), None)
            if model:
                self._states.pop((provider, model), None)

    def record_failure(
        self,
        provider: str,
        kind: str,
        *,
        model: Optional[str] = None,
        retry_after: Optional[float] = None,
        message: str = "",
        threshold_5xx: int = 1,
    ) -> float:
        now = self._clock()
        key = (provider, model or "") if kind == "quota" and model else (provider, "")
        with self._lock:
            st = self._states.setdefault(key, _BreakerEntry())
            st.last_error = message[:240]
            st.reason = kind
            if kind == "5xx":
                st.consecutive_5xx += 1
                if st.consecutive_5xx < threshold_5xx:
                    return 0.0
                dur = min(300.0, 30.0 * (2 ** min(3, st.consecutive_5xx - threshold_5xx)))
            elif kind == "spend_cap":
                # Upstream project/account spending cap affects every model on this provider.
                dur = max(1800.0, float(retry_after or 1800.0))
            elif kind == "quota":
                dur = min(300.0, max(30.0, float(retry_after or 60.0)))
            elif kind == "auth":
                dur = 120.0
            else:
                dur = 30.0
            st.open_until = max(st.open_until, now + dur)
            st.opened_count += 1
            return st.open_until - now

    def is_open(self, provider: str, model: Optional[str] = None) -> bool:
        now = self._clock()
        with self._lock:
            for key in ((provider, ""), *(([(provider, model)]) if model else [])):
                st = self._states.get(key)
                if st and st.open_until > now:
                    return True
            return False

    def score_multiplier(self, provider: str, model: Optional[str] = None) -> float:
        now = self._clock()
        with self._lock:
            for key in ((provider, ""), *(([(provider, model)]) if model else [])):
                st = self._states.get(key)
                if not st:
                    continue
                if st.open_until > now:
                    return 0.0
                if st.consecutive_5xx > 0:
                    return 0.5
            return 1.0

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = self._clock()
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            for (prov, mdl), st in sorted(self._states.items()):
                label = f"{prov}:{mdl}" if mdl else prov
                remaining = max(0.0, round(st.open_until - now, 1))
                out[label] = {
                    "open": remaining > 0,
                    "remaining_s": remaining,
                    "consecutive_5xx": st.consecutive_5xx,
                    "reason": st.reason,
                    "last_error": st.last_error,
                }
        return out


# ------------------------------------------------------------------ atomic JSON ledger IO --
def _locked_json_update(
    path: Path,
    default_factory: Callable[[], dict[str, Any]],
    fn: Callable[[dict[str, Any]], Any],
) -> Any:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = default_factory()
            except (OSError, ValueError):
                data = default_factory()
            res = fn(data)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
            return res
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _locked_json_read(path: Path, default_factory: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    if not path.exists():
        return default_factory()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else default_factory()
    except (OSError, ValueError):
        return default_factory()


# -------------------------------------------------------------------- Gemini USD spend cap --
class SpendTracker:
    """Persistent daily + monthly USD spend ledger with pre-call reservation for Gemini."""

    def __init__(self, home: Optional[Path] = None, *, clock: Callable[[], float] = time.time):
        self._home = home
        self._clock = clock
        self._lock = threading.Lock()
        self._inflight: dict[str, float] = {}

    def path(self) -> Path:
        return hermes_home(self._home) / "pool-llm" / "gemini_spend.json"

    def _keys(self) -> tuple[str, str]:
        dt = datetime.fromtimestamp(self._clock(), tz=timezone.utc)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m")

    @staticmethod
    def _normalize_doc(doc: dict[str, Any], day: str, month: str) -> dict[str, Any]:
        days = doc.setdefault("days", {})
        months = doc.setdefault("months", {})
        # Keep recent 45 days and 6 months bounded.
        for old_day in sorted(days)[:-45]:
            days.pop(old_day, None)
        for old_month in sorted(months)[:-6]:
            months.pop(old_month, None)
        days.setdefault(day, {"usd": 0.0, "calls": 0, "by_model": {}})
        months.setdefault(month, {"usd": 0.0, "calls": 0})
        return doc

    def check_and_reserve(
        self,
        reservation_id: str,
        model: str,
        est_prompt_tokens: int,
        max_tokens: int,
        *,
        daily_cap_usd: float,
        monthly_cap_usd: float,
    ) -> float:
        day, month = self._keys()
        est_usd = estimate_gemini_precall_usd(model, est_prompt_tokens, max_tokens)
        with self._lock:
            doc = _locked_json_read(self.path(), dict)
            day_spent = float(((doc.get("days") or {}).get(day) or {}).get("usd") or 0.0)
            month_spent = float(((doc.get("months") or {}).get(month) or {}).get("usd") or 0.0)
            inflight_usd = sum(self._inflight.values())
            if daily_cap_usd > 0 and (
                day_spent + inflight_usd >= daily_cap_usd
                or day_spent + inflight_usd + est_usd > daily_cap_usd
            ):
                raise SpendCapExceeded(
                    f"Gemini daily USD spend cap reached (${day_spent + inflight_usd:.4f} / ${daily_cap_usd:.2f})",
                    spent_usd=day_spent + inflight_usd,
                    cap_usd=daily_cap_usd,
                    period="daily",
                )
            if monthly_cap_usd > 0 and (
                month_spent + inflight_usd >= monthly_cap_usd
                or month_spent + inflight_usd + est_usd > monthly_cap_usd
            ):
                raise SpendCapExceeded(
                    f"Gemini monthly USD spend cap reached (${month_spent + inflight_usd:.4f} / ${monthly_cap_usd:.2f})",
                    spent_usd=month_spent + inflight_usd,
                    cap_usd=monthly_cap_usd,
                    period="monthly",
                )
            self._inflight[reservation_id] = est_usd
            return est_usd

    def commit(
        self,
        reservation_id: str,
        model: str,
        *,
        prompt_tokens: int,
        output_tokens: int,
        cached_tokens: int = 0,
    ) -> float:
        day, month = self._keys()
        actual = compute_gemini_cost_usd(
            model,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            utc_day=day,
        )
        with self._lock:
            self._inflight.pop(reservation_id, None)

            def update(doc: dict[str, Any]) -> None:
                self._normalize_doc(doc, day, month)
                d = doc["days"][day]
                d["usd"] = round(float(d.get("usd") or 0.0) + actual, 8)
                d["calls"] = int(d.get("calls") or 0) + 1
                bm = d.setdefault("by_model", {})
                bare = bare_gemini_model(model)
                bm[bare] = round(float(bm.get(bare) or 0.0) + actual, 8)
                m = doc["months"][month]
                m["usd"] = round(float(m.get("usd") or 0.0) + actual, 8)
                m["calls"] = int(m.get("calls") or 0) + 1
                doc["updated_at"] = round(self._clock(), 3)

            _locked_json_update(self.path(), dict, update)
        return actual

    def release(self, reservation_id: str) -> None:
        with self._lock:
            self._inflight.pop(reservation_id, None)

    def snapshot(self, *, daily_cap_usd: float, monthly_cap_usd: float) -> dict[str, Any]:
        day, month = self._keys()
        with self._lock:
            doc = _locked_json_read(self.path(), dict)
            day_row = (doc.get("days") or {}).get(day) or {}
            month_row = (doc.get("months") or {}).get(month) or {}
            inflight_usd = round(sum(self._inflight.values()), 6)
        day_usd = round(float(day_row.get("usd") or 0.0), 6)
        month_usd = round(float(month_row.get("usd") or 0.0), 6)
        return {
            "day": day,
            "spent_today_usd": day_usd,
            "daily_cap_usd": daily_cap_usd,
            "remaining_today_usd": max(0.0, round(daily_cap_usd - day_usd - inflight_usd, 6)) if daily_cap_usd > 0 else None,
            "calls_today": int(day_row.get("calls") or 0),
            "by_model_today_usd": dict(day_row.get("by_model") or {}),
            "month": month,
            "spent_month_usd": month_usd,
            "monthly_cap_usd": monthly_cap_usd,
            "remaining_month_usd": max(0.0, round(monthly_cap_usd - month_usd - inflight_usd, 6)) if monthly_cap_usd > 0 else None,
            "inflight_usd": inflight_usd,
        }


# ------------------------------------------------------------------ self-work token ledger --
class TokenLedger:
    """Daily token accounting enforcing <=10% ceiling for Hermes self-work."""

    def __init__(self, home: Optional[Path] = None, *, clock: Callable[[], float] = time.time):
        self._home = home
        self._clock = clock
        self._lock = threading.Lock()
        self._inflight: dict[str, tuple[int, bool]] = {}

    def path(self) -> Path:
        return hermes_home(self._home) / "pool-llm" / "token_ledger.json"

    def _day(self) -> str:
        return datetime.fromtimestamp(self._clock(), tz=timezone.utc).strftime("%Y-%m-%d")

    @staticmethod
    def _ensure_day(doc: dict[str, Any], day: str) -> dict[str, Any]:
        days = doc.setdefault("days", {})
        for old_day in sorted(days)[:-30]:
            days.pop(old_day, None)
        return days.setdefault(
            day,
            {
                "total_tokens": 0,
                "self_work_tokens": 0,
                "by_workload": {},
                "by_tier": {},
                "by_provider": {},
            },
        )

    def check_and_reserve(
        self,
        reservation_id: str,
        ctx: WorkloadContext,
        est_tokens: int,
        *,
        max_self_work_share: float,
    ) -> None:
        day = self._day()
        est = max(1, int(est_tokens or 1))
        with self._lock:
            if ctx.is_self_work:
                doc = _locked_json_read(self.path(), dict)
                row = (doc.get("days") or {}).get(day) or {}
                total = int(row.get("total_tokens") or 0) + sum(t for t, _ in self._inflight.values())
                self_toks = int(row.get("self_work_tokens") or 0) + sum(t for t, sw in self._inflight.values() if sw)
                if (
                    (total > 0 and (self_toks / total) >= max_self_work_share)
                    or ((self_toks + est) / (total + est)) > max_self_work_share
                ):
                    raise SelfWorkCeilingExceeded(
                        f"Hermes self-work daily token ceiling exceeded "
                        f"({self_toks}/{total} tokens, cap={max_self_work_share:.0%})",
                        self_work_tokens=self_toks,
                        total_tokens=total,
                        cap_share=max_self_work_share,
                    )
            self._inflight[reservation_id] = (est, ctx.is_self_work)

    def commit(
        self,
        reservation_id: str,
        *,
        ctx: WorkloadContext,
        tier: str,
        provider: str,
        total_tokens: int,
    ) -> None:
        day = self._day()
        toks = max(0, int(total_tokens or 0))
        with self._lock:
            self._inflight.pop(reservation_id, None)

            def update(doc: dict[str, Any]) -> None:
                row = self._ensure_day(doc, day)
                row["total_tokens"] = int(row.get("total_tokens") or 0) + toks
                if ctx.is_self_work:
                    row["self_work_tokens"] = int(row.get("self_work_tokens") or 0) + toks
                for bucket, key in (("by_workload", ctx.workload), ("by_tier", tier), ("by_provider", provider)):
                    b = row.setdefault(bucket, {})
                    b[key] = int(b.get(key) or 0) + toks
                doc["updated_at"] = round(self._clock(), 3)

            _locked_json_update(self.path(), dict, update)

    def release(self, reservation_id: str) -> None:
        with self._lock:
            self._inflight.pop(reservation_id, None)

    def snapshot(self, *, max_self_work_share: float) -> dict[str, Any]:
        day = self._day()
        with self._lock:
            doc = _locked_json_read(self.path(), dict)
            row = (doc.get("days") or {}).get(day) or {}
        total = int(row.get("total_tokens") or 0)
        self_toks = int(row.get("self_work_tokens") or 0)
        return {
            "day": day,
            "total_tokens": total,
            "self_work_tokens": self_toks,
            "self_work_share": round(self_toks / total, 6) if total > 0 else 0.0,
            "self_work_cap_share": max_self_work_share,
            "by_workload": dict(row.get("by_workload") or {}),
            "by_tier": dict(row.get("by_tier") or {}),
            "by_provider": dict(row.get("by_provider") or {}),
        }


# ---------------------------------------------------------------- candidate scoring & order --
@dataclass(frozen=True)
class ScoredCandidate:
    route: RouteSpec
    tier: str
    score: float
    headroom: Optional[float]
    eligible: bool
    skip_reason: str = ""


def build_tier_candidates(
    tier: str,
    managed_cfg: Optional[dict] = None,
    *,
    include_gemini: bool = True,
) -> list[RouteSpec]:
    """Build candidate routes for ``tier``, preserving registry model order per provider
    while ignoring static ``weight`` (never honoring weight=97 hacks) and appending metered
    Gemini routes as bounded fallback."""
    out: list[RouteSpec] = []
    seen: set[tuple[str, str]] = set()

    if managed_cfg and isinstance(managed_cfg.get("model_routing"), dict):
        policy = managed_cfg["model_routing"]
        raw_routes = (policy.get("routes") or {}).get(tier) or []
        for r in raw_routes:
            if not isinstance(r, dict):
                continue
            if r.get("eligible") is False or r.get("funding_verified") is False:
                continue
            prov = str(r.get("provider") or "").strip()
            model = str(r.get("model") or "").strip()
            billing = str(r.get("billing") or ("metered" if prov == "gemini" else "subscription"))
            if not prov or not model or (prov, model) in seen:
                continue
            if prov != "gemini" and billing != "subscription":
                continue
            caps = r.get("capabilities") if isinstance(r.get("capabilities"), dict) else {}
            spec = RouteSpec(
                provider=prov,
                model=model,
                billing=billing,
                context_tokens=int(caps.get("context_tokens") or (1_000_000 if prov == "anthropic" else 272_000)),
                tools=bool(caps.get("tools", True)),
                vision=bool(caps.get("vision", True)),
                streaming=bool(caps.get("streaming", True)),
            )
            seen.add((prov, model))
            out.append(spec)

    for spec in DEFAULT_TIER_ROUTES.get(tier, ()):
        if spec.billing == "metered" and not include_gemini:
            continue
        # When managed_cfg exists, respect provider exclusions for subscription providers if the
        # host explicitly marked ALL routes of that provider ineligible in that tier, unless empty.
        if (spec.provider, spec.model) not in seen:
            if spec.billing == "subscription" and managed_cfg and isinstance(managed_cfg.get("model_routing"), dict):
                raw_tier = (managed_cfg["model_routing"].get("routes") or {}).get(tier) or []
                if any(isinstance(r, dict) and r.get("provider") == spec.provider and r.get("eligible") is False for r in raw_tier):
                    continue
                if raw_tier and not any(
                    isinstance(r, dict) and r.get("provider") == spec.provider for r in raw_tier
                ):
                    continue
            seen.add((spec.provider, spec.model))
            out.append(spec)

    if not include_gemini:
        out = [s for s in out if s.provider != "gemini"]
    return out


def score_candidates(
    candidates: Iterable[RouteSpec],
    *,
    tier: str,
    ctx: WorkloadContext,
    cfg: RouterConfig,
    pacing: dict[str, PoolHeadroom],
    breaker: CircuitBreaker,
    pool_availability: Optional[dict[str, float]] = None,
    excluded_providers: set[str] = frozenset(),
    preferred_provider: Optional[str] = None,
    min_context_tokens: int = 0,
    needs_tools: bool = False,
) -> list[ScoredCandidate]:
    """Score and sort candidates by live headroom, respecting 20%/30% floors and breaker state."""
    avail_map = pool_availability or {}
    any_fresh_pacing = any(
        p is not None and p.headroom is not None and not p.stale
        for p in pacing.values()
    )
    scored: list[ScoredCandidate] = []

    for idx, spec in enumerate(candidates):
        prov = spec.provider
        if prov in excluded_providers:
            scored.append(ScoredCandidate(spec, tier, -1.0, None, False, "excluded"))
            continue
        if min_context_tokens and spec.context_tokens < min_context_tokens:
            scored.append(ScoredCandidate(spec, tier, -1.0, None, False, "context_too_small"))
            continue
        if needs_tools and not spec.tools:
            scored.append(ScoredCandidate(spec, tier, -1.0, None, False, "no_tools"))
            continue
        if breaker.is_open(prov, spec.model):
            scored.append(ScoredCandidate(spec, tier, 0.0, None, False, "circuit_breaker_open"))
            continue

        if spec.billing == "metered" or prov == "gemini":
            if not cfg.gemini_fallback_enabled and preferred_provider != "gemini" and tier != "carbon":
                scored.append(ScoredCandidate(spec, tier, -1.0, None, False, "gemini_fallback_disabled"))
                continue
            if ctx.is_self_work:
                scored.append(ScoredCandidate(spec, tier, -1.0, None, False, "self_work_no_metered_gemini"))
                continue
            if ctx.is_background_sheddable and preferred_provider != "gemini" and tier != "carbon":
                # Background/cron should be shed when subscription pools are <30%, not spill to paid Google.
                scored.append(ScoredCandidate(spec, tier, -1.0, None, False, "background_shed_no_metered_spill"))
                continue
            # Metered Gemini always ranks behind healthy subscription pools (base score 0.01) unless explicitly chosen.
            base = 0.80 if preferred_provider == "gemini" or tier == "carbon" else 0.01
            mult = breaker.score_multiplier(prov, spec.model)
            scored.append(ScoredCandidate(spec, tier, round(base * mult - idx * 1e-4, 6), 1.0, True))
            continue

        p_info = pacing.get(prov)
        live_avail = avail_map.get(prov)
        if live_avail is not None and live_avail <= 0.0:
            scored.append(ScoredCandidate(spec, tier, 0.0, 0.0, False, "pool_exhausted"))
            continue

        if p_info is not None and p_info.headroom is not None and not p_info.stale:
            hr = p_info.headroom
            if live_avail is not None and live_avail < 1.0:
                hr = min(hr, live_avail)
        elif any_fresh_pacing and preferred_provider != prov:
            # When live pacing is active for sibling pools, don't let an unpaced/stale pool
            # preempt healthy paced pools or bypass interactive/background headroom floors.
            unpaced_default = max(0.0, cfg.interactive_floor - 0.05)
            hr = unpaced_default if live_avail is None else min(live_avail, unpaced_default)
        else:
            hr = 1.0 if live_avail is None else live_avail

        if hr <= 0.0:
            scored.append(ScoredCandidate(spec, tier, 0.0, hr, False, "headroom_zero"))
            continue

        if ctx.is_background_sheddable and hr < cfg.background_shed_threshold:
            scored.append(
                ScoredCandidate(spec, tier, 0.0, hr, False, f"background_shed_below_{int(cfg.background_shed_threshold*100)}pct")
            )
            continue

        if not ctx.is_interactive and hr <= cfg.interactive_floor:
            scored.append(
                ScoredCandidate(spec, tier, 0.0, hr, False, f"reserved_interactive_floor_{int(cfg.interactive_floor*100)}pct")
            )
            continue

        mult = breaker.score_multiplier(prov, spec.model)
        pref_bonus = 0.05 if preferred_provider and prov == preferred_provider else 0.0
        # Keep subscription pools strictly above metered Gemini fallback (base >= 0.05 + headroom).
        final_score = round(0.10 + (hr * mult) + pref_bonus - idx * 1e-4, 6)
        scored.append(ScoredCandidate(spec, tier, final_score, hr, True))

    scored.sort(key=lambda item: (item.eligible, item.score), reverse=True)
    return scored


def order_entries_by_headroom(
    entries: list[Any],
    pacing_entry: Optional[PoolHeadroom],
) -> list[Any]:
    """Sort available pool entries descending by live account headroom when known."""
    if not entries or pacing_entry is None or not pacing_entry.account_scores or pacing_entry.stale:
        return list(entries)

    def key(entry: Any) -> tuple[float, int]:
        label = str(getattr(entry, "label", "") or "")
        aid = account_id_hash(label) if label else ""
        score = pacing_entry.account_scores.get(aid, 0.5)
        prio = int(getattr(entry, "priority", 0) or 0)
        return (-score, prio)

    return sorted(entries, key=key)


def router_status_snapshot(
    *,
    home: Optional[Path] = None,
    cfg: Optional[RouterConfig] = None,
    breaker: Optional[CircuitBreaker] = None,
    spend_tracker: Optional[SpendTracker] = None,
    token_ledger: Optional[TokenLedger] = None,
    pool_availability: Optional[dict[str, float]] = None,
) -> dict[str, Any]:
    cfg = cfg or load_router_config()
    pacing = read_pacing_snapshot(home, stale_seconds=cfg.pacing_stale_seconds)
    pools_out: dict[str, Any] = {}
    for prov in SUBSCRIPTION_PROVIDERS:
        info = pacing.get(prov)
        pools_out[prov] = {
            "headroom": round(info.headroom, 4) if info and info.headroom is not None else None,
            "headroom_pct": round(info.headroom * 100.0, 2) if info and info.headroom is not None else None,
            "at_reserve": info.at_reserve if info else False,
            "pace_state": info.pace_state if info else "unknown",
            "stale": info.stale if info else True,
            "accounts": info.account_count if info else 0,
            "live_availability": (pool_availability or {}).get(prov),
            "interactive_only": (
                info is not None and info.headroom is not None and not info.stale
                and info.headroom <= cfg.interactive_floor
            ),
            "background_shed": (
                info is not None and info.headroom is not None and not info.stale
                and info.headroom < cfg.background_shed_threshold
            ),
        }

    st = spend_tracker or SpendTracker(home)
    tl = token_ledger or TokenLedger(home)
    return {
        "version": "v2",
        "policy": {
            "interactive_floor": cfg.interactive_floor,
            "background_shed_threshold": cfg.background_shed_threshold,
            "self_work_max_share": cfg.self_work_max_share,
            "gemini_daily_cap_usd": cfg.gemini_daily_cap_usd,
            "gemini_monthly_cap_usd": cfg.gemini_monthly_cap_usd,
            "enforce_tier_policy": cfg.enforce_tier_policy,
            "reroute_on_policy_block": cfg.reroute_on_policy_block,
        },
        "pools": pools_out,
        "circuit_breaker": breaker.snapshot() if breaker else {},
        "gemini_spend": st.snapshot(
            daily_cap_usd=cfg.gemini_daily_cap_usd,
            monthly_cap_usd=cfg.gemini_monthly_cap_usd,
        ),
        "token_ledger": tl.snapshot(max_self_work_share=cfg.self_work_max_share),
    }
