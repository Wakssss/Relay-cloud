"""Gemini x Groq Multimodal Co-Director for Prompt-Driven Clip Studio Generation.

Workflow:
1. Stage 1 (Groq Fast Story Hunter): Sweeps the full word-timed transcript in parallel chunks
   to locate candidate sections matching the user's natural-language prompt (or falls back to
   Gemini / visual timeline sampling for sparse-dialogue action/anime/gaming footage).
2. Stage 2 (Gemini Vision Hook & Framing Architect): Visually inspects extracted keyframes from
   the candidate sections alongside the dialogue, verifies what is actually on screen, builds
   video-adapted 3-angle hooks + cold-open strategy (flash payoff splice vs. visual climax tease
   vs. razor-clean cold open), and selects the optimal framing & caption recipe per clip.
"""

from __future__ import annotations

import base64
import io
import math
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from PIL import Image, ImageDraw

import gemini_ai
import groq_ai
from story_moments import (
    apply_selected_hook_angle,
    detect_content_profile,
    normalize_hook_options,
    refine_clip_opening,
    run_chunked_meaning_finder,
    sanitize_on_screen_hook,
    validate_and_rank_ai_moments,
)

VALID_CAPTION_STYLES = frozenset({
    "doom_editorial",
    "cinema_serif",
    "editorial_italic",
    "gothic_aura",
    "highlight_reveal",
    "clean_reveal",
    "bold_pop",
    "mint_focus",
    "comic_punch",
    "cinema",
    "standard",
})

VALID_FRAMING_MODES = frozenset({"auto", "vlog_action", "podcast_hybrid", "fit", "crop"})
VALID_SFX_STYLES = frozenset({"whoosh_snap", "sub_boom", "record_scratch"})
VALID_HOOK_STRATEGIES = frozenset({"flash_payoff_splice", "climax_visual_tease", "clean_cold_open"})


def _ffmpeg_bin() -> str:
    return shutil.which("ffmpeg") or "ffmpeg"


def _fmt_mmss(sec: float) -> str:
    s = max(0, int(round(float(sec or 0.0))))
    return f"{s // 60:02d}:{s % 60:02d}"


def parse_prompt_intent(user_prompt: str, base_profile: dict, campaign: dict | None = None) -> dict:
    """Adapt duration bounds & style hints when the user's prompt mentions length or edit vibe."""
    profile = dict(base_profile)
    text = " ".join(str(user_prompt or "").split()).strip()
    lower = text.casefold()

    camp_min = float((campaign or {}).get("min_seconds") or 0)
    camp_max = float((campaign or {}).get("max_seconds") or 0)

    # Detect explicit seconds requests like "15s", "under 30 seconds", "20-35 sec", "around 45 seconds"
    range_m = re.search(r"\b(\d{1,3})\s*(?:-|to|–)\s*(\d{1,3})\s*(?:s|sec|secs|seconds)\b", lower)
    under_m = re.search(r"\b(?:under|max|below|less than)\s+(\d{1,3})\s*(?:s|sec|secs|seconds)\b", lower)
    exact_m = re.search(r"\b(\d{1,3})\s*(?:s|sec|secs|second|seconds)\b", lower)

    if range_m:
        lo_req = max(6.0, float(range_m.group(1)))
        hi_req = min(120.0, max(lo_req + 4.0, float(range_m.group(2))))
        profile["min_sec"] = max(6.0, lo_req - 3.0)
        profile["sweet_lo"] = lo_req
        profile["sweet_hi"] = hi_req
        profile["max_sec"] = min(125.0, hi_req + 5.0)
    elif under_m:
        cap = max(10.0, min(120.0, float(under_m.group(1))))
        profile["max_sec"] = cap
        profile["sweet_hi"] = max(9.0, cap - 2.0)
        profile["sweet_lo"] = max(7.0, min(profile["sweet_lo"], cap * 0.55))
        profile["min_sec"] = max(6.0, min(profile["min_sec"], profile["sweet_lo"] - 2.0))
    elif exact_m:
        target = max(8.0, min(110.0, float(exact_m.group(1))))
        profile["min_sec"] = max(6.0, target - 7.0)
        profile["sweet_lo"] = max(7.0, target - 4.0)
        profile["sweet_hi"] = min(115.0, target + 5.0)
        profile["max_sec"] = min(120.0, target + 9.0)
    elif any(w in lower for w in ("quick", "fast", "short punchy", "snappy", "bite-sized")):
        profile["min_sec"] = max(7.0, min(profile["min_sec"], 11.0))
        profile["sweet_lo"] = 13.0
        profile["sweet_hi"] = 26.0
        profile["max_sec"] = min(profile["max_sec"], 34.0)
    elif any(w in lower for w in ("deep story", "full story", "long story", "detailed", "full arc")):
        profile["min_sec"] = max(profile["min_sec"], 24.0)
        profile["sweet_lo"] = max(profile["sweet_lo"], 32.0)
        profile["sweet_hi"] = max(profile["sweet_hi"], 54.0)
        profile["max_sec"] = max(profile["max_sec"], 65.0)

    if camp_min > 0:
        profile["min_sec"] = max(profile["min_sec"], camp_min)
        profile["sweet_lo"] = max(profile["sweet_lo"], camp_min)
    if camp_max > 0:
        profile["max_sec"] = min(profile["max_sec"], camp_max)
        profile["sweet_hi"] = min(profile["sweet_hi"], camp_max)
        profile["sweet_lo"] = min(profile["sweet_lo"], max(5.0, camp_max - 4.0))
        profile["min_sec"] = min(profile["min_sec"], profile["sweet_lo"])

    wants_mini_edit = any(
        k in lower
        for k in ("beat drop", "beat-drop", "mini edit", "mini-edit", "velocity", "hype edit", "music drop", "transition edit")
    )
    wants_flash_hook = any(
        k in lower for k in ("flash hook", "teaser hook", "cold open flash", "payoff flash", "climax hook")
    )
    wants_clean_open = any(
        k in lower for k in ("no flash", "clean cold open", "clean open", "straight into", "no splice")
    )
    wants_keywords = any(
        k in lower for k in ("keyword caption", "keywords only", "minimal caption", "few keyword", "high contrast")
    )

    return {
        "profile": profile,
        "wants_mini_edit": wants_mini_edit,
        "wants_flash_hook": wants_flash_hook,
        "wants_clean_open": wants_clean_open,
        "wants_keywords": wants_keywords,
    }


def _extract_single_frame_rgb(video_path: str | Path, timestamp: float, tmp_dir: Path, idx: int) -> Image.Image | None:
    """Fast input-seek single low-res frame extraction (~50 KB RAM, 512 MB Render safe)."""
    out_jpg = tmp_dir / f"f_{idx:03d}.jpg"
    cmd = [
        _ffmpeg_bin(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(timestamp)):.2f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=240:-2",
        "-q:v",
        "5",
        "-y",
        str(out_jpg),
    ]
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        subprocess.run(
            cmd,
            check=False,
            timeout=12,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        if out_jpg.is_file() and out_jpg.stat().st_size > 200:
            with Image.open(out_jpg) as im:
                return im.convert("RGB")
    except Exception:
        return None
    return None


def _build_candidate_contact_sheets(
    video_path: str | Path,
    frame_specs: list[dict],
    per_sheet: int = 12,
    max_frames: int = 24,
) -> list[dict]:
    """Extract & stitch numbered keyframes into 1-2 compact JPEG contact sheets for Gemini Vision."""
    if not video_path or not Path(video_path).is_file() or not frame_specs:
        return []
    extracted: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="cv_codir_") as tmp:
        tmp_dir = Path(tmp)
        for idx, spec in enumerate(frame_specs[:max_frames], start=1):
            im = _extract_single_frame_rgb(video_path, spec["time"], tmp_dir, idx)
            if im is not None:
                extracted.append({**spec, "frame_no": idx, "image": im})

    if not extracted:
        return []

    tw, th = 240, 144
    cols = 4
    sheets: list[dict] = []
    for s_idx in range(0, len(extracted), per_sheet):
        batch = extracted[s_idx : s_idx + per_sheet]
        rows = max(1, math.ceil(len(batch) / cols))
        canvas = Image.new("RGB", (cols * tw, rows * th), (11, 15, 13))
        draw = ImageDraw.Draw(canvas)
        for i, item in enumerate(batch):
            resized = item["image"].resize((tw, th), Image.Resampling.BILINEAR)
            gx, gy = (i % cols) * tw, (i // cols) * th
            canvas.paste(resized, (gx, gy))
            tag = item.get("tag") or f"F{item['frame_no']:02d} {_fmt_mmss(item['time'])}"
            draw.rectangle([gx + 3, gy + 3, gx + min(tw - 6, len(tag) * 7 + 12), gy + 22], fill=(0, 0, 0))
            draw.text((gx + 7, gy + 6), tag[:28], fill=(182, 232, 107))
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=78)
        sheets.append({
            "label": f"Video keyframes ({batch[0].get('tag', '')} .. {batch[-1].get('tag', '')}):",
            "mime_type": "image/jpeg",
            "b64": base64.b64encode(buf.getvalue()).decode("ascii"),
        })
    return sheets


def _excerpt_for_window(cues: list[dict], start: float, end: float, max_chars: int = 520) -> str:
    parts = [
        " ".join(str(c.get("text") or "").split()).strip()
        for c in (cues or [])
        if float(c.get("end") or 0.0) > start and float(c.get("start") or 0.0) < end
    ]
    joined = " ".join(p for p in parts if p)
    return (joined[: max_chars - 3] + "...") if len(joined) > max_chars else joined


