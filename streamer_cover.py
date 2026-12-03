"""Automatic streamer facecam detection & crazy-moment cover composition from 16:9 source footage."""
import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from content import font, frame_signature, _score_frame


_NON_GAMING_FORMAT_RE = re.compile(
    r"\b(?:"
    r"podcast|podcasts|interview|interviews|irl|vlog|vlogs|vlogging|just[\s_-]*chatting|"
    r"cooking|recipe|recipes|workout|fitness|gym|bodybuilding|"
    r"finance|investing|stocks|real[\s_-]*estate|business|entrepreneur|motivation|motivational|"
    r"sermon|church|preaching|politics|political|debate|news|breaking[\s_-]*news|"
    r"stand[\s_-]*up|comedy[\s_-]*special|music[\s_-]*video|official[\s_-]*video|lyric[\s_-]*video|"
    r"unboxing|product[\s_-]*review|makeup|skincare|grwm|fashion[\s_-]*haul|"
    r"webinar|keynote|lecture|ted[\s_-]*talk|documentary|movie[\s_-]*recap|anime[\s_-]*recap|"
    r"movie[\s_-]*clip|tv[\s_-]*show|trailer[\s_-]*reaction|music[\s_-]*reaction"
    r")\b",
    re.I,
)

_GAME_TITLE_OR_TAG_RE = re.compile(
    r"\b(?:"
    r"gta\s*(?:6|vi|5|v|4|iv)?|gta6|gta5|gtavi|gtav|grand[\s_-]*theft[\s_-]*auto|vice[\s_-]*city|"
    r"minecraft|roblox|fortnite|valorant|call[\s_-]*of[\s_-]*duty|warzone|modern[\s_-]*warfare|black[\s_-]*ops|"
    r"apex[\s_-]*legends|cs2|csgo|counter[\s_-]*strike|ea[\s_-]*fc|fc\s*2[4-9]|fifa|nba[\s_-]*2k|madden|"
    r"elden[\s_-]*ring|dark[\s_-]*souls|league[\s_-]*of[\s_-]*legends|overwatch|marvel[\s_-]*rivals|"
    r"pubg|rocket[\s_-]*league|helldivers|palworld|baldur'?s[\s_-]*gate|cyberpunk|red[\s_-]*dead|rdr2|"
    r"zelda|mario|pokemon|terraria|rust|dayz|tarkov|rainbow[\s_-]*six|r6[\s_-]*siege|destiny[\s_-]*2|"
    r"halo|diablo|world[\s_-]*of[\s_-]*warcraft|runescape|brawl[\s_-]*stars|clash[\s_-]*royale|clash[\s_-]*of[\s_-]*clans|"
    r"among[\s_-]*us|lethal[\s_-]*company|schedule[\s_-]*1|arc[\s_-]*raiders|battlefield|stardew[\s_-]*valley|"
    r"fnaf|five[\s_-]*nights|poppy[\s_-]*playtime|blox[\s_-]*fruits|dress[\s_-]*to[\s_-]*impress|"
    r"steal[\s_-]*a[\s_-]*brainrot|grow[\s_-]*a[\s_-]*garden|hollow[\s_-]*knight|silksong|subnautica|"
    r"phasmophobia|dead[\s_-]*by[\s_-]*daylight|fall[\s_-]*guys|geometry[\s_-]*dash|genshin|honkai|"
    r"wuthering[\s_-]*waves|street[\s_-]*fighter|tekken|mortal[\s_-]*kombat|smash[\s_-]*bros|"
    r"gran[\s_-]*turismo|forza|f1[\s_-]*2[3-9]|sims[\s_-]*4|resident[\s_-]*evil|silent[\s_-]*hill|"
    r"god[\s_-]*of[\s_-]*war|spider[\s_-]*man|last[\s_-]*of[\s_-]*us|witcher|skyrim|fallout|starfield|"
    r"dota[\s_-]*2|hearthstone|beamng|assetto[\s_-]*corsa|the[\s_-]*finals|delta[\s_-]*force|chained[\s_-]*together|"
    r"gameplay|gaming|gamer|playthrough|let'?s[\s_-]*play|speedrun|walkthrough|esports|"
    r"final[\s_-]*mission|main[\s_-]*mission|story[\s_-]*mode|boss[\s_-]*fight|battle[\s_-]*royale|"
    r"ps5|playstation|xbox|nintendo[\s_-]*switch"
    r")\b",
    re.I,
)

_GAMEPLAY_SPEECH_RE = re.compile(
    r"\b(?:"
    r"mission|missions|spawn|spawned|respawn|lobby|lobbies|controller|boss[\s-]*fight|quest|"
    r"checkpoint|inventory|loadout|loot|headshot|cutscene|npc|npcs|glitch|glitched|lagging|"
    r"ping|ranked|level[\s-]*up|health[\s-]*bar|minimap|wanted[\s-]*level|cheat[\s-]*code|modded|"
    r"multiplayer|co-op|speedrun|playthrough|gameplay|game[\s-]*over|beat[\s-]*the[\s-]*game|"
    r"playing[\s-]*this[\s-]*game|this[\s-]*game|console|xbox|playstation|ps5|nintendo|steam|"
    r"ammo|shield|hp|dps|respawning|speedrunning|server|servers|emote|loadouts"
    r")\b",
    re.I,
)


def _normalize_search_text(text):
    return re.sub(r"[_\-/\\]+", " ", str(text or "")).strip()


