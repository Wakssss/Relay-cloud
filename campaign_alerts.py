"""New campaign watcher & alert delivery (Expo Push, Email via Resend/SMTP, and Webhook)."""
from __future__ import annotations

from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape as html_escape
import ipaddress
import json
import os
import re
import smtplib
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

import requests

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
RESEND_API_URL = "https://api.resend.com/emails"
VAULT_SECRET_KEY = "campaign_alert_secrets"
VALID_SOURCES = ("content_rewards", "vyro")
EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
EXPO_TOKEN_RE = re.compile(r"^(?:ExponentPushToken|ExpoPushToken)\[[A-Za-z0-9._~+-]{6,160}\]$")

DEFAULT_CONFIG = {
    "enabled": True,
    "interval_minutes": 15,
    "sources": ["content_rewards", "vyro"],
    "min_rate": 0.0,
    "max_age_hours": 48,
    "include_pools": True,
    "skip_locked_vyro": True,
    "alert_on_vyro_unlock": True,
    "push_enabled": True,
    "email_enabled": False,
    "email_to": "",
    "email_provider": "auto",  # "auto" | "resend" | "smtp"
    "email_from": "",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": 465,
    "smtp_user": "",
    "webhook_enabled": False,
}

DEFAULT_META = {
    "initialized": False,
    "last_checked_at": None,
    "last_alert_at": None,
    "last_read_at": None,
    "last_error": None,
    "last_delivery": None,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_text(val) -> str:
    return re.sub(r"[\u2066-\u2069]", "", str(val or "")).strip()


def _parse_rate_info(item: dict) -> tuple[float | None, bool, str]:
    """Return (max_rate_usd_per_1k, is_pool, display_rate)."""
    raw_rate = _clean_text(item.get("rate") or item.get("pay_rate") or "")
    summary = _clean_text(item.get("listing_summary") or "")
    if not raw_rate and summary:
        m = re.search(
            r"(\$[\d.,]+(?:\s*[–-]\s*\$?[\d.,]+)?\s*/\s*1[Kk]|\$[\d.,]+[KkMm]?\s+pool)",
            summary,
            re.I,
        )
        if m:
            raw_rate = m.group(1)
    is_pool = "pool" in raw_rate.lower()
    if is_pool:
        return None, True, raw_rate
    if isinstance(item.get("headline_rate"), (int, float)):
        return float(item["headline_rate"]), False, raw_rate or f"${item['headline_rate']:g} / 1K"
    nums = [float(x.replace(",", "")) for x in re.findall(r"\$([\d.,]+)", raw_rate)]
    if nums:
        return max(nums), False, raw_rate
    return None, False, raw_rate


def _is_vyro(item: dict) -> bool:
    return item.get("source") == "vyro" or str(item.get("id") or "").startswith("vyro_")


def _is_vyro_locked(item: dict) -> bool:
    if not _is_vyro(item):
        return False
    if item.get("vyro_locked"):
        return True
    st = str(item.get("status") or "").strip().lower()
    if st in ("locked", "ended", "paused", "budget full"):
        return True
    rem = item.get("budget_remaining")
    if isinstance(rem, (int, float)) and rem <= 0:
        return True
    return False


def _validate_webhook_url(raw_url: str) -> str:
    url = str(raw_url or "").strip()
    if not url:
        return ""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Webhook URL must be a valid https:// URL.")
    host = parsed.hostname.lower().strip(".")
    if host in ("localhost",) or host.endswith((".local", ".internal")):
        raise ValueError("Webhook URL cannot point to a local or private host.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError("Webhook URL cannot point to a private IP address.")
    except ValueError as exc:
        if "private" in str(exc):
            raise
        # Domain name — check resolved IPs if resolvable, fail open only if DNS temporarily unavailable
        try:
            for fam, _, _, _, sockaddr in socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM):
                ip = ipaddress.ip_address(sockaddr[0])
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                    raise ValueError("Webhook URL resolves to a private network address.")
        except ValueError:
            raise
        except Exception:
            pass
    return url


def _parse_email_list(raw: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"[,;\s]+", str(raw or "")) if p.strip()]
    out = []
    for p in parts:
        if not EMAIL_RE.fullmatch(p):
            raise ValueError(f"Invalid email address: '{p}'")
        if p.lower() not in [x.lower() for x in out]:
            out.append(p)
    return out[:5]


def _campaign_age_hours(item: dict) -> float | None:
    """Return how many hours ago a campaign was released, or None if unknown."""
    if isinstance(item.get("age_hours"), (int, float)) and item["age_hours"] >= 0:
        return float(item["age_hours"])
    try:
        from campaigns import campaign_age_seconds
        secs = campaign_age_seconds(item)
        return round(secs / 3600.0, 2) if secs is not None else None
    except Exception:
        return None


def _campaign_summary_record(item: dict, reason: str = "new", discovered_at: str | None = None) -> dict:
    _, _, rate_txt = _parse_rate_info(item)
    src = "vyro" if _is_vyro(item) else "content_rewards"
    age_h = _campaign_age_hours(item)
    return {
        "id": str(item.get("id") or ""),
        "title": str(item.get("title") or "Untitled Campaign").strip(),
        "organizer": str(item.get("organizer") or ("Vyro" if src == "vyro" else "Content Rewards")).strip(),
        "source": src,
        "source_label": "Vyro" if src == "vyro" else "Content Rewards",
        "rate": rate_txt or item.get("rate") or "",
        "budget_display": str(item.get("budget_display") or "").strip(),
        "money_left": str(item.get("money_left") or "").strip(),
        "platforms": list(item.get("platforms") or []),
        "url": str(item.get("url") or "").strip(),
        "thumbnail_url": item.get("thumbnail_url"),
        "status": str(item.get("status") or "Accepting clips"),
        "start_date": item.get("start_date"),
        "listed_age": item.get("listed_age"),
        "age_hours": age_h,
        "reason": reason,
        "discovered_at": discovered_at or _now_iso(),
        "notified_channels": [],
    }


