"""CutVelo Self-Learning Per-Handle Content Differentiation & Creator Profile Overview.

Differentiates connected YouTube & Instagram handles automatically from their real content history
AND adapts continuously as creators generate, assign, and post clips from CutVelo:
1. Classifies every clip into a content niche (Anime Edits, Movies & Cinema, Gaming & Streamers,
   Podcasts & Clips, Campaigns & Rewards, Sports & Fitness, Comedy & Memes, Music & Lifestyle, or Mixed).
2. Learns each YouTube & Instagram handle's live content profile using recency-weighted history from:
   - CutVelo posted clips (highest weight),
   - CutVelo generated/assigned/queued clips, and
   - Real synced YouTube/Instagram channel videos (`channel_videos` SQLite table).
3. Automatically selects & routes new clips to the best-matching YouTube & Instagram handles based on
   their evolving history (plus optional manual niche/keyword overrides) — and updates learned profiles
   on every generate, reassign, or publish so handles smoothly pivot if the creator's content shifts.
4. Powers the Settings -> Profile dashboard showing per-handle content breakdowns, auto-learned topics,
   posted/queued stats, recent clips per handle, and overall creator content mix.
"""

from __future__ import annotations

import re
import time
from flask import jsonify, request

from publisher import (
    PLATFORMS,
    get_platform_account,
    list_platform_accounts,
    upsert_platform_account,
)

CONTENT_NICHES: list[dict] = [
    {
        "id": "anime_edits",
        "label": "Anime Edits",
        "short": "Anime",
        "color": "#A855F7",
        "icon": "sparkles-outline",
        "keywords": (
            "anime", "jjk", "jujutsu", "gojo", "kashimo", "sukuna", "geto", "toji", "hakari",
            "naruto", "sasuke", "itachi", "madara", "one piece", "luffy", "zoro", "demon slayer",
            "tanjiro", "bleach", "ichigo", "goku", "dragon ball", "vegeta", "aot", "eren",
            "chainsaw man", "solo leveling", "jinwoo", "amv", "twixtor", "manga", "sakuga",
            "shonen", "otaku", "hollow purple", "domain expansion", "viral_glow_loop",
            "electric_flash_amv", "hopecore_cinema", "square_cinema",
        ),
    },
    {
        "id": "movies_cinema",
        "label": "Movies & Cinema",
        "short": "Movies",
        "color": "#38BDF8",
        "icon": "film-outline",
        "keywords": (
            "movie", "movies", "film", "cinema", "noisy", "noisy_cinema", "doom", "villain",
            "dread", "marvel", "avengers", "batman", "joker", "spiderman", "spider-man",
            "interstellar", "oppenheimer", "peaky blinders", "shelby", "breaking bad", "walter white",
            "patrick bateman", "american psycho", "john wick", "star wars", "darth vader",
            "scene", "trailer", "actor", "hollywood", "series", "tv show", "netflix",
        ),
    },
    {
        "id": "gaming_streamers",
        "label": "Gaming & Streamers",
        "short": "Gaming",
        "color": "#A3FF12",
        "icon": "game-controller-outline",
        "keywords": (
            "gaming", "gamer", "streamer", "stream", "twitch", "kick", "vod", "live",
            "gta", "gta6", "gta 6", "fortnite", "minecraft", "valorant", "warzone", "cod",
            "roblox", "fifa", "fc25", "speed", "ishowspeed", "kai cenat", "mrbeast", "mr beast",
            "foltyn", "caseoh", "jynxzi", "adin", "xqc", "shroud", "clutch", "gameplay", "esports",
        ),
    },
    {
        "id": "podcasts_interviews",
        "label": "Podcasts & Clips",
        "short": "Podcasts",
        "color": "#34D399",
        "icon": "mic-outline",
        "keywords": (
            "podcast", "interview", "joe rogan", "jre", "theo von", "lex fridman", "huberman",
            "advice", "debate", "motivation", "mindset", "business", "money", "finance",
            "crypto", "trading", "forex", "entrepreneur", "quote", "speech", "talk", "ceo",
            "self improvement", "discipline", "storytime",
        ),
    },
    {
        "id": "campaigns_brands",
        "label": "Campaigns & Rewards",
        "short": "Campaigns",
        "color": "#F59E0B",
        "icon": "trophy-outline",
        "keywords": (
            "campaign", "whop", "vyro", "content rewards", "contentrewards", "sponsor",
            "sponsored", "brand deal", "promo", "bounty", "payout", "reward", "giveaway",
        ),
    },
    {
        "id": "sports_fitness",
        "label": "Sports & Fitness",
        "short": "Sports",
        "color": "#F43F5E",
        "icon": "barbell-outline",
        "keywords": (
            "football", "soccer", "nba", "basketball", "ufc", "mma", "boxing", "f1", "formula 1",
            "nfl", "cricket", "rugby", "gym", "workout", "fitness", "bodybuilding", "ronaldo",
            "messi", "neymar", "mbappe", "lebron", "kobe", "mcgregor", "knockout", "goal", "dunk",
        ),
    },
    {
        "id": "comedy_memes",
        "label": "Comedy & Memes",
        "short": "Comedy",
        "color": "#FB923C",
        "icon": "happy-outline",
        "keywords": (
            "comedy", "funny", "meme", "memes", "skit", "prank", "fail", "fails",
            "react", "reaction", "roast", "joke", "laugh", "hilarious", "crazy moment",
        ),
    },
    {
        "id": "music_lifestyle",
        "label": "Music & Lifestyle",
        "short": "Lifestyle",
        "color": "#EC4899",
        "icon": "musical-notes-outline",
        "keywords": (
            "music", "song", "rap", "hiphop", "hip-hop", "concert", "phonk", "lyrics",
            "beat", "producer", "vlog", "car", "cars", "supercar", "porsche", "ferrari",
            "luxury", "fashion", "travel", "aesthetic", "lifestyle", "beauty_reflection",
        ),
    },
    {
        "id": "general",
        "label": "Mixed / General",
        "short": "Mixed",
        "color": "#94A3B8",
        "icon": "layers-outline",
        "keywords": (),
    },
]

