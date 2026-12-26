"""CutVelo AI Frame Analyst & Raw Scene Pack Finder.

Layered on top of CutVelo's existing fast montage scanner (never replacing it):
1. `search_scene_packs(query)`: finds clean raw anime/movie scene packs & Twixtor fight clips
   on YouTube so editors pull 1-2 cohesive episodes/scenes instead of random pre-edited clumps.
2. `analyze_frames_for_edit(...)`: extracts up to 36 sharp candidate frames from the user's
   1-2 focused sources (or multi-source mix), renders numbered contact sheets, and uses
   Gemini Vision (with a cohesive temporal-cluster fallback) to actually SEE every frame,
   filter out junk/side-characters/empty backgrounds, sequence a real editor's
   Hook -> Buildup -> Drop -> Action -> Climax arc, and return runner-up alternates for
   1-tap frame swapping before render.
"""

from __future__ import annotations

import base64
import io
import math
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from montage_builder import (
    _ffmpeg,
    _grab_small_rgb,
    _rgb_to_thumb_b64,
    _score_cinematic_frame,
)

_RAW_BOOST_RE = re.compile(
    r"\b(scene\s*pack|scenepack|twixtor|raw\s*clip|raw\s*scene|clips?\s*for\s*edit|no\s*music|"
    r"fight\s*scene|full\s*fight|4k\s*60|4k|2160p|1440p|1080p|60fps|hd\s*clips?|awakening|domain\s*expansion|"
    r"vs\.?|ungraded|clean\s*clips?|blu[\s-]*ray|uhd)\b",
    re.I,
)
_HD_4K_RE = re.compile(r"\b(4k|2160p|uhd)\b", re.I)
_HD_1080_RE = re.compile(r"\b(1080p|1440p|fhd|full\s*hd|60fps|blu[\s-]*ray|\bbd\b|twixtor|remux)\b", re.I)
_LOW_RES_REJECT_RE = re.compile(
    r"\b(240p|360p|380p|420p|480p|low\s*quality|camrip|cam\s*rip|hdcam|tsrip|3gp|potato\s*quality)\b",
    re.I,
)
_EDIT_PENALTY_RE = re.compile(
    r"(#shorts|\bedit\b|\bamv\b|\bmv\b|\breaction\b|\bexplained\b|\breview\b|\bbreakdown\b|"
    r"\btop\s*\d+|\branking\b|\bpodcast\b|\btheory\b|\btrailer\s*reaction\b|\bsub\s*vs\s*dub\b|"
    r"\bfunny\s*moments\b|\bcompilation\b)",
    re.I,
)
_SCOUT_ANGLE_STOP = frozenset({
    "the", "and", "for", "with", "from", "this", "that", "your", "best", "viral", "edit", "edits",
    "anime", "amv", "clip", "clips", "shorts", "tiktok", "reels", "youtube", "scene", "pack",
    "scenepack", "twixtor", "raw", "full", "video", "videos", "fyp", "trending", "hd", "4k",
    "1080p", "60fps", "part", "episode", "movie", "official", "music", "song", "audio",
})


def _parse_duration_sec(text: str) -> int:
    s = str(text or "").strip()
    if not s:
        return 0
    parts = [p for p in re.split(r":", s) if p.isdigit()]
    if not parts:
        return 0
    vals = [int(p) for p in parts]
    if len(vals) == 2:
        return vals[0] * 60 + vals[1]
    if len(vals) == 3:
        return vals[0] * 3600 + vals[1] * 60 + vals[2]
    return vals[0]


def _extract_scout_angles(base_query: str, scout_items: list[dict], max_angles: int = 4) -> list[str]:
    """Extract trending character/arc/moment angles from CutVelo Scout viral clips."""
    base_tokens = set(re.findall(r"[a-z0-9]{2,}", str(base_query or "").lower()))
    freq: dict[str, float] = {}
    for idx, it in enumerate(scout_items or []):
        title = str(it.get("title") or "").lower()
        weight = max(1.0, 2.5 - idx * 0.25)
        if int(it.get("view_count") or 0) >= 100_000:
            weight += 1.5
        toks = re.findall(r"[a-z][a-z0-9]{2,18}", title)
        seen_t: set[str] = set()
        for t in toks:
            if t in _SCOUT_ANGLE_STOP or t in base_tokens or t in seen_t:
                continue
            seen_t.add(t)
            freq[t] = freq.get(t, 0.0) + weight
    ranked = sorted(freq.items(), key=lambda kv: kv[1], reverse=True)
    return [tok for tok, _ in ranked[:max_angles]]


