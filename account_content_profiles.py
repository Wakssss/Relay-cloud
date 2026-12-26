"""CutVelo Per-Handle Content Differentiation & Creator Profile Overview.

Differentiates connected YouTube & Instagram handles by the types of content they post:
1. Classifies every clip into a content niche (Anime Edits, Movies & Cinema, Gaming & Streamers,
   Podcasts & Clips, Campaigns & Rewards, Sports & Fitness, Comedy & Memes, Music & Lifestyle, or Mixed).
2. Lets each YouTube / Instagram handle store its own multi-niche content profile + custom keywords +
   auto-route toggle (persisted in vault & DriveSync).
3. Auto-routes new clips to the best-matching YouTube & Instagram handle based on content (while always
   allowing manual override per clip).
4. Powers the Settings -> Profile dashboard showing per-handle content breakdowns, posted/queued stats,
   recent clips per handle, and overall creator content mix.
"""

from __future__ import annotations

import re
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


def _clip_searchable_text(clip: dict) -> str:
    meta = clip.get("metadata") or {}
    montage = clip.get("montage") or {}
    prov = clip.get("provenance") or {}
    parts = [
        str(meta.get("title") or ""),
        str(meta.get("caption") or ""),
        str(meta.get("hashtags") or ""),
        str(meta.get("cover_text") or ""),
        str(clip.get("filename") or ""),
        str(clip.get("origin") or ""),
        str(montage.get("style") or ""),
        str(montage.get("hook_caption") or ""),
        str(prov.get("campaign_title") or ""),
        str(prov.get("campaign_id") or ""),
        str(clip.get("campaign_id") or ""),
    ]
    return " ".join(p for p in parts if p).lower()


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


def match_accounts_for_clip(vault, clip: dict) -> dict[str, dict]:
    """Score connected YouTube & Instagram handles against a clip's content niche & custom keywords.
    Returns {platform: matched_account_info} only for platforms with a clear positive match.
    """
    if vault is None or not isinstance(clip, dict):
        return {}
    info = classify_clip_content(clip)
    cat = info["category"]
    text = _clip_searchable_text(clip)

    matches: dict[str, dict] = {}
    for platform in PLATFORMS:
        accounts = [a for a in list_platform_accounts(vault, platform) if a.get("access_token") and not a.get("auth_error")]
        if not accounts:
            continue
        best_acc = None
        best_score = 0.0
        best_reason = ""
        for acc in accounts:
            if acc.get("auto_route") is False:
                continue
            niches = [str(x).strip().lower() for x in (acc.get("content_niches") or []) if str(x).strip()]
            kws = [str(x).strip().lower() for x in (acc.get("content_keywords") or []) if str(x).strip()]
            if not niches and not kws:
                continue
            sc = 0.0
            reason_parts: list[str] = []
            for kw in kws:
                if kw and kw in text:
                    sc += 10.0
                    reason_parts.append(f"keyword '{kw}'")
            if cat in niches:
                sc += 14.0 if clip.get("content_category_manual") else 6.0
                reason_parts.append(NICHE_BY_ID[cat]["label"])
            elif "general" in niches and sc == 0.0:
                sc += 1.0
                reason_parts.append("Mixed / General")
            if sc > best_score:
                best_score = sc
                best_acc = acc
                best_reason = " · ".join(reason_parts[:2])
        if best_acc and best_score >= 1.0:
            label = (
                f"@{str(best_acc.get('username') or '').lstrip('@')}"
                if platform == "instagram" and best_acc.get("username")
                else str(best_acc.get("name") or best_acc.get("username") or best_acc.get("id") or platform)
            )
            matches[platform] = {
                "account_id": str(best_acc["id"]),
                "account_label": label,
                "score": best_score,
                "reason": best_reason,
            }
    return matches