NICHE_BY_ID: dict[str, dict] = {n["id"]: n for n in CONTENT_NICHES}
PUBLIC_NICHES: list[dict] = [
    {k: n[k] for k in ("id", "label", "short", "color", "icon")}
    for n in CONTENT_NICHES
]

# Stop words excluded when extracting recurring topic tokens from an account's posting history
_HISTORY_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "this", "that", "from", "your", "you", "are", "was", "were",
    "have", "has", "had", "not", "but", "all", "can", "will", "just", "out", "about", "what",
    "when", "how", "why", "who", "into", "over", "after", "before", "more", "most", "best",
    "new", "full", "part", "ep", "eps", "episode", "clip", "clips", "edit", "edits", "video",
    "videos", "short", "shorts", "reel", "reels", "tiktok", "youtube", "instagram", "viral",
    "fyp", "fypage", "foryou", "trending", "cutvelo", "relay", "montage", "mp4", "mov", "hd",
    "4k", "60fps", "1080p", "official", "moment", "moments", "insane", "crazy", "wait", "watch",
    "until", "end", "dont", "cant", "real", "true", "life", "day", "time", "like", "sub",
    "subscribe", "follow", "comment", "share", "untitled",
})


def _clip_searchable_text(clip: dict) -> str:
    meta = clip.get("metadata") or {}
    montage = clip.get("montage") or {}
    prov = clip.get("provenance") or {}
    parts = [
        str(meta.get("title") or ""),
        str(meta.get("youtube_title") or ""),
        str(meta.get("caption") or ""),
        str(meta.get("instagram_caption") or ""),
        str(meta.get("hashtags") or ""),
        str(meta.get("cover_text") or ""),
        str(clip.get("title") or ""),
        str(clip.get("caption") or ""),
        str(clip.get("filename") or ""),
        str(clip.get("origin") or ""),
        str(montage.get("style") or ""),
        str(montage.get("hook_caption") or ""),
        str(prov.get("campaign_title") or ""),
        str(prov.get("campaign_id") or ""),
        str(clip.get("campaign_id") or ""),
    ]
    return " ".join(p for p in parts if p).lower()


def _extract_topic_tokens(text: str) -> list[str]:
    """Extract clean recurring topic keywords from a video/clip title (excluding generic filler)."""
    tokens = re.findall(r"[a-z][a-z0-9]{2,20}", str(text or "").lower())
    out: list[str] = []
    seen: set[str] = set()
    for t in tokens:
        if t in _HISTORY_STOP_WORDS or t in seen or t.isdigit():
            continue
        seen.add(t)
        out.append(t)
    return out


def classify_clip_content(clip: dict) -> dict:
    """Classify a clip into a primary content niche using metadata, montage style, campaign provenance & keywords."""
    if not isinstance(clip, dict):
        n = NICHE_BY_ID["general"]
        return {"category": n["id"], "label": n["label"], "short": n["short"], "color": n["color"], "matched_keywords": []}

    # Respect manual user override
    if clip.get("content_category_manual") and clip.get("content_category") in NICHE_BY_ID:
        n = NICHE_BY_ID[clip["content_category"]]
        return {
            "category": n["id"],
            "label": n["label"],
            "short": n["short"],
            "color": n["color"],
            "matched_keywords": list(clip.get("content_matched_keywords") or []),
            "manual": True,
        }

    text = _clip_searchable_text(clip)
    prov = clip.get("provenance") or {}
    montage = clip.get("montage") or {}

    best_id = "general"
    best_score = 0.0
    best_hits: list[str] = []

    for niche in CONTENT_NICHES:
        nid = niche["id"]
        if nid == "general":
            continue
        score = 0.0
        hits: list[str] = []
        for kw in niche["keywords"]:
            if len(kw) <= 3:
                if re.search(rf"\b{re.escape(kw)}\b", text):
                    score += 2.2
                    hits.append(kw)
            elif kw in text:
                score += 2.8 if " " in kw or "_" in kw else 2.2
                hits.append(kw)
        # Strong structural signals
        if nid == "campaigns_brands" and (clip.get("campaign_id") or prov.get("campaign_id") or prov.get("campaign_title")):
            score += 4.5
            hits.append("campaign")
        if nid == "anime_edits" and montage.get("style") in ("viral_glow_loop", "electric_flash_amv", "hopecore_cinema", "square_cinema"):
            score += 2.6
        if nid == "movies_cinema" and montage.get("style") == "noisy_cinema":
            score += 3.2
        if score > best_score:
            best_score = score
            best_id = nid
            best_hits = hits[:4]

    n = NICHE_BY_ID.get(best_id, NICHE_BY_ID["general"])
    return {
        "category": n["id"],
        "label": n["label"],
        "short": n["short"],
        "color": n["color"],
        "matched_keywords": best_hits,
        "manual": False,
    }


def enrich_clip_content_meta(clip_dict: dict) -> dict:
    """Attach content_category / content_label / content_color cleanly onto a serialized clip dict."""
    if not isinstance(clip_dict, dict):
        return clip_dict
    existing = str(clip_dict.get("content_category") or "").strip()
    if existing in NICHE_BY_ID:
        n = NICHE_BY_ID[existing]
        clip_dict.setdefault("content_label", n["label"])
        clip_dict.setdefault("content_short", n["short"])
        clip_dict.setdefault("content_color", n["color"])
        return clip_dict
    info = classify_clip_content(clip_dict)
    clip_dict["content_category"] = info["category"]
    clip_dict["content_label"] = info["label"]
    clip_dict["content_short"] = info["short"]
    clip_dict["content_color"] = info["color"]
    return clip_dict