def is_gaming_streamer_content(filename="", campaign=None, metadata=None, cues=None, explicit_mode=None):
    """Return True ONLY when the source/clip is a streamer playing a video game (not podcasts, IRL, vlogs, etc.)."""
    if explicit_mode is False:
        return False
    if explicit_mode is True:
        return True

    camp = campaign if isinstance(campaign, dict) else {}
    meta = metadata if isinstance(metadata, dict) else {}

    primary_parts = [
        _normalize_search_text(filename),
        _normalize_search_text(camp.get("title", "")),
        _normalize_search_text(" ".join(str(x) for x in (camp.get("topics") or []))),
        _normalize_search_text(" ".join(str(x) for x in (camp.get("hashtags") or camp.get("required_hashtags") or []))),
        _normalize_search_text(" ".join(str(x) for x in (camp.get("rules") or []))),
        _normalize_search_text(meta.get("youtube_title", "")),
        _normalize_search_text(meta.get("description", "")),
        _normalize_search_text(meta.get("instagram_caption", "")),
        _normalize_search_text(" ".join(str(x) for x in (meta.get("tags") or []))),
    ]
    primary_blob = " ".join(p for p in primary_parts if p)

    # Reject explicit non-gaming genres (podcasts, interviews, IRL vlogs, news, music videos, etc.)
    # even if they briefly mention a game name in conversation.
    if primary_blob and _NON_GAMING_FORMAT_RE.search(primary_blob):
        return False

    # Strong positive signal: explicit game title, gaming tag, or gameplay label in filename/campaign/metadata.
    if primary_blob and _GAME_TITLE_OR_TAG_RE.search(primary_blob):
        return True

    # Fallback for generic filenames (e.g. "VOD_01.mp4"): inspect transcript speech for clear gameplay signals.
    cue_list = list(cues or [])
    if cue_list:
        if len(cue_list) > 160:
            step = max(1, len(cue_list) // 160)
            sampled = cue_list[:60] + cue_list[60::step][:100]
        else:
            sampled = cue_list
        speech = " ".join(str(c.get("text", "")) for c in sampled if isinstance(c, dict))
        if speech:
            if _GAME_TITLE_OR_TAG_RE.search(speech) and _GAMEPLAY_SPEECH_RE.search(speech):
                return True
            distinct_hits = {m.group(0).lower() for m in _GAMEPLAY_SPEECH_RE.finditer(speech)}
            if len(distinct_hits) >= 2:
                return True

    return False


def is_gaming_source(source, moment=None, cues=None):
    """Check whether a Clip Studio source (and optional moment) represents a streamer playing a game."""
    if not isinstance(source, dict):
        return False
    explicit = None
    if isinstance(moment, dict) and moment.get("streamer_split") is False:
        explicit = False
    elif source.get("content_type") == "streamer_gaming":
        explicit = True
    elif source.get("content_type") and source.get("content_type") != "streamer_gaming":
        explicit = False
    meta = {"youtube_title": (moment or {}).get("hook", "")} if isinstance(moment, dict) else {}
    return is_gaming_streamer_content(
        filename=source.get("filename", ""),
        campaign=source.get("campaign"),
        metadata=meta,
        cues=cues if cues is not None else source.get("cues"),
        explicit_mode=explicit,
    )


def is_gaming_clip(clip, source_ctx=None, cues=None):
    """Check whether a Video Library clip (and its Studio source) represents a streamer playing a game."""
    if not isinstance(clip, dict):
        return False
    src = source_ctx if isinstance(source_ctx, dict) else {}
    provenance = clip.get("studio_provenance") or {}
    campaign = provenance.get("campaign") or src.get("campaign")
    explicit = None
    if clip.get("content_type") == "streamer_gaming" or src.get("content_type") == "streamer_gaming":
        explicit = True
    elif clip.get("content_type") or src.get("content_type"):
        explicit = False
    filename = " ".join(x for x in (clip.get("filename", ""), src.get("filename", "")) if x)
    combined_cues = cues if cues is not None else (clip.get("library_transcript") or src.get("cues"))
    return is_gaming_streamer_content(
        filename=filename,
        campaign=campaign,
        metadata=clip.get("metadata"),
        cues=combined_cues,
        explicit_mode=explicit,
    )


def resolve_source_context(clip, store):
    """Locate the original 16:9 Studio source video, clip window, audio energy, and campaign overlay (gaming streams only)."""
    provenance = clip.get("studio_provenance") or {}
    source_id = provenance.get("source_id")
    export_id = provenance.get("export_id")
    if not source_id or not store or not hasattr(store, "connect"):
        return None
    try:
        with store.connect() as db:
            row = db.execute("SELECT body FROM studio WHERE id=?", (source_id,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    source = json.loads(row["body"])
    video_path = source.get("video")
    if not video_path or not Path(video_path).is_file():
        return None
    info = source.get("info") or {}
    w, h = int(info.get("width", 0) or 0), int(info.get("height", 0) or 0)
    if w <= h or w < 640:
        return None
    export = next((e for e in source.get("exports", []) if e.get("id") == export_id), None)
    if not export or not export.get("moment"):
        return None
    start = float(export["moment"].get("start", 0.0))
    end = float(export["moment"].get("end", start + float((clip.get("info") or {}).get("duration", 0.0))))
    if end <= start + 0.5:
        return None

    # Gate: streamer split/viral cover pipeline applies ONLY to streamers playing games.
    if not is_gaming_clip(clip, source_ctx=source, cues=clip.get("library_transcript") or source.get("cues")):
        return None

    # Optional campaign overlay PNG (e.g. KreekCraft Overlay.png)
    overlay_path = None
    camp_id = ((provenance.get("campaign") or {}).get("id") or (source.get("campaign") or {}).get("id"))
    if camp_id and hasattr(store, "directory"):
        asset_dir = Path(store.directory) / "campaign-assets" / str(camp_id)
        if asset_dir.is_dir():
            pngs = sorted(asset_dir.glob("*.png"))
            if pngs:
                overlay_path = str(pngs[0])

    return {
        "source_id": source_id,
        "filename": source.get("filename", ""),
        "campaign": source.get("campaign"),
        "content_type": source.get("content_type"),
        "video": str(video_path),
        "width": w,
        "height": h,
        "duration": float(info.get("duration", end) or end),
        "start": start,
        "end": end,
        "audio_energy": source.get("audio_energy"),
        "overlay_path": overlay_path,
        "cached_facecam": source.get("facecam"),
        "is_gaming_streamer": True,
    }


def crazy_moment_times(src_ctx, clip_duration):
    """Return clip-relative timestamps of the loudest/most intense reaction spikes inside the clip."""
    if not src_ctx:
        return []
    ae = src_ctx.get("audio_energy")
    if not isinstance(ae, dict):
        return []
    if ae.get("samples"):
        step = float(ae.get("step", 0.1) or 0.1)
        samples = ae["samples"]
    elif ae.get("db_per_sec"):
        step = 1.0
        samples = ae["db_per_sec"]
    else:
        return []
    start = src_ctx["start"]
    end = src_ctx["end"]
    i0 = max(0, int(start / step))
    i1 = min(len(samples), int(end / step))
    if i1 <= i0 + 3:
        return []
    window = samples[i0:i1]
    # Smooth over 0.3s (3 samples) to find sustained shout/laugh/action peaks, not single clicks.
    scored = []
    for k in range(1, len(window) - 1):
        avg = (window[k - 1] + window[k] * 1.4 + window[k + 1]) / 3.4
        t_rel = round(k * step, 3)
        if 0.35 <= t_rel <= clip_duration - 0.35:
            scored.append((avg, t_rel))
    scored.sort(key=lambda x: x[0], reverse=True)
    peaks = []
    for _, t_rel in scored:
        if all(abs(t_rel - p) >= 1.4 for p in peaks):
            peaks.append(t_rel)
        if len(peaks) >= 8:
            break
    return peaks


def release_memory():
    """Return freed Pillow/NumPy heap arenas to the OS on memory-constrained Linux hosts."""
    import gc
    gc.collect()
    if os.name != "nt":
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def _extract_frame(video_path, at_seconds, out_path):
    cloud = os.name != "nt" and bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))
    in_threads = ["-threads", "1"] if cloud else []
    p = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            *in_threads,
            "-ss",
            f"{max(0.0, float(at_seconds)):.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(out_path),
        ],
        capture_output=True,
        timeout=60,
    )
    if p.returncode or not Path(out_path).is_file():
        return None
    with Image.open(out_path) as im:
        rgb = im.convert("RGB").copy()
    Path(out_path).unlink(missing_ok=True)
    return rgb