def apply_content_routing(vault, clip: dict, force_reroute: bool = False) -> dict:
    """Classify clip content and auto-assign matching YouTube/Instagram handles based on handle content profiles."""
    if not isinstance(clip, dict):
        return clip
    info = classify_clip_content(clip)
    clip["content_category"] = info["category"]
    clip["content_label"] = info["label"]
    clip["content_short"] = info["short"]
    clip["content_color"] = info["color"]
    clip["content_matched_keywords"] = info.get("matched_keywords") or []

    matches = match_accounts_for_clip(vault, clip)
    if not matches:
        return clip

    targets = dict(clip.get("target_accounts") or {})
    delivery = dict(clip.get("delivery") or {})
    routed: dict[str, dict] = dict(clip.get("content_routed") or {})

    for platform, m in matches.items():
        del_key = "ig_account_id" if platform == "instagram" else "yt_account_id"
        has_explicit = bool(targets.get(platform) or delivery.get(del_key))
        if has_explicit and not force_reroute:
            continue
        targets[platform] = m["account_id"]
        delivery[del_key] = m["account_id"]
        routed[platform] = {
            "account_id": m["account_id"],
            "account_label": m["account_label"],
            "reason": m["reason"],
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


def _clip_status_for_platform(clip: dict, platform: str) -> tuple[str, str, str, str]:
    """Return (status, account_id, account_name, url) for a clip on *platform*."""
    res = (clip.get("results") or {}).get(platform) or {}
    delivery = clip.get("delivery") or {}
    del_plat = delivery.get(platform) or {}
    res_state = str(res.get("state") or "").lower()
    is_posted = (
        res_state in ("published", "complete", "uploaded_unlisted", "uploaded_private")
        or str(del_plat.get("status") or "").lower() == "posted"
    )
    del_key = "ig_account_id" if platform == "instagram" else "yt_account_id"
    explicit_id = str(delivery.get(del_key) or (clip.get("target_accounts") or {}).get(platform) or "").strip()
    posted_id = str(res.get("account_id") or del_plat.get("account_id") or "").strip()
    posted_name = str(res.get("account_name") or del_plat.get("account_name") or "").strip()
    url = str(res.get("url") or del_plat.get("url") or "").strip()

    if is_posted:
        return "posted", (posted_id or explicit_id), posted_name, url
    is_queued = (
        str(del_plat.get("status") or "").lower() in ("queued", "due", "scheduled")
        or str(clip.get("state") or "").lower() == "scheduled"
        or bool(delivery.get("scheduled_at"))
    )
    if is_queued:
        return "queued", (explicit_id or posted_id), posted_name, url
    return "ready", (explicit_id or posted_id), posted_name, url


def build_profile_overview(store, vault, clips_list: list[dict] | None = None, owned_fn=None) -> dict:
    """Build complete Creator Profile & Per-Handle Content Differentiation breakdown."""
    clips = list(clips_list) if clips_list is not None else list(store.clips())
    overall_counts: dict[str, dict] = {}
    total_posted_clips = 0
    total_queued_clips = 0

    # Prepare connected account buckets for YouTube and Instagram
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
        for acc in all_plat:
            aid = str(acc.get("id") or "").strip()
            if not aid:
                continue
            uname = str(acc.get("username") or "").strip()
            name = str(acc.get("name") or "").strip()
            label = f"@{uname.lstrip('@')}" if (plat == "instagram" and uname) else (name or (f"@{uname.lstrip('@')}" if uname else aid))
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
                "posted_count": 0,
                "queued_count": 0,
                "ready_count": 0,
                "total_clips": 0,
                "_cat_stats": {},
                "recent_clips": [],
            }

    # Include TikTok read-only handle if connected
    try:
        tk = vault.get("tiktok") or {}
        if isinstance(tk, dict) and tk.get("access_token") and not tk.get("auth_error"):
            tid = str(tk.get("id") or tk.get("open_id") or "tiktok").strip()
            tuser = str(tk.get("username") or tk.get("name") or "TikTok").strip()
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
        title = str(meta.get("title") or clip.get("filename") or "Untitled Clip")[:72]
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

            # Resolve target bucket (exact account_id -> active default -> first connected account)
            target_id = aid or active_ids.get(plat) or first_ids.get(plat) or ""
            if not target_id:
                continue
            key = (plat, target_id)
            if key not in acct_buckets:
                if status != "posted":
                    continue
                # Preserve historical posted handle even if currently disconnected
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
                    "auto_route": True,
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

    # Finalize percentages & clean internal fields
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
        # Suggest dominant observed niche if none configured yet
        b["observed_primary_niche"] = cat_rows[0]["category"] if cat_rows else None
        accounts_out.append(b)

    # Order: connected first, YouTube & Instagram before TikTok, active first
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
    """Install Creator Profile & Per-Handle Content Differentiation routes onto the Flask app."""

    @app.get("/api/profile/overview")
    def profile_overview_route():
        ua = app.extensions.get("user_auth") or {}
        cur_user = None
        try:
            cur_user = ua.get("resolve_current_user", lambda: None)()
        except Exception:
            cur_user = None
        clips = store.clips()
        if cur_user and cur_user.get("id"):
            uid = str(cur_user["id"])
            clips = [c for c in clips if not c.get("owner_user_id") or str(c.get("owner_user_id")) == uid]

        def _owned_for_plat(plat: str):
            if not (cur_user and cur_user.get("id")):
                return None
            owned_fn = ua.get("owned_account_ids")
            if callable(owned_fn):
                ids = owned_fn(plat, cur_user)
                return set(ids) if ids else None
            return None

        overview = build_profile_overview(store, vault, clips_list=clips, owned_fn=_owned_for_plat)
        return jsonify(ok=True, **overview)

    @app.post("/api/accounts/<platform>/<account_id>/content-profile")
    def update_account_content_profile_route(platform, account_id):
        body = request.get_json(silent=True) or {}
        updated = update_account_content_profile(vault, platform, account_id, body, drive_sync=drive_sync)
        return jsonify(ok=True, account=updated)

    @app.post("/api/clips/<clip_id>/content-category")
    def update_clip_content_category_route(clip_id):
        body = request.get_json(silent=True) or {}
        cat = str(body.get("content_category") or "").strip().lower()
        if cat not in NICHE_BY_ID:
            raise ValueError("Choose a valid content category.")
        reroute = bool(body.get("reroute", True))
        clip = store.get(clip_id)
        if not clip:
            return jsonify(ok=False, error="Clip not found."), 404
        n = NICHE_BY_ID[cat]
        clip["content_category"] = n["id"]
        clip["content_label"] = n["label"]
        clip["content_short"] = n["short"]
        clip["content_color"] = n["color"]
        clip["content_category_manual"] = True
        if reroute:
            apply_content_routing(vault, clip, force_reroute=True)
        store.save(clip)
        return jsonify(
            ok=True,
            clip_id=clip_id,
            content_category=clip["content_category"],
            content_label=clip["content_label"],
            content_color=clip["content_color"],
            target_accounts=clip.get("target_accounts") or {},
            delivery=clip.get("delivery") or {},
        )