def _parse_ts_epoch(val) -> float:
    """Convert ISO-8601 strings or Unix epoch numbers into a comparable float timestamp (0.0 if missing/invalid)."""
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        try:
            f = float(val)
            return f if f > 0 else 0.0
        except Exception:
            return 0.0
    s = str(val).strip()
    if not s:
        return 0.0
    try:
        f = float(s)
        if f > 0:
            return f
    except ValueError:
        pass
    try:
        from datetime import datetime, timezone
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except Exception:
        return 0.0


def _clip_status_for_platform(clip: dict, platform: str) -> tuple[str, str, str, str]:
    """Return (status, account_id, account_name, url) for a clip on *platform*."""
    res = (clip.get("results") or {}).get(platform) or {}
    delivery = clip.get("delivery") or {}
    del_plat = delivery.get(platform) or {}
    res_state = str(res.get("state") or "").lower()
    posted_to = clip.get("posted_to") or []
    posted_to_match = None
    if isinstance(posted_to, list):
        for entry in posted_to:
            if isinstance(entry, dict) and str(entry.get("platform") or "").lower() == platform:
                posted_to_match = entry
                break
    is_posted = (
        res_state in ("published", "complete", "uploaded_unlisted", "uploaded_private")
        or str(del_plat.get("status") or "").lower() == "posted"
        or posted_to_match is not None
    )
    del_key = "ig_account_id" if platform == "instagram" else "yt_account_id"
    explicit_id = str(delivery.get(del_key) or (clip.get("target_accounts") or {}).get(platform) or "").strip()
    posted_id = str(
        res.get("account_id")
        or del_plat.get("account_id")
        or (posted_to_match.get("account_id") if posted_to_match else "")
        or ""
    ).strip()
    posted_name = str(res.get("account_name") or del_plat.get("account_name") or "").strip()
    url = str(res.get("url") or del_plat.get("url") or "").strip()

    if is_posted:
        return "posted", (posted_id or explicit_id), posted_name, url
    is_queued = (
        str(del_plat.get("status") or "").lower() in ("queued", "due", "scheduled")
        or str(clip.get("state") or "").lower() == "scheduled"
        or bool(delivery.get("scheduled_at") or delivery.get("slot_at"))
    )
    if is_queued:
        return "queued", (explicit_id or posted_id), posted_name, url
    return "ready", (explicit_id or posted_id), posted_name, url


def _load_channel_video_history(store, platform: str, account_id: str, limit: int = 30) -> list[dict]:
    """Read synced real YouTube/Instagram video titles from SQLite `channel_videos` (0ms local read)."""
    if store is None or not account_id or not hasattr(store, "connect"):
        return []
    try:
        with store.connect() as db:
            rows = db.execute(
                "SELECT video_id, title, published_at FROM channel_videos "
                "WHERE platform=? AND account_id=? ORDER BY published_at DESC LIMIT ?",
                (str(platform), str(account_id), int(limit)),
            ).fetchall()
        out = []
        for r in rows or []:
            vid_id = str(r["video_id"] if hasattr(r, "keys") else r[0] or "").strip()
            title = str(r["title"] if hasattr(r, "keys") else r[1] or "").strip()
            pub_at = str(r["published_at"] if hasattr(r, "keys") else r[2] or "").strip()
            if title:
                out.append({"video_id": vid_id, "title": title, "timestamp": pub_at})
        return out
    except Exception:
        return []


