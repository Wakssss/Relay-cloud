"""AI Spend Guard, Burst Rate-Limiter, Backup Key Failover, and Plan-Based Model Tiering for CutVelo.

Protects the server owner from surprise Groq / Gemini API bills:
1. Hard monthly USD spend cap (`AI_MONTHLY_BUDGET_USD`, default $20.00; set 0 to disable).
2. Per-minute burst rate limit (`AI_MAX_CALLS_PER_MIN`, default 30 calls/min).
3. Automatic backup key failover (`GROQ_API_KEY_2` / `GROQ_API_KEY_3`, `GEMINI_API_KEY_2` / `GEMINI_API_KEY_3`).
4. Plan-based model tiering: Free tier uses ultra-cheap fast models; Pro / Agency / Owner get flagship models.
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time


_LOCK = threading.Lock()
_CALL_TIMESTAMPS: deque[float] = deque()
_THREAD_CTX = threading.local()
_LEDGER_PATH: Path | None = None

# Conservative per-million-token USD pricing estimates (slightly above list so cap triggers safely early)
_MODEL_RATES_PER_1M: dict[str, tuple[float, float]] = {
    # Groq models: (input_usd_per_1M, output_usd_per_1M)
    "openai/gpt-oss-120b": (0.30, 0.75),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    # Gemini models
    "gemini-3.8-flash": (0.15, 0.60),
    "gemini-3.5-flash-lite": (0.05, 0.20),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 5.00),
}
# Groq Whisper Large v3 Turbo: ~$0.04 per audio hour (~$0.00067/min)
_WHISPER_USD_PER_MIN = 0.0008

FREE_GROQ_MODEL = "llama-3.1-8b-instant"
FREE_GEMINI_MODEL = "gemini-3.5-flash-lite"


def configure_ledger(data_dir: str | Path) -> None:
    """Point the persistent monthly spend ledger into the app's data directory."""
    global _LEDGER_PATH
    with _LOCK:
        _LEDGER_PATH = Path(data_dir) / "ai_spend_ledger.json"


def _month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def monthly_budget_usd() -> float:
    raw = str(os.environ.get("AI_MONTHLY_BUDGET_USD") or "20").strip()
    try:
        val = float(raw)
        return max(0.0, val)
    except ValueError:
        return 20.0


def max_calls_per_min() -> int:
    raw = str(os.environ.get("AI_MAX_CALLS_PER_MIN") or "30").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 30