def _build_visual_timeline_candidates(
    duration: float,
    profile: dict,
    audio_energy: dict | None = None,
    excluded: list[dict] | None = None,
    target_windows: int = 10,
) -> list[dict]:
    """Generate candidate time windows for sparse-speech / action / anime / music videos."""
    if duration <= 3.0:
        return []
    target_len = min(
        max(8.0, float(profile.get("sweet_lo") or 15.0)),
        max(6.0, duration),
    )
    if duration <= target_len + 3.0:
        return [{
            "cand_id": 1,
            "start": 0.0,
            "end": round(duration, 2),
            "hook": "HIGHLIGHT CLIP",
            "reason": "Full short-form source window",
        }]

    # Prefer audio energy peaks when available, supplemented with even timeline coverage
    centers: list[float] = []
    levels = (audio_energy or {}).get("levels") if isinstance(audio_energy, dict) else None
    step_sec = float((audio_energy or {}).get("step") or 1.0) if isinstance(audio_energy, dict) else 1.0
    if isinstance(levels, list) and len(levels) >= 6:
        scored_idx = sorted(range(len(levels)), key=lambda idx: float(levels[idx] or 0.0), reverse=True)
        for idx in scored_idx:
            t_c = idx * step_sec
            if t_c < 1.5 or t_c > duration - 2.0:
                continue
            if all(abs(t_c - prev) >= max(6.0, target_len * 0.55) for prev in centers):
                centers.append(t_c)
            if len(centers) >= target_windows // 2 + 1:
                break

    slots = max(3, target_windows)
    for idx in range(slots):
        if len(centers) >= target_windows:
            break
        t_c = ((idx + 0.5) / slots) * duration
        if all(abs(t_c - prev) >= max(5.0, target_len * 0.45) for prev in centers):
            centers.append(t_c)

    centers.sort()
    windows: list[dict] = []
    for c_t in centers:
        s = max(0.0, round(c_t - target_len * 0.35, 2))
        e = min(round(duration, 2), round(s + target_len, 2))
        if e - s < 4.5:
            s = max(0.0, round(e - target_len, 2))
        win_len = e - s
        if any(
            max(0.0, min(e, float(r["end"])) - max(s, float(r["start"])))
            / max(1e-6, min(win_len, float(r["end"]) - float(r["start"]))) >= 0.35
            for r in (excluded or [])
            if "start" in r and "end" in r
        ):
            continue
        windows.append({
            "cand_id": len(windows) + 1,
            "start": s,
            "end": e,
            "hook": f"SCENE {len(windows) + 1}",
            "reason": f"Visual/audio candidate window {_fmt_mmss(s)}-{_fmt_mmss(e)}",
        })
    return windows[:12]


def _default_recipe_for_video(
    *,
    video_info: dict | None,
    profile: dict,
    intent: dict,
    has_speech: bool,
    campaign: dict | None,
) -> dict:
    w = int((video_info or {}).get("width") or 1920)
    h = int((video_info or {}).get("height") or 1080)
    is_landscape = w > h * 1.12
    ctype = profile.get("content_type") or "short_punchy"

    prompt_l = str(intent.get("raw_prompt") or "").lower()
    wants_vlog = any(
        kw in prompt_l
        for kw in ("vlog", "irl", "day in", "lifestyle", "action", "workout", "gym", "travel", "challenge", "prank", "cooking", "full body")
    )
    if campaign and campaign.get("layout") == "fit":
        framing = "fit"
    elif wants_vlog and is_landscape:
        framing = "vlog_action"
    elif ctype == "podcast_interview" and is_landscape:
        framing = "podcast_hybrid"
    else:
        framing = "auto"

    if intent.get("wants_keywords") or not has_speech:
        cap_density = "keywords"
    else:
        cap_density = "full"

    if ctype == "podcast_interview":
        cap_style = "clean_reveal"
    elif ctype == "story_commentary":
        cap_style = "doom_editorial"
    else:
        cap_style = "bold_pop" if cap_density == "keywords" else "highlight_reveal"

    return {
        "framing_mode": framing,
        "caption_style": cap_style,
        "caption_density": cap_density,
        "mini_edit_enabled": bool(intent.get("wants_mini_edit")),
        "mini_edit_style": "beat_drop",
    }


def _apply_hook_strategy_to_moment(
    moment: dict,
    *,
    hook_strategy: str,
    sfx_style: str,
    intent: dict,
    has_speech: bool,
) -> None:
    """Configure cold_open & selected hook angle cleanly according to video type + user prompt."""
    sfx = sfx_style if sfx_style in VALID_SFX_STYLES else "whoosh_snap"
    clip_len = float(moment["end"]) - float(moment["start"])
    teaser_text = sanitize_on_screen_hook(
        moment.get("on_screen_hook") or moment.get("hook") or "",
        max_words=6,
    )

    if intent.get("wants_clean_open") or clip_len < 9.0:
        moment["cold_open"] = {"enabled": False}
        moment["hook_strategy"] = "clean_cold_open"
        return

    strategy = hook_strategy if hook_strategy in VALID_HOOK_STRATEGIES else ""
    if intent.get("wants_flash_hook") and strategy == "clean_cold_open":
        strategy = "flash_payoff_splice" if has_speech else "climax_visual_tease"

    existing_co = moment.get("cold_open") if isinstance(moment.get("cold_open"), dict) else {}
    sp = moment.get("splice_recommendation") if isinstance(moment.get("splice_recommendation"), dict) else {}

    if strategy == "clean_cold_open":
        moment["cold_open"] = {"enabled": False}
        moment["hook_strategy"] = "clean_cold_open"
        return

    if (
        strategy == "flash_payoff_splice"
        and sp.get("strategy") == "flash_payoff_splice"
        and isinstance(sp.get("clip_rel_start"), (int, float))
        and isinstance(sp.get("clip_rel_end"), (int, float))
    ):
        moment["cold_open"] = {
            "enabled": True,
            "cold_open_start": round(float(sp["clip_rel_start"]), 2),
            "cold_open_end": round(float(sp["clip_rel_end"]), 2),
            "teaser_text": teaser_text,
            "sfx_style": sfx,
        }
        moment["hook_strategy"] = "flash_payoff_splice"
        return

    if existing_co.get("enabled") and existing_co.get("cold_open_start") is not None:
        existing_co["sfx_style"] = sfx
        if teaser_text:
            existing_co["teaser_text"] = teaser_text
        moment["cold_open"] = existing_co
        moment["hook_strategy"] = strategy or "flash_payoff_splice"
        return

    if strategy in ("climax_visual_tease", "flash_payoff_splice") or (not has_speech and clip_len >= 9.5):
        # Auto climax window detected by cold_open.auto_detect_climax_window during render_pair
        moment["cold_open"] = {
            "enabled": True,
            "teaser_text": teaser_text,
            "sfx_style": "sub_boom" if not has_speech and sfx == "whoosh_snap" else sfx,
        }
        moment["hook_strategy"] = "climax_visual_tease" if not has_speech else (strategy or "flash_payoff_splice")
        return

    # Default: respect whatever normalize_hook_options recommended
    if isinstance(existing_co, dict) and existing_co.get("enabled"):
        moment["hook_strategy"] = "flash_payoff_splice"
    else:
        moment["cold_open"] = {"enabled": False}
        moment["hook_strategy"] = "clean_cold_open"


_PROMPT_SCOUT_FILLER = frozenset({
    "clip", "clips", "make", "create", "find", "get", "give", "show", "want", "need",
    "please", "from", "with", "about", "into", "onto", "that", "this", "these", "those",
    "their", "they", "them", "there", "where", "when", "what", "which", "while", "then",
    "than", "just", "only", "really", "very", "some", "more", "most", "best", "good",
    "great", "cool", "nice", "video", "videos", "short", "shorts", "moment", "moments",
    "section", "sections", "part", "parts", "scene", "scenes", "hook", "hooks", "build",
    "using", "under", "over", "around", "seconds", "second", "secs", "mins", "minute",
    "minutes", "few", "one", "two", "three", "four", "five", "for", "the", "and", "his",
    "her", "him", "you", "your", "our", "out", "off", "are", "was", "were", "has", "have",
    "me", "my", "of", "at", "to", "in", "on", "by", "as", "is", "be", "do", "it", "we", "he", "up", "so", "or",
})

_JUNK_FILENAME_RE = re.compile(
    r"^(?:img|vid|mov|dsc|pxl|dcim|rpreplay|screen[-_\s]*recording|screenshot|source|video|clip|download|upload|untitled|export)[-_\s0-9a-z]*$",
    re.I,
)