def compute_learned_profile_for_account(
    store,
    platform: str,
    account_id: str,
    clips: list[dict] | None = None,
    only_account_on_platform: bool = False,
) -> dict:
    """Learn an account's evolving content niches & recurring topics from its real posting + generation history.

    Combines (with deduplication between posted clips and synced channel_videos):
      1. CutVelo clips posted to this handle (weight 3.0)
      2. Synced live channel videos from YouTube / Instagram Analytics (`channel_videos`, weight 2.5)
      3. CutVelo clips manually assigned or queued/scheduled to this handle (weight 1.8)
      4. CutVelo unposted ready clips that were only auto-guessed for this handle (weight 0.6, preventing echo chambers)

    Applies exponential recency decay (0.86^rank) sorted by true numeric Unix epoch timestamps so newer
    generated & posted clips continuously adapt the handle's profile whenever a creator shifts content!
    """
    aid = str(account_id or "").strip()
    if not aid:
        return {
            "learned_niches": [],
            "learned_niche_weights": {},
            "learned_keywords": [],
            "learned_sample_count": 0,
            "history_sources": {"cutvelo_posted": 0, "cutvelo_generated": 0, "channel_synced": 0},
        }

    if clips is None and store is not None and hasattr(store, "clips"):
        try:
            clips = list(store.clips())
        except Exception:
            clips = []
    clips = list(clips or [])

    events: list[dict] = []
    cv_posted = 0
    cv_generated = 0
    seen_video_ids: set[str] = set()
    seen_posted_titles: set[str] = set()

    for clip in clips:
        if not isinstance(clip, dict):
            continue
        status, target_aid, _pname, url = _clip_status_for_platform(clip, platform)
        # Only attribute clips that explicitly belong to this handle (or when it's the sole handle on platform)
        belongs = (target_aid == aid) or (not target_aid and only_account_on_platform and platform in (clip.get("platforms") or ["youtube", "instagram"]))
        if not belongs:
            continue
        info = classify_clip_content(clip)
        text = _clip_searchable_text(clip)
        res = (clip.get("results") or {}).get(platform) or {}
        delivery = clip.get("delivery") or {}
        del_plat = delivery.get(platform) or {}
        posted_to_at = None
        if isinstance(clip.get("posted_to"), list):
            for entry in clip["posted_to"]:
                if isinstance(entry, dict) and str(entry.get("platform") or "").lower() == platform:
                    posted_to_at = entry.get("at") or entry.get("posted_at")
                    break
        raw_ts = (
            res.get("published_at")
            or res.get("at")
            or del_plat.get("posted_at")
            or posted_to_at
            or clip.get("posted_at")
            or delivery.get("scheduled_at")
            or delivery.get("slot_at")
            or clip.get("created_at")
            or ""
        )
        ts_epoch = _parse_ts_epoch(raw_ts)

        routed_info = (clip.get("content_routed") or {}).get(platform) or {}
        manual_targets = clip.get("manual_target_accounts") or {}
        is_pure_auto_guess = (
            status == "ready"
            and not manual_targets.get(platform)
            and bool(routed_info)
            and str(routed_info.get("account_id") or "") == aid
        )

        if status == "posted":
            base_w = 3.0
            cv_posted += 1
            for vid_cand in (res.get("video_id"), res.get("id"), res.get("media_id"), del_plat.get("video_id")):
                vc = str(vid_cand or "").strip()
                if vc:
                    seen_video_ids.add(vc)
            if url:
                m_yt = re.search(r"(?:v=|shorts/|youtu\.be/)([A-Za-z0-9_-]{8,15})", url)
                if m_yt:
                    seen_video_ids.add(m_yt.group(1))
            meta = clip.get("metadata") or {}
            norm_title = " ".join(str(meta.get("youtube_title") or meta.get("title") or clip.get("title") or "").lower().split())
            if len(norm_title) >= 6:
                seen_posted_titles.add(norm_title)
        elif is_pure_auto_guess:
            base_w = 0.6
            cv_generated += 1
        else:
            base_w = 1.8
            cv_generated += 1

        events.append({
            "category": info["category"],
            "text": text,
            "weight": base_w,
            "ts_epoch": ts_epoch,
        })

    synced_videos = _load_channel_video_history(store, platform, aid, limit=30)
    synced_added = 0
    for vid in synced_videos:
        vid_id = str(vid.get("video_id") or "").strip()
        norm_title = " ".join(str(vid.get("title") or "").lower().split())
        if (vid_id and vid_id in seen_video_ids) or (len(norm_title) >= 6 and norm_title in seen_posted_titles):
            continue
        fake_clip = {"metadata": {"title": vid["title"]}}
        info = classify_clip_content(fake_clip)
        events.append({
            "category": info["category"],
            "text": vid["title"].lower(),
            "weight": 2.5,
            "ts_epoch": _parse_ts_epoch(vid.get("timestamp") or ""),
        })
        synced_added += 1

    if not events:
        return {
            "learned_niches": [],
            "learned_niche_weights": {},
            "learned_keywords": [],
            "learned_sample_count": 0,
            "history_sources": {"cutvelo_posted": 0, "cutvelo_generated": 0, "channel_synced": 0},
        }

    # Sort newest -> oldest by true numeric epoch timestamp so recent posts smoothly adapt the handle's focus
    events.sort(key=lambda e: float(e.get("ts_epoch") or 0.0), reverse=True)

    niche_scores: dict[str, float] = {}
    token_scores: dict[str, float] = {}
    token_counts: dict[str, int] = {}

    for rank, ev in enumerate(events[:40]):
        decay = 0.86 ** rank
        w = float(ev["weight"]) * decay
        cat = ev["category"]
        niche_scores[cat] = niche_scores.get(cat, 0.0) + w
        for tok in _extract_topic_tokens(ev["text"]):
            token_scores[tok] = token_scores.get(tok, 0.0) + w
            token_counts[tok] = token_counts.get(tok, 0) + 1

    # Prefer specific niches over 'general' if specific niches exist
    non_general = {k: v for k, v in niche_scores.items() if k != "general" and v > 0}
    active_scores = non_general if non_general else niche_scores
    total_w = sum(active_scores.values()) or 1.0

    weights_norm = {
        k: round(v / total_w, 3)
        for k, v in sorted(active_scores.items(), key=lambda kv: kv[1], reverse=True)
    }

    # Keep top 1-3 niches representing >= 22% share (always keep top #1)
    learned_niches: list[str] = []
    for idx, (nid, share) in enumerate(weights_norm.items()):
        if idx == 0 or (share >= 0.22 and len(learned_niches) < 3):
            learned_niches.append(nid)

    # Extract top 6 recurring topic keywords (require count>=2 when >=3 events, else top recent tokens)
    min_occ = 2 if len(events) >= 3 else 1
    ranked_tokens = sorted(
        [(tok, sc) for tok, sc in token_scores.items() if token_counts.get(tok, 0) >= min_occ],
        key=lambda kv: kv[1],
        reverse=True,
    )
    learned_keywords = [tok for tok, _ in ranked_tokens[:6]]

    return {
        "learned_niches": learned_niches,
        "learned_niche_weights": weights_norm,
        "learned_keywords": learned_keywords,
        "learned_sample_count": len(events),
        "history_sources": {
            "cutvelo_posted": cv_posted,
            "cutvelo_generated": cv_generated,
            "channel_synced": synced_added,
        },
    }


def sync_learned_account_profiles(store, vault, drive_sync=None) -> int:
    """Recompute & persist learned history profiles for all connected YouTube & Instagram handles.
    Only writes to vault when an account's learned niches/keywords/count actually changed.
    Returns number of accounts updated.
    """
    if store is None or vault is None:
        return 0
    try:
        clips = list(store.clips())
    except Exception:
        clips = []

    changed = 0
    for plat in PLATFORMS:
        accounts = list_platform_accounts(vault, plat)
        if not accounts:
            continue
        sole = len(accounts) == 1
        active_cur = vault.get(plat) or {}
        active_id = str(active_cur.get("id") or "")
        for acc in accounts:
            aid = str(acc.get("id") or "").strip()
            if not aid:
                continue
            learned = compute_learned_profile_for_account(
                store, plat, aid, clips=clips, only_account_on_platform=sole
            )
            if (
                list(acc.get("learned_niches") or []) == learned["learned_niches"]
                and dict(acc.get("learned_niche_weights") or {}) == learned["learned_niche_weights"]
                and list(acc.get("learned_keywords") or []) == learned["learned_keywords"]
                and int(acc.get("learned_sample_count") or 0) == learned["learned_sample_count"]
            ):
                continue
            updated = dict(acc)
            updated["learned_niches"] = learned["learned_niches"]
            updated["learned_niche_weights"] = learned["learned_niche_weights"]
            updated["learned_keywords"] = learned["learned_keywords"]
            updated["learned_sample_count"] = learned["learned_sample_count"]
            updated["learned_history_sources"] = learned["history_sources"]
            updated["last_learned_at"] = int(time.time())
            upsert_platform_account(vault, plat, updated, set_active=(aid == active_id))
            changed += 1

    if changed > 0 and drive_sync is not None:
        try:
            drive_sync.schedule()
        except Exception:
            pass
    return changed