def search_scene_packs_with_scout(query: str, limit: int = 10, include_scout: bool = True) -> dict:
    """CutVelo 2-step Scene Pack Helper:
    1. Run Inspiration Scout first to see what viral clips/angles are winning right now.
    2. Search varied raw scene packs / Twixtor clips matching those viral angles, strictly
       rejecting low-res (<720p) slop and prioritizing 1080p+ / 4K high-bitrate masters.
    """
    q = " ".join(str(query or "").split()).strip()[:72]
    if len(q) < 2:
        return {"items": [], "scout_refs": [], "scout_angles": [], "min_quality": "720p+ HD (1080p+ preferred)"}
    limit = max(3, min(14, int(limit or 10)))

    try:
        from campaign_scout import _search_youtube, scout_viral_references
    except Exception:
        return {"items": [], "scout_refs": [], "scout_angles": [], "min_quality": "720p+ HD (1080p+ preferred)"}

    # Step 1: Scout viral references FIRST so we know which scenes/arcs are trending
    scout_refs: list[dict] = []
    scout_angles: list[str] = []
    if include_scout:
        try:
            scout_q = q if "edit" in q.lower() else f"{q} edit"
            s_res = scout_viral_references(query=scout_q, limit=6)
            for it in (s_res.get("items") or [])[:5]:
                t = str(it.get("title") or "").strip()
                u = str(it.get("url") or "").strip()
                if not t:
                    continue
                scout_refs.append({
                    "title": t[:96],
                    "url": u,
                    "platform": str(it.get("platform") or "tiktok"),
                    "views": str(it.get("views") or ""),
                    "view_count": int(it.get("view_count") or 0),
                    "channel": str(it.get("channel") or "")[:36],
                })
            scout_angles = _extract_scout_angles(q, scout_refs, max_angles=4)
        except Exception:
            scout_refs = []
            scout_angles = []

    # Step 2: Pull varied, strictly HD (1080p+/4K preferred) raw scene packs guided by Scout angles
    low_q = q.lower()
    queries: list[tuple[str, str]] = []
    if "scene pack" in low_q or "twixtor" in low_q or "raw" in low_q:
        queries.append((f"{q} 1080p", ""))
        queries.append((f"{q} 4k hd clips", ""))
    else:
        queries.append((f"{q} scene pack 1080p", ""))
        queries.append((f"{q} twixtor 4k raw clips", ""))
        if scout_angles:
            queries.append((f"{q} {scout_angles[0]} scene pack 1080p", scout_angles[0]))
        if len(scout_angles) >= 2:
            queries.append((f"{q} {scout_angles[1]} raw clips hd", scout_angles[1]))
        else:
            queries.append((f"{q} fight scene 1080p hd", ""))

    seen_urls: set[str] = set()
    scored: list[tuple[float, dict]] = []
    q_tokens = [t for t in re.findall(r"[a-z0-9]{2,}", low_q) if t not in ("the", "and", "for", "edit", "clips")]

    for q_idx, (sub_q, angle_tag) in enumerate(queries):
        try:
            raw_items = _search_youtube(sub_q, shorts=False, sort="relevant", exclude_streamers=True, max_items=12)
        except Exception:
            raw_items = []
        for it in raw_items or []:
            url = str(it.get("url") or "").strip()
            if not url or url in seen_urls or "/shorts/" in url.lower():
                continue
            seen_urls.add(url)
            title = str(it.get("title") or "").strip()
            if not title:
                continue
            # Hard-reject explicitly low-res (<720p) slop
            if _LOW_RES_REJECT_RE.search(title):
                continue

            dur_text = str(it.get("duration") or it.get("duration_text") or "").strip()
            dur_sec = int(it.get("duration_sec") or 0) or _parse_duration_sec(dur_text)

            # Skip ultra-short pre-edited clips (<18s) and multi-hour streams (>35 min)
            if dur_sec and (dur_sec < 18 or dur_sec > 2100):
                continue

            low_t = title.lower()
            score = 10.0 - q_idx * 0.9
            hits = sum(1 for tok in q_tokens if tok in low_t)
            score += hits * 3.5

            # Strong quality boosts for 4K / 1080p / 60fps / Twixtor raw masters
            is_4k = bool(_HD_4K_RE.search(title))
            is_1080 = bool(_HD_1080_RE.search(title))
            if is_4k:
                score += 7.0
                quality_badge = "4K UHD"
            elif is_1080:
                score += 5.0
                quality_badge = "1080p+ HD"
            else:
                quality_badge = "720p+ HD"

            boosts = len(_RAW_BOOST_RE.findall(title))
            score += boosts * 3.5

            # Boost when pack matches a trending Scout viral angle
            matched_angle = angle_tag
            if not matched_angle:
                for ang in scout_angles:
                    if ang in low_t:
                        matched_angle = ang
                        break
            if matched_angle:
                score += 3.5

            # Penalize already-edited AMVs / reactions / essays
            penalties = len(_EDIT_PENALTY_RE.findall(title))
            if "scene pack" not in low_t and "twixtor" not in low_t and "clips for" not in low_t:
                score -= penalties * 4.5

            # Ideal source duration sweet spot: 35s .. 10m
            if 35 <= dur_sec <= 600:
                score += 4.0
            elif 18 <= dur_sec <= 1200:
                score += 1.5

            if "scene pack" in low_t or "scenepack" in low_t:
                badge = "Raw Scene Pack"
            elif "twixtor" in low_t:
                badge = "Twixtor Source"
            elif "fight" in low_t or "vs" in low_t:
                badge = "Fight Scene"
            elif "raw" in low_t or "clips" in low_t:
                badge = "Raw Clips"
            else:
                badge = "HD Source"

            scored.append((
                score,
                {
                    "title": title[:110],
                    "url": url,
                    "channel": str(it.get("channel") or it.get("author") or "YouTube")[:48],
                    "thumbnail": str(it.get("thumbnail") or ""),
                    "duration_text": dur_text or (f"{dur_sec // 60}:{dur_sec % 60:02d}" if dur_sec else ""),
                    "duration_sec": dur_sec,
                    "views": str(it.get("views") or ""),
                    "badge": badge,
                    "quality_badge": quality_badge,
                    "is_max_hd": bool(is_4k or is_1080),
                    "scout_angle": matched_angle,
                },
            ))
        if len(scored) >= limit * 3:
            break

    scored.sort(key=lambda x: x[0], reverse=True)
    return {
        "items": [item for _, item in scored[:limit]],
        "scout_refs": scout_refs,
        "scout_angles": scout_angles,
        "min_quality": "720p+ HD (1080p+ preferred)",
    }


