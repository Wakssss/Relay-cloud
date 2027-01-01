"""Read-only Noisy (noisy.la) paid song & edit campaigns reader + 1-click song import to Music Library."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import re
import threading
from urllib.parse import urlsplit

import requests
from flask import abort, jsonify, request

NOISY_BASE = "https://noisy.la"
NOISY_LIVE_URL = NOISY_BASE + "/campaigns/public-promoter-campaigns/"
NOISY_ENDED_URL = NOISY_BASE + "/campaigns/public-promoter-campaigns/ended/"
ALLOWED_MEDIA_HOSTS = frozenset({"songs.noisy.la", "videos.noisy.la", "noisy.la", "cdn.jsdelivr.net"})
ALLOWED_AUDIO_HOSTS = frozenset({"songs.noisy.la"})
NOISY_ID_RE = re.compile(r"^(?:noisy_)?(\d{1,9})$")

PLATFORM_LABELS = {
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "youtube": "YouTube",
    "x": "X",
}

VIDEO_TYPE_LABELS = {
    "edit": "Edit",
    "clips": "Clips",
    "slideshow": "Slideshow",
    "direct_promo": "Direct Promo",
}

CONTENT_TYPE_LABELS = {
    "sports": "Sports",
    "anime": "Anime",
    "film_tv": "Film & TV",
    "gaming": "Gaming",
    "celebrity_influencer": "Celebrity",
    "influencer": "Influencer",
    "automotive": "Automotive",
    "fitness": "Fitness",
    "comedy_meme": "Comedy & Meme",
    "aesthetic_lifestyle": "Aesthetic",
    "looksmaxx_blackpill": "Looksmaxx",
    "fashion": "Fashion",
    "history": "History",
    "motivation": "Motivation",
    "money_larp": "Finance / Luxury",
}


def _safe_url(value, allowed_hosts=None):
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        u = urlsplit(raw)
        if u.scheme != "https" or not u.hostname or u.username or u.password or u.port not in (None, 443):
            return None
        if allowed_hosts is not None and u.hostname.lower() not in allowed_hosts:
            return None
        return raw
    except ValueError:
        return None


def _cents_to_usd(val):
    if isinstance(val, (int, float)) and val >= 0:
        return round(float(val) / 100.0, 2)
    return None


def _fmt_usd(amount):
    if amount is None:
        return None
    if amount >= 1000:
        return f"${amount:,.0f}" if abs(amount - round(amount)) < 0.01 else f"${amount:,.2f}"
    if abs(amount - round(amount)) < 0.01:
        return f"${int(round(amount))}"
    return f"${amount:.2f}"


def _fmt_rate(usd):
    if usd is None or usd <= 0:
        return None
    return f"${usd:.2f} / 1K"


def _parse_rate_entry(entry):
    if not isinstance(entry, dict):
        return None
    cpm = _cents_to_usd(entry.get("cpm_in_cents")) or 0.0
    t1 = _cents_to_usd(entry.get("engagement_tier1_cpm_in_cents"))
    t2 = _cents_to_usd(entry.get("engagement_tier2_cpm_in_cents"))
    flat = _cents_to_usd(entry.get("flat_payout_in_cents")) or 0.0
    desc_bonus = _cents_to_usd(entry.get("desc_promo_cpm_in_cents")) or 0.0
    wm_bonus = _cents_to_usd(entry.get("watermark_promo_cpm_in_cents")) or 0.0
    min_like = entry.get("minimum_like_rate_percent")
    if cpm <= 0 and flat <= 0 and not t1 and not t2:
        return None
    return {
        "cpm_usd": cpm,
        "tier1_usd": t1,
        "tier2_usd": t2,
        "flat_usd": flat,
        "desc_promo_usd": desc_bonus,
        "watermark_promo_usd": wm_bonus,
        "min_like_rate_pct": min_like if isinstance(min_like, (int, float)) else None,
    }


def parse_noisy_campaign(raw, ended=False):
    if not isinstance(raw, dict):
        return None
    nid = raw.get("id")
    if not isinstance(nid, int) or nid <= 0:
        return None

    song_name = str(raw.get("song_name") or "").strip()
    artist_name = str(raw.get("artist_name") or "").strip()
    ctype = str(raw.get("campaign_type") or "song_promo").strip()
    if not song_name:
        if ctype == "noisy_promo":
            song_name = "Noisy Official Promo"
            artist_name = artist_name or "Noisy"
        else:
            song_name = f"Noisy Campaign #{nid}"
    genre = str(raw.get("genre") or "").strip()

    budget_total = _cents_to_usd(raw.get("budget_in_cents"))
    budget_rem = _cents_to_usd(raw.get("remaining_budget_in_cents"))
    total_paid = _cents_to_usd(raw.get("total_paid_out_in_cents"))
    top_earner = _cents_to_usd(raw.get("top_earner_in_cents"))
    max_payout = _cents_to_usd(raw.get("max_payout_in_cents"))
    max_per_acct = _cents_to_usd(raw.get("max_earnings_per_account_in_cents"))
    min_views = int(raw["minimum_views_for_payout"]) if isinstance(raw.get("minimum_views_for_payout"), (int, float)) else None

    budget_pct = None
    if budget_total and budget_total > 0 and budget_rem is not None:
        used = max(0.0, budget_total - budget_rem)
        budget_pct = round(min(100.0, max(0.0, (used / budget_total) * 100.0)), 1)

    if budget_rem is not None and budget_total is not None:
        budget_display = f"{_fmt_usd(budget_rem)} left / {_fmt_usd(budget_total)}"
        money_left = f"{_fmt_usd(budget_rem)} left of {_fmt_usd(budget_total)}"
    elif budget_total is not None:
        budget_display = f"{_fmt_usd(budget_total)} pool"
        money_left = budget_display
    else:
        budget_display = None
        money_left = None

    # Parse CPM rates by type & platform
    cpm_raw = raw.get("cpm_rates") if isinstance(raw.get("cpm_rates"), dict) else {}
    rbt = cpm_raw.get("rates_by_type") if isinstance(cpm_raw.get("rates_by_type"), dict) else {}
    rbp = cpm_raw.get("rates_by_platform") if isinstance(cpm_raw.get("rates_by_platform"), dict) else {}

    rates_by_type = {}
    for k, v in rbt.items():
        parsed = _parse_rate_entry(v)
        if parsed:
            rates_by_type[k] = parsed

    rates_by_platform = {}
    for plat_key, plat_map in rbp.items():
        if not isinstance(plat_map, dict):
            continue
        p_out = {}
        for k, v in plat_map.items():
            parsed = _parse_rate_entry(v)
            if parsed:
                p_out[k] = parsed
        if p_out:
            rates_by_platform[plat_key.lower()] = p_out

    accepted_platforms_raw = raw.get("accepted_platforms") if isinstance(raw.get("accepted_platforms"), list) else []
    plat_keys = [str(p).lower().strip() for p in accepted_platforms_raw if str(p).strip()]
    if not plat_keys and rates_by_platform:
        plat_keys = list(rates_by_platform.keys())
    platforms = [PLATFORM_LABELS.get(p, p.title()) for p in dict.fromkeys(plat_keys)]

    accepted_vtypes_raw = raw.get("accepted_video_types") if isinstance(raw.get("accepted_video_types"), list) else []
    video_types = [str(v).lower().strip() for v in accepted_vtypes_raw if str(v).strip()]
    video_type_labels = [VIDEO_TYPE_LABELS.get(v, v.replace("_", " ").title()) for v in dict.fromkeys(video_types)]

    accepted_ctypes_raw = raw.get("accepted_content_types") if isinstance(raw.get("accepted_content_types"), list) else []
    content_types = [str(c).lower().strip() for c in accepted_ctypes_raw if str(c).strip()]
    content_type_labels = [CONTENT_TYPE_LABELS.get(c, c.replace("_", " ").title()) for c in dict.fromkeys(content_types)]

    # Determine headline CPM & edit/clips/slideshow rates
    edit_rate = rates_by_type.get("edit") or {}
    clips_rate = rates_by_type.get("clips") or {}
    slide_rate = rates_by_type.get("slideshow") or {}
    edit_cpm = edit_rate.get("cpm_usd") or 0.0
    edit_t1 = edit_rate.get("tier1_usd")
    edit_t2 = edit_rate.get("tier2_usd")
    clips_cpm = clips_rate.get("cpm_usd") or 0.0
    slide_cpm = slide_rate.get("cpm_usd") or 0.0

    # Collect all positive CPMs for best_cpm sorting
    all_cpms = []
    for r_entry in rates_by_type.values():
        if r_entry.get("cpm_usd"):
            all_cpms.append(r_entry["cpm_usd"])
    for p_map in rates_by_platform.values():
        for r_entry in p_map.values():
            if r_entry.get("cpm_usd"):
                all_cpms.append(r_entry["cpm_usd"])

    best_base_cpm = max(all_cpms) if all_cpms else 0.0
    best_boosted_cpm = max([best_base_cpm] + [x for x in (edit_t1, edit_t2) if x]) if best_base_cpm > 0 else 0.0

    if edit_cpm > 0 and edit_t2 and edit_t2 > edit_cpm:
        rate_str = f"${edit_cpm:.2f} – ${edit_t2:.2f} / 1K"
    elif best_base_cpm > 0:
        rate_str = _fmt_rate(best_base_cpm)
    else:
        rate_str = "See Noisy"

    is_closed = bool(ended or raw.get("closed") or str(raw.get("status") or "").lower() in ("ended", "closed", "completed"))
    status_label = "Ended" if is_closed else "Live"

    guidelines = str(raw.get("additional_guidelines") or "").strip()
    promo_phrase = str(raw.get("promo_phrase") or "").strip()
    copy_phrase = str(raw.get("song_artist_copy_phrase") or "").strip()
    exclusive_countries = [str(c).upper() for c in (raw.get("exclusive_countries") or []) if isinstance(c, str) and len(c) == 2]

    # Build clear human-readable rules list
    rules = []
    if guidelines:
        rules.append(f"Guidelines: {guidelines}")
    if raw.get("verify_using_correct_tiktok_sound"):
        rules.append("Must use the official TikTok sound linked on Noisy")
    if raw.get("allow_song_speed_change") is False:
        rules.append("Do NOT speed up or slow down the song")
    elif raw.get("allow_song_speed_change") is True:
        rules.append("Sped-up / slowed song edits allowed")
    if raw.get("require_song_artist_in_description"):
        if copy_phrase:
            rules.append(f"Required in caption/description: {copy_phrase}")
        else:
            rules.append("Song & artist name required in video description")
    if min_views and min_views > 0:
        rules.append(f"Minimum {min_views:,} views per video to qualify for payout")
    if max_payout and max_payout > 0:
        rules.append(f"Max payout per video: {_fmt_usd(max_payout)}")
    if max_per_acct and max_per_acct > 0:
        rules.append(f"Max earnings per account: {_fmt_usd(max_per_acct)}")
    min_eng = cpm_raw.get("minimum_engagement_rate_percent")
    if isinstance(min_eng, (int, float)) and min_eng > 0:
        rules.append(f"Minimum engagement rate: {min_eng:g}%")
    if cpm_raw.get("adjust_cpm_based_on_country_tier"):
        t2_pct = cpm_raw.get("country_tier_2_cpm_percent", 70)
        t3_pct = cpm_raw.get("country_tier_3_cpm_percent", 50)
        rules.append(f"Country tier CPM: Tier 1 = 100%, Tier 2 = {t2_pct}%, Tier 3 = {t3_pct}%")
    if exclusive_countries:
        sample = ", ".join(exclusive_countries[:10])
        more = f" (+{len(exclusive_countries) - 10} more)" if len(exclusive_countries) > 10 else ""
        rules.append(f"Eligible viewer countries ({len(exclusive_countries)}): {sample}{more}")

    examples = []
    for ex in (raw.get("example_posts") or [])[:8]:
        if not isinstance(ex, dict):
            continue
        ex_url = _safe_url(ex.get("url"))
        ex_dl = _safe_url(ex.get("download_url"), ALLOWED_MEDIA_HOSTS)
        if ex_url or ex_dl:
            examples.append({
                "platform": str(ex.get("platform") or "tiktok").lower(),
                "post_id": str(ex.get("post_id") or ""),
                "url": ex_url,
                "download_url": ex_dl,
                "note": str(ex.get("note") or "").strip(),
            })

    wm_raw = raw.get("watermark_promo_urls") if isinstance(raw.get("watermark_promo_urls"), dict) else {}
    watermarks = {
        k: _safe_url(v, ALLOWED_MEDIA_HOSTS)
        for k, v in wm_raw.items()
        if _safe_url(v, ALLOWED_MEDIA_HOSTS)
    }

    return {
        "id": f"noisy_{nid}",
        "noisy_id": nid,
        "source": "noisy",
        "source_label": "Noisy",
        "title": song_name,
        "artist": artist_name,
        "genre": genre,
        "campaign_type": ctype,
        "status": status_label,
        "is_live": not is_closed,
        "url": NOISY_BASE + "/",
        "thumbnail_url": _safe_url(raw.get("photo_url"), ALLOWED_MEDIA_HOSTS),
        "song_mp3_url": _safe_url(raw.get("song_mp3_url"), ALLOWED_AUDIO_HOSTS),
        "spotify_url": _safe_url(raw.get("spotify_url")),
        "scenepack_url": _safe_url(raw.get("scenepack_url")),
        "platforms": platforms,
        "video_types": video_types,
        "video_type_labels": video_type_labels,
        "content_types": content_types,
        "content_type_labels": content_type_labels,
        "rate": rate_str,
        "best_cpm_usd": best_base_cpm,
        "best_boosted_cpm_usd": best_boosted_cpm,
        "edit_cpm_usd": edit_cpm,
        "edit_tier1_usd": edit_t1,
        "edit_tier2_usd": edit_t2,
        "clips_cpm_usd": clips_cpm,
        "slideshow_cpm_usd": slide_cpm,
        "rates_by_type": rates_by_type,
        "rates_by_platform": rates_by_platform,
        "min_engagement_pct": min_eng if isinstance(min_eng, (int, float)) else None,
        "adjust_by_country": bool(cpm_raw.get("adjust_cpm_based_on_country_tier")),
        "country_tier_2_pct": cpm_raw.get("country_tier_2_cpm_percent"),
        "country_tier_3_pct": cpm_raw.get("country_tier_3_cpm_percent"),
        "budget_remaining": budget_rem,
        "budget_total": budget_total,
        "budget_percent": budget_pct,
        "budget_display": budget_display,
        "money_left": money_left,
        "total_paid_usd": total_paid,
        "top_earner_usd": top_earner,
        "max_payout_usd": max_payout,
        "max_per_account_usd": max_per_acct,
        "min_views": min_views,
        "creators_count": int(raw.get("participating_creators_count") or 0),
        "approved_videos_count": int(raw.get("approved_videos_count") or 0),
        "guidelines": guidelines,
        "promo_phrase": promo_phrase,
        "song_artist_copy_phrase": copy_phrase,
        "verify_tiktok_sound": bool(raw.get("verify_using_correct_tiktok_sound")),
        "allow_speed_change": raw.get("allow_song_speed_change"),
        "require_desc_credit": bool(raw.get("require_song_artist_in_description")),
        "exclusive_countries_count": len(exclusive_countries),
        "rules": rules,
        "watermark_urls": watermarks,
        "example_posts": examples,
        "deadline": raw.get("deadline"),
        "completion_date": raw.get("completion_date"),
    }


def _fetch_noisy_json(url):
    with requests.get(
        url,
        headers={
            "User-Agent": "CutVelo/8 (public campaign reader)",
            "Accept": "application/json",
        },
        timeout=(5, 20),
        stream=True,
        allow_redirects=False,
    ) as r:
        r.raise_for_status()
        if r.status_code != 200 or "json" not in r.headers.get("Content-Type", "").lower():
            raise ValueError("Noisy did not return a public JSON campaign feed.")
        chunks = []
        size = 0
        for chunk in r.iter_content(65536):
            size += len(chunk)
            if size > 5 * 1024 * 1024:
                raise ValueError("Noisy campaign response is too large.")
            chunks.append(chunk)
        data = json.loads(b"".join(chunks).decode("utf-8"))
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            return data["results"]
        if not isinstance(data, list):
            raise ValueError("Unexpected Noisy campaign feed format.")
        return data


class NoisyDirectory:
    def __init__(self, store, fetch=_fetch_noisy_json):
        self.store = store
        self.fetch = fetch
        self.lock = threading.RLock()
        with store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS campaign_cache (id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def _cached(self, key):
        with self.store.connect() as db:
            r = db.execute("SELECT body FROM campaign_cache WHERE id=?", (key,)).fetchone()
        return json.loads(r["body"]) if r else None

    def _put_cache(self, key, payload):
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO campaign_cache VALUES (?,?)", (key, json.dumps(payload)))

    def listing(self, force=False):
        from campaigns import has_zero_budget_left

        def _drop_zero_live(payload):
            live = [c for c in (payload.get("data") or []) if not has_zero_budget_left(c)]
            ended = list(payload.get("ended") or [])
            return {
                **payload,
                "data": live,
                "ended": ended,
                "counts": {"live": len(live), "ended": len(ended), "all": len(live) + len(ended)},
            }

        with self.lock:
            old = self._cached("noisy_listing")
            now = datetime.now(timezone.utc)
            age = (
                (now - datetime.fromisoformat(old["checked_at"])).total_seconds()
                if old and old.get("schema") == 1 and old.get("checked_at")
                else float("inf")
            )
            if old and (age < 60 or (not force and age < 900)):
                return {**_drop_zero_live(old), "stale": False, "error": None}
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    f_live = pool.submit(self.fetch, NOISY_LIVE_URL)
                    f_ended = pool.submit(self.fetch, NOISY_ENDED_URL)
                    raw_live = f_live.result()
                    try:
                        raw_ended = f_ended.result()
                    except Exception:
                        raw_ended = []
                live_items = [
                    x for x in (parse_noisy_campaign(r, ended=False) for r in raw_live)
                    if x and not has_zero_budget_left(x)
                ]
                ended_items = [x for x in (parse_noisy_campaign(r, ended=True) for r in raw_ended) if x]
                # Sort live newest-first (auto-incrementing Noisy campaign ID descending)
                live_items.sort(key=lambda c: (int(c.get("noisy_id") or 0), c.get("best_cpm_usd") or 0.0), reverse=True)
                result = {
                    "data": live_items,
                    "ended": ended_items,
                    "checked_at": now.isoformat(),
                    "source_url": NOISY_BASE + "/",
                    "counts": {"live": len(live_items), "ended": len(ended_items), "all": len(live_items) + len(ended_items)},
                    "schema": 1,
                }
                self._put_cache("noisy_listing", result)
                return {**result, "stale": False, "error": None}
            except Exception:
                msg = "Could not refresh Noisy (noisy.la). Check noisy.la directly."
                if old:
                    return {**_drop_zero_live(old), "stale": True, "error": msg}
                return {
                    "data": [],
                    "ended": [],
                    "checked_at": None,
                    "source_url": NOISY_BASE + "/",
                    "counts": {"live": 0, "ended": 0, "all": 0},
                    "stale": True,
                    "error": msg,
                }

    def find(self, campaign_id):
        m = NOISY_ID_RE.fullmatch(str(campaign_id or "").strip())
        if not m:
            return None
        target = f"noisy_{m.group(1)}"
        res = self.listing(force=False)
        for item in (res.get("data") or []) + (res.get("ended") or []):
            if item.get("id") == target:
                return item
        return None


def _noisy_enabled() -> bool:
    import os
    for name in ("ENABLE_THIRD_PARTY_CAMPAIGNS", "ENABLE_NOISY"):
        raw = str(os.environ.get(name, "")).strip().lower()
        if raw in ("0", "false", "no", "off", "disabled"):
            return False
    return True


def install_noisy(app, store, data_dir):
    directory = NoisyDirectory(store)
    app.config["NOISY"] = directory

    @app.get("/api/noisy")
    def noisy_listing():
        if not _noisy_enabled():
            return jsonify(data=[], count=0, checked_at=None, stale=False, error=None, disabled=True)
        return jsonify(directory.listing(force=False))

    @app.post("/api/noisy/refresh")
    def noisy_refresh():
        if not _noisy_enabled():
            return jsonify(data=[], count=0, checked_at=None, stale=False, error=None, disabled=True)
        return jsonify(directory.listing(force=True))

    @app.post("/api/noisy/<campaign_id>/import-song")
    def noisy_import_song(campaign_id):
        if not _noisy_enabled():
            abort(404, description="Third-party song campaigns are currently disabled.")
        from background_music import save_track_bytes, MAX_TRACK_BYTES

        item = directory.find(campaign_id)
        if not item:
            abort(404, description="Noisy campaign not found.")
        mp3_url = _safe_url(item.get("song_mp3_url"), ALLOWED_AUDIO_HOSTS)
        if not mp3_url:
            raise ValueError("This Noisy campaign does not include a downloadable MP3 track.")

        with requests.get(
            mp3_url,
            headers={"User-Agent": "CutVelo/8 (public campaign reader)"},
            timeout=(8, 45),
            stream=True,
            allow_redirects=False,
        ) as r:
            r.raise_for_status()
            if r.status_code != 200:
                raise ValueError("Could not download the Noisy song MP3.")
            chunks = []
            size = 0
            for chunk in r.iter_content(65536):
                size += len(chunk)
                if size > MAX_TRACK_BYTES:
                    raise ValueError("Song file exceeds the 50 MB Music Library limit.")
                chunks.append(chunk)
            raw_bytes = b"".join(chunks)

        title = f"{item['title']} — {item['artist']}" if item.get("artist") else item["title"]
        safe_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_")[:48] or f"noisy_{item['noisy_id']}"
        track, already_saved = save_track_bytes(
            data_dir,
            filename=f"{safe_slug}.mp3",
            raw_bytes=raw_bytes,
            title=f"[Noisy] {title}",
            category="Noisy Songs",
            source_key=f"noisy:{item['noisy_id']}",
        )
        return jsonify(ok=True, track=track, already_saved=already_saved), (200 if already_saved else 201)

    return directory