def match_accounts_for_clip(
    vault,
    clip: dict,
    store=None,
    allowed_account_ids: dict[str, set[str]] | None = None,
) -> dict[str, dict]:
    """Score connected YouTube & Instagram handles against a clip using BOTH:
    1. Explicit user-pinned niches & custom keywords (highest priority), AND
    2. Self-learning recency-weighted posting/generation history (`learned_niches`, `learned_niche_weights`, `learned_keywords`)!
    Strictly respects *allowed_account_ids* in multi-user mode so a clip never auto-routes to another user's handle.
    Returns {platform: matched_account_info} for platforms with a clear positive match.
    """
    if vault is None or not isinstance(clip, dict):
        return {}
    info = classify_clip_content(clip)
    cat = info["category"]
    text = _clip_searchable_text(clip)
    clip_tokens = set(_extract_topic_tokens(text))
    is_manual_cat = bool(clip.get("content_category_manual"))
    clip_owner = str(clip.get("owner_user_id") or "").strip()

    # Pre-fetch clips once (scoped to the clip owner when multi-user) so learning is always 100% up-to-date
    live_clips = None
    if store is not None and hasattr(store, "clips"):
        try:
            raw = list(store.clips())
            if clip_owner:
                raw = [c for c in raw if str(c.get("owner_user_id") or "") == clip_owner]
            # Exclude the clip currently being classified so it doesn't bias its own routing
            cur_cid = str(clip.get("id") or "")
            live_clips = [c for c in raw if not cur_cid or str(c.get("id") or "") != cur_cid]
        except Exception:
            live_clips = None

    matches: dict[str, dict] = {}
    for platform in PLATFORMS:
        accounts = [a for a in list_platform_accounts(vault, platform) if a.get("access_token") and not a.get("auth_error")]
        if allowed_account_ids is not None and platform in allowed_account_ids:
            allowed = allowed_account_ids[platform]
            accounts = [a for a in accounts if str(a.get("id") or "") in allowed]
        if not accounts:
            continue
        sole = len(accounts) == 1
        best_acc = None
        best_score = 0.0
        best_reason = ""
        best_source = "history"

        for acc in accounts:
            if acc.get("auto_route") is False:
                continue
            aid = str(acc.get("id") or "").strip()
            manual_niches = [str(x).strip().lower() for x in (acc.get("content_niches") or []) if str(x).strip()]
            manual_kws = [str(x).strip().lower() for x in (acc.get("content_keywords") or []) if str(x).strip()]

            # Pull live recency-weighted history (or fall back to cached learned fields on account)
            if live_clips is not None or (store is not None and hasattr(store, "connect")):
                learned = compute_learned_profile_for_account(
                    store, platform, aid, clips=live_clips, only_account_on_platform=sole
                )
            else:
                learned = {
                    "learned_niches": list(acc.get("learned_niches") or []),
                    "learned_niche_weights": dict(acc.get("learned_niche_weights") or {}),
                    "learned_keywords": list(acc.get("learned_keywords") or []),
                    "learned_sample_count": int(acc.get("learned_sample_count") or 0),
                }

            l_weights = learned.get("learned_niche_weights") or {}
            l_niches = learned.get("learned_niches") or []
            l_kws = learned.get("learned_keywords") or []

            if not manual_niches and not manual_kws and not l_niches and not l_kws:
                continue

            sc = 0.0
            manual_hit = False
            history_hit = False
            reason_parts: list[str] = []

            # 1. Manual pinned keywords & niches
            for kw in manual_kws:
                if kw and kw in text:
                    sc += 10.0
                    manual_hit = True
                    reason_parts.append(f"keyword '{kw}'")
            if cat in manual_niches:
                sc += 15.0 if is_manual_cat else 7.5
                manual_hit = True
                reason_parts.append(NICHE_BY_ID[cat]["label"])
            elif "general" in manual_niches and sc == 0.0:
                sc += 1.0
                manual_hit = True
                reason_parts.append("Mixed / General")

            # 2. Auto-learned recency-weighted history (niche affinity + recurring topic tokens)
            hist_share = float(l_weights.get(cat) or 0.0)
            if hist_share > 0.0:
                boost = (11.5 * max(0.5, hist_share)) if is_manual_cat else (8.0 * hist_share)
                sc += boost
                history_hit = True
                reason_parts.append(f"History {round(hist_share * 100)}% {NICHE_BY_ID[cat]['short']}")
            elif cat in l_niches:
                sc += 6.0 if is_manual_cat else 4.0
                history_hit = True
                reason_parts.append(f"History {NICHE_BY_ID[cat]['short']}")

            kw_bonus = 0.0
            for lkw in l_kws:
                if lkw and (lkw in clip_tokens or lkw in text):
                    kw_bonus += 4.5
                    history_hit = True
                    if len(reason_parts) < 2:
                        reason_parts.append(f"topic '{lkw}'")
                    if kw_bonus >= 13.5:
                        break
            sc += kw_bonus

            if sc > best_score:
                best_score = sc
                best_acc = acc
                best_reason = " · ".join(reason_parts[:2])
                best_source = "hybrid" if (manual_hit and history_hit) else ("manual" if manual_hit else "history")

        if best_acc and best_score >= 1.2:
            label = (
                f"@{str(best_acc.get('username') or '').lstrip('@')}"
                if platform == "instagram" and best_acc.get("username")
                else str(best_acc.get("name") or best_acc.get("username") or best_acc.get("id") or platform)
            )
            matches[platform] = {
                "account_id": str(best_acc["id"]),
                "account_label": label,
                "score": round(best_score, 2),
                "reason": best_reason,
                "source": best_source,
            }
    return matches