def _build_prompt_scout_query(user_prompt: str, filename: str = "", campaign: dict | None = None) -> str:
    """Turn a user prompt like 'clip reactions from mrbeast' into a clean Scout search query ('mrbeast reactions')
    so Inspiration Scout researches any creator, person, meme, game, or keyword CutVelo doesn't understand yet."""
    raw = " ".join(str(user_prompt or "").split()).strip()
    tokens = re.findall(r"[A-Za-z0-9']+", raw)
    keep: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        clean_tok = tok.strip("'")
        low = clean_tok.lower()
        if len(low) < 2 or low in _PROMPT_SCOUT_FILLER or low.isdigit():
            continue
        if low in seen:
            continue
        seen.add(low)
        keep.append(clean_tok)
        if len(keep) >= 6:
            break

    # Put named entities following "from"/"of"/"by"/"featuring" first (e.g. "clip reactions from mrbeast" -> "mrbeast reactions")
    from_m = re.search(
        r"\b(?:from|of|by|with|featuring|feat\.?)\s+([A-Za-z0-9][A-Za-z0-9'\-]{1,28}(?:\s+[A-Za-z0-9][A-Za-z0-9'\-]{1,24})?)",
        raw,
        re.I,
    )
    if from_m:
        ent_tokens = [
            t.strip("'")
            for t in from_m.group(1).split()
            if t.strip("'").lower() not in _PROMPT_SCOUT_FILLER and len(t.strip("'")) >= 2
        ]
        if ent_tokens:
            ent_low = {t.lower() for t in ent_tokens}
            rest = [t for t in keep if t.lower() not in ent_low]
            keep = (ent_tokens + rest)[:6]

    prompt_q = " ".join(keep).strip()
    if len(keep) >= 2:
        return prompt_q

    extra = ""
    if isinstance(campaign, dict) and campaign.get("title"):
        extra = str(campaign.get("title") or "").strip()
    elif filename:
        stem = re.sub(r"\.[a-z0-9]{2,5}$", "", str(filename), flags=re.I).strip()
        if stem and not _JUNK_FILENAME_RE.match(stem):
            extra = re.sub(r"[_\-]+", " ", stem).strip()
    return f"{extra} {prompt_q}".strip()[:90]


def _is_low_ram_scan() -> bool:
    if os.name == "nt":
        return False
    if str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes"):
        return False
    return bool(os.environ.get("RENDER"))


def _prompt_needs_visual_subject_check(user_prompt: str, cues: list[dict]) -> tuple[bool, list[str]]:
    """Detect when the user asks for a specific person/creator/reaction or keywords absent from the transcript
    (e.g. 'mostly only include mrbeast in the clip' or 'reactions from mrbeast')."""
    raw = str(user_prompt or "").strip()
    low = raw.lower()
    visual_cue = bool(
        re.search(
            r"\b(?:"
            r"reaction|reactions|react|reacting|reacted|face|faces|laugh|laughing|shocked|crying|expression|"
            r"doing|action|mostly|only|include|featuring|starring|solo|spotlight|appearance|cameo|"
            r"on\s+screen|in\s+frame|focus\s+on|show(?:ing)?\s+[a-z0-9]+|"
            r"from\s+[a-z0-9]+|of\s+[a-z0-9]+|with\s+[a-z0-9]+"
            r")\b",
            low,
        )
    )
    transcript_blob = " ".join(str(c.get("text") or "") for c in (cues or [])[:400]).lower()
    tokens = [
        t.strip("'").lower()
        for t in re.findall(r"[A-Za-z0-9']{3,}", raw)
        if t.strip("'").lower() not in _PROMPT_SCOUT_FILLER and not t.isdigit()
    ]
    missing = [t for t in dict.fromkeys(tokens) if t not in transcript_blob]
    return (visual_cue or bool(missing)), missing[:6]


def _prompt_wants_strict_person_focus(user_prompt: str) -> bool:
    """Return True when the user explicitly asks to keep a specific person/subject on screen for most/all of the clip."""
    low = str(user_prompt or "").lower()
    return bool(
        re.search(
            r"\b(?:mostly|only|just|solo|include|focus\s+on|spotlight|featuring|starring|on\s+screen|in\s+frame|show(?:ing)?\s+only)\b",
            low,
        )
    )


def _snap_window_to_cues(start: float, end: float, cues: list[dict], duration: float, min_sec: float, max_sec: float) -> tuple[float, float]:
    """Gently align a visually matched window to clean transcript sentence boundaries without losing the subject."""
    s, e = max(0.0, float(start)), min(float(duration), float(end))
    if not cues:
        return round(s, 2), round(e, 2)
    sorted_c = sorted(cues, key=lambda c: float(c.get("start") or 0.0))
    # Snap start to nearest cue start within [-3.5s, +2.0s]
    best_s = s
    best_s_dist = 99.0
    for c in sorted_c:
        cs = float(c.get("start") or 0.0)
        if s - 3.5 <= cs <= s + 2.0:
            d = abs(cs - s)
            if d < best_s_dist and (e - cs) <= max_sec and (e - cs) >= min_sec * 0.7:
                best_s = cs
                best_s_dist = d
    # Snap end to nearest cue end within [-2.0s, +4.0s]
    best_e = e
    best_e_dist = 99.0
    for c in sorted_c:
        ce = float(c.get("end") or 0.0)
        if e - 2.0 <= ce <= e + 4.0:
            d = abs(ce - e)
            if d < best_e_dist and (ce - best_s) <= max_sec and (ce - best_s) >= min_sec * 0.7:
                best_e = ce
                best_e_dist = d
    return round(max(0.0, best_s), 2), round(min(float(duration), best_e), 2)


def _build_windows_from_person_scan(
    *,
    matched_frames: list[dict],
    step_sec: float,
    duration: float,
    profile: dict,
    cues: list[dict],
    audio_energy: dict | None = None,
    excluded: list[dict] | None = None,
    max_windows: int = 6,
) -> list[dict]:
    """Group consecutive Person Finder matched frames into ranked, sentence-snapped candidate clip windows."""
    if not matched_frames or duration <= 3.0:
        return []
    ordered = sorted(matched_frames, key=lambda m: float(m["time"]))
    min_sec = max(6.0, float(profile.get("min_sec") or 12.0))
    max_sec = max(min_sec + 4.0, float(profile.get("max_sec") or 55.0))
    target_len = min(
        max(min_sec, float(profile.get("sweet_lo") or 18.0)),
        max(6.0, duration),
    )

    # Group consecutive frames where subject remains on screen
    runs: list[list[dict]] = []
    for item in ordered:
        if not runs:
            runs.append([item])
            continue
        prev = runs[-1][-1]
        run_start = float(runs[-1][0]["time"])
        gap = float(item["time"]) - float(prev["time"])
        if gap <= max(step_sec * 1.45, 8.0) and (float(item["time"]) - run_start) <= max_sec * 0.85:
            runs[-1].append(item)
        else:
            runs.append([item])

    prom_weights = {"solo": 3.0, "main": 2.4, "group": 1.4, "brief": 0.8}
    energy_peaks = list((audio_energy or {}).get("peaks") or [])

    scored: list[dict] = []
    for run in runs:
        r_s = float(run[0]["time"])
        r_e = float(run[-1]["time"])
        r_span = r_e - r_s
        pad = max(3.0, (target_len - r_span) * 0.5) if r_span < target_len else min(4.0, step_sec * 0.4)
        w_s = max(0.0, r_s - pad)
        w_e = min(duration, r_e + pad)
        if w_e - w_s < min_sec and duration >= min_sec:
            short = min_sec - (w_e - w_s)
            w_s = max(0.0, w_s - short * 0.5)
            w_e = min(duration, w_s + min_sec)
        if w_e - w_s > max_sec:
            mid = (r_s + r_e) * 0.5
            w_s = max(0.0, mid - max_sec * 0.5)
            w_e = min(duration, w_s + max_sec)

        w_s, w_e = _snap_window_to_cues(w_s, w_e, cues, duration, min_sec, max_sec)
        if w_e - w_s < 4.0:
            continue

        # Skip excluded windows
        if any(
            max(0.0, min(w_e, float(ex.get("end") or 0)) - max(w_s, float(ex.get("start") or 0)))
            / max(1e-6, min(w_e - w_s, max(0.1, float(ex.get("end") or 0) - float(ex.get("start") or 0)))) >= 0.35
            for ex in (excluded or [])
        ):
            continue

        prom_score = sum(prom_weights.get(str(m.get("prominence") or "main").lower(), 1.8) for m in run)
        # Prefer multi-frame runs where the subject stays on screen continuously
        continuity_bonus = 2.5 * max(0, len(run) - 1)
        energy_bonus = 0.0
        for pk in energy_peaks:
            pt = float(pk.get("time") if isinstance(pk, dict) else 0.0)
            if w_s <= pt <= w_e:
                energy_bonus += 0.6

        notes = [str(m.get("note") or "").strip() for m in run if str(m.get("note") or "").strip()]
        best_prom = max(
            (str(m.get("prominence") or "main").lower() for m in run),
            key=lambda p: prom_weights.get(p, 1.5),
            default="main",
        )
        scored.append({
            "start": w_s,
            "end": w_e,
            "hook": "",
            "on_screen_hook": "",
            "spoken_hook": "",
            "_person_scan": True,
            "person_verified": True,
            "person_prominence": best_prom,
            "matched_frame_count": len(run),
            "matched_times": [round(float(m["time"]), 1) for m in run],
            "visual_match_note": " | ".join(notes[:2]) or "Subject visually verified on screen",
            "reason": f"Person Finder verified subject on screen ({len(run)} frame(s), {best_prom})",
            "prompt_match_reason": f"Visually verified on screen ({best_prom}): {' / '.join(notes[:2])}"[:220],
            "_scan_score": round(prom_score + continuity_bonus + energy_bonus, 3),
        })

    scored.sort(key=lambda x: float(x.get("_scan_score") or 0.0), reverse=True)
    # Deduplicate overlapping windows
    chosen: list[dict] = []
    for item in scored:
        if len(chosen) >= max_windows:
            break
        ilen = item["end"] - item["start"]
        if any(
            max(0.0, min(item["end"], c["end"]) - max(item["start"], c["start"]))
            / max(1e-6, min(ilen, c["end"] - c["start"])) >= 0.30
            for c in chosen
        ):
            continue
        chosen.append(item)
    return chosen