def _skin_mask(rgb_array):
    """Vectorized YCbCr skin-tone detector for reliable local facecam corner identification."""
    r = rgb_array[:, :, 0].astype(np.float32)
    g = rgb_array[:, :, 1].astype(np.float32)
    b = rgb_array[:, :, 2].astype(np.float32)
    y = 0.299 * r + 0.587 * g + 0.114 * b
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    return (y >= 48) & (y <= 242) & (cb >= 77) & (cb <= 127) & (cr >= 133) & (cr <= 173)


def detect_facecam(source_video, start, end, tmp_dir, source_duration=None):
    """Detect a stationary streamer facecam corner across distant scenes of the 16:9 source video."""
    if not shutil.which("ffmpeg"):
        return None
    total_dur = float(source_duration or 0.0)
    if total_dur >= 60.0:
        # Sample 5 distant scenes across the full VOD so passing gameplay scenery never mimics a stationary facecam.
        sample_times = [total_dur * p for p in (0.08, 0.28, 0.50, 0.72, 0.90)]
    else:
        dur = max(1.0, end - start)
        sample_times = [start + dur * p for p in (0.15, 0.50, 0.85)]
    frames = []
    orig_w, orig_h = 0, 0
    for idx, t in enumerate(sample_times):
        im = _extract_frame(source_video, t, Path(tmp_dir) / f"fc-probe-{idx}.jpg")
        if im is not None:
            if not orig_w:
                orig_w, orig_h = im.size
            if im.width > 640:
                scale = 640.0 / im.width
                small = im.resize((640, max(2, int(round(im.height * scale)))), Image.Resampling.BILINEAR)
                im.close()
                im = small
            frames.append(im)
    def _cleanup_frames():
        for _im in frames:
            try:
                _im.close()
            except Exception:
                pass
        release_memory()

    if len(frames) < 2:
        _cleanup_frames()
        return None

    w, h = frames[0].size
    if w <= h:
        _cleanup_frames()
        return None
    scale_x = orig_w / float(w)
    scale_y = orig_h / float(h)

    # Measure center gameplay motion first so warm/sunny game scenery in a moving corner cannot outscore a stationary facecam.
    center_box = (int(w * 0.33), int(h * 0.14), int(w * 0.67), int(h * 0.76))
    center_crops = [np.asarray(im.crop(center_box)).astype(np.float32) for im in frames]
    center_masks = [_skin_mask(c) for c in center_crops]
    center_persistent_skin = float((np.mean([m.astype(np.float32) for m in center_masks], axis=0) >= 0.6).mean())
    center_pixel_std = float(np.std(np.stack(center_crops, axis=0), axis=0).mean())
    # 1. Centered talking head / full-screen livestream host (stationary person in middle of frame, not corner webcam over gameplay).
    if center_persistent_skin >= 0.045 and center_pixel_std < 38.0:
        _cleanup_frames()
        return None
    # 2. Static non-gameplay studio / full-screen livestream room across distant scenes in a long video.
    if total_dur >= 60.0 and len(frames) >= 3 and center_pixel_std < 22.0:
        _cleanup_frames()
        return None

    cw, ch = int(w * 0.25), int(h * 0.48)
    corners = {
        "top-left": (0, 0, cw, ch),
        "top-right": (w - cw, 0, w, ch),
        "bottom-left": (0, h - ch, cw, h),
        "bottom-right": (w - cw, h - ch, w, h),
    }

    best_corner = None
    best_score = 0.0
    best_masks = None
    corner_stats = {}

    for name, box in corners.items():
        ratios = []
        masks = []
        crops = []
        for im in frames:
            arr = np.asarray(im.crop(box))
            crops.append(arr.astype(np.float32))
            mask = _skin_mask(arr)
            ratios.append(float(mask.mean()))
            masks.append(mask)
        min_r = min(ratios)
        avg_r = sum(ratios) / len(ratios)
        # Pixel-wise skin consistency across distant scenes: a real facecam has skin in the same pixels in >= 60% of scenes.
        skin_freq = np.mean([m.astype(np.float32) for m in masks], axis=0)
        persistent_skin = float((skin_freq >= 0.6).mean())
        # Temporal color stability (streamer room/chair/border/mic stay visually consistent across distant game scenes).
        per_pixel_std = np.std(np.stack(crops, axis=0), axis=0).mean(axis=2)
        pixel_std = float(per_pixel_std.mean())
        static_frac = float((per_pixel_std < 22.0).mean())
        # Cap skin ratios to realistic facecam coverage so sunny beige roads/walls (60-99% skin-colored) do not beat real faces.
        eff_ratios = [min(r, 0.35) if r <= 0.55 else max(0.0, 0.35 - (r - 0.55)) for r in ratios]
        min_eff = min(eff_ratios)
        avg_eff = sum(eff_ratios) / len(eff_ratios)
        eff_persistent = min(persistent_skin, 0.35)
        rel_stability = max(0.0, (center_pixel_std - pixel_std) / max(12.0, center_pixel_std))
        stability_bonus = max(0.0, (55.0 - pixel_std) / 55.0) * 0.18
        score = min_eff * 1.2 + avg_eff * 0.8 + eff_persistent * 2.4 + rel_stability * 1.2 + static_frac * 0.8 + stability_bonus
        corner_stats[name] = {
            "score": score,
            "persistent_skin": persistent_skin,
            "pixel_std": pixel_std,
        }
        # In long gameplay videos, a genuine corner facecam must be noticeably more stationary than the changing gameplay center.
        if total_dur >= 60.0 and len(frames) >= 3 and pixel_std > 1.0 and center_pixel_std < pixel_std * 1.10:
            continue
        if min_r >= 0.015 and persistent_skin >= 0.018 and score > best_score:
            best_score = score
            best_corner = name
            best_masks = (box, masks)

    if not best_corner or best_score < 0.09:
        _cleanup_frames()
        return None

    # 3. Two-person podcast/interview with stationary people on BOTH left and right sides.
    best_side = "left" if "left" in best_corner else "right"
    opp_side = "right" if best_side == "left" else "left"
    opp_stats = [st for cname, st in corner_stats.items() if opp_side in cname]
    if opp_stats:
        top_opp = max(opp_stats, key=lambda st: st["score"])
        opp_stationary = top_opp["pixel_std"] < 34.0 and (
            total_dur < 60.0 or len(frames) < 3 or center_pixel_std > top_opp["pixel_std"] * 1.22
        )
        if opp_stationary and 0.025 <= top_opp["persistent_skin"] <= 0.48 and top_opp["score"] >= best_score * 0.68:
            _cleanup_frames()
            return None

    # Compute a clean, tight crop box around the streamer's head/face/shoulders (trimming bottom banners like sub counts).
    bx1, by1, bx2, by2 = best_masks[0]
    union_mask = np.mean([m.astype(np.float32) for m in best_masks[1]], axis=0) >= 0.5
    ys, xs = np.where(union_mask)
    if len(xs) < 40:
        for im in frames:
            im.close()
        release_memory()
        return {
            "corner": best_corner,
            "box": (int(round(bx1 * scale_x)), int(round(by1 * scale_y)), int(round(bx2 * scale_x)), int(round(by2 * scale_y))),
        }

    # Use 5th–95th percentiles so stray skin-colored game pixels don't pull the box off the face.
    fx1, fx2 = int(np.percentile(xs, 8)), int(np.percentile(xs, 92))
    fy1, fy2 = int(np.percentile(ys, 8)), int(np.percentile(ys, 92))
    fw = max(14, fx2 - fx1)
    fh = max(14, fy2 - fy1)
    cx = bx1 + (fx1 + fx2) // 2
    cy = by1 + (fy1 + fy2) // 2

    # Expand generously upward for hair/hat/headphones and moderately down for shoulders (stopping above sub-goal banners).
    crop_w = int(max(fw * 2.35, w * 0.21))
    crop_h = int(max(fh * 2.45, h * 0.42))
    crop_w = min(crop_w, int(w * 0.28))
    crop_h = min(crop_h, int(h * 0.47))

    x1 = max(0, min(w - crop_w, cx - crop_w // 2))
    y1 = max(0, min(h - crop_h, int(cy - crop_h * 0.54)))
    x2 = min(w, x1 + crop_w)
    y2 = min(h, y1 + crop_h)

    # Snap to the exact stationary webcam rectangle across distant scenes (clips off decorative colored borders & gameplay bleed).
    if total_dur >= 60.0 and len(frames) >= 3 and center_pixel_std >= 24.0:
        sw, sh = int(w * 0.34), int(h * 0.56)
        sx1 = 0 if "left" in best_corner else w - sw
        sy1 = 0 if "top" in best_corner else h - sh
        s_crops = [np.asarray(im.crop((sx1, sy1, sx1 + sw, sy1 + sh))).astype(np.float32) for im in frames]
        s_pstd = np.std(np.stack(s_crops, axis=0), axis=0).mean(axis=2)
        static = s_pstd < min(28.0, center_pixel_std * 0.72)
        band_w = min(sw, int(w * 0.18))
        band_h = min(sh, int(h * 0.28))
        row_slice = static[:, :band_w] if "left" in best_corner else static[:, sw - band_w :]
        col_slice = static[:band_h, :] if "top" in best_corner else static[sh - band_h :, :]
        s_ys = np.where(row_slice.mean(axis=1) >= 0.45)[0]
        s_xs = np.where(col_slice.mean(axis=0) >= 0.45)[0]
        if len(s_xs) > 0 and len(s_ys) > 0:
            rx1, rx2 = sx1 + int(s_xs[0]), sx1 + int(s_xs[-1])
            ry1, ry2 = sy1 + int(s_ys[0]), sy1 + int(s_ys[-1])
            span_x, span_y = rx2 - rx1, ry2 - ry1
            if int(w * 0.13) <= span_x <= int(w * 0.32) and int(h * 0.20) <= span_y <= int(h * 0.50):
                if rx1 <= cx <= rx2 and ry1 <= cy <= ry2:
                    inset_x = max(3, int(span_x * 0.038))
                    inset_y = max(3, int(span_y * 0.042))
                    x1 = max(0, rx1 + inset_x)
                    x2 = min(w, rx2 - inset_x)
                    y1 = max(0, ry1 + inset_y)
                    y2 = min(h, ry2 - inset_y)

    # Trim high-saturation red/neon horizontal banner bars along the bottom 15% of the facecam box (e.g., viewer/sub counters).
    sample_cam = np.asarray(frames[0].crop((x1, y1, x2, y2)))
    cam_h = sample_cam.shape[0]
    r_ch = sample_cam[:, :, 0].astype(np.int16)
    g_ch = sample_cam[:, :, 1].astype(np.int16)
    b_ch = sample_cam[:, :, 2].astype(np.int16)
    red_bar = ((r_ch > 180) & (g_ch < 65) & (b_ch < 65)).mean(axis=1)
    for row_idx in range(int(cam_h * 0.72), cam_h):
        if red_bar[row_idx] > 0.35:
            y2 = y1 + max(int(cam_h * 0.70), row_idx - 2)
            break

    full_box = (
        max(0, min(orig_w - 2, int(round(x1 * scale_x)))),
        max(0, min(orig_h - 2, int(round(y1 * scale_y)))),
        max(2, min(orig_w, int(round(x2 * scale_x)))),
        max(2, min(orig_h, int(round(y2 * scale_y)))),
    )
    for im in frames:
        im.close()
    release_memory()
    return {"corner": best_corner, "box": full_box}


def manual_facecam_box(src_w, src_h, corner):
    """Build a clean standard streamer webcam crop box for an explicit user-selected corner (handles green-screen & <60s clips)."""
    c = str(corner or "").strip().lower()
    if c not in ("top-left", "top-right", "bottom-left", "bottom-right"):
        return None
    w, h = int(src_w or 0), int(src_h or 0)
    if w <= h or w < 320:
        return None
    bw = int(round(w * 0.24))
    bh = int(round(h * 0.38))
    mx = max(8, int(round(w * 0.012)))
    my = max(8, int(round(h * 0.016)))
    x1 = mx if "left" in c else max(0, w - bw - mx)
    y1 = my if "top" in c else max(0, h - bh - my)
    x2 = min(w, x1 + bw)
    y2 = min(h, y1 + bh)
    return {"corner": c, "box": (x1, y1, x2, y2), "manual": True}


def clip_has_corner_facecam(source_video, start, end, facecam, tmp_dir):
    """Verify the corner facecam is actually active inside THIS specific clip window (rejects full-screen cam & cam-off segments)."""
    if not facecam or not facecam.get("box") or not shutil.which("ffmpeg"):
        return False
    dur = max(0.5, float(end) - float(start))
    sample_times = [float(start) + dur * p for p in (0.18, 0.50, 0.82)]
    frames = []
    orig_w, orig_h = 0, 0
    for idx, t in enumerate(sample_times):
        im = _extract_frame(source_video, t, Path(tmp_dir) / f"fc-clip-check-{idx}.jpg")
        if im is not None:
            if not orig_w:
                orig_w, orig_h = im.size
            if im.width > 640:
                scale = 640.0 / im.width
                small = im.resize((640, max(2, int(round(im.height * scale)))), Image.Resampling.BILINEAR)
                im.close()
                im = small
            frames.append(im)
    if not frames:
        release_memory()
        return False
    w, h = frames[0].size
    if w <= h:
        for im in frames:
            im.close()
        release_memory()
        return False
    inv_x = w / float(orig_w)
    inv_y = h / float(orig_h)
    ox1, oy1, ox2, oy2 = [int(v) for v in facecam["box"]]
    x1 = max(0, min(w - 2, int(round(ox1 * inv_x))))
    y1 = max(0, min(h - 2, int(round(oy1 * inv_y))))
    x2 = max(x1 + 2, min(w, int(round(ox2 * inv_x))))
    y2 = max(y1 + 2, min(h, int(round(oy2 * inv_y))))

    cam_skins = []
    center_box = (int(w * 0.28), int(h * 0.10), int(w * 0.72), int(h * 0.78))
    center_crops = []
    center_masks = []
    for im in frames:
        cam_arr = np.asarray(im.crop((x1, y1, x2, y2)))
        cam_skins.append(float(_skin_mask(cam_arr).mean()))
        c_arr = np.asarray(im.crop(center_box)).astype(np.float32)
        center_crops.append(c_arr)
        center_masks.append(_skin_mask(c_arr))

    avg_cam_skin = sum(cam_skins) / len(cam_skins)
    min_cam_skin = min(cam_skins)
    center_persistent = float((np.mean([m.astype(np.float32) for m in center_masks], axis=0) >= 0.6).mean())
    center_std = float(np.std(np.stack(center_crops, axis=0), axis=0).mean()) if len(center_crops) >= 2 else 99.0
    for im in frames:
        im.close()
    release_memory()
    # If the streamer switched to full-screen camera (corner is now room/wall) or hid their facecam for a cutscene, skip split-screen.
    if avg_cam_skin < 0.020 or min_cam_skin < 0.008:
        return False

    # Reject a static full-screen camera shot where the person sits centered and the corner only catches faint edge skin.
    if center_persistent >= 0.08 and center_std < 18.0 and avg_cam_skin < 0.045:
        return False

    return True


def _gameplay_crop(src_frame, facecam_corner):
    """Crop the vertical gameplay region from a 16:9 frame while shifting away from the facecam corner."""
    w, h = src_frame.size
    target_w = min(w, int(round(h * 9 / 16)))
    if facecam_corner and "left" in facecam_corner:
        # Shift slightly right of the left-side facecam so gameplay is completely unobstructed.
        left = min(w - target_w, max(int(w * 0.23), (w - target_w) // 2 + int(w * 0.08)))
    elif facecam_corner and "right" in facecam_corner:
        left = max(0, min(w - target_w - int(w * 0.23), (w - target_w) // 2 - int(w * 0.08)))
    else:
        left = (w - target_w) // 2
    return src_frame.crop((left, 0, left + target_w, h))


def _draw_headline(canvas, text, start_y_min=1350, bottom_limit=1670):
    clean_text = " ".join(str(text or "").split()).strip()
    if not clean_text:
        return canvas
    upper = clean_text.upper()
    upper_nb = re.sub(r"\b(GTA|PART|DAY|TOP)\s+(\d+|VI|IV|V)\b", "\\1\u00a0\\2", upper)
    font_size = 76 if len(upper) <= 34 else (68 if len(upper) <= 46 else 62)
    wrap_width = 17 if font_size >= 72 else (19 if font_size >= 66 else 21)
    lines = textwrap.wrap(upper_nb, width=wrap_width, break_long_words=False)[:3]
    if len(lines) >= 2 and len(lines[-1]) <= 6 and len(lines[-2]) + 1 + len(lines[-1]) <= wrap_width + 3:
        lines[-2] = lines[-2] + " " + lines[-1]
        lines.pop()
    lines = [ln.replace("\u00a0", " ") for ln in lines]
    fnt = font(font_size)
    line_h = int(font_size * 1.24)
    total_h = len(lines) * line_h
    start_y = min(bottom_limit - total_h, max(start_y_min, 1525 - total_h // 2))

    shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_layer)
    text_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    text_draw = ImageDraw.Draw(text_layer)

    for idx, line in enumerate(lines):
        bbox = text_draw.textbbox((0, 0), line, font=fnt, stroke_width=6)
        tw = bbox[2] - bbox[0]
        x = max(56, (1080 - tw) // 2)
        y = start_y + idx * line_h
        shadow_draw.text((x, y + 8), line, font=fnt, fill=(0, 0, 0, 215), stroke_width=8, stroke_fill=(0, 0, 0, 215))
        fill = "#FFE600" if (len(lines) >= 2 and idx == len(lines) - 1) else "#FFFFFF"
        text_draw.text((x, y), line, font=fnt, fill=fill, stroke_width=6, stroke_fill="#0B1018")

    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=6))
    canvas = Image.alpha_composite(canvas, shadow_layer)
    return Image.alpha_composite(canvas, text_layer)


def _apply_overlay(canvas, overlay_path, y_pos=115, width_ratio=0.38):
    if not overlay_path or not Path(overlay_path).is_file():
        return canvas
    try:
        with Image.open(overlay_path) as ov:
            ov_rgba = ov.convert("RGBA")
            target_w = int(1080 * width_ratio)
            target_h = max(1, int(round(ov_rgba.height * target_w / max(1, ov_rgba.width))))
            ov_resized = ov_rgba.resize((target_w, target_h), Image.Resampling.LANCZOS)
            layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            layer.paste(ov_resized, ((1080 - target_w) // 2, y_pos), ov_resized)
            return Image.alpha_composite(canvas, layer)
    except Exception:
        return canvas


VIRAL_COVER_STYLES = ("red_pill", "seam_bold", "neon_pop", "blur_header", "clean_split")


def _draw_red_pill_banner(canvas, text, center_y=540):
    """Style 2 (2.2M views): Solid vibrant red rounded pill box with bold white hook text on the top-third seam."""
    clean_text = " ".join(str(text or "").split()).strip()
    if not clean_text:
        return canvas
    upper_nb = re.sub(r"\b(GTA|PART|DAY|TOP)\s+(\d+|VI|IV|V)\b", "\\1\u00a0\\2", clean_text)
    font_size = 70 if len(clean_text) <= 28 else 60
    wrap_w = 18 if font_size >= 68 else 21
    lines = [ln.replace("\u00a0", " ") for ln in textwrap.wrap(upper_nb, width=wrap_w, break_long_words=False)[:2]]
    fnt = font(font_size)
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    line_widths = []
    line_heights = []
    for ln in lines:
        bb = probe.textbbox((0, 0), ln, font=fnt)
        line_widths.append(bb[2] - bb[0])
        line_heights.append(bb[3] - bb[1])
    line_step = int(font_size * 1.18)
    max_tw = max(line_widths) if line_widths else 200
    pad_x = 44
    pad_y = 26
    box_w = min(980, max_tw + pad_x * 2)
    box_h = len(lines) * line_step + pad_y * 2 - int(font_size * 0.14)
    bx1 = (1080 - box_w) // 2
    by1 = max(280, center_y - box_h // 2)
    bx2 = bx1 + box_w
    by2 = by1 + box_h

    # Soft drop shadow behind pill
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((bx1, by1 + 10, bx2, by2 + 10), radius=28, fill=(0, 0, 0, 185))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=12))
    canvas = Image.alpha_composite(canvas, sh)

    # Solid vibrant YouTube-red rounded pill
    pill_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    pd = ImageDraw.Draw(pill_layer)
    pd.rounded_rectangle((bx1, by1, bx2, by2), radius=28, fill=(230, 0, 18, 255))
    text_y = by1 + pad_y - 4
    for idx, ln in enumerate(lines):
        bb = pd.textbbox((0, 0), ln, font=fnt)
        tw = bb[2] - bb[0]
        tx = (1080 - tw) // 2
        pd.text((tx, text_y + idx * line_step), ln, font=fnt, fill="#FFFFFF")
    return Image.alpha_composite(canvas, pill_layer)


def _draw_seam_pop_text(canvas, text, center_y=768, neon=False):
    """Style 1 (8.8M Kai bold white) & Style 3 (3.1M Speed green / 348K purple neon pop) centered on the split seam."""
    clean_text = " ".join(str(text or "").split()).strip().upper()
    if not clean_text:
        return canvas
    font_size = (128 if len(clean_text) <= 8 else 102) if neon else (84 if len(clean_text) <= 18 else 72)
    fnt = font(font_size)
    stroke = 10 if neon else 9
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    bb = probe.textbbox((0, 0), clean_text, font=fnt, stroke_width=stroke)
    tw = bb[2] - bb[0]
    if tw > 980:
        font_size = max(48, int(font_size * 940 / max(1, tw)))
        fnt = font(font_size)
        bb = probe.textbbox((0, 0), clean_text, font=fnt, stroke_width=stroke)
        tw = bb[2] - bb[0]
    th = bb[3] - bb[1]
    x = (1080 - tw) // 2
    y = center_y - th // 2 - bb[1]

    if neon:
        # Alternate electric lime green (#4ADE80 / #39FF14) and vivid purple (#E040FB) deterministically by text hash
        neon_fill = "#39FF14" if (sum(ord(c) for c in clean_text) % 2 == 0) else "#E040FB"
        glow_rgba = (57, 255, 20, 170) if neon_fill == "#39FF14" else (224, 64, 251, 175)
        glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(glow).text((x, y), clean_text, font=fnt, fill=glow_rgba, stroke_width=stroke + 8, stroke_fill=glow_rgba)
        glow = glow.filter(ImageFilter.GaussianBlur(radius=14))
        canvas = Image.alpha_composite(canvas, glow)
    else:
        neon_fill = "#FFFFFF"

    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).text((x, y + 8), clean_text, font=fnt, fill=(0, 0, 0, 225), stroke_width=stroke + 3, stroke_fill=(0, 0, 0, 225))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=7))
    canvas = Image.alpha_composite(canvas, sh)

    tl = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(tl).text((x, y), clean_text, font=fnt, fill=neon_fill, stroke_width=stroke, stroke_fill="#080B10")
    return Image.alpha_composite(canvas, tl)


def compose_streamer_cover(src_frame, facecam, text="", layout="red_pill", plain=False, overlay_path=None, hook_variants=None):
    """Compose a 1080x1920 vertical Shorts cover in one of 5 proven viral styles (zero bottom-UI collision)."""
    corner = facecam["corner"]
    cam_crop = src_frame.crop(facecam["box"])
    cam_crop = ImageEnhance.Contrast(cam_crop).enhance(1.09)
    cam_crop = ImageEnhance.Color(cam_crop).enhance(1.11)
    cam_crop = cam_crop.filter(ImageFilter.UnsharpMask(radius=1.1, percent=125, threshold=2))

    gameplay_raw = _gameplay_crop(src_frame, corner)
    gameplay_raw = ImageEnhance.Contrast(gameplay_raw).enhance(1.09)
    gameplay_raw = ImageEnhance.Color(gameplay_raw).enhance(1.13)
    gameplay_raw = gameplay_raw.filter(ImageFilter.UnsharpMask(radius=1.2, percent=120, threshold=3))

    hv = hook_variants or {}
    pill_text = hv.get("pill") or text
    seam_text = hv.get("seam") or text
    pop_text = hv.get("pop") or text

    # Legacy alias compatibility ("card" -> red_pill, "split" -> seam_bold)
    if layout == "card":
        layout = "red_pill"
    elif layout == "split":
        layout = "seam_bold"

    # Style 4: Blurred full-bleed background + original 16:9 widescreen frame + bold top header ('SPEED GETS PRESSED' style)
    if layout == "blur_header":
        bg = ImageOps.fit(src_frame, (1080, 1920), method=Image.Resampling.LANCZOS)
        bg = bg.filter(ImageFilter.GaussianBlur(radius=28))
        bg = ImageEnhance.Brightness(bg).enhance(0.75).convert("RGBA")
        # Fit full 16:9 original frame cleanly across full 1080px width in the center
        w16 = 1080
        h16 = int(round(src_frame.height * w16 / max(1, src_frame.width)))
        fg = src_frame.resize((w16, h16), Image.Resampling.LANCZOS)
        fg = ImageEnhance.Contrast(fg).enhance(1.09)
        fg = ImageEnhance.Color(fg).enhance(1.12)
        fg = fg.filter(ImageFilter.UnsharpMask(radius=1.1, percent=120, threshold=2)).convert("RGBA")
        fg_y = (1920 - h16) // 2 + 40
        bg.paste(fg, (0, fg_y))
        if not plain and seam_text:
            bg = _draw_seam_pop_text(bg, seam_text, center_y=max(240, fg_y - 95), neon=False)
        bg = _apply_overlay(bg, overlay_path, y_pos=72, width_ratio=0.34)
        return bg.convert("RGB")

    # Style 1 (seam_bold), Style 2 (red_pill), Style 3 (neon_pop), Style 5 (clean_split)
    top_ratio = 0.29 if layout == "red_pill" else 0.40
    top_h = int(round(1920 * top_ratio))
    bot_h = 1920 - top_h
    canvas = Image.new("RGBA", (1080, 1920), (8, 12, 20, 255))
    top_cam = ImageOps.fit(cam_crop, (1080, top_h), method=Image.Resampling.LANCZOS, centering=(0.5, 0.34))
    bot_game = ImageOps.fit(gameplay_raw, (1080, bot_h), method=Image.Resampling.LANCZOS)
    canvas.paste(top_cam.convert("RGBA"), (0, 0))
    canvas.paste(bot_game.convert("RGBA"), (0, top_h))

    if not plain:
        if layout == "red_pill":
            canvas = _draw_red_pill_banner(canvas, pill_text, center_y=top_h + 25)
        elif layout == "seam_bold":
            canvas = _draw_seam_pop_text(canvas, seam_text, center_y=top_h, neon=False)
        elif layout == "neon_pop":
            canvas = _draw_seam_pop_text(canvas, pop_text, center_y=top_h, neon=True)
        # clean_split deliberately leaves zero extra cover text for a pure visual thumbnail!

    canvas = _apply_overlay(canvas, overlay_path, y_pos=42 if layout == "red_pill" else 56, width_ratio=0.32)
    return canvas.convert("RGB")


def make_streamer_cover_from_source(src_ctx, facecam, directory, text, candidates, selected=None, layout="red_pill", plain=False, excluded_signatures=None, hook_variants=None):
    """Pick the best crazy-moment frame from the 16:9 source and compose a streamer+action cover."""
    directory = Path(directory)
    cloud = os.name != "nt" and bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))
    moments = [selected] if selected is not None else list(candidates or [])
    if cloud and selected is None and len(moments) > 4:
        moments = moments[:4]
    if not moments:
        raise ValueError("No candidate timestamps available.")
    clip_dur = max(0.5, src_ctx["end"] - src_ctx["start"])
    best = None
    for idx, t_rel in enumerate(moments):
        t_rel = max(0.05, min(float(t_rel), clip_dur - 0.1))
        src_t = src_ctx["start"] + t_rel
        im = _extract_frame(src_ctx["video"], src_t, directory / f"src-frame-{idx}.jpg")
        if im is None:
            continue
        gameplay = _gameplay_crop(im, facecam["corner"])
        sig = frame_signature(gameplay)
        if any((int(sig, 16) ^ int(old, 16)).bit_count() <= 8 for old in (excluded_signatures or [])):
            gameplay.close()
            im.close()
            continue
        score = _score_frame(gameplay, index=idx, has_candidates=bool(candidates))
        gameplay.close()
        if best is None or score > best[0]:
            if best is not None:
                best[1].close()
            best = (score, im, t_rel, sig)
        else:
            im.close()
    if best is None:
        release_memory()
        raise ValueError("No fresh distinct streamer cover frame was found.")
    (directory / "frame-signature.txt").write_text(best[3], encoding="utf-8")
    cover_img = compose_streamer_cover(
        best[1],
        facecam,
        text=text,
        layout=layout,
        plain=plain,
        overlay_path=src_ctx.get("overlay_path"),
        hook_variants=hook_variants,
    )
    best[1].close()
    cover_img.save(directory / "cover.jpg", quality=92, optimize=True)
    cover_img.close()
    release_memory()
    return round(best[2], 3)


def split_screen_filter(src_w, src_h, facecam, width=1080, height=1920, top_ratio=0.38):
    """Build an FFmpeg filtergraph that places the live streamer facecam on top and clean gameplay below."""
    x1, y1, x2, y2 = [int(v) for v in facecam["box"]]
    fc_w = max(64, min(src_w - x1, x2 - x1))
    fc_h = max(64, min(src_h - y1, y2 - y1))
    fc_w -= fc_w % 2
    fc_h -= fc_h % 2
    top_h = int(round(height * top_ratio))
    top_h -= top_h % 2
    bot_h = height - top_h

    # Gameplay crop shifted away from the facecam corner so the streamer is not duplicated below.
    corner = facecam.get("corner", "top-left")
    gm_aspect = width / max(1, bot_h)
    gm_h = src_h
    gm_w = min(src_w, int(round(gm_h * gm_aspect)))
    gm_w -= gm_w % 2
    if "left" in corner:
        gm_x = min(src_w - gm_w, max(int(src_w * 0.22), (src_w - gm_w) // 2 + int(src_w * 0.08)))
    elif "right" in corner:
        gm_x = max(0, min(src_w - gm_w - int(src_w * 0.22), (src_w - gm_w) // 2 - int(src_w * 0.08)))
    else:
        gm_x = (src_w - gm_w) // 2

    # Uses split=2 + vstack=inputs=2 (no wasted full-frame bg buffer) — halves RAM and doubles speed on 512MB cloud servers.
    scale_flags = "bilinear" if (os.name != "nt" and (os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))) else "lanczos"
    graph = (
        f"[0:v]split=2[fc_src][gm_src];"
        f"[fc_src]crop={fc_w}:{fc_h}:{x1}:{y1},"
        f"scale={width}:{top_h}:force_original_aspect_ratio=increase:flags={scale_flags},"
        f"crop={width}:{top_h}:(iw-ow)/2:(ih-oh)*0.30[top_cam];"
        f"[gm_src]crop={gm_w}:{gm_h}:{gm_x}:0,"
        f"scale={width}:{bot_h}:force_original_aspect_ratio=increase:flags={scale_flags},"
        f"crop={width}:{bot_h}:(iw-ow)/2:(ih-oh)/2[bot_game];"
        f"[top_cam][bot_game]vstack=inputs=2,setsar=1"
    )
    return graph, top_h


def render_hook_banner_png(text, out_path, width=1080):
    """Render a crisp, high-CTR transparent uppercase hook banner PNG to overlay on the split seam."""
    clean_text = " ".join(str(text or "").split()).strip().upper()
    if not clean_text:
        return None
    scale = width / 1080.0
    upper_nb = re.sub(r"\b(GTA|PART|DAY|TOP)\s+(\d+|VI|IV|V)\b", "\\1\u00a0\\2", clean_text)
    base_size = 64 if len(clean_text) <= 24 else (54 if len(clean_text) <= 34 else 46)
    font_size = max(24, int(round(base_size * scale)))
    wrap_w = 22 if len(clean_text) <= 24 else 24
    lines = [ln.replace("\u00a0", " ") for ln in textwrap.wrap(upper_nb, width=wrap_w, break_long_words=False)[:2]]
    fnt = font(font_size)
    stroke = max(3, int(round(6 * scale)))
    line_h = int(round(font_size * 1.20))
    pad_y = int(round(20 * scale))
    canvas_h = max(int(round(110 * scale)), len(lines) * line_h + pad_y * 2)

    shadow_img = Image.new("RGBA", (width, canvas_h), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_img)
    text_img = Image.new("RGBA", (width, canvas_h), (0, 0, 0, 0))
    text_draw = ImageDraw.Draw(text_img)

    start_y = (canvas_h - len(lines) * line_h) // 2
    for idx, line in enumerate(lines):
        bbox = text_draw.textbbox((0, 0), line, font=fnt, stroke_width=stroke)
        tw = bbox[2] - bbox[0]
        # Auto-shrink slightly if a single line ever exceeds 92% frame width.
        line_fnt = fnt
        if tw > int(width * 0.92):
            shrink = max(22, int(font_size * (width * 0.90) / max(1, tw)))
            line_fnt = font(shrink)
            bbox = text_draw.textbbox((0, 0), line, font=line_fnt, stroke_width=stroke)
            tw = bbox[2] - bbox[0]
        x = max(int(round(28 * scale)), (width - tw) // 2)
        y = start_y + idx * line_h
        shadow_draw.text((x, y + int(round(6 * scale))), line, font=line_fnt, fill=(0, 0, 0, 220), stroke_width=stroke + 2, stroke_fill=(0, 0, 0, 220))
        text_draw.text((x, y), line, font=line_fnt, fill="#FFFFFF", stroke_width=stroke, stroke_fill="#0A0E14")

    shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=max(2, int(round(5 * scale)))))
    combined = Image.alpha_composite(shadow_img, text_img)
    out = Path(out_path)
    combined.save(out, format="PNG")
    return {"path": str(out), "width": width, "height": canvas_h}