def apply_content_routing(
    vault,
    clip: dict,
    force_reroute: bool = False,
    store=None,
    allowed_account_ids: dict[str, set[str]] | None = None,
    allow_update_auto_routed: bool = False,
) -> dict:
    """Classify clip content and auto-select matching YouTube/Instagram handles based on evolving history & niches."""
    if not isinstance(clip, dict):
        return clip
    info = classify_clip_content(clip)
    clip["content_category"] = info["category"]
    clip["content_label"] = info["label"]
    clip["content_short"] = info["short"]
    clip["content_color"] = info["color"]
    clip["content_matched_keywords"] = info.get("matched_keywords") or []

    matches = match_accounts_for_clip(vault, clip, store=store, allowed_account_ids=allowed_account_ids)
    if not matches:
        return clip

    targets = dict(clip.get("target_accounts") or {})
    delivery = dict(clip.get("delivery") or {})
    routed: dict[str, dict] = dict(clip.get("content_routed") or {})
    manual_targets = clip.get("manual_target_accounts") or {}

    for platform, m in matches.items():
        status, _aid, _pname, _url = _clip_status_for_platform(clip, platform)
        if status == "posted" and not force_reroute:
            continue
        del_key = "ig_account_id" if platform == "instagram" else "yt_account_id"
        existing_aid = str(targets.get(platform) or delivery.get(del_key) or "").strip()
        was_auto_routed = bool(routed.get(platform)) and str(routed[platform].get("account_id") or "") == existing_aid
        is_manual_locked = bool(manual_targets.get(platform))
        if existing_aid and not force_reroute:
            if not (allow_update_auto_routed and was_auto_routed and not is_manual_locked):
                continue
        targets[platform] = m["account_id"]
        delivery[del_key] = m["account_id"]
        routed[platform] = {
            "account_id": m["account_id"],
            "account_label": m["account_label"],
            "reason": m["reason"],
            "source": m.get("source", "history"),
        }

    clip["target_accounts"] = targets
    clip["delivery"] = delivery
    if routed:
        clip["content_routed"] = routed
    return clip


def update_account_content_profile(vault, platform: str, account_id: str, payload: dict, drive_sync=None) -> dict:
    """Save content niches, custom keywords, bio note & auto_route flag onto a connected YT/IG handle."""
    plat = str(platform or "").strip().lower()
    if plat not in PLATFORMS:
        raise ValueError("Platform must be 'youtube' or 'instagram'.")
    aid = str(account_id or "").strip()
    if not aid:
        raise ValueError("Account ID is required.")
    acct = get_platform_account(vault, plat, aid)
    if not acct or str(acct.get("id") or "") != aid:
        raise ValueError("Connected account not found.")

    raw_niches = payload.get("content_niches")
    if raw_niches is None:
        raw_niches = payload.get("niches")
    clean_niches: list[str] = []
    if isinstance(raw_niches, list):
        for n in raw_niches[:6]:
            nid = str(n or "").strip().lower()
            if nid in NICHE_BY_ID and nid not in clean_niches:
                clean_niches.append(nid)

    raw_kws = payload.get("content_keywords")
    if raw_kws is None:
        raw_kws = payload.get("keywords")
    clean_kws: list[str] = []
    if isinstance(raw_kws, str):
        raw_kws = [x.strip() for x in re.split(r"[,;\n]+", raw_kws)]
    if isinstance(raw_kws, list):
        for kw in raw_kws[:20]:
            k = " ".join(str(kw or "").split()).strip().lower()[:32]
            if k and k not in clean_kws:
                clean_kws.append(k)

    note = " ".join(str(payload.get("content_note") if payload.get("content_note") is not None else payload.get("note", acct.get("content_note", ""))).split()).strip()[:120]
    auto_route = bool(payload.get("auto_route", acct.get("auto_route", True)))

    updated = dict(acct)
    updated["content_niches"] = clean_niches
    updated["content_keywords"] = clean_kws
    updated["content_note"] = note
    updated["auto_route"] = auto_route

    active_cur = vault.get(plat) or {}
    is_active = str(active_cur.get("id") or "") == aid
    upsert_platform_account(vault, plat, updated, set_active=is_active)
    if drive_sync is not None:
        try:
            drive_sync.schedule()
        except Exception:
            pass

    return {
        "platform": plat,
        "id": aid,
        "content_niches": clean_niches,
        "content_keywords": clean_kws,
        "content_note": note,
        "auto_route": auto_route,
    }