def search_scene_packs(query: str, limit: int = 10) -> list[dict]:
    """Backwards-compatible wrapper returning Scout-guided, strictly HD scene packs."""
    return search_scene_packs_with_scout(query, limit=limit, include_scout=True).get("items") or []


def _rank_sources_for_cohesive_arc(sources: list[dict], focus_prompt: str, max_sources: int = 2) -> list[dict]:
    """In cohesive_arc mode, lock onto the strongest 1-2 HD sources matching the user's focus prompt
    instead of clumping random frames across many unrelated episodes/clips.
    """
    if len(sources) <= max_sources:
        return list(sources)
    tokens = [t for t in re.findall(r"[a-z0-9]{2,}", (focus_prompt or "").lower()) if t not in ("the", "and", "edit", "with", "from")]
    ranked: list[tuple[float, int, dict]] = []
    for idx, src in enumerate(sources):
        name_l = str(src.get("name") or "").lower()
        dur = float(src.get("duration") or 0.0)
        w = int(src.get("width") or 0)
        h = int(src.get("height") or 0)
        min_side = min(w, h) if (w and h) else 0
        sc = 0.0
        if tokens:
            sc += sum(5.0 for tok in tokens if tok in name_l)
        # Prefer crisp 1080p+ HD sources over low-res footage
        if min_side >= 1080:
            sc += 3.5
        elif min_side >= 720:
            sc += 1.5
        elif 0 < min_side < 720:
            sc -= 4.0
        # Prefer substantial single scenes / episodes (30s..30m) over tiny 5s clips when building a cohesive arc
        if 25.0 <= dur <= 1800.0:
            sc += 3.0
        elif dur >= 10.0:
            sc += 1.0
        # Slight preference for the primary (first selected) source if scores tie
        sc += max(0.0, 1.5 - idx * 0.25)
        ranked.append((sc, -idx, src))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [r[2] for r in ranked[:max_sources]]