class CampaignAlertMonitor:
    """Watches Content Rewards + Vyro listings for new/unlocked campaigns and dispatches alerts."""

    def __init__(self, store, vault, directory, drive_sync=None, logger=None):
        self.store = store
        self.vault = vault
        self.directory = directory
        self.drive_sync = drive_sync
        self.logger = logger
        self.lock = threading.RLock()
        self._boot_monotonic = time.monotonic()
        self._last_poll_monotonic = 0.0
        with store.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS campaign_alerts_state "
                "(key TEXT PRIMARY KEY, body TEXT NOT NULL)"
            )

    def _log(self, msg: str):
        if self.logger:
            try:
                self.logger.info("[campaign_alerts] %s", msg)
            except Exception:
                pass

    def _mark_dirty(self):
        if self.drive_sync:
            try:
                self.drive_sync.mark_state_dirty()
            except Exception:
                pass

    def _get_kv(self, key: str, default):
        with self.store.connect() as db:
            row = db.execute(
                "SELECT body FROM campaign_alerts_state WHERE key=?", (key,)
            ).fetchone()
        if not row:
            return json.loads(json.dumps(default))
        try:
            val = json.loads(row["body"])
            if isinstance(default, dict) and isinstance(val, dict):
                merged = dict(default)
                merged.update(val)
                return merged
            return val
        except Exception:
            return json.loads(json.dumps(default))

    def _set_kv(self, key: str, value):
        with self.store.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO campaign_alerts_state (key, body) VALUES (?, ?)",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def _secrets(self) -> dict:
        raw = self.vault.get(VAULT_SECRET_KEY) if self.vault else None
        out = dict(raw) if isinstance(raw, dict) else {}
        out.setdefault("expo_push_tokens", [])
        out.setdefault("resend_api_key", "")
        out.setdefault("smtp_password", "")
        out.setdefault("webhook_url", "")
        return out

    def _save_secrets(self, secrets: dict):
        if self.vault:
            self.vault.set(VAULT_SECRET_KEY, secrets)

    def _effective_config(self) -> dict:
        cfg = self._get_kv("config", DEFAULT_CONFIG)
        # Allow optional Render env-var fallbacks when UI fields are blank
        if not cfg.get("email_to") and os.environ.get("RELAY_ALERT_EMAIL_TO", "").strip():
            cfg["email_to"] = os.environ["RELAY_ALERT_EMAIL_TO"].strip()
        if not cfg.get("email_from") and os.environ.get("RELAY_ALERT_EMAIL_FROM", "").strip():
            cfg["email_from"] = os.environ["RELAY_ALERT_EMAIL_FROM"].strip()
        if not cfg.get("smtp_user") and os.environ.get("RELAY_SMTP_USER", "").strip():
            cfg["smtp_user"] = os.environ["RELAY_SMTP_USER"].strip()
        if os.environ.get("RELAY_SMTP_HOST", "").strip() and cfg.get("smtp_host") == DEFAULT_CONFIG["smtp_host"]:
            cfg["smtp_host"] = os.environ["RELAY_SMTP_HOST"].strip()
        if os.environ.get("RELAY_SMTP_PORT", "").strip():
            try:
                cfg["smtp_port"] = int(os.environ["RELAY_SMTP_PORT"].strip())
            except ValueError:
                pass
        return cfg

    def _effective_secrets(self) -> dict:
        sec = self._secrets()
        if not sec.get("resend_api_key"):
            sec["resend_api_key"] = os.environ.get("RESEND_API_KEY", "").strip()
        if not sec.get("smtp_password"):
            sec["smtp_password"] = (
                os.environ.get("RELAY_SMTP_PASSWORD", "").strip()
                or os.environ.get("SMTP_PASSWORD", "").strip()
            )
        if not sec.get("webhook_url"):
            sec["webhook_url"] = os.environ.get("RELAY_ALERT_WEBHOOK_URL", "").strip()
        return sec

    # --- Drive Snapshot Persistence ---

    def export_snapshot(self) -> dict:
        """Return non-secret alert config, seen campaign map, discoveries, and meta for Drive backup."""
        with self.lock:
            return {
                "config": self._get_kv("config", DEFAULT_CONFIG),
                "seen": self._get_kv("seen", {}),
                "discoveries": self._get_kv("discoveries", [])[:40],
                "meta": self._get_kv("meta", DEFAULT_META),
            }

    def import_snapshot(self, snap: dict, overwrite: bool = False) -> bool:
        """Restore non-secret campaign alert state after a cold boot / Render disk wipe."""
        if not isinstance(snap, dict):
            return False
        with self.lock:
            local_meta = self._get_kv("meta", DEFAULT_META)
            local_seen = self._get_kv("seen", {})
            if not overwrite and local_meta.get("initialized") and len(local_seen) > 0:
                return False
            if isinstance(snap.get("config"), dict):
                merged_cfg = dict(DEFAULT_CONFIG)
                merged_cfg.update(snap["config"])
                self._set_kv("config", merged_cfg)
            if isinstance(snap.get("seen"), dict):
                self._set_kv("seen", snap["seen"])
            if isinstance(snap.get("discoveries"), list):
                self._set_kv("discoveries", snap["discoveries"][:40])
            if isinstance(snap.get("meta"), dict):
                merged_meta = dict(DEFAULT_META)
                merged_meta.update(snap["meta"])
                self._set_kv("meta", merged_meta)
            self._log(
                f"Restored campaign alerts snapshot ({len(snap.get('seen') or {})} seen, "
                f"{len(snap.get('discoveries') or [])} discoveries)."
            )
            return True

    # --- Public State & Settings API ---

    def get_state(self) -> dict:
        with self.lock:
            cfg = self._effective_config()
            sec = self._effective_secrets()
            seen = self._get_kv("seen", {})
            discoveries = self._get_kv("discoveries", [])
            meta = self._get_kv("meta", DEFAULT_META)

            tokens = [t for t in (sec.get("expo_push_tokens") or []) if isinstance(t, dict) and t.get("token")]
            has_resend = bool(sec.get("resend_api_key"))
            has_smtp_pass = bool(sec.get("smtp_password"))
            smtp_ready = bool(cfg.get("smtp_user") and has_smtp_pass)
            email_ready = bool(cfg.get("email_to")) and (has_resend or smtp_ready)
            has_webhook = bool(sec.get("webhook_url"))

            last_read = meta.get("last_read_at") or ""
            unread_count = sum(
                1
                for d in discoveries
                if not last_read or str(d.get("discovered_at") or "") > last_read
            )

            return {
                "config": cfg,
                "status": {
                    "initialized": bool(meta.get("initialized")),
                    "seen_count": len(seen),
                    "push_device_count": len(tokens),
                    "push_devices": [
                        {
                            "platform": t.get("platform") or "unknown",
                            "device_name": t.get("device_name") or "CutVelo Mobile",
                            "registered_at": t.get("registered_at"),
                            "token_suffix": str(t.get("token") or "")[-8:],
                        }
                        for t in tokens
                    ],
                    "has_resend_key": has_resend,
                    "has_smtp_password": has_smtp_pass,
                    "smtp_ready": smtp_ready,
                    "email_ready": email_ready,
                    "has_webhook_url": has_webhook,
                    "last_checked_at": meta.get("last_checked_at"),
                    "last_alert_at": meta.get("last_alert_at"),
                    "last_read_at": meta.get("last_read_at"),
                    "last_error": meta.get("last_error"),
                    "last_delivery": meta.get("last_delivery"),
                },
                "unread_count": unread_count,
                "discoveries": discoveries[:30],
            }

    def save_config(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ValueError("Invalid alert settings payload.")
        with self.lock:
            cfg = self._get_kv("config", DEFAULT_CONFIG)
            sec = self._secrets()
            secrets_changed = False

            if "enabled" in body:
                cfg["enabled"] = bool(body["enabled"])
            if "interval_minutes" in body:
                try:
                    mins = int(body["interval_minutes"])
                except (TypeError, ValueError):
                    raise ValueError("Check interval must be a number of minutes (5–120).")
                cfg["interval_minutes"] = max(5, min(120, mins))
            if "sources" in body:
                raw_sources = body["sources"]
                if not isinstance(raw_sources, list):
                    raise ValueError("Sources must be a list.")
                cleaned = [s for s in raw_sources if s in VALID_SOURCES]
                cfg["sources"] = list(dict.fromkeys(cleaned)) or list(VALID_SOURCES)
            if "min_rate" in body:
                try:
                    mr = float(body["min_rate"] or 0.0)
                except (TypeError, ValueError):
                    raise ValueError("Minimum rate must be a number (e.g. 0, 1, 1.5, 2).")
                cfg["min_rate"] = max(0.0, min(100.0, round(mr, 2)))
            if "max_age_hours" in body:
                try:
                    mah = int(body["max_age_hours"])
                except (TypeError, ValueError):
                    raise ValueError("Max campaign age must be a number of hours (6–168).")
                cfg["max_age_hours"] = max(6, min(168, mah))
            if "include_pools" in body:
                cfg["include_pools"] = bool(body["include_pools"])
            if "skip_locked_vyro" in body:
                cfg["skip_locked_vyro"] = bool(body["skip_locked_vyro"])
            if "alert_on_vyro_unlock" in body:
                cfg["alert_on_vyro_unlock"] = bool(body["alert_on_vyro_unlock"])
            if "push_enabled" in body:
                cfg["push_enabled"] = bool(body["push_enabled"])
            if "email_enabled" in body:
                cfg["email_enabled"] = bool(body["email_enabled"])
            if "email_to" in body:
                raw_to = str(body["email_to"] or "").strip()
                if raw_to:
                    cfg["email_to"] = ", ".join(_parse_email_list(raw_to))
                else:
                    cfg["email_to"] = ""
            if "email_provider" in body:
                prov = str(body["email_provider"] or "auto").strip().lower()
                if prov not in ("auto", "resend", "smtp"):
                    raise ValueError("Email provider must be auto, resend, or smtp.")
                cfg["email_provider"] = prov
            if "email_from" in body:
                cfg["email_from"] = str(body["email_from"] or "").strip()[:160]
            if "smtp_host" in body:
                host = str(body["smtp_host"] or "").strip()[:160]
                cfg["smtp_host"] = host or "smtp.gmail.com"
            if "smtp_port" in body:
                try:
                    port = int(body["smtp_port"])
                except (TypeError, ValueError):
                    raise ValueError("SMTP port must be a number (465 or 587).")
                if port not in (25, 465, 587, 2525):
                    raise ValueError("SMTP port must be 465 (SSL), 587 (STARTTLS), or 2525.")
                cfg["smtp_port"] = port
            if "smtp_user" in body:
                u = str(body["smtp_user"] or "").strip()[:160]
                cfg["smtp_user"] = u
                # Auto-pick common SMTP host if blank/default and user enters Outlook/iCloud/Yahoo
                low = u.lower()
                if "smtp_host" not in body:
                    if low.endswith(("@gmail.com", "@googlemail.com")):
                        cfg["smtp_host"] = "smtp.gmail.com"
                        cfg["smtp_port"] = 465
                    elif low.endswith(("@outlook.com", "@hotmail.com", "@live.com")):
                        cfg["smtp_host"] = "smtp-mail.outlook.com"
                        cfg["smtp_port"] = 587
                    elif low.endswith(("@icloud.com", "@me.com")):
                        cfg["smtp_host"] = "smtp.mail.me.com"
                        cfg["smtp_port"] = 587
            if "webhook_enabled" in body:
                cfg["webhook_enabled"] = bool(body["webhook_enabled"])

            # Optional secret updates (blank string preserves existing secret; clear_* deletes it)
            if body.get("clear_resend_key"):
                sec["resend_api_key"] = ""
                secrets_changed = True
            elif isinstance(body.get("resend_api_key"), str) and body["resend_api_key"].strip():
                sec["resend_api_key"] = body["resend_api_key"].strip()
                secrets_changed = True

            if body.get("clear_smtp_password"):
                sec["smtp_password"] = ""
                secrets_changed = True
            elif isinstance(body.get("smtp_password"), str) and body["smtp_password"].strip():
                # Strip spaces (Google shows 16-char App Passwords in 4 groups of 4)
                sec["smtp_password"] = re.sub(r"\s+", "", body["smtp_password"].strip())
                secrets_changed = True

            if body.get("clear_webhook_url"):
                sec["webhook_url"] = ""
                secrets_changed = True
            elif isinstance(body.get("webhook_url"), str) and body["webhook_url"].strip():
                sec["webhook_url"] = _validate_webhook_url(body["webhook_url"])
                secrets_changed = True

            self._set_kv("config", cfg)
            if secrets_changed:
                self._save_secrets(sec)
            self._mark_dirty()
            return self.get_state()

    def register_push_token(self, token: str, platform: str = "ios", device_name: str = "") -> dict:
        tok = str(token or "").strip()
        if not EXPO_TOKEN_RE.fullmatch(tok):
            raise ValueError("Invalid Expo Push Token format.")
        plat = str(platform or "ios").strip().lower()[:24]
        name = str(device_name or ("iPhone" if plat == "ios" else "Android")).strip()[:80]
        with self.lock:
            sec = self._secrets()
            existing = [
                t for t in (sec.get("expo_push_tokens") or [])
                if isinstance(t, dict) and t.get("token") and t.get("token") != tok
            ]
            existing.insert(
                0,
                {
                    "token": tok,
                    "platform": plat,
                    "device_name": name,
                    "registered_at": _now_iso(),
                },
            )
            sec["expo_push_tokens"] = existing[:10]
            self._save_secrets(sec)
            cfg = self._get_kv("config", DEFAULT_CONFIG)
            if not cfg.get("push_enabled"):
                cfg["push_enabled"] = True
                self._set_kv("config", cfg)
            self._mark_dirty()
            return self.get_state()

    def unregister_push_token(self, token: str = "") -> dict:
        tok = str(token or "").strip()
        with self.lock:
            sec = self._secrets()
            if tok:
                sec["expo_push_tokens"] = [
                    t for t in (sec.get("expo_push_tokens") or [])
                    if isinstance(t, dict) and t.get("token") != tok
                ]
            else:
                sec["expo_push_tokens"] = []
            self._save_secrets(sec)
            self._mark_dirty()
            return self.get_state()

    def mark_read(self) -> dict:
        with self.lock:
            meta = self._get_kv("meta", DEFAULT_META)
            meta["last_read_at"] = _now_iso()
            self._set_kv("meta", meta)
            self._mark_dirty()
            return self.get_state()

    # --- Filtering & Diff Engine ---

    def _matches_filters(self, item: dict, cfg: dict, reason: str) -> bool:
        src = "vyro" if _is_vyro(item) else "content_rewards"
        allowed_sources = cfg.get("sources") or list(VALID_SOURCES)
        if src not in allowed_sources:
            return False
        # Strict freshness gate: never alert on stale / week-old campaigns that rotated back into a scrape
        max_age_h = float(cfg.get("max_age_hours") or 48.0)
        age_h = _campaign_age_hours(item)
        if age_h is not None:
            limit_h = max_age_h if reason == "new" else max(72.0, max_age_h * 1.5)
            if age_h > limit_h:
                self._log(
                    f"Skipped stale campaign '{str(item.get('title') or '')[:60]}' "
                    f"(age ~{age_h:.1f}h > {limit_h:.0f}h limit)."
                )
                return False
        if src == "vyro":
            locked = _is_vyro_locked(item)
            if reason == "new" and locked and cfg.get("skip_locked_vyro", True):
                return False
            if reason == "unlocked" and not cfg.get("alert_on_vyro_unlock", True):
                return False
        min_rate = float(cfg.get("min_rate") or 0.0)
        if min_rate > 0.0:
            rate_num, is_pool, _ = _parse_rate_info(item)
            if is_pool:
                return bool(cfg.get("include_pools", True))
            if rate_num is None or rate_num < min_rate:
                return False
        return True

    def process_listing(self, listing_result: dict, send_alerts: bool = True) -> dict:
        """Compare a fresh combined listing against seen IDs; seed silently on first run or alert on new drops."""
        if not isinstance(listing_result, dict):
            return {"ok": False, "error": "Invalid listing result."}
        items = listing_result.get("data") or []
        source_errors = listing_result.get("source_errors") or {}
        if not items:
            return {"ok": False, "initialized_now": False, "new_count": 0, "discoveries": []}

        with self.lock:
            cfg = self._effective_config()
            seen = self._get_kv("seen", {})
            discoveries = self._get_kv("discoveries", [])
            meta = self._get_kv("meta", DEFAULT_META)
            now = _now_iso()

            # Only trust a source that had items and no error in this fetch
            valid_sources = set()
            if any(not _is_vyro(c) for c in items) and "content_rewards" not in source_errors:
                valid_sources.add("content_rewards")
            if any(_is_vyro(c) for c in items) and "vyro" not in source_errors:
                valid_sources.add("vyro")

            if not valid_sources:
                meta["last_checked_at"] = now
                self._set_kv("meta", meta)
                return {"ok": True, "initialized_now": False, "new_count": 0, "discoveries": []}

            # First-ever seed: record all current campaigns without spamming alerts
            if not meta.get("initialized") or not seen:
                for item in items:
                    cid = str(item.get("id") or "").strip()
                    if not cid:
                        continue
                    src = "vyro" if _is_vyro(item) else "content_rewards"
                    seen[cid] = {
                        "title": str(item.get("title") or "")[:120],
                        "source": src,
                        "status": str(item.get("status") or ""),
                        "vyro_locked": _is_vyro_locked(item),
                        "first_seen_at": now,
                    }
                meta["initialized"] = True
                meta["last_checked_at"] = now
                meta["last_error"] = None
                if not meta.get("last_read_at"):
                    meta["last_read_at"] = now
                self._set_kv("seen", seen)
                self._set_kv("meta", meta)
                self._mark_dirty()
                self._log(f"Baseline seeded with {len(seen)} live campaigns (no alerts sent).")
                return {
                    "ok": True,
                    "initialized_now": True,
                    "seen_count": len(seen),
                    "new_count": 0,
                    "discoveries": [],
                    "delivery": None,
                }

            # Subsequent poll: detect brand-new campaigns & unlocked Vyro campaigns
            newly_alertable = []
            seen_changed = False
            for item in items:
                cid = str(item.get("id") or "").strip()
                if not cid:
                    continue
                src = "vyro" if _is_vyro(item) else "content_rewards"
                if src not in valid_sources:
                    continue
                locked_now = _is_vyro_locked(item)
                prev = seen.get(cid)
                if prev is None:
                    seen[cid] = {
                        "title": str(item.get("title") or "")[:120],
                        "source": src,
                        "status": str(item.get("status") or ""),
                        "vyro_locked": locked_now,
                        "first_seen_at": now,
                    }
                    seen_changed = True
                    if self._matches_filters(item, cfg, reason="new"):
                        newly_alertable.append(_campaign_summary_record(item, reason="new", discovered_at=now))
                else:
                    was_locked = bool(prev.get("vyro_locked"))
                    if src == "vyro" and was_locked and not locked_now:
                        prev["vyro_locked"] = False
                        prev["status"] = str(item.get("status") or "Accepting clips")
                        seen[cid] = prev
                        seen_changed = True
                        if self._matches_filters(item, cfg, reason="unlocked"):
                            newly_alertable.append(_campaign_summary_record(item, reason="unlocked", discovered_at=now))
                    elif src == "vyro" and was_locked != locked_now:
                        prev["vyro_locked"] = locked_now
                        prev["status"] = str(item.get("status") or "")
                        seen[cid] = prev
                        seen_changed = True

            # Order newly alertable drops newest-first
            if newly_alertable:
                newly_alertable.sort(
                    key=lambda r: float(r["age_hours"]) if isinstance(r.get("age_hours"), (int, float)) else float("inf")
                )

            # Safety cap: if a listing parser glitch ever dropped >25 brand-new IDs at once after init,
            # record them silently rather than blasting 25+ spam pings.
            delivery = None
            if len(newly_alertable) > 25:
                self._log(
                    f"Saw {len(newly_alertable)} unseen campaigns in one poll — recording quietly to avoid spam."
                )
                newly_alertable = []
            elif newly_alertable:
                if send_alerts and cfg.get("enabled", True):
                    delivery = self._dispatch_alerts(newly_alertable, cfg, is_test=False)
                    sent_channels = [
                        ch for ch, res in (delivery or {}).items()
                        if isinstance(res, dict) and res.get("ok")
                    ]
                    for rec in newly_alertable:
                        rec["notified_channels"] = sent_channels
                    meta["last_alert_at"] = now
                    meta["last_delivery"] = delivery
                # Prepend to recent discoveries (dedupe by id+reason)
                existing_keys = {(d.get("id"), d.get("reason")) for d in newly_alertable}
                kept = [d for d in discoveries if (d.get("id"), d.get("reason")) not in existing_keys]
                discoveries = (newly_alertable + kept)[:40]
                self._set_kv("discoveries", discoveries)

            meta["last_checked_at"] = now
            meta["last_error"] = None
            if seen_changed:
                # Prune super-old seen entries only if map grows absurdly huge (>2000)
                if len(seen) > 2000:
                    sorted_ids = sorted(seen.keys(), key=lambda k: seen[k].get("first_seen_at") or "", reverse=True)
                    seen = {k: seen[k] for k in sorted_ids[:1500]}
                self._set_kv("seen", seen)
            self._set_kv("meta", meta)
            if seen_changed or newly_alertable:
                self._mark_dirty()

            return {
                "ok": True,
                "initialized_now": False,
                "seen_count": len(seen),
                "new_count": len(newly_alertable),
                "discoveries": newly_alertable,
                "delivery": delivery,
            }

    def check_now(self, force_refresh: bool = True) -> dict:
        """Fetch live Content Rewards + Vyro listings and check for new campaigns immediately."""
        try:
            listing = self.directory.listing(force=force_refresh, source="all")
            self._last_poll_monotonic = time.monotonic()
            return self.process_listing(listing, send_alerts=True)
        except Exception as exc:
            with self.lock:
                meta = self._get_kv("meta", DEFAULT_META)
                meta["last_checked_at"] = _now_iso()
                meta["last_error"] = str(exc)
                self._set_kv("meta", meta)
            return {"ok": False, "error": str(exc), "new_count": 0, "discoveries": []}

    def poll_if_due(self):
        """Called every 15s by CutVelo's background scheduler_loop; runs check at configured interval."""
        # Wait for Google Drive restore on cold start before initializing/diffing!
        if self.drive_sync and self.drive_sync.configured():
            if getattr(self.drive_sync, "restoring", False):
                return
            if not getattr(self.drive_sync, "last_sync_at", None):
                if (time.monotonic() - self._boot_monotonic) < 90:
                    return

        with self.lock:
            cfg = self._effective_config()
            if not cfg.get("enabled", True):
                return
            interval_sec = max(300, int(cfg.get("interval_minutes") or 15) * 60)
            now_mono = time.monotonic()
            if self._last_poll_monotonic and (now_mono - self._last_poll_monotonic) < interval_sec:
                return
            # On very first tick after boot (or Drive restore), wait 20s so startup stays snappy
            if not self._last_poll_monotonic and (now_mono - self._boot_monotonic) < 20:
                return
            self._last_poll_monotonic = now_mono

        self.check_now(force_refresh=True)

    # --- Test Ping ---

    def send_test_alert(self) -> dict:
        with self.lock:
            cfg = self._effective_config()
            sample = {
                "id": "cutvelo_test_campaign",
                "title": "Test Alert: New $2/1K Clipping Campaign",
                "organizer": "CutVelo Campaign Watcher",
                "source": "content_rewards",
                "source_label": "Content Rewards & Vyro",
                "rate": "$2.00 / 1K",
                "budget_display": "$0 / $15K",
                "money_left": "$15K left",
                "platforms": ["Instagram", "TikTok", "YouTube"],
                "url": "https://contentrewards.com/c/discover/clipping",
                "status": "Accepting clips",
                "reason": "new",
                "discovered_at": _now_iso(),
            }
            results = self._dispatch_alerts([sample], cfg, is_test=True)
            any_ok = any(isinstance(v, dict) and v.get("ok") for v in results.values())
            meta = self._get_kv("meta", DEFAULT_META)
            meta["last_delivery"] = results
            self._set_kv("meta", meta)
            return {"ok": any_ok, "results": results}

    # --- Channel Dispatchers ---

    def _dispatch_alerts(self, items: list[dict], cfg: dict, is_test: bool = False) -> dict:
        sec = self._effective_secrets()
        results = {}

        # 1. Expo Push Notifications
        tokens = [t for t in (sec.get("expo_push_tokens") or []) if isinstance(t, dict) and t.get("token")]
        if cfg.get("push_enabled", True):
            if tokens:
                results["push"] = self._send_expo_push(items, tokens, is_test=is_test)
            elif is_test:
                results["push"] = {
                    "ok": False,
                    "skipped": True,
                    "detail": "No phone push token registered yet — tap 'Enable Push on This Phone' in CutVelo Mobile.",
                }

        # 2. Email (Resend HTTPS or SMTP)
        if cfg.get("email_enabled"):
            if cfg.get("email_to"):
                results["email"] = self._send_email(items, cfg, sec, is_test=is_test)
            elif is_test:
                results["email"] = {
                    "ok": False,
                    "skipped": True,
                    "detail": "Enter your email address first.",
                }

        # 3. Optional Webhook (ntfy.sh / Discord / Custom)
        if cfg.get("webhook_enabled"):
            if sec.get("webhook_url"):
                results["webhook"] = self._send_webhook(items, sec["webhook_url"], is_test=is_test)
            elif is_test:
                results["webhook"] = {
                    "ok": False,
                    "skipped": True,
                    "detail": "No webhook URL configured.",
                }

        if is_test and not results:
            results["alerts"] = {
                "ok": False,
                "skipped": True,
                "detail": "Turn on Phone Push, Email Alerts, or Webhook above before sending a test ping.",
            }

        return results

    def _send_expo_push(self, items: list[dict], token_records: list[dict], is_test: bool = False) -> dict:
        messages = []
        if len(items) <= 3:
            for item in items:
                is_unlock = item.get("reason") == "unlocked"
                prefix = "TEST • " if is_test else ("⚡ Unlocked: " if is_unlock else "🚀 New Campaign: ")
                src_label = item.get("source_label") or "Campaign"
                rate = item.get("rate") or ""
                bud = item.get("money_left") or item.get("budget_display") or ""
                plats = " · ".join(item.get("platforms") or [])
                body_parts = [p for p in (src_label, rate, bud, plats) if p]
                for rec in token_records:
                    messages.append(
                        {
                            "to": rec["token"],
                            "sound": "default",
                            "priority": "high",
                            "channelId": "relay-campaign-alerts",
                            "title": f"{prefix}{item['title']}"[:100],
                            "body": " • ".join(body_parts)[:180] or "Tap to inspect in CutVelo Campaigns.",
                            "data": {
                                "type": "new_campaign",
                                "campaign_id": item.get("id") or "",
                                "campaign_title": item.get("title") or "",
                                "source": item.get("source") or "",
                                "url": item.get("url") or "",
                                "test": is_test,
                            },
                        }
                    )
        else:
            top_names = ", ".join(c["title"][:28] for c in items[:3])
            for rec in token_records:
                messages.append(
                    {
                        "to": rec["token"],
                        "sound": "default",
                        "priority": "high",
                        "channelId": "relay-campaign-alerts",
                        "title": f"🔥 {len(items)} New Clipping Campaigns Dropped",
                        "body": f"{top_names} & more — tap to check before budgets fill.",
                        "data": {
                            "type": "new_campaign",
                            "campaign_id": items[0].get("id") or "",
                            "count": len(items),
                        },
                    }
                )

        try:
            resp = requests.post(
                EXPO_PUSH_URL,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                json=messages,
                timeout=15,
            )
            payload = resp.json() if resp.content else {}
            tickets = payload.get("data") if isinstance(payload.get("data"), list) else []
            ok_count = 0
            bad_tokens = set()
            errors = []
            for idx, ticket in enumerate(tickets):
                if not isinstance(ticket, dict):
                    continue
                if ticket.get("status") == "ok":
                    ok_count += 1
                else:
                    msg = str(ticket.get("message") or ticket.get("status") or "Push failed")
                    det_err = str(((ticket.get("details") or {}).get("error")) or "")
                    if det_err == "DeviceNotRegistered" and idx < len(messages):
                        bad_tokens.add(messages[idx]["to"])
                    errors.append(f"{det_err + ': ' if det_err else ''}{msg}")

            # Automatically prune unregistered device tokens
            if bad_tokens:
                sec = self._secrets()
                sec["expo_push_tokens"] = [
                    t for t in (sec.get("expo_push_tokens") or [])
                    if isinstance(t, dict) and t.get("token") not in bad_tokens
                ]
                self._save_secrets(sec)

            if resp.ok and ok_count > 0:
                return {
                    "ok": True,
                    "sent": ok_count,
                    "detail": f"Sent {ok_count} push notification{'s' if ok_count != 1 else ''} to your device.",
                }
            return {
                "ok": False,
                "sent": ok_count,
                "detail": errors[0] if errors else f"Expo Push HTTP {resp.status_code}",
            }
        except Exception as exc:
            return {"ok": False, "sent": 0, "detail": f"Push request failed: {exc}"}

    def _build_email_content(self, items: list[dict], is_test: bool = False) -> tuple[str, str, str]:
        if is_test:
            subject = "CutVelo Alerts Test — New Campaign Pings Are Live"
        elif len(items) == 1:
            it = items[0]
            tag = "Unlocked" if it.get("reason") == "unlocked" else "New Campaign"
            rate_bit = f" ({it['rate']})" if it.get("rate") else ""
            subject = f"🚀 {tag}: {it['title']}{rate_bit} [{it['source_label']}]"
        else:
            subject = f"🔥 {len(items)} New Clipping Campaigns Dropped (Content Rewards & Vyro)"

        plain_lines = [
            "CutVelo Campaign Watcher spotted new clipping opportunities:"
            if not is_test
            else "This is a test ping from CutVelo Campaign Watcher. Your email alerts are working!",
            "",
        ]
        cards_html = []
        for it in items:
            badge_bg = "#3b1764" if it.get("source") == "vyro" else "#123823"
            badge_fg = "#c084fc" if it.get("source") == "vyro" else "#4ade80"
            reason_pill = (
                "<span style='background:#422006;color:#fbbf24;padding:2px 8px;border-radius:999px;"
                "font-size:11px;font-weight:700;margin-left:6px;'>UNLOCKED</span>"
                if it.get("reason") == "unlocked"
                else "<span style='background:#052e16;color:#4ade80;padding:2px 8px;border-radius:999px;"
                "font-size:11px;font-weight:700;margin-left:6px;'>NEW DROP</span>"
            )
            plats = ", ".join(it.get("platforms") or []) or "All platforms"
            rate = it.get("rate") or "Check brief"
            bud = it.get("money_left") or it.get("budget_display") or "Live budget"
            url = it.get("url") or "https://contentrewards.com/c/discover/clipping"

            plain_lines.append(
                f"- [{it['source_label']}] {it['title']} | {rate} | {bud} | {plats}\n  {url}"
            )
            cards_html.append(
                f"""
                <div style="background:#141a16;border:1px solid #26332a;border-radius:12px;padding:16px;margin-bottom:12px;">
                  <div style="margin-bottom:8px;">
                    <span style="background:{badge_bg};color:{badge_fg};padding:3px 9px;border-radius:999px;font-size:11px;font-weight:700;">
                      {html_escape(it['source_label'])}
                    </span>
                    {reason_pill}
                  </div>
                  <div style="font-size:16px;font-weight:700;color:#f3f4f6;margin-bottom:6px;">
                    {html_escape(it['title'])}
                  </div>
                  <div style="font-size:13px;color:#9ca3af;margin-bottom:12px;">
                    <strong style="color:#4ade80;">{html_escape(rate)}</strong>
                    &nbsp;&bull;&nbsp;{html_escape(bud)}
                    &nbsp;&bull;&nbsp;{html_escape(plats)}
                  </div>
                  <a href="{html_escape(url)}" style="display:inline-block;background:#4ade80;color:#052e16;text-decoration:none;font-weight:700;font-size:13px;padding:8px 14px;border-radius:8px;">
                    Open Campaign &rarr;
                  </a>
                </div>
                """
            )

        html = f"""
        <div style="background:#0b110d;color:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;padding:24px;max-width:560px;margin:0 auto;">
          <div style="font-size:20px;font-weight:800;letter-spacing:-0.4px;margin-bottom:4px;color:#ffffff;">
            cutvelo. <span style="color:#4ade80;font-size:13px;font-weight:700;">CAMPAIGN ALERTS</span>
          </div>
          <p style="font-size:13px;color:#9ca3af;margin:0 0 18px 0;">
            {"Test email confirmed — CutVelo will ping you here whenever a new campaign drops." if is_test else "Fresh campaign opportunity detected before the budget fills:"}
          </p>
          {''.join(cards_html)}
          <div style="font-size:11px;color:#6b7280;margin-top:16px;">
            Manage alert filters or pause emails anytime in CutVelo &rarr; Campaigns &rarr; Alerts Bell.
          </div>
        </div>
        """
        return subject, "\n".join(plain_lines), html

    def _send_email(self, items: list[dict], cfg: dict, sec: dict, is_test: bool = False) -> dict:
        try:
            recipients = _parse_email_list(cfg.get("email_to") or "")
        except ValueError as exc:
            return {"ok": False, "detail": str(exc)}
        if not recipients:
            return {"ok": False, "detail": "No recipient email address configured."}

        provider = str(cfg.get("email_provider") or "auto").strip().lower()
        resend_key = str(sec.get("resend_api_key") or "").strip()
        smtp_user = str(cfg.get("smtp_user") or "").strip()
        smtp_pass = str(sec.get("smtp_password") or "").strip()

        chosen = provider
        if chosen == "auto":
            if resend_key:
                chosen = "resend"
            elif smtp_user and smtp_pass:
                chosen = "smtp"
            else:
                return {
                    "ok": False,
                    "detail": "Add either a Gmail App Password (SMTP) or a free Resend API key to send emails.",
                }

        subject, plain_body, html_body = self._build_email_content(items, is_test=is_test)

        if chosen == "resend":
            if not resend_key:
                return {"ok": False, "detail": "Resend API key is missing."}
            from_addr = str(cfg.get("email_from") or "").strip() or "CutVelo Alerts <onboarding@resend.dev>"
            try:
                resp = requests.post(
                    RESEND_API_URL,
                    headers={
                        "Authorization": f"Bearer {resend_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "from": from_addr,
                        "to": recipients,
                        "subject": subject,
                        "html": html_body,
                        "text": plain_body,
                    },
                    timeout=15,
                )
                data = resp.json() if resp.content else {}
                if resp.ok:
                    return {
                        "ok": True,
                        "provider": "resend",
                        "detail": f"Email sent to {', '.join(recipients)} via Resend.",
                    }
                return {
                    "ok": False,
                    "provider": "resend",
                    "detail": str(data.get("message") or data.get("error") or f"Resend HTTP {resp.status_code}"),
                }
            except Exception as exc:
                return {"ok": False, "provider": "resend", "detail": f"Resend request failed: {exc}"}

        # SMTP (Gmail App Password / Outlook / Custom)
        if not smtp_user or not smtp_pass:
            return {
                "ok": False,
                "provider": "smtp",
                "detail": "Enter your SMTP email (e.g. your Gmail) and 16-character App Password.",
            }
        smtp_host = str(cfg.get("smtp_host") or "smtp.gmail.com").strip()
        smtp_port = int(cfg.get("smtp_port") or 465)
        from_addr = str(cfg.get("email_from") or "").strip() or f"CutVelo Alerts <{smtp_user}>"

        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = ", ".join(recipients)
        msg.attach(MIMEText(plain_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        try:
            ctx = ssl.create_default_context()
            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15, context=ctx) as server:
                    server.login(smtp_user, smtp_pass)
                    server.sendmail(smtp_user, recipients, msg.as_string())
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                    server.ehlo()
                    server.starttls(context=ctx)
                    server.ehlo()
                    server.login(smtp_user, smtp_pass)
                    server.sendmail(smtp_user, recipients, msg.as_string())
            return {
                "ok": True,
                "provider": "smtp",
                "detail": f"Email sent to {', '.join(recipients)} via {smtp_host}.",
            }
        except smtplib.SMTPAuthenticationError:
            return {
                "ok": False,
                "provider": "smtp",
                "detail": "SMTP login rejected. For Gmail, use a 16-char Google App Password (not your regular Gmail password).",
            }
        except (OSError, TimeoutError) as exc:
            return {
                "ok": False,
                "provider": "smtp",
                "detail": f"Outbound SMTP port {smtp_port} is blocked on Render's free tier ({exc}). Switch Email Sender to Resend API (Free · HTTPS) — it works reliably on CutVelo Cloud.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": "smtp",
                "detail": f"SMTP failed ({exc}). Switch Email Sender to Resend API (Free · HTTPS) for CutVelo Cloud.",
            }

    def _send_webhook(self, items: list[dict], webhook_url: str, is_test: bool = False) -> dict:
        try:
            url = _validate_webhook_url(webhook_url)
            parsed = urlsplit(url)
            host = (parsed.hostname or "").lower()

            if host in ("discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com"):
                embeds = []
                for it in items[:5]:
                    embeds.append(
                        {
                            "title": f"{'⚡ Unlocked: ' if it.get('reason') == 'unlocked' else '🚀 '}{it['title']}"[:250],
                            "url": it.get("url") or None,
                            "color": 0xA855F7 if it.get("source") == "vyro" else 0x4ADE80,
                            "description": " • ".join(
                                p
                                for p in (
                                    it.get("source_label"),
                                    it.get("rate"),
                                    it.get("money_left") or it.get("budget_display"),
                                    ", ".join(it.get("platforms") or []),
                                )
                                if p
                            ),
                        }
                    )
                resp = requests.post(
                    url,
                    json={
                        "content": "🧪 CutVelo Test Ping" if is_test else f"🔥 {len(items)} new campaign alert(s) from CutVelo:",
                        "embeds": embeds,
                    },
                    timeout=12,
                )
            elif host == "ntfy.sh" or host.endswith(".ntfy.sh"):
                first = items[0]
                title = (
                    "CutVelo Test Ping"
                    if is_test
                    else (
                        f"New Campaign: {first['title']}"
                        if len(items) == 1
                        else f"{len(items)} New Clipping Campaigns"
                    )
                )
                lines = [
                    f"{c['title']} ({c.get('rate') or 'Live'} • {c.get('source_label')})"
                    for c in items[:5]
                ]
                headers = {
                    "Title": title[:120],
                    "Priority": "4",
                    "Tags": "rocket,moneybag",
                }
                if first.get("url"):
                    headers["Click"] = first["url"]
                resp = requests.post(
                    url,
                    data="\n".join(lines).encode("utf-8"),
                    headers=headers,
                    timeout=12,
                )
            else:
                resp = requests.post(
                    url,
                    json={
                        "event": "cutvelo.campaign_alerts.test" if is_test else "cutvelo.campaign_alerts.new",
                        "count": len(items),
                        "campaigns": items,
                    },
                    timeout=12,
                )

            if resp.ok:
                return {"ok": True, "detail": f"Webhook ping delivered (HTTP {resp.status_code})."}
            return {"ok": False, "detail": f"Webhook returned HTTP {resp.status_code}."}
        except Exception as exc:
            return {"ok": False, "detail": f"Webhook failed: {exc}"}

    def send_custom_push(self, title: str, body: str, data: dict | None = None) -> dict:
        """Send a push notification (milestones, publish alerts, render done) to all registered Expo devices."""
        try:
            with self._lock:
                sec = self._read_secrets()
                tokens = [
                    t["token"]
                    for t in (sec.get("expo_push_tokens") or [])
                    if isinstance(t, dict) and t.get("token")
                ]
            if not tokens:
                return {"ok": False, "sent": 0, "detail": "No registered push devices."}
            messages = [
                {
                    "to": tok,
                    "sound": "default",
                    "priority": "high",
                    "channelId": "relay-campaign-alerts",
                    "title": str(title or "CutVelo")[:100],
                    "body": str(body or "")[:180],
                    "data": data or {"type": "cutvelo_alert"},
                }
                for tok in tokens
            ]
            resp = requests.post(
                EXPO_PUSH_URL,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                json=messages,
                timeout=12,
            )
            return {"ok": resp.ok, "sent": len(messages) if resp.ok else 0}
        except Exception as exc:
            return {"ok": False, "sent": 0, "detail": str(exc)}