def build_profile_overview(store, vault, clips_list: list[dict] | None = None, owned_fn=None) -> dict:
    """Build complete Creator Profile & Per-Handle Self-Learning Content Differentiation breakdown."""
    clips = list(clips_list) if clips_list is not None else list(store.clips())
    overall_counts: dict[str, dict] = {}
    total_posted_clips = 0
    total_queued_clips = 0

    acct_buckets: dict[tuple[str, str], dict] = {}
    active_ids: dict[str, str] = {}
    first_ids: dict[str, str] = {}

    for plat in PLATFORMS:
        active = get_platform_account(vault, plat) or {}
        active_ids[plat] = str(active.get("id") or "")
        all_plat = list_platform_accounts(vault, plat)
        if owned_fn is not None:
            owned_ids = owned_fn(plat)
            if owned_ids is not None:
                all_plat = [a for a in all_plat if str(a.get("id") or "") in owned_ids]
        if all_plat:
            first_ids[plat] = str(all_plat[0].get("id") or "")
        sole = len(all_plat) == 1
        for acc in all_plat:
            aid = str(acc.get("id") or "").strip()
            if not aid:
                continue
            uname = str(acc.get("username") or "").strip()
            name = str(acc.get("name") or "").strip()
            label = f"@{uname.lstrip('@')}" if (plat == "instagram" and uname) else (name or (f"@{uname.lstrip('@')}" if uname else aid))
            learned = compute_learned_profile_for_account(
                store, plat, aid, clips=clips, only_account_on_platform=sole
            )
            acct_buckets[(plat, aid)] = {
                "platform": plat,
                "id": aid,
                "name": name,
                "username": uname,
                "label": label,
                "connected": bool(acc.get("access_token")) and not bool(acc.get("auth_error")),
                "active": aid == active_ids[plat],
                "content_niches": list(acc.get("content_niches") or []),
                "content_keywords": list(acc.get("content_keywords") or []),
                "content_note": str(acc.get("content_note") or ""),
                "auto_route": bool(acc.get("auto_route", True)),
                "learned_niches": learned["learned_niches"],
                "learned_niche_weights": learned["learned_niche_weights"],
                "learned_keywords": learned["learned_keywords"],
                "learned_sample_count": learned["learned_sample_count"],
                "history_sources": learned["history_sources"],
                "posted_count": 0,
                "queued_count": 0,
                "ready_count": 0,
                "total_clips": 0,
                "_cat_stats": {},
                "recent_clips": [],
            }

    # Include TikTok read-only handle if connected (scoped to user ownership in multi-user mode)
    try:
        tk = vault.get("tiktok") or {}
        if isinstance(tk, dict) and tk.get("access_token") and not tk.get("auth_error"):
            tid = str(tk.get("id") or tk.get("open_id") or "tiktok").strip()
            tk_allowed = True
            if owned_fn is not None:
                tk_owned = owned_fn("tiktok")
                if tk_owned is not None and tid not in tk_owned:
                    tk_allowed = False
            if tk_allowed:
                tuser = str(tk.get("username") or tk.get("name") or "TikTok").strip()
                tk_learned = compute_learned_profile_for_account(store, "tiktok", tid, clips=[], only_account_on_platform=True)
                acct_buckets[("tiktok", tid)] = {
                    "platform": "tiktok",
                    "id": tid,
                    "name": str(tk.get("name") or tuser),
                    "username": tuser,
                    "label": f"@{tuser.lstrip('@')}" if tuser else "TikTok",
                    "connected": True,
                    "active": True,
                    "read_only": True,
                    "content_niches": list(tk.get("content_niches") or []),
                    "content_keywords": list(tk.get("content_keywords") or []),
                    "content_note": "Read-only analytics (TikTok direct posting unavailable)",
                    "auto_route": False,
                    "learned_niches": tk_learned["learned_niches"],
                    "learned_niche_weights": tk_learned["learned_niche_weights"],
                    "learned_keywords": tk_learned["learned_keywords"],
                    "learned_sample_count": tk_learned["learned_sample_count"],
                    "history_sources": tk_learned["history_sources"],
                    "posted_count": 0,
                    "queued_count": 0,
                    "ready_count": 0,
                    "total_clips": 0,
                    "_cat_stats": {},
                    "recent_clips": [],
                }
    except Exception:
        pass

    # Aggregate every clip's content type overall AND per YouTube / Instagram handle
    for clip in clips:
        info = classify_clip_content(clip)
        cat = info["category"]
        meta = clip.get("metadata") or {}
        title = str(meta.get("title") or clip.get("title") or clip.get("filename") or "Untitled Clip")[:72]
        created_at = str(clip.get("created_at") or "")
        clip_platforms = list(clip.get("platforms") or ["youtube", "instagram"])

        oc = overall_counts.setdefault(cat, {"category": cat, "label": info["label"], "short": info["short"], "color": info["color"], "count": 0, "posted_count": 0})
        oc["count"] += 1

        any_posted = False
        any_queued = False

        for plat in PLATFORMS:
            status, aid, posted_name, url = _clip_status_for_platform(clip, plat)
            if plat not in clip_platforms and status == "ready" and not aid:
                continue
            if status == "posted":
                any_posted = True
            elif status == "queued":
                any_queued = True

            act_id = active_ids.get(plat) or ""
            safe_active = act_id if (act_id and (plat, act_id) in acct_buckets) else ""
            target_id = aid or safe_active or first_ids.get(plat) or ""
            if not target_id:
                continue
            key = (plat, target_id)
            if key not in acct_buckets:
                if status != "posted":
                    continue
                hist_label = (f"@{posted_name.lstrip('@')}" if (plat == "instagram" and posted_name) else (posted_name or target_id))
                acct_buckets[key] = {
                    "platform": plat,
                    "id": target_id,
                    "name": posted_name or target_id,
                    "username": posted_name if plat == "instagram" else "",
                    "label": hist_label,
                    "connected": False,
                    "active": False,
                    "content_niches": [],
                    "content_keywords": [],
                    "content_note": "",
                    "auto_route": False,
                    "learned_niches": [],
                    "learned_niche_weights": {},
                    "learned_keywords": [],
                    "learned_sample_count": 0,
                    "history_sources": {"cutvelo_posted": 0, "cutvelo_generated": 0, "channel_synced": 0},
                    "posted_count": 0,
                    "queued_count": 0,
                    "ready_count": 0,
                    "total_clips": 0,
                    "_cat_stats": {},
                    "recent_clips": [],
                }

            b = acct_buckets[key]
            b["total_clips"] += 1
            if status == "posted":
                b["posted_count"] += 1
            elif status == "queued":
                b["queued_count"] += 1
            else:
                b["ready_count"] += 1

            cs = b["_cat_stats"].setdefault(
                cat,
                {"category": cat, "label": info["label"], "short": info["short"], "color": info["color"], "posted": 0, "queued": 0, "total": 0},
            )
            cs["total"] += 1
            if status == "posted":
                cs["posted"] += 1
            elif status == "queued":
                cs["queued"] += 1

            if len(b["recent_clips"]) < 6:
                b["recent_clips"].append({
                    "id": str(clip.get("id") or ""),
                    "title": title,
                    "content_category": cat,
                    "content_label": info["label"],
                    "content_short": info["short"],
                    "content_color": info["color"],
                    "status": status,
                    "url": url,
                    "created_at": created_at,
                })

        if any_posted:
            total_posted_clips += 1
            oc["posted_count"] += 1
        elif any_queued:
            total_queued_clips += 1

    total_clips = len(clips)
    overall_breakdown = sorted(overall_counts.values(), key=lambda x: (x["posted_count"], x["count"]), reverse=True)
    for row in overall_breakdown:
        row["pct"] = round((row["count"] / total_clips) * 100) if total_clips > 0 else 0

    accounts_out: list[dict] = []
    for b in acct_buckets.values():
        cat_rows = sorted(b.pop("_cat_stats").values(), key=lambda x: (x["posted"], x["total"]), reverse=True)
        denom = max(1, b["total_clips"])
        for cr in cat_rows:
            cr["pct"] = round((cr["total"] / denom) * 100) if b["total_clips"] > 0 else 0
        b["content_breakdown"] = cat_rows
        b["observed_primary_niche"] = cat_rows[0]["category"] if cat_rows else (b["learned_niches"][0] if b["learned_niches"] else None)
        accounts_out.append(b)

    plat_order = {"youtube": 0, "instagram": 1, "tiktok": 2}
    accounts_out.sort(key=lambda a: (0 if a["connected"] else 1, plat_order.get(a["platform"], 9), 0 if a["active"] else 1, -a["total_clips"]))

    return {
        "niches_catalog": PUBLIC_NICHES,
        "totals": {
            "total_clips": total_clips,
            "total_posted": total_posted_clips,
            "total_queued": total_queued_clips,
            "connected_handles": sum(1 for a in accounts_out if a["connected"]),
            "content_types_count": len([r for r in overall_breakdown if r["count"] > 0]),
        },
        "overall_breakdown": overall_breakdown,
        "accounts": accounts_out,
    }


