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
        subprocess.run(cmd, check=False, timeout=12, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
) -> list[dict]:
    """Extract & stitch numbered keyframes into 1-2 compact JPEG contact sheets for Gemini Vision."""
    if not video_path or not Path(video_path).is_file() or not frame_specs:
        return []
    extracted: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="cv_codir_") as tmp:
        tmp_dir = Path(tmp)
        for idx, spec in enumerate(frame_specs[:20], start=1):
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


def _prompt_needs_visual_subject_check(user_prompt: str, cues: list[dict]) -> tuple[bool, list[str]]:
    """Detect when the user asks for a specific person/creator/reaction or keywords absent from the transcript
    (e.g. 'reactions from mrbeast' where MrBeast reacts on screen without saying his own name)."""
    raw = str(user_prompt or "").strip()
    low = raw.lower()
    visual_cue = bool(
        re.search(
            r"\b(?:reaction|reactions|react|reacting|reacted|face|faces|laugh|laughing|shocked|crying|expression|doing|action|from\s+[a-z0-9]+|of\s+[a-z0-9]+)\b",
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


def _build_scout_research_block(scout_refs: dict | None, scout_query: str) -> str:
    """Build a compact Scout research block with real matching viral titles & channels for Groq + Gemini Vision."""
    if not isinstance(scout_refs, dict):
        return ""
    raw_items = list(scout_refs.get("items") or [])
    # Never pollute Gemini/Groq with off-topic trending Shorts that matched zero query keywords
    has_hit_field = any("term_hits" in it for it in raw_items if isinstance(it, dict))
    items = [it for it in raw_items if isinstance(it, dict) and (not has_hit_field or int(it.get("term_hits") or 0) > 0)]
    summary = ((scout_refs.get("playbook") or {}).get("summary") or "").strip() if items else ""
    if not items:
        return ""
    lines = [f"INSPIRATION SCOUT RESEARCH FOR \"{scout_query or scout_refs.get('query', '')}\":"]
    for it in items[:6]:
        title = str(it.get("title") or "").strip()
        chan = str(it.get("channel") or "").strip()
        views = str(it.get("views") or "").strip()
        if not title:
            continue
        meta = " | ".join(p for p in (chan, views) if p)
        lines.append(f"  - {title}" + (f" ({meta})" if meta else ""))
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
    progress_cb=None,
) -> dict:
    """Co-direct prompt-matched clips using Inspiration Scout + Groq (full-transcript story hunter) +
    Gemini Vision (visual frame verifier + video-adaptive hook & render recipe architect)."""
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
            progress_cb(41, f"Scout researching '{prompt_scout_q}' viral clips & keywords...")
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(query=prompt_scout_q, campaign=None, filename="", limit=10)
            if not (scout_refs or {}).get("items") and campaign:
                scout_refs = scout_viral_references(campaign=campaign, filename=filename, limit=10)
        except Exception:
            scout_refs = {"query": prompt_scout_q, "items": [], "playbook": {}, "prompt_block": ""}

    scout_research_block = _build_scout_research_block(scout_refs, prompt_scout_q)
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

    # Visual-only / sparse-speech timeline windows (e.g., anime raw, gaming action, B-roll)
    # ALSO: if the user asked for a named person/creator/reaction or keywords absent from the transcript
    # (e.g. "clip reactions from mrbeast" where MrBeast reacts on screen without saying his own name),
    # add up to 3 non-overlapping visual peak windows so Gemini Vision inspects the whole video visually!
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
    elif needs_visual_boost and has_gemini and duration >= 18.0 and len(candidates) < 8:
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
            for idx, cand in enumerate(candidates[:8], start=1):
                cs, ce = float(cand["start"]), float(cand["end"])
                cdur = max(2.0, ce - cs)
                t_open = min(ce - 0.3, cs + min(1.0, cdur * 0.15))
                t_peak = min(ce - 0.3, cs + cdur * 0.65)
                frame_specs.append({"time": t_open, "tag": f"C{idx}A {_fmt_mmss(t_open)}"})
                frame_specs.append({"time": t_peak, "tag": f"C{idx}B {_fmt_mmss(t_peak)}"})
                excerpt = _excerpt_for_window(cues, cs, ce, max_chars=420)
                manifest_blocks.append(
                    f"CANDIDATE C{idx}: [{cs:.1f}s - {ce:.1f}s] ({cdur:.1f}s, {_fmt_mmss(cs)}-{_fmt_mmss(ce)}) | "
                    f"Frames: C{idx}A (open), C{idx}B (payoff)\n"
                    f"  Groq Hook: {cand.get('on_screen_hook') or cand.get('hook')}\n"
                    f"  Spoken Hook: {cand.get('spoken_hook') or ''}\n"
                    f"  Match Note: {cand.get('prompt_match_reason') or cand.get('reason') or ''}\n"
                    f"  Dialogue: \"{excerpt}\""
                )
        else:
            for win in visual_only_windows[:10]:
                cid = win["cand_id"]
                ws, we = float(win["start"]), float(win["end"])
                mid = ws + (we - ws) * 0.45
                frame_specs.append({"time": mid, "tag": f"C{cid} {_fmt_mmss(mid)}"})
                manifest_blocks.append(
                    f"VISUAL WINDOW C{cid}: [{ws:.1f}s - {we:.1f}s] ({we - ws:.1f}s, {_fmt_mmss(ws)}-{_fmt_mmss(we)}) | Frame: C{cid}"
                )

        sheets = _build_candidate_contact_sheets(video_path, frame_specs, per_sheet=12)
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

        gem_prompt = (
            "You are CutVelo's Gemini Multimodal Co-Director collaborating with Groq & Inspiration Scout.\n"
            "Inspiration Scout researched real viral clips for the user's keywords, Groq scanned the audio/timeline, "
            "and we extracted real keyframes from the video.\n\n"
            f"USER CLIP PROMPT (PRIMARY GOAL): \"{clean_prompt}\"\n"
            f"VIDEO SPECS: {w}x{h}, total={duration:.1f}s, has_dialogue={has_speech}, detected_profile={profile['content_type']} "
            f"(target {profile['min_sec']:.0f}-{profile['max_sec']:.0f}s, sweet spot {profile['sweet_lo']:.0f}-{profile['sweet_hi']:.0f}s).\n"
            f"{camp_note}"
            f"{missing_note}"
            f"{(scout_research_block + chr(10)) if scout_research_block else ''}\n"
            "YOUR CO-DIRECTOR TASKS:\n"
            f"1. Visually inspect the keyframes + dialogue and pick the TOP {clip_count} DISTINCT non-overlapping clips that best match the user's prompt.\n"
            "   - MANDATORY VISUAL SUBJECT & REACTION CHECK: If the user asks for a specific person, creator, character, or their reactions "
            "(e.g. 'reactions from MrBeast', 'Kai Cenat laughing', etc.), use the Scout research above + your visual recognition of the frames "
            "to VERIFY that the requested person/subject is actually on screen and reacting/performing what the user asked for. "
            "Strongly prefer candidates where the requested person & reaction are clearly visible over unrelated speakers or random clips!\n"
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
                image_parts=sheets if sheets else None,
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
            cand_copy.pop("_visual_boost", None)
            cand_copy.setdefault("id", uuid.uuid4().hex)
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
        "scout_references": scout_refs,
        "moments": final_moments,
    }