def _scan_full_timeline_for_subject(
    *,
    gem_cfg: dict,
    video_path: str | Path,
    duration: float,
    clean_prompt: str,
    scout_research_block: str,
    profile: dict,
    cues: list[dict],
    audio_energy: dict | None = None,
    excluded: list[dict] | None = None,
    max_windows: int = 6,
    scout_visual_sheet: dict | None = None,
    progress_cb=None,
) -> dict:
    """Full-Timeline Person & Visual Subject Finder:
    Extracts 16-24 evenly spaced frames across the ENTIRE video into 1-2 compact contact sheets
    and uses Gemini Vision (grounded by real Scout reference thumbnails REF1..REF4 when available)
    to locate every timestamp where the requested person/subject is on screen."""
    empty = {"windows": [], "scanned_frames": 0, "matched_frames": 0, "subject_name": ""}
    if not video_path or not Path(video_path).is_file() or duration < 10.0 or not gem_cfg.get("api_key"):
        return empty

    low_ram = _is_low_ram_scan()
    max_scan = 18 if low_ram else 36
    min_scan = 8 if low_ram else 12
    total_budget = min(max_scan, max(min_scan, int(duration // (7.0 if low_ram else 4.0))))

    # Hybrid Peak-Anchored Sampling:
    # ~75% uniform timeline coverage + up to ~25% top audio/reaction peaks sitting in gaps between uniform ticks,
    # so even on 40-60 min videos a quick 3-second laugh/reaction/twist between uniform intervals gets caught!
    raw_peaks = list((audio_energy or {}).get("peaks") or []) if isinstance(audio_energy, dict) else []
    peak_budget = min(4 if low_ram else 9, max(0, total_budget // 4)) if (raw_peaks and duration >= 30.0) else 0
    uniform_n = max(min_scan, total_budget - peak_budget)

    pad = min(2.0, duration * 0.03)
    usable = max(1.0, duration - 2.0 * pad)
    step = usable / max(1, uniform_n - 1) if uniform_n > 1 else usable

    chosen_times: list[float] = [
        round(min(duration - 0.4, max(0.2, pad + i * step)), 2)
        for i in range(uniform_n)
    ]

    if peak_budget > 0:
        min_gap = max(2.5, step * 0.30)
        sorted_peaks = sorted(
            (
                (float(p.get("energy") or p.get("score") or p.get("level") or 1.0), float(p.get("time") or 0.0))
                for p in raw_peaks
                if isinstance(p, dict) and p.get("time") is not None
            ),
            key=lambda x: x[0],
            reverse=True,
        )
        added_peaks = 0
        for _, pt in sorted_peaks:
            if added_peaks >= peak_budget:
                break
            if pt < pad or pt > duration - pad:
                continue
            if all(abs(pt - ct) >= min_gap for ct in chosen_times):
                chosen_times.append(round(pt, 2))
                added_peaks += 1

    chosen_times = sorted(dict.fromkeys(chosen_times))[:max_scan]
    n_frames = len(chosen_times)

    scan_specs: list[dict] = []
    frame_map: dict[str, dict] = {}
    for i, t in enumerate(chosen_times):
        fid = f"S{i + 1}"
        spec = {"time": t, "tag": f"{fid} {_fmt_mmss(t)}", "frame_id": fid}
        scan_specs.append(spec)
        frame_map[fid] = spec

    if callable(progress_cb):
        progress_cb(46, f"Person Finder scanning full video ({n_frames} frames) for subject...")

    sheets = _build_candidate_contact_sheets(
        video_path,
        scan_specs,
        per_sheet=12,
        max_frames=max_scan,
    )
    if not sheets:
        return empty

    vision_images = ([scout_visual_sheet] + sheets) if (isinstance(scout_visual_sheet, dict) and scout_visual_sheet.get("b64")) else sheets
    visual_ref_note = (
        f"VISUAL REFERENCE GROUNDING: The FIRST image attached (`SCOUT VISUAL REFERENCE SHEET`: REF1..REF{scout_visual_sheet.get('ref_count', 4)}) "
        f"contains REAL retrieved thumbnails for '{scout_visual_sheet.get('query', '')}'. "
        "Use those REF thumbnails to visually recognize the exact person/creator/character's face, look, and style when scanning S1..S" + str(n_frames) + "!\n"
        if (isinstance(scout_visual_sheet, dict) and scout_visual_sheet.get("b64"))
        else ""
    )

    strict_focus = _prompt_wants_strict_person_focus(clean_prompt)
    scan_prompt = (
        "You are CutVelo's Full-Timeline Visual Subject & Person Finder.\n"
        f"USER PROMPT: \"{clean_prompt}\"\n"
        f"VIDEO LENGTH: {duration:.1f}s ({n_frames} evenly-spaced frames S1..S{n_frames} across the ENTIRE video).\n"
        f"{visual_ref_note}"
        f"{(scout_research_block + chr(10)) if scout_research_block else ''}\n"
        "TASK:\n"
        "Inspect EVERY numbered frame (S1..S" + str(n_frames) + ") in the user's video contact sheet(s) above (do NOT return REF tags, only S1..S" + str(n_frames) + ").\n"
        "Find EVERY frame where the specific person, creator, character, reaction, or visual subject requested by the user is CLEARLY VISIBLE on screen.\n"
        + (
            "The user specifically wants the clip to MOSTLY/ONLY include this person/subject — tag `solo` when they are alone or dominant in frame, "
            "`main` when they are the clear focal subject, `group` when sharing the frame with others, and skip frames where they are absent or tiny in the background.\n"
            if strict_focus
            else "Tag `solo` if alone in frame, `main` if clearly visible & focal, `group` if with others, `brief` if partially visible.\n"
        )
        + "Do NOT guess frames where the subject is NOT actually visible.\n\n"
        "Return STRICT JSON only:\n"
        "{\n"
        '  "subject_name": "Name of requested person/subject",\n'
        '  "matches": [\n'
        '    {"frame": "S3", "prominence": "solo", "note": "Short 5-10 word description of what they are doing"}\n'
        "  ]\n"
        "}"
    )

    try:
        res = gemini_ai._call_gemini_vision(
            gem_cfg["api_key"],
            gem_cfg["model"],
            scan_prompt,
            image_parts=vision_images,
            timeout=50,
        )
    except Exception:
        return {"windows": [], "scanned_frames": len(scan_specs), "matched_frames": 0, "subject_name": ""}

    if not isinstance(res, dict):
        return {"windows": [], "scanned_frames": len(scan_specs), "matched_frames": 0, "subject_name": ""}

    raw_matches = res.get("matches") if isinstance(res.get("matches"), list) else []
    subject_name = str(res.get("subject_name") or "").strip()[:60]
    matched_frames: list[dict] = []
    seen_fids: set[str] = set()
    for m in raw_matches:
        if not isinstance(m, dict):
            continue
        raw_fid = str(m.get("frame") or m.get("frame_id") or m.get("tag") or "").strip().upper()
        fid_match = re.search(r"\bS(\d+)\b", raw_fid)
        if not fid_match:
            continue
        fid = f"S{int(fid_match.group(1))}"
        if fid in seen_fids or fid not in frame_map:
            continue
        seen_fids.add(fid)
        prom = str(m.get("prominence") or "main").strip().lower()
        if prom not in ("solo", "main", "group", "brief"):
            prom = "main"
        matched_frames.append({
            "frame_id": fid,
            "time": frame_map[fid]["time"],
            "prominence": prom,
            "note": " ".join(str(m.get("note") or "").split()).strip()[:110],
        })

    windows = _build_windows_from_person_scan(
        matched_frames=matched_frames,
        step_sec=step,
        duration=duration,
        profile=profile,
        cues=cues,
        audio_energy=audio_energy,
        excluded=excluded,
        max_windows=max_windows,
    )
    return {
        "windows": windows,
        "scanned_frames": len(scan_specs),
        "matched_frames": len(matched_frames),
        "subject_name": subject_name,
    }


def _build_scout_research_block(scout_refs: dict | None, scout_query: str) -> str:
    """Build a compact grounded Scout research block with real matching viral outliers & extracted style rules."""
    if not isinstance(scout_refs, dict):
        return ""
    raw_items = list(scout_refs.get("items") or [])
    # Never pollute Gemini/Groq with off-topic trending Shorts that matched zero query keywords
    has_hit_field = any("term_hits" in it for it in raw_items if isinstance(it, dict))
    items = [it for it in raw_items if isinstance(it, dict) and (not has_hit_field or int(it.get("term_hits") or 0) > 0)]
    if not items:
        return ""
    playbook = scout_refs.get("playbook") if isinstance(scout_refs.get("playbook"), dict) else {}
    patterns = list(scout_refs.get("patterns") or [])
    lines = [f"INSPIRATION SCOUT GROUNDED REFERENCES FOR \"{scout_query or scout_refs.get('query', '')}\":"]
    for it in items[:6]:
        title = str(it.get("title") or "").strip()
        chan = str(it.get("channel") or "").strip()
        views = str(it.get("views") or "").strip()
        dur_s = f"{int(round(float(it['duration_sec'])))}s" if it.get("duration_sec") else ""
        if not title:
            continue
        meta = " | ".join(p for p in (chan, views, dur_s) if p)
        lines.append(f"  - {title}" + (f" ({meta})" if meta else ""))
    angles = list(playbook.get("dominant_angles") or [])
    if angles:
        lines.append(f"  Extracted Winning Angles: {', '.join(str(a) for a in angles[:4])}")
    db = playbook.get("duration_band") if isinstance(playbook.get("duration_band"), dict) else None
    if db and db.get("median_sec"):
        lines.append(f"  Extracted Niche Pacing: ~{int(round(db['median_sec']))}s median (range {int(round(db.get('p25_sec') or 15))}-{int(round(db.get('p75_sec') or 40))}s)")
    if patterns:
        pat_txt = "; ".join(str(p.get("label") or "").strip() for p in patterns[:3] if isinstance(p, dict) and p.get("label"))
        if pat_txt:
            lines.append(f"  Extracted Format Rules: {pat_txt}")
    summary = str(playbook.get("summary") or "").strip()
    if summary:
        lines.append(f"  Playbook: {summary}")
    return "\n".join(lines)


def run_prompt_co_director(
    *,
    vault,
    video_path: str | Path,
    cues: list[dict],
    duration: float,
    video_info: dict | None,
    user_prompt: str,
    clip_count: int = 3,
    campaign: dict | None = None,
    excluded: list[dict] | None = None,
    filename: str = "",
    scout_refs: dict | None = None,
    audio_energy: dict | None = None,
    data_dir: str | Path | None = None,
    progress_cb=None,
) -> dict:
    """Co-direct prompt-matched clips using visually-grounded Inspiration Scout + Groq (full-transcript story hunter) +
    Gemini Vision (full-timeline Person Finder + visual frame verifier + video-adaptive hook & render recipe architect)."""
    clean_prompt = " ".join(str(user_prompt or "").split()).strip()[:500]
    if not clean_prompt:
        raise ValueError("Describe the type of clip you want first.")
    clip_count = max(1, min(4, int(clip_count or 3)))

    ai_st = groq_ai.get_ai_settings(vault) if vault else {}
    groq_cfg = groq_ai.get_groq_config(vault) if vault else {"api_key": "", "model": ""}
    gem_cfg = gemini_ai.get_config(vault) if vault else {"api_key": "", "model": ""}
    has_groq = bool(groq_cfg.get("api_key"))
    has_gemini = bool(gem_cfg.get("api_key"))
    if not has_groq and not has_gemini:
        raise ValueError("Configure Groq or Gemini API keys in Settings first.")

    prompt_scout_q = _build_prompt_scout_query(clean_prompt, filename=filename, campaign=campaign)
    if scout_refs is None:
        if callable(progress_cb) and prompt_scout_q:
            progress_cb(41, f"Scout retrieving viral reference clips for '{prompt_scout_q}'...")
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(query=prompt_scout_q, campaign=None, filename="", limit=10)
            if not (scout_refs or {}).get("items") and campaign:
                scout_refs = scout_viral_references(campaign=campaign, filename=filename, limit=10)
        except Exception:
            scout_refs = {"query": prompt_scout_q, "items": [], "playbook": {}, "prompt_block": ""}

    scout_research_block = _build_scout_research_block(scout_refs, prompt_scout_q)
    scout_visual_sheet = None
    if has_gemini and isinstance(scout_refs, dict) and scout_refs.get("items"):
        try:
            from campaign_scout import build_scout_visual_reference_sheet
            scout_cache_dir = str(Path(data_dir) / "scout_cache") if data_dir else None
            scout_visual_sheet = build_scout_visual_reference_sheet(
                scout_refs,
                query=prompt_scout_q,
                max_refs=4,
                cache_dir=scout_cache_dir,
            )
        except Exception:
            scout_visual_sheet = None
    needs_visual_boost, missing_prompt_terms = _prompt_needs_visual_subject_check(clean_prompt, cues or [])

    base_profile = detect_content_profile(
        cues or [],
        duration,
        campaign=campaign,
        filename=filename,
        scout_refs=scout_refs,
    )
    intent = parse_prompt_intent(clean_prompt, base_profile, campaign=campaign)
    profile = intent["profile"]
    has_speech = len(cues or []) >= 3
    baseline = groq_ai.VIRAL_BASELINE_PROMPT if ai_st.get("viral_baseline", True) else ""

    candidates: list[dict] = []
    stage1_provider = ""
    models_used: list[str] = []
    candidate_pool_size = min(8, max(clip_count + 3, clip_count * 2))

    # =========================================================================
    # STAGE 1: GROQ FAST FULL-TRANSCRIPT STORY HUNTER (with Gemini fallback)
    # =========================================================================
    if has_speech:
        if has_groq:
            if callable(progress_cb):
                progress_cb(44, f"Groq ({groq_cfg['model']}) scanning transcript for your prompt...")
            try:
                candidates = run_chunked_meaning_finder(
                    call_llm_fn=lambda p: groq_ai._call_groq_json(groq_cfg["api_key"], groq_cfg["model"], p, timeout=55),
                    cues=cues,
                    duration=duration,
                    campaign=campaign,
                    excluded=excluded,
                    filename=filename,
                    scout_refs=scout_refs,
                    audio_energy=audio_energy,
                    baseline_prompt=baseline,
                    provider_label=f"Groq ({groq_cfg['model']})",
                    editing_approach="co_director_prompt",
                    max_chunk_chars=12500,
                    max_chunks=6,
                    max_results=candidate_pool_size,
                    user_prompt=clean_prompt,
                    profile_override=profile,
                )
                if candidates:
                    stage1_provider = f"Groq ({groq_cfg['model']})"
                    models_used.append(stage1_provider)
            except Exception:
                candidates = []

        # Broaden search or fall back to Gemini transcript sweep if strict pass yielded 0
        if not candidates and has_gemini:
            if callable(progress_cb):
                progress_cb(48, f"Gemini ({gem_cfg['model']}) scanning full transcript for your prompt...")
            try:
                candidates = run_chunked_meaning_finder(
                    call_llm_fn=lambda p: gemini_ai._call_gemini(gem_cfg["api_key"], gem_cfg["model"], p, timeout=65),
                    cues=cues,
                    duration=duration,
                    campaign=campaign,
                    excluded=excluded,
                    filename=filename,
                    scout_refs=scout_refs,
                    audio_energy=audio_energy,
                    provider_label=f"Gemini ({gem_cfg['model']})",
                    editing_approach="co_director_prompt",
                    max_chunk_chars=26000,
                    max_chunks=4,
                    max_results=candidate_pool_size,
                    user_prompt=clean_prompt,
                    profile_override=profile,
                )
                if candidates:
                    stage1_provider = f"Gemini ({gem_cfg['model']})"
                    if stage1_provider not in models_used:
                        models_used.append(stage1_provider)
            except Exception:
                candidates = []

        # Closest-angle semantic fallback if the user asked for a vibe rather than a literal topic
        if not candidates and (has_groq or has_gemini):
            soft_prompt = f"Closest high-impact moments matching the vibe or theme of: {clean_prompt}"
            runner_fn = (
                (lambda p: groq_ai._call_groq_json(groq_cfg["api_key"], groq_cfg["model"], p, timeout=55))
                if has_groq
                else (lambda p: gemini_ai._call_gemini(gem_cfg["api_key"], gem_cfg["model"], p, timeout=65))
            )
            lbl = f"Groq ({groq_cfg['model']})" if has_groq else f"Gemini ({gem_cfg['model']})"
            candidates = run_chunked_meaning_finder(
                call_llm_fn=runner_fn,
                cues=cues,
                duration=duration,
                campaign=campaign,
                excluded=excluded,
                filename=filename,
                scout_refs=scout_refs,
                audio_energy=audio_energy,
                baseline_prompt=baseline if has_groq else "",
                provider_label=lbl,
                editing_approach="co_director_prompt",
                max_chunk_chars=13500 if has_groq else 26000,
                max_chunks=5,
                max_results=candidate_pool_size,
                user_prompt=soft_prompt,
                profile_override=profile,
            )
            if candidates and lbl not in models_used:
                models_used.append(lbl)

    # =========================================================================
    # STAGE 1.5: FULL-TIMELINE PERSON & VISUAL SUBJECT FINDER (Gemini Vision)
    # When the user asks for a specific person/character/reaction or "mostly/only include X",
    # scan 16-24 evenly-spaced frames across the ENTIRE video first so we find EVERY timestamp
    # that subject is actually on screen (even when they aren't mentioned in the transcript).
    # =========================================================================
    strict_person_focus = _prompt_wants_strict_person_focus(clean_prompt)
    person_scan = {"windows": [], "scanned_frames": 0, "matched_frames": 0, "subject_name": ""}
    if needs_visual_boost and has_gemini and video_path and Path(video_path).is_file() and duration >= 10.0:
        person_scan = _scan_full_timeline_for_subject(
            gem_cfg=gem_cfg,
            video_path=video_path,
            duration=duration,
            clean_prompt=clean_prompt,
            scout_research_block=scout_research_block,
            profile=profile,
            cues=cues or [],
            audio_energy=audio_energy,
            excluded=excluded,
            max_windows=max(6, clip_count * 2),
            scout_visual_sheet=scout_visual_sheet,
            progress_cb=progress_cb,
        )
        scan_wins = list(person_scan.get("windows") or [])
        if scan_wins:
            pf_label = f"Person Finder ({person_scan['matched_frames']}/{person_scan['scanned_frames']} frames)"
            if pf_label not in models_used:
                models_used.append(pf_label)
            # Boost any Groq dialogue candidates that overlap a visually verified subject window
            verified_groq: list[dict] = []
            unverified_groq: list[dict] = []
            for gc in candidates:
                gs, ge = float(gc["start"]), float(gc["end"])
                glen = max(1e-6, ge - gs)
                best_sw = None
                best_ov = 0.0
                for sw in scan_wins:
                    ov = max(0.0, min(ge, sw["end"]) - max(gs, sw["start"])) / max(1e-6, min(glen, sw["end"] - sw["start"]))
                    if ov > best_ov:
                        best_ov = ov
                        best_sw = sw
                if best_sw and best_ov >= 0.20:
                    gc_copy = dict(gc)
                    gc_copy["person_verified"] = True
                    gc_copy["person_prominence"] = best_sw.get("person_prominence") or "main"
                    gc_copy["visual_match_note"] = best_sw.get("visual_match_note") or ""
                    gc_copy["matched_times"] = best_sw.get("matched_times") or []
                    verified_groq.append(gc_copy)
                else:
                    unverified_groq.append(gc)

            # Build prioritized pool: visually verified subject windows + overlapping Groq hits FIRST!
            merged_pool: list[dict] = []
            for item in (scan_wins + verified_groq if strict_person_focus else verified_groq + scan_wins):
                ilen = max(1e-6, float(item["end"]) - float(item["start"]))
                if any(
                    max(0.0, min(float(item["end"]), float(ex["end"])) - max(float(item["start"]), float(ex["start"])))
                    / max(1e-6, min(ilen, float(ex["end"]) - float(ex["start"]))) >= 0.35
                    for ex in merged_pool
                ):
                    continue
                merged_pool.append(item)
                if len(merged_pool) >= 8:
                    break
            # Pad remaining slots (up to 8) with unverified Groq candidates as backup context
            for gc in unverified_groq:
                if len(merged_pool) >= 8:
                    break
                ilen = max(1e-6, float(gc["end"]) - float(gc["start"]))
                if any(
                    max(0.0, min(float(gc["end"]), float(ex["end"])) - max(float(gc["start"]), float(ex["start"])))
                    / max(1e-6, min(ilen, float(ex["end"]) - float(ex["start"]))) >= 0.35
                    for ex in merged_pool
                ):
                    continue
                merged_pool.append(gc)
            candidates = merged_pool[:8]

    # Visual-only / sparse-speech timeline windows (e.g., anime raw, gaming action, B-roll)
    visual_only_windows: list[dict] = []
    if not candidates:
        visual_only_windows = _build_visual_timeline_candidates(
            duration=duration,
            profile=profile,
            audio_energy=audio_energy,
            excluded=excluded,
            target_windows=max(8, clip_count * 3),
        )
        if not visual_only_windows:
            raise ValueError("Could not find valid clip sections in this video. Check video length or try a broader prompt.")
    elif needs_visual_boost and not person_scan.get("windows") and has_gemini and duration >= 18.0 and len(candidates) < 8:
        extra_wins = _build_visual_timeline_candidates(
            duration=duration,
            profile=profile,
            audio_energy=audio_energy,
            excluded=list(excluded or []) + list(candidates),
            target_windows=min(3, 8 - len(candidates)),
        )
        for ew in extra_wins:
            candidates.append({
                "start": ew["start"],
                "end": ew["end"],
                "hook": "",
                "on_screen_hook": "",
                "spoken_hook": "",
                "_visual_boost": True,
                "reason": "Visual/audio peak window added for Gemini Vision subject & reaction check",
                "prompt_match_reason": "Visual check for requested person/reaction in frames",
            })

    # =========================================================================
    # STAGE 2: GEMINI VISION CO-DIRECTOR (Visual Verification + Adaptive Hooks)
    # =========================================================================
    default_recipe = _default_recipe_for_video(
        video_info=video_info,
        profile=profile,
        intent=intent,
        has_speech=has_speech,
        campaign=campaign,
    )
    video_archetype = profile.get("content_type") or "short_punchy"
    director_summary = ""
    final_moments: list[dict] = []

    if has_gemini:
        if callable(progress_cb):
            progress_cb(58, f"Gemini Vision ({gem_cfg['model']}) inspecting frames & building hooks...")

        frame_specs: list[dict] = []
        manifest_blocks: list[str] = []

        if candidates:
            low_ram_s2 = _is_low_ram_scan()
            s2_max_frames = 20 if low_ram_s2 else 36
            for idx, cand in enumerate(candidates[:8], start=1):
                cs, ce = float(cand["start"]), float(cand["end"])
                cdur = max(2.0, ce - cs)
                rem = s2_max_frames - len(frame_specs)
                if not low_ram_s2 and idx <= 6 and rem >= 5:
                    # 5-frame dense micro-zoom (10%, 30%, 50%, 70%, 90%) catches 3s middle reactions, twists & cutaways!
                    pts = [
                        (f"C{idx}A", min(ce - 0.25, cs + min(1.0, cdur * 0.10)), "open"),
                        (f"C{idx}_2", min(ce - 0.25, cs + cdur * 0.30), "30%"),
                        (f"C{idx}M", min(ce - 0.25, cs + cdur * 0.50), "mid"),
                        (f"C{idx}_4", min(ce - 0.25, cs + cdur * 0.70), "70%"),
                        (f"C{idx}B", min(ce - 0.25, cs + cdur * 0.90), "close"),
                    ]
                elif rem >= 3:
                    # 3-frame open/mid/close (even on Render 512MB so middle reactions aren't blind!)
                    pts = [
                        (f"C{idx}A", min(ce - 0.25, cs + min(1.0, cdur * 0.15)), "open"),
                        (f"C{idx}M", min(ce - 0.25, cs + cdur * 0.50), "mid"),
                        (f"C{idx}B", min(ce - 0.25, cs + cdur * 0.85), "close"),
                    ]
                elif rem >= 2:
                    pts = [
                        (f"C{idx}A", min(ce - 0.25, cs + min(1.0, cdur * 0.15)), "open"),
                        (f"C{idx}B", min(ce - 0.25, cs + cdur * 0.70), "payoff"),
                    ]
                else:
                    pts = []

                for tag_id, t_pt, _ in pts:
                    frame_specs.append({"time": round(t_pt, 2), "tag": f"{tag_id} {_fmt_mmss(t_pt)}"})
                frame_lbl = ", ".join(f"{tag_id} ({lbl} {_fmt_mmss(t_pt)})" for tag_id, t_pt, lbl in pts) if pts else "dialogue only"
                excerpt = _excerpt_for_window(cues, cs, ce, max_chars=420)
                pf_tag = (
                    f"  [PERSON FINDER VERIFIED ({cand.get('person_prominence') or 'main'}): {cand.get('visual_match_note') or 'Subject visible on screen'}]\n"
                    if cand.get("person_verified")
                    else ""
                )
                manifest_blocks.append(
                    f"CANDIDATE C{idx}: [{cs:.1f}s - {ce:.1f}s] ({cdur:.1f}s, {_fmt_mmss(cs)}-{_fmt_mmss(ce)}) | "
                    f"Frames: {frame_lbl}\n"
                    f"{pf_tag}"
                    f"  Groq Hook: {cand.get('on_screen_hook') or cand.get('hook')}\n"
                    f"  Spoken Hook: {cand.get('spoken_hook') or ''}\n"
                    f"  Match Note: {cand.get('prompt_match_reason') or cand.get('reason') or ''}\n"
                    f"  Dialogue: \"{excerpt}\""
                )
        else:
            s2_max_frames = 20 if _is_low_ram_scan() else 36
            for win in visual_only_windows[:10]:
                cid = win["cand_id"]
                ws, we = float(win["start"]), float(win["end"])
                wdur = max(2.0, we - ws)
                t1, t2 = ws + wdur * 0.25, ws + wdur * 0.72
                frame_specs.append({"time": round(t1, 2), "tag": f"C{cid}A {_fmt_mmss(t1)}"})
                frame_specs.append({"time": round(t2, 2), "tag": f"C{cid}B {_fmt_mmss(t2)}"})
                manifest_blocks.append(
                    f"VISUAL WINDOW C{cid}: [{ws:.1f}s - {we:.1f}s] ({wdur:.1f}s, {_fmt_mmss(ws)}-{_fmt_mmss(we)}) | Frames: C{cid}A (early), C{cid}B (payoff)"
                )

        sheets = _build_candidate_contact_sheets(video_path, frame_specs, per_sheet=12, max_frames=s2_max_frames)
        has_scout_vref = bool(sheets) and isinstance(scout_visual_sheet, dict) and bool(scout_visual_sheet.get("b64"))
        stage2_images = ([scout_visual_sheet] + sheets) if has_scout_vref else sheets
        scout_vref_note = (
            f"SCOUT VISUAL REFERENCE GROUNDING: The FIRST image attached (`SCOUT VISUAL REFERENCE SHEET`: REF1..REF{scout_visual_sheet.get('ref_count', 4)}) "
            f"shows REAL retrieved viral clip thumbnails for '{scout_visual_sheet.get('query', '')}'. "
            "Use those REF frames to visually verify who/what the user asked for AND to match the visual framing/hook energy of top outliers (never pick REF frames as timestamps — only pick from CANDIDATES C1..C8).\n"
            if has_scout_vref
            else ""
        )
        w = int((video_info or {}).get("width") or 1920)
        h = int((video_info or {}).get("height") or 1080)
        camp_note = ""
        if campaign:
            camp_note = (
                f"Campaign: {campaign.get('title', '')} | Layout: {campaign.get('layout', 'auto')} | "
                f"Rules: {'; '.join(str(r) for r in (campaign.get('rules') or [])[:8])[:600]}\n"
            )
        missing_note = (
            f"KEYWORDS NOT LITERALLY IN TRANSCRIPT (VERIFY VISUALLY IN FRAMES + VIA SCOUT): {', '.join(missing_prompt_terms)}\n"
            if missing_prompt_terms
            else ""
        )
        person_scan_note = (
            f"FULL-TIMELINE PERSON FINDER SCAN: Scanned {person_scan['scanned_frames']} frames across the whole video and visually matched "
            f"{person_scan['matched_frames']} frame(s) featuring '{person_scan.get('subject_name') or clean_prompt[:40]}'. "
            "Candidates tagged [PERSON FINDER VERIFIED] are confirmed to show that subject on screen!\n"
            if person_scan.get("matched_frames")
            else ""
        )
        strict_focus_rule = (
            "   - STRICT SUBJECT DOMINANCE RULE: The user explicitly asked to MOSTLY/ONLY include this person/subject in the clip. "
            "Strongly prefer candidates where they are visible across open (A), mid (M), AND close (B) frames (especially `solo`/`main`). "
            "Tighten `start` and `end` timestamps to trim out parts where other people take over, and NEVER pick a clip where the requested person is absent!\n"
            if strict_person_focus
            else ""
        )

        gem_prompt = (
            "You are CutVelo's Gemini Multimodal Co-Director collaborating with Groq & visually-grounded Inspiration Scout.\n"
            "Inspiration Scout retrieved real viral reference clips & thumbnails for the user's keywords, Groq scanned the audio/timeline, "
            "and we extracted real keyframes from the video.\n\n"
            f"USER CLIP PROMPT (PRIMARY GOAL): \"{clean_prompt}\"\n"
            f"VIDEO SPECS: {w}x{h}, total={duration:.1f}s, has_dialogue={has_speech}, detected_profile={profile['content_type']} "
            f"(target {profile['min_sec']:.0f}-{profile['max_sec']:.0f}s, sweet spot {profile['sweet_lo']:.0f}-{profile['sweet_hi']:.0f}s).\n"
            f"{camp_note}"
            f"{missing_note}"
            f"{scout_vref_note}"
            f"{person_scan_note}"
            f"{(scout_research_block + chr(10)) if scout_research_block else ''}\n"
            "YOUR CO-DIRECTOR TASKS:\n"
            f"1. Visually inspect the keyframes + dialogue and pick the TOP {clip_count} DISTINCT non-overlapping clips that best match the user's prompt.\n"
            "   - MANDATORY VISUAL SUBJECT & REACTION CHECK: If the user asks for a specific person, creator, character, or their reactions "
            "(e.g. 'mostly only include MrBeast', 'reactions from MrBeast', 'Kai Cenat laughing', etc.), use the Scout visual reference thumbnails (REF1..REF4) + Person Finder tags + your visual recognition of the frames "
            "to VERIFY that the requested person/subject is actually on screen and reacting/performing what the user asked for. "
            "Strongly prefer candidates where the requested person & reaction are clearly visible over unrelated speakers or random clips!\n"
            f"{strict_focus_rule}"
            "2. Identify `video_archetype` from the frames: `vlog_action` (vlogs/IRL/moving people/challenges/reactions), `podcast_multi_speaker` (2+ speakers / interview), `talking_head_solo` (1 speaker), "
            "`streamer_gameplay` (facecam + game), `anime_cinema_action` (anime/film/action), or `burned_captions_wide` (existing edge text/graphics on video that must not be cropped off).\n"
            "3. BUILD A VIDEO-ADAPTED HOOK FOR EACH CLIP:\n"
            "   - Choose `hook_strategy` depending on the video & clip:\n"
            "     * `flash_payoff_splice`: Pulls a 1.5-2.3s high-tension payoff line from later in the clip to 0.0s with transition SFX before resuming the story (best when setup builds into an explosive line/reaction).\n"
            "     * `climax_visual_tease`: Flashes peak visual/action climax at 0.0s with `sub_boom` + bold hook text (best for action, gaming, anime, or visual reactions).\n"
            "     * `clean_cold_open`: Starts straight at `start` with zero flash splice (best when the very first sentence/frame is already an instant 10/10 cold open).\n"
            "   - Provide all 3 `hook_options` (`contrast_underdog`, `curiosity_gap`, `contrarian_identity`) tailored to the user's prompt & video:\n"
            "     * `on_screen_hook`: MAX 6 words, ALL CAPS ASCII, punchy, zero generic AI filler ('WAIT FOR IT', 'WATCH THIS', 'INSANE MOMENT', 'STOP SCROLLING' are BANNED).\n"
            "     * `spoken_hook`: Under 12 words in the speaker's authentic cadence (or punchy voice/narrator hook line if visual-only).\n"
            "     * `splice_start` / `splice_end`: absolute video timestamps (1.5-2.3s window >= 3s after `start`) when `flash_payoff_splice` fits, else `null`.\n"
            "4. Choose the optimal `render_recipe` per clip based on what you SEE in the frames:\n"
            "   - `framing_mode`: `vlog_action` (vlogs, IRL, lifestyle, challenges, workouts, or ANY clip where people are moving/doing physical action so full bodies, faces & action stay visible without getting cut off), `podcast_hybrid` (seated 2+ speaker podcast/interview), `fit` (wide anime/cinema/sports OR burned-in edge text that cropping would cut off), or `auto`.\n"
            "   - `caption_style`: `clean_reveal` (podcasts/interviews), `doom_editorial` or `cinema_serif` (deep story/cinema), `bold_pop` or `highlight_reveal` (high-energy/funny/gaming).\n"
            "   - `caption_density`: `keywords` (fast edits/action/high-contrast) or `full` (story/podcast dialogue).\n\n"
            "CANDIDATES:\n"
            + "\n\n".join(manifest_blocks)
            + "\n\nReturn STRICT JSON only:\n"
            "{\n"
            '  "video_archetype": "podcast_multi_speaker",\n'
            '  "director_summary": "1 punchy sentence explaining how Groq + Gemini matched the prompt and tailored the hooks to this video",\n'
            '  "picks": [\n'
            "    {\n"
            '      "candidate_id": "C1",\n'
            '      "start": 124.5,\n'
            '      "end": 168.0,\n'
            '      "prompt_match_score": 96,\n'
            '      "prompt_match_reason": "Exact section requested by user",\n'
            '      "visual_note": "What is visible on screen and why this framing/hook fits",\n'
            '      "hook_strategy": "flash_payoff_splice",\n'
            '      "cold_open_sfx": "whoosh_snap",\n'
            '      "recommended_hook_angle": "curiosity_gap",\n'
            '      "render_recipe": {"framing_mode": "podcast_hybrid", "caption_style": "clean_reveal", "caption_density": "full"},\n'
            '      "hook_options": [\n'
            '        {"angle": "contrast_underdog", "spoken_hook": "...", "on_screen_hook": "MAX SIX WORDS CAPS", "splice_start": null, "splice_end": null, "splice_note": "..."},\n'
            '        {"angle": "curiosity_gap", "spoken_hook": "...", "on_screen_hook": "MAX SIX WORDS CAPS", "splice_start": 141.2, "splice_end": 143.2, "splice_note": "..."},\n'
            '        {"angle": "contrarian_identity", "spoken_hook": "...", "on_screen_hook": "MAX SIX WORDS CAPS", "splice_start": 141.2, "splice_end": 143.2, "splice_note": "..."}\n'
            "      ]\n"
            "    }\n"
            "  ]\n"
            "}"
        )

        try:
            gem_res = gemini_ai._call_gemini_vision(
                gem_cfg["api_key"],
                gem_cfg["model"],
                gem_prompt,
                image_parts=stage2_images if stage2_images else None,
                timeout=65,
            )
            gem_label = f"Gemini Vision ({gem_cfg['model']})" if sheets else f"Gemini ({gem_cfg['model']})"
            if gem_label not in models_used:
                models_used.append(gem_label)

            if isinstance(gem_res, dict):
                video_archetype = str(gem_res.get("video_archetype") or video_archetype).strip()[:50]
                director_summary = " ".join(str(gem_res.get("director_summary") or "").split()).strip()[:320]
                raw_picks = (
                    gem_res.get("picks")
                    if isinstance(gem_res.get("picks"), list)
                    else (gem_res.get("clips") if isinstance(gem_res.get("clips"), list) else [])
                )

                cand_lookup = {f"C{i}": c for i, c in enumerate(candidates[:8], start=1)}
                win_lookup = {f"C{w['cand_id']}": w for w in visual_only_windows[:10]}

                merged_raw: list[dict] = []
                for pk in raw_picks:
                    if not isinstance(pk, dict):
                        continue
                    cid = str(pk.get("candidate_id") or "").strip().upper()
                    if not cid and isinstance(pk.get("candidate_index"), int):
                        cid = f"C{int(pk['candidate_index']) + 1}"
                    base_c = cand_lookup.get(cid) or win_lookup.get(cid) or {}
                    s_val = pk.get("start", base_c.get("start"))
                    e_val = pk.get("end", base_c.get("end"))
                    if s_val is None or e_val is None:
                        continue

                    raw_rec = pk.get("render_recipe") if isinstance(pk.get("render_recipe"), dict) else {}
                    f_mode = str(raw_rec.get("framing_mode") or pk.get("framing_mode") or default_recipe["framing_mode"]).strip().lower()
                    if f_mode not in VALID_FRAMING_MODES:
                        f_mode = default_recipe["framing_mode"]
                    if video_archetype == "burned_captions_wide" or (campaign and campaign.get("layout") == "fit"):
                        f_mode = "fit"
                    elif video_archetype == "podcast_multi_speaker" and f_mode == "auto":
                        f_mode = "podcast_hybrid"
                    elif any(k in video_archetype.lower() for k in ("vlog", "irl", "action", "challenge", "lifestyle")) and f_mode == "auto":
                        f_mode = "vlog_action"

                    c_style = str(raw_rec.get("caption_style") or pk.get("caption_style") or default_recipe["caption_style"]).strip().lower()
                    if c_style not in VALID_CAPTION_STYLES:
                        c_style = default_recipe["caption_style"]
                    c_dens = str(raw_rec.get("caption_density") or pk.get("caption_density") or default_recipe["caption_density"]).strip().lower()
                    if c_dens not in ("full", "keywords"):
                        c_dens = default_recipe["caption_density"]
                    if intent.get("wants_keywords"):
                        c_dens = "keywords"

                    recipe = {
                        "framing_mode": f_mode,
                        "caption_style": c_style,
                        "caption_density": c_dens,
                        "mini_edit_enabled": bool(intent.get("wants_mini_edit") or raw_rec.get("mini_edit_enabled")),
                        "mini_edit_style": str(raw_rec.get("mini_edit_style") or "beat_drop"),
                    }

                    merged_raw.append({
                        "start": s_val,
                        "end": e_val,
                        "idea_type": base_c.get("idea_type") or video_archetype,
                        "story_arc": base_c.get("story_arc") or "",
                        "meaning_score": base_c.get("meaning_score") or pk.get("prompt_match_score") or 90,
                        "prompt_match_score": pk.get("prompt_match_score") or base_c.get("prompt_match_score") or 92,
                        "prompt_match_reason": pk.get("prompt_match_reason") or base_c.get("prompt_match_reason") or "",
                        "visual_note": pk.get("visual_note") or "",
                        "hook_strategy": pk.get("hook_strategy") or "",
                        "cold_open_sfx": pk.get("cold_open_sfx") or "whoosh_snap",
                        "recommended_hook_angle": pk.get("recommended_hook_angle") or base_c.get("selected_hook_angle") or "",
                        "hook_options": pk.get("hook_options") or base_c.get("hook_options"),
                        "on_screen_hook": pk.get("on_screen_hook") or base_c.get("on_screen_hook") or base_c.get("hook") or "",
                        "reason": pk.get("prompt_match_reason") or base_c.get("reason") or "Gemini x Groq Co-Director pick",
                        "render_recipe": recipe,
                    })

                if merged_raw:
                    co_label = "Gemini × Groq Co-Director" if (has_groq and has_gemini) else gem_label
                    final_moments = validate_and_rank_ai_moments(
                        merged_raw,
                        cues or [],
                        duration,
                        profile,
                        provider_label=co_label,
                        editing_approach="co_director_prompt",
                        excluded=excluded,
                        scout_refs=scout_refs,
                        audio_energy=audio_energy,
                        max_results=clip_count,
                        user_prompt=clean_prompt,
                    )
                    # Apply video-adaptive cold_open strategy to each validated moment
                    for m_idx, m in enumerate(final_moments):
                        src_pk = merged_raw[min(m_idx, len(merged_raw) - 1)]
                        # Match closest merged_raw entry by start timestamp
                        best_pk = min(
                            merged_raw,
                            key=lambda x: abs(float(x.get("start") or 0.0) - float(m["start"])),
                        )
                        _apply_hook_strategy_to_moment(
                            m,
                            hook_strategy=str(best_pk.get("hook_strategy") or src_pk.get("hook_strategy") or ""),
                            sfx_style=str(best_pk.get("cold_open_sfx") or "whoosh_snap"),
                            intent=intent,
                            has_speech=has_speech,
                        )
        except Exception:
            # Graceful fallback to Stage 1 Groq candidates if Gemini Vision times out or hits quota
            final_moments = []

    # Fallback / Top-up from Stage 1 candidates if Gemini skipped or returned fewer than requested
    if len(final_moments) < clip_count and candidates:
        for cand in candidates:
            if len(final_moments) >= clip_count:
                break
            if cand.get("_visual_boost"):
                continue
            c_len = float(cand["end"]) - float(cand["start"])
            if any(
                max(0.0, min(float(cand["end"]), float(ex["end"])) - max(float(cand["start"]), float(ex["start"])))
                / max(1e-6, min(c_len, float(ex["end"]) - float(ex["start"]))) >= 0.25
                for ex in final_moments
            ):
                continue
            cand_copy = dict(cand)
            is_person_scan_cand = bool(cand_copy.pop("_person_scan", False))
            cand_copy.pop("_visual_boost", None)
            cand_copy.pop("_scan_score", None)
            cand_copy.setdefault("id", uuid.uuid4().hex)
            if is_person_scan_cand and not cand_copy.get("on_screen_hook"):
                subj_lbl = str(person_scan.get("subject_name") or "").strip()
                pf_fb = sanitize_on_screen_hook(f"{subj_lbl} MOMENT" if subj_lbl else "KEY MOMENT", max_words=4) or "KEY MOMENT"
                hb_pf = normalize_hook_options(
                    None,
                    cues or [],
                    float(cand_copy["start"]),
                    float(cand_copy["end"]),
                    fallback_hook=pf_fb,
                    idea_type="person_highlight",
                )
                cand_copy["hook"] = hb_pf["on_screen_hook"]
                cand_copy["on_screen_hook"] = hb_pf["on_screen_hook"]
                cand_copy["spoken_hook"] = hb_pf["spoken_hook"]
                cand_copy["hook_banner_text"] = hb_pf["on_screen_hook"]
                cand_copy["selected_hook_angle"] = hb_pf["selected_hook_angle"]
                cand_copy["hook_options"] = hb_pf["hook_options"]
                cand_copy["splice_recommendation"] = hb_pf["splice_recommendation"]
                cand_copy.setdefault("title", hb_pf["on_screen_hook"])
                cand_copy.setdefault("score", 88)
                cand_copy.setdefault("meaning_score", 88)
                cand_copy.setdefault("crop_x", 50)
            cand_copy.setdefault("render_recipe", dict(default_recipe))
            _apply_hook_strategy_to_moment(
                cand_copy,
                hook_strategy=str(cand_copy.get("hook_strategy") or ""),
                sfx_style="whoosh_snap",
                intent=intent,
                has_speech=has_speech,
            )
            final_moments.append(cand_copy)

    # Last-resort visual fallback if speechless video and Gemini failed
    if not final_moments and visual_only_windows:
        for win in visual_only_windows[:clip_count]:
            ws, we = float(win["start"]), float(win["end"])
            hb = normalize_hook_options(
                None,
                [],
                ws,
                we,
                fallback_hook=sanitize_on_screen_hook(clean_prompt, max_words=5) or "PEAK SCENE",
                idea_type="visual_highlight",
            )
            m_vis = {
                "id": uuid.uuid4().hex,
                "start": ws,
                "end": we,
                "hook": hb["on_screen_hook"],
                "on_screen_hook": hb["on_screen_hook"],
                "spoken_hook": hb["spoken_hook"],
                "hook_banner_text": hb["on_screen_hook"],
                "selected_hook_angle": hb["selected_hook_angle"],
                "hook_options": hb["hook_options"],
                "splice_recommendation": hb["splice_recommendation"],
                "title": hb["on_screen_hook"],
                "reason": f"Visual scene match for \"{clean_prompt[:120]}\"",
                "prompt_query": clean_prompt,
                "prompt_match_score": 85,
                "score": 85,
                "meaning_score": 85,
                "rank": 100 - len(final_moments) * 5,
                "crop_x": 50,
                "feedback": "keep",
                "editing_approach": "co_director_prompt",
                "ai_generated_suggestion": True,
                "render_recipe": dict(default_recipe),
            }
            _apply_hook_strategy_to_moment(
                m_vis,
                hook_strategy="climax_visual_tease",
                sfx_style="sub_boom",
                intent=intent,
                has_speech=False,
            )
            final_moments.append(m_vis)

    if not final_moments:
        raise ValueError("No matching sections could be found for that prompt. Try describing the topic or moment in a few different words.")

    co_models_str = " + ".join(models_used) if models_used else "CutVelo AI"
    if not director_summary:
        director_summary = (
            f"{co_models_str} matched {len(final_moments)} clip(s) to \"{clean_prompt[:90]}\" "
            f"with {video_archetype.replace('_', ' ')} hooks & framing."
        )

    for idx, m in enumerate(final_moments):
        m["feedback"] = "keep"
        m["prompt_query"] = clean_prompt
        m["co_director_models"] = models_used
        m["video_archetype"] = video_archetype
        m.setdefault("render_recipe", dict(default_recipe))
        if m.get("selected_hook_angle") and m.get("hook_options"):
            synced = apply_selected_hook_angle(
                m,
                m["selected_hook_angle"],
                sfx_style=((m.get("cold_open") or {}).get("sfx_style") if isinstance(m.get("cold_open"), dict) else "whoosh_snap"),
            )
            co_keep = m.get("cold_open")
            if synced:
                m.update(synced)
                if co_keep is not None:
                    m["cold_open"] = co_keep
        m["rank"] = 100 - idx * 5

    return {
        "prompt": clean_prompt,
        "models_used": models_used,
        "co_director_label": "Gemini × Groq Co-Director" if len(models_used) >= 2 else co_models_str,
        "video_archetype": video_archetype,
        "director_summary": director_summary,
        "scout_query": (scout_refs or {}).get("query") or prompt_scout_q,
        "scout_count": len((scout_refs or {}).get("items") or []),
        "scout_visual_refs": int((scout_visual_sheet or {}).get("ref_count") or 0),
        "person_scan_frames": int(person_scan.get("scanned_frames") or 0),
        "person_scan_matches": int(person_scan.get("matched_frames") or 0),
        "person_scan_subject": str(person_scan.get("subject_name") or ""),
        "scout_references": scout_refs,
        "moments": final_moments,
    }