def install_account_profiles(app, store, vault, drive_sync=None):
    """Install Creator Profile & Self-Learning Per-Handle Content Differentiation routes onto the Flask app."""

    def _current_user():
        ua = app.extensions.get("user_auth") or {}
        try:
            return ua.get("resolve_current_user", lambda: None)()
        except Exception:
            return None

    def _owned_ids_map(cur_user) -> dict[str, set[str]] | None:
        if not (cur_user and cur_user.get("id")):
            return None
        ua = app.extensions.get("user_auth") or {}
        owned_fn = ua.get("owned_account_ids")
        if not callable(owned_fn):
            return None
        uid = str(cur_user["id"])
        return {plat: set(owned_fn(plat, uid) or set()) for plat in (*PLATFORMS, "tiktok")}

    @app.get("/api/profile/overview")
    def profile_overview_route():
        # Keep cached learned profiles fresh whenever the user opens Profile
        try:
            sync_learned_account_profiles(store, vault, drive_sync=drive_sync)
        except Exception:
            pass
        cur_user = _current_user()
        clips = store.clips()
        if cur_user and cur_user.get("id"):
            uid = str(cur_user["id"])
            clips = [c for c in clips if str(c.get("owner_user_id") or "") == uid]

        owned_map = _owned_ids_map(cur_user)

        def _owned_for_plat(plat: str):
            if owned_map is None:
                return None
            return owned_map.get(plat, set())

        overview = build_profile_overview(store, vault, clips_list=clips, owned_fn=_owned_for_plat)
        return jsonify(ok=True, **overview)

    @app.post("/api/accounts/<platform>/<account_id>/content-profile")
    def update_account_content_profile_route(platform, account_id):
        cur_user = _current_user()
        owned_map = _owned_ids_map(cur_user)
        plat = str(platform or "").strip().lower()
        aid = str(account_id or "").strip()
        if owned_map is not None and aid not in owned_map.get(plat, set()):
            return jsonify(ok=False, error="Connected account not found."), 404
        body = request.get_json(silent=True) or {}
        updated = update_account_content_profile(vault, platform, account_id, body, drive_sync=drive_sync)
        return jsonify(ok=True, account=updated)

    @app.post("/api/clips/<clip_id>/content-category")
    def update_clip_content_category_route(clip_id):
        cur_user = _current_user()
        owned_map = _owned_ids_map(cur_user)
        body = request.get_json(silent=True) or {}
        cat = str(body.get("content_category") or "").strip().lower()
        if cat not in NICHE_BY_ID:
            raise ValueError("Choose a valid content category.")
        reroute = bool(body.get("reroute", True))
        clip = store.get(clip_id)
        if not clip:
            return jsonify(ok=False, error="Clip not found."), 404
        if cur_user and cur_user.get("id") and str(clip.get("owner_user_id") or "") != str(cur_user["id"]):
            return jsonify(ok=False, error="Clip not found."), 404
        n = NICHE_BY_ID[cat]
        clip["content_category"] = n["id"]
        clip["content_label"] = n["label"]
        clip["content_short"] = n["short"]
        clip["content_color"] = n["color"]
        clip["content_category_manual"] = True
        if reroute:
            apply_content_routing(
                vault,
                clip,
                force_reroute=True,
                store=store,
                allowed_account_ids=owned_map,
            )
        store.save(clip)
        try:
            sync_learned_account_profiles(store, vault, drive_sync=drive_sync)
        except Exception:
            pass
        return jsonify(
            ok=True,
            clip_id=clip_id,
            content_category=clip["content_category"],
            content_label=clip["content_label"],
            content_color=clip["content_color"],
            target_accounts=clip.get("target_accounts") or {},
            delivery=clip.get("delivery") or {},
            content_routed=clip.get("content_routed") or {},
        )
