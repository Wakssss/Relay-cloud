"""CutVelo Gift Code Engine: create, list, revoke, and redeem Pro & Agency gift codes.

- Persists codes & redemptions to `<data>/gift_codes.json`.
- Also supports env-var bootstrap (`CUTVELO_GIFT_CODES="CODE:pro:30:10,VIPAGY:agency:30:5"`)
  so codes configured in Render Environment survive ephemeral disk restarts.
- Includes brute-force rate limiting on `/api/gift-codes/redeem`.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import threading
import time


_LOCK = threading.Lock()
_STORE_PATH: Path | None = None
_REDEEM_ATTEMPTS: deque[float] = deque()

# Unambiguous uppercase alphanumeric alphabet (no 0/O/1/I/L)
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_VALID_PLANS = {
    "pro": {"name": "Pro", "monthly_clips": 40},
    "agency": {"name": "Agency", "monthly_clips": 150},
}


def configure_store(data_dir: str | Path) -> None:
    global _STORE_PATH
    with _LOCK:
        _STORE_PATH = Path(data_dir) / "gift_codes.json"
        _bootstrap_env_codes_locked()


def _normalize_code(raw: str) -> str:
    return "".join(ch for ch in str(raw or "").upper().strip() if ch.isalnum() or ch == "-")[:32]


def _load_locked() -> dict:
    if _STORE_PATH is None or not _STORE_PATH.is_file():
        return {"codes": {}}
    try:
        data = json.loads(_STORE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("codes"), dict):
            return data
    except Exception:
        pass
    return {"codes": {}}


def _save_locked(data: dict) -> None:
    if _STORE_PATH is None:
        return
    try:
        _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _STORE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(_STORE_PATH)
    except Exception:
        pass


def _bootstrap_env_codes_locked() -> None:
    """Seed gift codes from CUTVELO_GIFT_CODES env var (e.g. 'CUTV-PRO-VIP1:pro:30:10,AGYFREE:agency:14:5')."""
    raw = str(os.environ.get("CUTVELO_GIFT_CODES") or "").strip()
    if not raw:
        return
    data = _load_locked()
    codes = data["codes"]
    changed = False
    for entry in raw.split(","):
        parts = [p.strip() for p in entry.split(":")]
        if len(parts) < 2:
            continue
        code = _normalize_code(parts[0])
        plan_id = parts[1].lower()
        if not code or plan_id not in _VALID_PLANS or code in codes:
            continue
        try:
            days = max(0, int(parts[2])) if len(parts) >= 3 else 30
        except ValueError:
            days = 30
        try:
            max_uses = max(1, int(parts[3])) if len(parts) >= 4 else 1
        except ValueError:
            max_uses = 1
        codes[code] = {
            "code": code,
            "plan_id": plan_id,
            "duration_days": days,
            "max_uses": max_uses,
            "uses": 0,
            "active": True,
            "note": "env",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "redeemers": [],
        }
        changed = True
    if changed:
        _save_locked(data)


def _generate_random_code(plan_id: str) -> str:
    prefix = "AGY" if plan_id == "agency" else "PRO"
    part1 = "".join(secrets.choice(_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(_ALPHABET) for _ in range(4))
    return f"CUTV-{prefix}-{part1}-{part2}"


def create_codes(
    *,
    plan_id: str = "pro",
    duration_days: int = 30,
    max_uses: int = 1,
    count: int = 1,
    custom_code: str = "",
    note: str = "",
) -> list[dict]:
    plan = str(plan_id or "pro").strip().lower()
    if plan not in _VALID_PLANS:
        raise ValueError("Plan must be 'pro' or 'agency'.")
    try:
        days = max(0, min(3650, int(duration_days)))
    except (TypeError, ValueError):
        days = 30
    try:
        uses_cap = max(1, min(10000, int(max_uses)))
    except (TypeError, ValueError):
        uses_cap = 1
    try:
        n = max(1, min(25, int(count)))
    except (TypeError, ValueError):
        n = 1

    clean_note = " ".join(str(note or "").split()).strip()[:120]
    created: list[dict] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    with _LOCK:
        _bootstrap_env_codes_locked()
        data = _load_locked()
        codes = data["codes"]
        if custom_code:
            code = _normalize_code(custom_code)
            if len(code) < 4:
                raise ValueError("Custom gift code must be at least 4 characters.")
            if code in codes:
                raise ValueError(f"Gift code '{code}' already exists.")
            rec = {
                "code": code,
                "plan_id": plan,
                "duration_days": days,
                "max_uses": uses_cap,
                "uses": 0,
                "active": True,
                "note": clean_note,
                "created_at": now_iso,
                "redeemers": [],
            }
            codes[code] = rec
            created.append(dict(rec))
        else:
            for _ in range(n):
                code = _generate_random_code(plan)
                while code in codes:
                    code = _generate_random_code(plan)
                rec = {
                    "code": code,
                    "plan_id": plan,
                    "duration_days": days,
                    "max_uses": uses_cap,
                    "uses": 0,
                    "active": True,
                    "note": clean_note,
                    "created_at": now_iso,
                    "redeemers": [],
                }
                codes[code] = rec
                created.append(dict(rec))
        _save_locked(data)
    return created


def list_codes() -> list[dict]:
    with _LOCK:
        _bootstrap_env_codes_locked()
        data = _load_locked()
        items = list(data["codes"].values())
    items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return items


def revoke_code(raw_code: str) -> dict:
    code = _normalize_code(raw_code)
    if not code:
        raise ValueError("Provide a gift code to revoke.")
    with _LOCK:
        data = _load_locked()
        rec = data["codes"].get(code)
        if not rec:
            raise ValueError(f"Gift code '{code}' not found.")
        rec["active"] = False
        _save_locked(data)
        return dict(rec)


def redeem_code(raw_code: str, redeemer_id: str = "") -> dict:
    """Validate and redeem a gift code, returning the unlocked plan & expiry."""
    now_mono = time.monotonic()
    code = _normalize_code(raw_code)
    if len(code) < 4:
        raise ValueError("Enter a valid gift code.")

    clean_redeemer = str(redeemer_id or "").strip()[:120]

    with _LOCK:
        # Brute-force protection: max 15 redeem attempts per minute globally
        cutoff = now_mono - 60.0
        while _REDEEM_ATTEMPTS and _REDEEM_ATTEMPTS[0] < cutoff:
            _REDEEM_ATTEMPTS.popleft()
        if len(_REDEEM_ATTEMPTS) >= 15:
            raise ValueError("Too many gift code attempts. Wait a minute and try again.")
        _REDEEM_ATTEMPTS.append(now_mono)

        _bootstrap_env_codes_locked()
        data = _load_locked()
        rec = data["codes"].get(code)
        if not rec or not rec.get("active", True):
            raise ValueError("Invalid or expired gift code.")

        uses = int(rec.get("uses") or 0)
        max_uses = int(rec.get("max_uses") or 1)
        redeemers = list(rec.get("redeemers") or [])

        if clean_redeemer and clean_redeemer in redeemers:
            raise ValueError("You have already redeemed this gift code.")
        if uses >= max_uses:
            raise ValueError("This gift code has already been fully claimed.")

        plan_id = str(rec.get("plan_id") or "pro").lower()
        if plan_id not in _VALID_PLANS:
            plan_id = "pro"
        plan_info = _VALID_PLANS[plan_id]
        days = max(0, int(rec.get("duration_days") or 0))
        now_dt = datetime.now(timezone.utc)
        expires_at = (now_dt + timedelta(days=days)).isoformat() if days > 0 else "lifetime"

        rec["uses"] = uses + 1
        if clean_redeemer:
            redeemers.append(clean_redeemer)
            rec["redeemers"] = redeemers[-500:]
        rec["last_redeemed_at"] = now_dt.isoformat()
        _save_locked(data)

    dur_label = f"for {days} days" if days > 0 else "(Lifetime)"
    return {
        "ok": True,
        "code": code,
        "plan_id": plan_id,
        "plan_name": plan_info["name"],
        "monthly_clips": plan_info["monthly_clips"],
        "duration_days": days,
        "expires_at": expires_at,
        "message": f"{plan_info['name']} plan unlocked {dur_label} — Zero Ads & Flagship AI active!",
    }