def _load_ledger_locked() -> dict:
    month = _month_key()
    empty = {
        "month": month,
        "spent_usd": 0.0,
        "calls": {"groq": 0, "whisper": 0, "gemini": 0},
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if _LEDGER_PATH is None or not _LEDGER_PATH.is_file():
        return empty
    try:
        data = json.loads(_LEDGER_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("month") == month:
            data.setdefault("spent_usd", 0.0)
            data.setdefault("calls", {"groq": 0, "whisper": 0, "gemini": 0})
            return data
    except Exception:
        pass
    return empty


def _save_ledger_locked(ledger: dict) -> None:
    if _LEDGER_PATH is None:
        return
    try:
        _LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
        ledger["updated_at"] = datetime.now(timezone.utc).isoformat()
        tmp = _LEDGER_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        tmp.replace(_LEDGER_PATH)
    except Exception:
        pass


def check_ai_guard(provider: str = "ai") -> None:
    """Enforce both hard monthly spend cap and per-minute burst limit before any paid AI call."""
    budget = monthly_budget_usd()
    rpm = max_calls_per_min()
    now = time.monotonic()

    with _LOCK:
        ledger = _load_ledger_locked()
        if budget > 0 and float(ledger.get("spent_usd") or 0.0) >= budget:
            raise ValueError(
                f"Monthly AI budget limit (${budget:.2f}) reached. Increase AI_MONTHLY_BUDGET_USD or wait until next month."
            )
        if rpm > 0:
            cutoff = now - 60.0
            while _CALL_TIMESTAMPS and _CALL_TIMESTAMPS[0] < cutoff:
                _CALL_TIMESTAMPS.popleft()
            if len(_CALL_TIMESTAMPS) >= rpm:
                raise ValueError("AI server is busy right now. Wait a few seconds and try again.")
            _CALL_TIMESTAMPS.append(now)


def record_llm_spend(provider: str, model: str, prompt_chars: int, response_chars: int = 1200, image_count: int = 0) -> float:
    """Estimate & persist USD spend for a Groq or Gemini LLM/Vision call."""
    in_tok = max(100, int(prompt_chars / 3.8)) + int(image_count) * 450
    out_tok = max(80, int(response_chars / 3.8))
    in_rate, out_rate = _MODEL_RATES_PER_1M.get(model, (0.30, 0.75))
    cost = (in_tok * in_rate + out_tok * out_rate) / 1_000_000.0
    _add_spend(provider, cost)
    return cost


def record_whisper_spend(duration_sec: float) -> float:
    """Estimate & persist USD spend for a Groq Whisper transcription call."""
    mins = max(0.25, float(duration_sec or 60.0) / 60.0)
    cost = mins * _WHISPER_USD_PER_MIN
    _add_spend("whisper", cost)
    return cost


def _add_spend(bucket: str, cost_usd: float) -> None:
    with _LOCK:
        ledger = _load_ledger_locked()
        ledger["spent_usd"] = round(float(ledger.get("spent_usd") or 0.0) + max(0.0, float(cost_usd)), 6)
        calls = ledger.setdefault("calls", {"groq": 0, "whisper": 0, "gemini": 0})
        calls[bucket] = int(calls.get(bucket) or 0) + 1
        _save_ledger_locked(ledger)


def get_budget_status() -> dict:
    """Return current monthly AI spend, cap, call counts, and backup key availability."""
    budget = monthly_budget_usd()
    with _LOCK:
        ledger = _load_ledger_locked()
    spent = round(float(ledger.get("spent_usd") or 0.0), 4)
    pct = round(min(100.0, (spent / budget) * 100.0), 1) if budget > 0 else 0.0
    return {
        "month": ledger.get("month") or _month_key(),
        "spent_usd": spent,
        "budget_usd": budget,
        "remaining_usd": round(max(0.0, budget - spent), 4) if budget > 0 else None,
        "pct_used": pct,
        "cap_reached": bool(budget > 0 and spent >= budget),
        "max_calls_per_min": max_calls_per_min(),
        "calls": dict(ledger.get("calls") or {}),
        "groq_backup_keys": len(get_backup_keys("GROQ_API_KEY")),
        "gemini_backup_keys": len(get_backup_keys("GEMINI_API_KEY")),
        "free_tier_models": {"groq": FREE_GROQ_MODEL, "gemini": FREE_GEMINI_MODEL},
    }


def get_backup_keys(env_prefix: str) -> list[str]:
    """Read optional backup keys like GROQ_API_KEY_2, GROQ_API_KEY_3 from environment."""
    out: list[str] = []
    for idx in (2, 3, 4):
        val = str(os.environ.get(f"{env_prefix}_{idx}") or "").strip()
        if val and val not in out:
            out.append(val)
    return out


def candidate_keys(primary_key: str, env_prefix: str) -> list[str]:
    """Return ordered list of [primary_key, ...backup_keys] without duplicates."""
    keys: list[str] = []
    p = str(primary_key or "").strip()
    if p:
        keys.append(p)
    for bk in get_backup_keys(env_prefix):
        if bk not in keys:
            keys.append(bk)
    return keys


@contextmanager
def plan_context(plan_id: str | None):
    """Thread-local plan context ('free', 'pro', 'agency', 'owner') for automatic model tiering."""
    prev = getattr(_THREAD_CTX, "plan_id", None)
    _THREAD_CTX.plan_id = str(plan_id or "").strip().lower() or None
    try:
        yield
    finally:
        _THREAD_CTX.plan_id = prev


def current_plan_id() -> str:
    return str(getattr(_THREAD_CTX, "plan_id", None) or "").strip().lower()


def select_tiered_model(provider: str, requested_model: str, plan_id: str | None = None) -> str:
    """Use cost-efficient fast models for Free-tier users; flagship models for Pro / Agency / Owner."""
    tier = str(plan_id or current_plan_id() or "").strip().lower()
    if tier == "free":
        if provider == "groq":
            return FREE_GROQ_MODEL
        if provider == "gemini":
            return FREE_GEMINI_MODEL
    return requested_model