def _extract_candidate_frames(
    sources: list[dict],
    max_candidates: int = 36,
    shot_dur: float = 0.50,
    exclude_window: tuple[str, str, float, float] | None = None,
    seed_offset: int = 0,
) -> list[dict]:
    """Extract up to `max_candidates` sharp, visually distinct candidate frames across the scoped sources.
    Uses lightweight RGB scoring to reject blackouts/credits/blank frames before sending to Vision.
    """
    if not sources:
        return []
    ff = _ffmpeg()
    n_src = len(sources)
    # Sample ~1.6x candidates before deduping down to max_candidates (kept fast & Render-RAM-safe)
    sample_budget = min(56, max(max_candidates + 10, int(max_candidates * 1.5)))
    per_src = max(8, math.ceil(sample_budget / n_src))

    raw_cands: list[dict] = []
    for s_idx, src in enumerate(sources):
        dur = float(src.get("duration") or 0.0)
        if dur < 1.0:
            continue
        lo = dur * 0.08 if dur > 180 else min(0.35, dur * 0.04)
        hi = dur * 0.91 if dur > 180 else max(lo + 0.5, dur - shot_dur - 0.15)
        span = max(0.5, hi - lo)

        # Optional fast scene-change timestamp hints on medium clips (<= 4 min) so we land right on action peaks!
        scene_peaks: list[float] = []
        if 8.0 <= dur <= 240.0:
            try:
                sc_res = subprocess.run(
                    [
                        ff, "-hide_banner", "-nostdin", "-threads", "1",
                        "-ss", f"{lo:.2f}", "-t", f"{min(span, 200.0):.2f}",
                        "-i", str(src["path"]),
                        "-vf", "fps=4,scale=160:-2,select='gt(scene,0.28)',showinfo",
                        "-f", "null", "-",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                for m in re.finditer(r"pts_time:([0-9.]+)", sc_res.stderr or ""):
                    t_abs = round(lo + float(m.group(1)) + 0.08, 2)
                    if lo <= t_abs <= hi and (not scene_peaks or t_abs - scene_peaks[-1] >= max(0.8, span / (per_src * 1.4))):
                        scene_peaks.append(t_abs)
            except Exception:
                scene_peaks = []

        # Combine scene peaks (up to half budget) + evenly-spaced coverage so we never miss calm aura shots either
        timestamps: list[float] = []
        if scene_peaks:
            step_p = max(1, len(scene_peaks) // max(1, per_src // 2))
            timestamps.extend(scene_peaks[::step_p][: max(1, per_src // 2)])

        jitter = ((seed_offset * 0.31 + s_idx * 0.17) % 1.0) * (span / max(per_src, 1)) * 0.6
        grid_n = max(6, per_src - len(timestamps))
        for k in range(grid_n):
            ts = round(lo + ((k + 0.5) / grid_n) * span + jitter, 2)
            if ts > hi:
                ts = round(max(lo, hi - 0.1), 2)
            if all(abs(ts - existing) >= max(0.5, span / (per_src * 2.2)) for existing in timestamps):
                timestamps.append(ts)

        timestamps.sort()
        for ts in timestamps[:per_src]:
            if exclude_window and dur > 35.0:
                ex_type, ex_id, ex_s, ex_e = exclude_window
                if src["source_type"] == ex_type and src["source_id"] == ex_id:
                    if ex_s - 0.8 <= ts <= ex_e + 0.8:
                        continue
            rgb = _grab_small_rgb(src["path"], ts)
            if rgb is None:
                continue
            score, sig = _score_cinematic_frame(rgb)
            if score < 0:
                continue
            raw_cands.append({
                "src_idx": s_idx,
                "source_type": src["source_type"],
                "source_id": src["source_id"],
                "source_name": src["name"],
                "start": round(ts, 2),
                "score": round(float(score), 3),
                "sig": sig,
                "rgb": rgb,
            })

    if not raw_cands:
        return []

    # Keep visually distinct top candidates, then order chronologically per source so Vision sees real story flow!
    ranked = sorted(raw_cands, key=lambda c: c["score"], reverse=True)
    kept: list[dict] = []
    kept_obj_ids: set[int] = set()
    for relax in (0.12, 0.05, 0.0):
        for c in ranked:
            if len(kept) >= max_candidates:
                break
            if id(c) in kept_obj_ids:
                continue
            if relax > 0 and any(
                k["source_id"] == c["source_id"]
                and abs(k["start"] - c["start"]) < 1.2
                and float(np.sum(np.abs(k["sig"] - c["sig"]))) < relax
                for k in kept
            ):
                continue
            kept.append(c)
            kept_obj_ids.add(id(c))
        if len(kept) >= max_candidates:
            break

    kept.sort(key=lambda c: (c["src_idx"], c["start"]))
    for idx, c in enumerate(kept, start=1):
        c["id"] = idx
        c["thumb"] = _rgb_to_thumb_b64(c["rgb"])
    return kept


def _fmt_mmss(sec: float) -> str:
    s = max(0, int(round(sec)))
    return f"{s // 60}:{s % 60:02d}"


def _build_numbered_contact_sheets(candidates: list[dict], per_sheet: int = 18) -> list[dict]:
    """Stitch numbered candidate thumbnails into 1-2 clean 6x3 JPEG contact sheets for Gemini Vision."""
    sheets: list[dict] = []
    if not candidates:
        return sheets
    tw, th = 220, 146
    cols = 6
    for s_idx in range(0, len(candidates), per_sheet):
        chunk = candidates[s_idx : s_idx + per_sheet]
        rows = max(1, math.ceil(len(chunk) / cols))
        canvas = Image.new("RGB", (cols * tw, rows * th), (12, 12, 16))
        draw = ImageDraw.Draw(canvas)
        for i, c in enumerate(chunk):
            im = Image.fromarray(c["rgb"]).resize((tw, th), Image.Resampling.BILINEAR)
            gx, gy = (i % cols) * tw, (i // cols) * th
            canvas.paste(im, (gx, gy))
            tag = f"#{c['id']:02d} {_fmt_mmss(c['start'])}"
            draw.rectangle([gx + 3, gy + 3, gx + 104, gy + 24], fill=(0, 0, 0))
            draw.text((gx + 7, gy + 7), tag, fill=(170, 255, 80))
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=80)
        first_id = chunk[0]["id"]
        last_id = chunk[-1]["id"]
        src_names = list(dict.fromkeys(c["source_name"][:36] for c in chunk))
        sheets.append({
            "label": f"Candidate frames #{first_id:02d}–#{last_id:02d} from {', '.join(src_names)}:",
            "mime_type": "image/jpeg",
            "b64": base64.b64encode(buf.getvalue()).decode("ascii"),
        })
    return sheets


def _select_local_cohesive_cluster(
    candidates: list[dict],
    target_shots: int,
    scope_mode: str,
) -> tuple[list[dict], list[dict], dict | None, str]:
    """Offline fallback when Gemini Vision is not configured: locks onto the highest-scoring
    continuous temporal window (cohesive 1-2 scene cluster) instead of random scatter.
    """
    if not candidates:
        return [], [], None, "No usable frames detected."

    if scope_mode == "cohesive_arc":
        # Group by source and find the densest high-scoring window (~50% of candidates in the best source)
        by_src: dict[int, list[dict]] = {}
        for c in candidates:
            by_src.setdefault(c["src_idx"], []).append(c)
        best_src_idx = max(by_src.keys(), key=lambda si: sum(x["score"] for x in by_src[si]))
        primary = by_src[best_src_idx]
        if len(primary) >= target_shots:
            # Find highest-scoring contiguous slice of length min(len(primary), target_shots + 6)
            win_len = min(len(primary), max(target_shots, int(target_shots * 1.35)))
            best_i = 0
            best_sum = -1.0
            for i in range(0, len(primary) - win_len + 1):
                s = sum(x["score"] for x in primary[i : i + win_len])
                if s > best_sum:
                    best_sum = s
                    best_i = i
            pool = primary[best_i : best_i + win_len]
            pool_ids = {c["id"] for c in pool}
            rest = [c for c in candidates if c["id"] not in pool_ids]
        else:
            pool = list(candidates)
            rest = []
    else:
        pool = list(candidates)
        rest = []

    top = sorted(pool, key=lambda c: c["score"], reverse=True)[:target_shots]
    top.sort(key=lambda c: (c["src_idx"], c["start"]))

    picked_ids = {c["id"] for c in top}
    alt_pool = [c for c in (pool + rest) if c["id"] not in picked_ids]
    alt_pool.sort(key=lambda c: c["score"], reverse=True)
    alts = alt_pool[:12]

    roles_cycle = ("buildup", "aura", "drop", "action", "action", "aura", "action", "climax")
    selected = []
    for i, c in enumerate(top):
        role = "drop" if i == 0 else ("climax" if i == len(top) - 1 else roles_cycle[i % len(roles_cycle)])
        selected.append({
            **c,
            "role": role,
            "label": "Opening drop" if i == 0 else ("Climax frame" if i == len(top) - 1 else f"Peak frame #{c['id']}"),
        })
    alternates = [
        {**c, "role": "action", "label": f"Alt frame #{c['id']}"}
        for c in alts
    ]
    hook_pick = (
        {
            "id": top[0]["id"],
            "start": top[0]["start"],
            "source_type": top[0]["source_type"],
            "source_id": top[0]["source_id"],
            "source_name": top[0]["source_name"],
            "reason": "Strongest opening scene frame",
            "thumb": top[0]["thumb"],
        }
        if top else None
    )
    summary = (
        f"Locked onto the highest-energy continuous scene cluster ({len(selected)} cohesive frames)."
        if scope_mode == "cohesive_arc"
        else f"Selected {len(selected)} highest-contrast frames across your selected clips."
    )
    return selected, alternates, hook_pick, summary


def _parse_frame_id(val) -> int:
    """Safely parse integer frame IDs even if Gemini formats them as '#04' or 'Frame 4'."""
    if isinstance(val, int):
        return val
    m = re.search(r"\d+", str(val or ""))
    return int(m.group(0)) if m else 0


def analyze_frames_for_edit(
    *,
    vault,
    sources: list[dict],
    target_shots: int = 14,
    beat_sec: float = 0.48,
    focus_prompt: str = "",
    scope_mode: str = "cohesive_arc",
    pacing_mode: str = "rapid_beats",
    exclude_window: tuple[str, str, float, float] | None = None,
    seed_offset: int = 0,
) -> dict:
    """Visually inspect candidate frames via Gemini Vision (with cohesive fallback) and sequence
    an authentic editor-picked shot list + runner-up alternates for 1-tap frame swapping.
    """
    if not sources:
        raise ValueError("Select at least one Studio video or Library clip first.")

    target_shots = max(6, min(28, int(target_shots or 14)))
    shot_dur = round(max(0.35, min(1.30, float(beat_sec or 0.48))), 3)
    eff_scope = "multi_source" if str(scope_mode or "").strip().lower() == "multi_source" else "cohesive_arc"
    focus = " ".join(str(focus_prompt or "").split()).strip()[:140]

    scoped_sources = (
        _rank_sources_for_cohesive_arc(sources, focus, max_sources=2)
        if eff_scope == "cohesive_arc"
        else list(sources[:6])
    )

    candidates = _extract_candidate_frames(
        scoped_sources,
        max_candidates=36,
        shot_dur=shot_dur,
        exclude_window=exclude_window,
        seed_offset=seed_offset,
    )
    if not candidates:
        raise ValueError("Could not extract clear frames from the selected footage.")

    cand_by_id = {c["id"]: c for c in candidates}
    analyst_mode = "local_cluster"
    analyst_model = "Local Cohesive Cluster"
    subject = ""
    summary = ""
    hook_pick: dict | None = None
    selected_entries: list[dict] = []
    alternate_entries: list[dict] = []

    # Try Gemini Vision Frame Analyst when configured
    try:
        import gemini_ai
        g_cfg = gemini_ai.get_config(vault)
        if g_cfg.get("api_key"):
            sheets = _build_numbered_contact_sheets(candidates, per_sheet=18)
            manifest_lines = [
                f"#{c['id']:02d} | src={c['source_name'][:32]} | t={c['start']:.2f}s ({_fmt_mmss(c['start'])})"
                for c in candidates
            ]
            scope_instruction = (
                "COHESIVE 1–2 SCENE ARC MODE (CRITICAL): Pick frames that belong to 1–2 cohesive continuous scenes/fights "
                "with matching character, lighting, and story flow — just like a real top TikTok/AE editor cutting a single "
                "fight or awakening moment. NEVER clump unrelated random scenes together!"
                if eff_scope == "cohesive_arc"
                else "MULTI-SOURCE MIX MODE: Pull the most iconic, highest-aura character & action frames across the provided clips, "
                     "sequenced smoothly by energy and color flow."
            )
            focus_instruction = (
                f"USER CHARACTER / MOMENT FOCUS: \"{focus}\" — strongly prioritize frames clearly showing this character, "
                "their face/eyes, aura, power activation, or fight choreography. Reject unrelated side characters."
                if focus
                else "AUTO-DETECT MAIN SUBJECT: Identify the main hero/villain or strongest focal fight in the frames and lock onto them."
            )
            prompt = (
                "You are CutVelo's elite viral anime/cinema Frame Analyst (trained on top TikTok / After Effects edits).\n"
                "You are visually inspecting numbered candidate frames from raw footage.\n\n"
                f"{scope_instruction}\n"
                f"{focus_instruction}\n\n"
                "FRAME CURATION RULES:\n"
                "1. REJECT junk frames: empty backgrounds, dark/blank frames, blurry pans, random side characters, title cards, end credits, or heavy subtitle text blocks.\n"
                "2. PRIORITIZE viral edit frames: intense eye close-ups, smirks/stares, hand signs / fist clenches, glowing energy/aura shots, peak impact frames, dramatic wide silhouettes.\n"
                f"3. PICK EXACTLY {min(target_shots, len(candidates))} DISTINCT frame IDs ordered like a real edit arc: "
                "buildup -> beat drop slam -> escalating action/aura -> iconic climax payoff.\n"
                "4. ALSO return 8–12 strong runner-up frame IDs in `alternates` so the editor can 1-tap swap any frame.\n"
                "5. Pick 1 `hook_pick` frame ID that makes the strongest Act 1 opening (clear character face/dialogue/aura stare).\n\n"
                "CANDIDATE MANIFEST:\n"
                + "\n".join(manifest_lines)
                + "\n\nReturn STRICT JSON only:\n"
                "{\n"
                '  "subject": "2-4 word detected character or scene name",\n'
                '  "summary": "1 punchy sentence explaining the cohesive arc & why these frames feel like a real edit",\n'
                '  "hook_pick": {"id": 1, "reason": "short 3-6 word reason"},\n'
                '  "selected": [\n'
                '    {"id": 4, "role": "buildup|drop|action|aura|climax", "label": "2-4 word frame label"}\n'
                '  ],\n'
                '  "alternates": [\n'
                '    {"id": 9, "role": "buildup|drop|action|aura|climax", "label": "2-4 word frame label"}\n'
                '  ]\n'
                "}"
            )
            raw = gemini_ai._call_gemini_vision(
                g_cfg["api_key"],
                g_cfg["model"],
                prompt,
                image_parts=sheets,
                timeout=55,
            )
            if isinstance(raw, dict) and isinstance(raw.get("selected"), list):
                valid_roles = {"buildup", "drop", "action", "aura", "climax"}
                used_ids: set[int] = set()
                for item in raw.get("selected") or []:
                    if not isinstance(item, dict):
                        continue
                    cid = _parse_frame_id(item.get("id"))
                    if cid in cand_by_id and cid not in used_ids:
                        used_ids.add(cid)
                        role = str(item.get("role") or "action").strip().lower()
                        if role not in valid_roles:
                            role = "action"
                        lbl = str(item.get("label") or f"Frame #{cid}").strip()[:32]
                        selected_entries.append({**cand_by_id[cid], "role": role, "label": lbl})
                        if len(selected_entries) >= target_shots:
                            break
                for item in raw.get("alternates") or []:
                    if not isinstance(item, dict):
                        continue
                    cid = _parse_frame_id(item.get("id"))
                    if cid in cand_by_id and cid not in used_ids:
                        used_ids.add(cid)
                        role = str(item.get("role") or "action").strip().lower()
                        if role not in valid_roles:
                            role = "action"
                        lbl = str(item.get("label") or f"Alt #{cid}").strip()[:32]
                        alternate_entries.append({**cand_by_id[cid], "role": role, "label": lbl})
                        if len(alternate_entries) >= 12:
                            break
                hp = raw.get("hook_pick")
                if isinstance(hp, dict):
                    hid = _parse_frame_id(hp.get("id"))
                    if hid in cand_by_id:
                        hc = cand_by_id[hid]
                        hook_pick = {
                            "id": hid,
                            "source_type": hc["source_type"],
                            "source_id": hc["source_id"],
                            "source_name": hc["source_name"],
                            "start": hc["start"],
                            "reason": str(hp.get("reason") or "Best Act 1 opening frame").strip()[:64],
                            "thumb": hc["thumb"],
                        }
                if len(selected_entries) >= max(4, min(target_shots, len(candidates)) // 2):
                    analyst_mode = "gemini_vision"
                    analyst_model = f"Gemini Vision · {g_cfg['model']}"
                    subject = str(raw.get("subject") or focus or "Main Scene").strip()[:48]
                    summary = str(raw.get("summary") or "").strip()[:220]
                    # Pad to target_shots from remaining top candidates if Gemini returned slightly fewer
                    if len(selected_entries) < min(target_shots, len(candidates)):
                        rem = sorted([c for c in candidates if c["id"] not in used_ids], key=lambda x: x["score"], reverse=True)
                        for c in rem:
                            if len(selected_entries) >= target_shots:
                                break
                            used_ids.add(c["id"])
                            selected_entries.append({**c, "role": "action", "label": f"Peak frame #{c['id']}"})
                    # Fill runner-up alternates if needed so swap tray always has choices
                    if len(alternate_entries) < 8:
                        rem_alt = sorted([c for c in candidates if c["id"] not in used_ids], key=lambda x: x["score"], reverse=True)
                        for c in rem_alt[: 10 - len(alternate_entries)]:
                            used_ids.add(c["id"])
                            alternate_entries.append({**c, "role": "action", "label": f"Runner-up #{c['id']}"})
    except Exception:
        selected_entries = []

    if not selected_entries:
        selected_entries, alternate_entries, hook_pick, summary = _select_local_cohesive_cluster(
            candidates, target_shots=min(target_shots, len(candidates)), scope_mode=eff_scope
        )
        subject = focus or (scoped_sources[0]["name"][:36] if scoped_sources else "Main Scene")

    # Assign beat-synced shot durations matching pacing_mode
    major_pattern = (3, 2, 2, 1, 2, 2, 1, 1, 2)
    use_major = str(pacing_mode or "").strip().lower() == "major_drops"

    def _serialize_shot(entry: dict, idx: int, is_main: bool) -> dict:
        if is_main:
            if use_major:
                mult = 2 if idx == len(selected_entries) - 1 else major_pattern[idx % len(major_pattern)]
                dur_i = round(max(0.42, min(2.10, shot_dur * mult)), 3)
            else:
                dur_i = round(shot_dur + 0.45, 3) if idx == len(selected_entries) - 1 else shot_dur
        else:
            dur_i = shot_dur
        return {
            "source_type": entry["source_type"],
            "source_id": entry["source_id"],
            "source_name": entry["source_name"],
            "start": entry["start"],
            "duration": dur_i,
            "score": entry["score"],
            "thumb": entry["thumb"],
            "role": entry.get("role", "action"),
            "label": entry.get("label", ""),
        }

    shots_out = [_serialize_shot(e, i, True) for i, e in enumerate(selected_entries)]
    alts_out = [_serialize_shot(e, i, False) for i, e in enumerate(alternate_entries)]

    return {
        "analyst_mode": analyst_mode,
        "analyst_model": analyst_model,
        "scope_mode": eff_scope,
        "subject": subject,
        "summary": summary or f"Curated {len(shots_out)} frames for a cohesive edit arc.",
        "scanned_candidates": len(candidates),
        "scoped_sources": [
            {"source_type": s["source_type"], "source_id": s["source_id"], "name": s["name"]}
            for s in scoped_sources
        ],
        "hook_pick": hook_pick,
        "shots": shots_out,
        "alternates": alts_out,
        "beat_sec": shot_dur,
    }
