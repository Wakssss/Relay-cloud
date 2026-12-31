"""CutVelo Multi-Clip Montage Builder.

Turns 1-10 uploaded clips or full episodes (from Clip Studio Sources and/or Library Clips)
plus a Music Library track into a beat-synced cinema edit:
- Act 1: Uncut dialogue hook from a chosen source with automatic vocal isolation
  (RNNoise sh.rnnn + dialoguenhance + noise gate on Render; auto-upgrades to MDX-Net if configured)
  and optional glowing Cinzel serif opening-line caption (1st line only).
- Act 2: Automatically hunts & scores the most cinematic, high-contrast, non-duplicate frames
  across all selected clips/episodes (skipping anime OP/ED on long videos) and cuts them onto
  the song's exact beat drop grid in Hopecore Cinema, Square Cinema 1:1, Dark Aura, or Velocity Ramp.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from flask import jsonify, request
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from content import make_cover, metadata, probe
from mini_edit import (
    _decode_mono_f32,
    _encode_args,
    _ffmpeg,
    _has_audio_stream,
    _render_hook_caption_png,
    detect_song_drop,
)


MONTAGE_STYLES = [
    {
        "id": "adaptive_dynamic",
        "name": "Adaptive Engine · Auto-Shift",
        "badge": "Default · Audio-Synced",
        "summary": "Template-minimal high-contrast engine: analyzes your audio's real drops & each clip's tone, then randomly places downloaded VFX transitions & recorded camera shifts with clean keyword captions.",
        "default_hook_music_vol": 32,
        "default_music_vol": 114,
        "default_shots": 15,
    },
    {
        "id": "viral_glow_loop",
        "name": "Viral Glow Loop",
        "badge": "Seamless Loop",
        "summary": "High-contrast luminous HDR light bloom, chromatic & manga impact hits, randomized swipe-up/down, box-expand & split-slice transitions & true end-to-start infinite loop.",
        "default_hook_music_vol": 55,
        "default_music_vol": 115,
        "default_shots": 14,
    },
    {
        "id": "electric_flash_amv",
        "name": "Electric Flash AMV",
        "badge": "New · AE Flash Mix",
        "summary": "Raw intro → electric grade whiplash, crushed silver-cyan/violet bloom, milky white exposure flash decays, box-expand insets, manga ink hits, randomized swipes & hard blackout reverb outro.",
        "default_hook_music_vol": 45,
        "default_music_vol": 115,
        "default_shots": 16,
    },
    {
        "id": "noisy_cinema",
        "name": "Noisy Film Edit",
        "badge": "Noisy · Viral HDR",
        "summary": "Full 9:16 (or 4:3), Act 1 talking hook + captions, natural 1.0x flow, randomized whip/zoom/exposure transitions, punch-in impact hits & seamless loop (exact 1.0x Noisy sound).",
        "default_hook_music_vol": 38,
        "default_music_vol": 112,
        "default_shots": 16,
    },
    {
        "id": "beauty_reflection",
        "name": "Beauty of... HDR",
        "badge": "Intro VFX",
        "summary": "Rotating glossy chrome-glass blade intro with rapid memory flashes & zooming Gothic title, bursting into slow HDR painterly shots with randomized dreamy glide transitions.",
        "default_hook_music_vol": 68,
        "default_music_vol": 115,
        "default_shots": 11,
    },
    {
        "id": "hopecore_cinema",
        "name": "Hopecore Cinema",
        "badge": "Recommended",
        "summary": "Full-screen tall HDR framing, warm golden-hour halation glow, whisper-soft speech bed & randomized smooth glide/bloom beat cuts.",
        "default_hook_music_vol": 14,
        "default_music_vol": 112,
        "default_shots": 18,
    },
    {
        "id": "aura_blackout",
        "name": "Aura Blackout VFX",
        "badge": "Action · HDR",
        "summary": "Randomized blackout/exposure/box-expand/slice transitions, beat zoom cut-ins, manga ink slams & crisp high-contrast HDR cuts.",
        "default_hook_music_vol": 14,
        "default_music_vol": 115,
        "default_shots": 18,
    },
    {
        "id": "square_cinema",
        "name": "Square Cinema 1:1",
        "badge": "Anime Edit",
        "summary": "1:1 square on pure black canvas, cold silver-cyan HDR CC, sharp line-art & randomized AE velocity/box-expand/flash beat cuts.",
        "default_hook_music_vol": 14,
        "default_music_vol": 105,
        "default_shots": 16,
    },
    {
        "id": "dark_aura",
        "name": "Dark Aura / Phonk",
        "badge": "Hard Edit",
        "summary": "Moody high-contrast HDR dark grade, vignette & randomized whip/blackout/chromatic impact transitions on drop beats.",
        "default_hook_music_vol": 12,
        "default_music_vol": 110,
        "default_shots": 18,
    },
    {
        "id": "velocity_drop",
        "name": "Velocity Ramp",
        "badge": "TikTok Edit",
        "summary": "Vivid HDR crisp framing with randomized slow-mo/speed-ramp cuts, directional motion whips & exposure flashes locked to BPM.",
        "default_hook_music_vol": 16,
        "default_music_vol": 105,
        "default_shots": 16,
    },
]
VALID_MONTAGE_STYLES = {s["id"] for s in MONTAGE_STYLES}


def _is_render_constrained() -> bool:
    if os.name == "nt":
        return False
    if str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes"):
        return False
    return bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN")) and not os.environ.get("CUTVELO_HIGH_FPS")


def _target_fps() -> int:
    if os.environ.get("CUTVELO_HIGH_FPS") == "1" or not _is_render_constrained():
        return 60
    return 30


def _studio_rows(store) -> list[dict]:
    try:
        with store.connect() as db:
            rows = db.execute("SELECT body FROM studio ORDER BY rowid DESC").fetchall()
        return [json.loads(r["body"]) for r in rows]
    except Exception:
        return []


def resolve_input_source(store, source_type: str, source_id: str) -> dict | None:
    """Resolve either a Studio Source ('studio') or a Library Clip ('clip') to a local video descriptor."""
    st = str(source_type or "").strip().lower()
    sid = str(source_id or "").strip()
    if not sid:
        return None
    if st == "studio":
        for src in _studio_rows(store):
            if str(src.get("id")) == sid:
                vpath = Path(src.get("video") or "")
                if not vpath.is_file():
                    return None
                info = src.get("info") or {}
                dur = float(info.get("duration") or 0.0)
                if dur <= 0:
                    try:
                        info = probe(vpath)
                        dur = float(info.get("duration") or 0.0)
                    except Exception:
                        return None
                return {
                    "source_type": "studio",
                    "source_id": sid,
                    "name": src.get("name") or src.get("title") or vpath.name,
                    "path": vpath,
                    "duration": round(dur, 2),
                    "width": int(info.get("width") or 1280),
                    "height": int(info.get("height") or 720),
                    "cues": src.get("cues") if isinstance(src.get("cues"), list) else [],
                }
        return None
    if st == "clip":
        clip = store.get(sid)
        if not clip:
            return None
        vpath = Path(clip.get("video") or "")
        if not vpath.is_file():
            return None
        info = clip.get("info") or {}
        dur = float(info.get("duration") or 0.0)
        if dur <= 0:
            try:
                info = probe(vpath)
                dur = float(info.get("duration") or 0.0)
            except Exception:
                return None
        meta = clip.get("metadata") or {}
        return {
            "source_type": "clip",
            "source_id": sid,
            "name": meta.get("youtube_title") or meta.get("title") or clip.get("filename") or vpath.name,
            "path": vpath,
            "duration": round(dur, 2),
            "width": int(info.get("width") or 1080),
            "height": int(info.get("height") or 1920),
            "cues": clip.get("library_transcript") if isinstance(clip.get("library_transcript"), list) else [],
        }
    return None


def _dialogue_bounds(cues: list, total_dur: float) -> tuple[float | None, float | None]:
    """Return (first_speech_start, last_speech_end) from transcript cues, or (None, None)."""
    starts: list[float] = []
    ends: list[float] = []
    for c in cues or []:
        if not isinstance(c, dict):
            continue
        txt = str(c.get("text") or "").strip()
        if not txt:
            continue
        try:
            s0 = max(0.0, float(c.get("start") or 0.0))
            e0 = max(s0, float(c.get("end") or s0))
        except Exception:
            continue
        if total_dur > 0:
            s0 = min(s0, total_dur)
            e0 = min(e0, total_dur)
        starts.append(s0)
        ends.append(e0)
    if not starts or not ends:
        return None, None
    return round(min(starts), 2), round(max(ends), 2)


def _source_quality_meta(w: int, h: int) -> tuple[str, str]:
    """Return (quality_label, quality_warning) for a video source used in 9:16 vertical edits."""
    w, h = int(w or 0), int(h or 0)
    min_side = min(w, h) if (w and h) else 0
    is_landscape = w > h > 0
    if min_side >= 2160 or max(w, h) >= 3840:
        return "4K UHD", ""
    if min_side >= 1080:
        return "1080p HD", ""
    if min_side >= 720:
        if is_landscape:
            return "720p (Soft Crop)", "720p landscape crops to 405×720 in 9:16 — use 1080p+ for razor-sharp edits"
        return "720p HD", ""
    if min_side > 0:
        return f"Low-Res ({min_side}p)", f"Only {w}×{h} (<720p) — replace with 1080p+ HD source"
    return "HD", ""


def list_montage_inputs(store) -> dict:
    """List all locally available Studio Sources and Library Clips usable in the Montage Builder."""
    studio_items = []
    for src in _studio_rows(store):
        vpath = Path(src.get("video") or "")
        if not vpath.is_file():
            continue
        info = src.get("info") or {}
        dur = float(info.get("duration") or 0.0)
        if dur < 2.0:
            continue
        cues = src.get("cues") if isinstance(src.get("cues"), list) else []
        sp_start, sp_end = _dialogue_bounds(cues, dur)
        w = int(info.get("width") or 1280)
        h = int(info.get("height") or 720)
        q_lbl, q_warn = _source_quality_meta(w, h)
        studio_items.append({
            "source_type": "studio",
            "source_id": str(src["id"]),
            "name": str(src.get("name") or src.get("title") or vpath.name),
            "duration": round(dur, 2),
            "width": w,
            "height": h,
            "quality_label": q_lbl,
            "quality_warning": q_warn,
            "has_transcript": len(cues) > 0,
            "cue_count": len(cues),
            "speech_start": sp_start,
            "speech_end": sp_end,
        })

    clip_items = []
    for clip in store.clips():
        if clip.get("state") in ("invalid", "preparing"):
            continue
        vpath = Path(clip.get("video") or "")
        if not vpath.is_file():
            continue
        info = clip.get("info") or {}
        dur = float(info.get("duration") or 0.0)
        if dur < 2.0:
            continue
        cues = clip.get("library_transcript") if isinstance(clip.get("library_transcript"), list) else []
        sp_start, sp_end = _dialogue_bounds(cues, dur)
        meta = clip.get("metadata") or {}
        w = int(info.get("width") or 1080)
        h = int(info.get("height") or 1920)
        q_lbl, q_warn = _source_quality_meta(w, h)
        clip_items.append({
            "source_type": "clip",
            "source_id": str(clip["id"]),
            "name": str(meta.get("youtube_title") or meta.get("title") or clip.get("filename") or vpath.name),
            "filename": str(clip.get("filename") or ""),
            "duration": round(dur, 2),
            "width": w,
            "height": h,
            "quality_label": q_lbl,
            "quality_warning": q_warn,
            "has_transcript": len(cues) > 0,
            "cue_count": len(cues),
            "speech_start": sp_start,
            "speech_end": sp_end,
        })

    return {"studio": studio_items, "clips": clip_items}


def _clean_caption_line(text: str) -> str:
    txt = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(txt) <= 58:
        return txt
    cut = txt[:58].rsplit(" ", 1)[0]
    return (cut or txt[:56]).rstrip(",;:-") + "..."


def suggest_speech_hooks(src: dict, max_results: int = 3) -> list[dict]:
    """Suggest the strongest Act 1 dialogue windows from a Studio episode or Library clip."""
    dur = float(src["duration"])
    cues = src.get("cues") or []
    suggestions: list[dict] = []

    # 1. Transcript-powered iconic speech scoring (when Clip Studio or Library transcript exists)
    clean_cues = []
    for c in cues:
        if not isinstance(c, dict):
            continue
        try:
            s = float(c.get("start", 0))
            e = float(c.get("end", s))
            t = re.sub(r"\s+", " ", str(c.get("text") or "")).strip()
        except (TypeError, ValueError):
            continue
        if t and e > s and s >= 0 and e <= dur + 0.5:
            clean_cues.append((s, e, t))

    if clean_cues:
        # Skip OP/ED on long episodes (>180s)
        lo_t = dur * 0.08 if dur > 180 else 0.0
        hi_t = dur * 0.90 if dur > 180 else dur
        emotional_words = (
            "dream", "friend", "strongest", "never", "forget", "alone", "hurt", "pain",
            "promise", "believe", "protect", "world", "power", "become", "heart", "why",
            "who", "always", "sacrifice", "fear", "hope", "remember", "enough", "fight",
        )
        scored = []
        for i, (s0, e0, t0) in enumerate(clean_cues):
            if s0 < lo_t or s0 > hi_t - 6.0:
                continue
            end_t = e0
            texts = [t0]
            word_count = len(t0.split())
            j = i + 1
            while j < len(clean_cues):
                sj, ej, tj = clean_cues[j]
                if ej - s0 > 18.5:
                    break
                if sj - end_t > 2.6:
                    break
                end_t = ej
                texts.append(tj)
                word_count += len(tj.split())
                j += 1
            span = end_t - s0
            if span < 5.0 and dur > 12.0:
                continue
            joined = " ".join(texts)
            low = joined.lower()
            emo_hits = sum(1 for w in emotional_words if w in low)
            ideal_len_bonus = max(0.0, 1.0 - abs(span - 13.0) / 10.0)
            q_bonus = 0.6 if ("?" in t0 or "!" in joined) else 0.0
            density = min(2.5, word_count / max(span, 1.0))
            score = emo_hits * 1.4 + ideal_len_bonus * 2.0 + density * 0.8 + q_bonus
            scored.append((score, s0, min(dur, end_t + 0.35), t0, joined))

        scored.sort(key=lambda x: x[0], reverse=True)
        for sc, s0, e0, first_line, full_txt in scored:
            if any(abs(s0 - prev["start"]) < 14.0 for prev in suggestions):
                continue
            suggestions.append({
                "start": round(max(0.0, s0 - 0.15), 2),
                "duration": round(max(4.0, min(22.0, e0 - max(0.0, s0 - 0.15))), 2),
                "opening_line": _clean_caption_line(first_line),
                "preview_text": full_txt[:150] + ("…" if len(full_txt) > 150 else ""),
                "reason": "High-impact dialogue window",
            })
            if len(suggestions) >= max_results:
                break

    # 2. Fast audio speech-energy fallback when no transcript is available
    if not suggestions:
        if dur <= 28.0:
            hook_dur = round(max(3.5, min(14.0, dur * 0.55)), 2)
            suggestions.append({
                "start": 0.0,
                "duration": hook_dur,
                "opening_line": "",
                "preview_text": f"Opening speech hook (0.0s – {hook_dur:.1f}s)",
                "reason": "Short clip opening dialogue",
            })
            if dur >= 14.0:
                mid = round(max(0.0, dur * 0.25), 2)
                suggestions.append({
                    "start": mid,
                    "duration": round(min(12.0, dur - mid), 2),
                    "opening_line": "",
                    "preview_text": f"Mid-clip dialogue ({mid:.1f}s – {min(dur, mid + 12.0):.1f}s)",
                    "reason": "Alternate mid-clip dialogue",
                })
        else:
            # Sample 3 windows across the episode (skip OP/ED) and pick steady speech energy
            anchors = [dur * 0.18, dur * 0.42, dur * 0.66, dur * 0.78]
            cand = []
            for a in anchors:
                a0 = max(0.0, min(dur - 16.0, a))
                samples = _decode_mono_f32(src["path"], sr=8000, start=a0, max_seconds=28.0)
                if len(samples) < 8000 * 6:
                    continue
                win = 8000
                n_w = len(samples) // win
                frames = samples[: n_w * win].reshape(n_w, win)
                rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-10)
                # Look for 12s span with clear speech energy (neither silent nor slammed explosion)
                best_off = 0
                best_sc = -1.0
                for off in range(0, max(1, n_w - 12)):
                    seg = rms[off : off + 12]
                    mean_r = float(np.mean(seg))
                    active = float(np.mean(seg > max(0.012, np.percentile(rms, 35))))
                    sc = active * 2.0 + (1.0 if 0.015 <= mean_r <= 0.25 else 0.3)
                    if sc > best_sc:
                        best_sc = sc
                        best_off = off
                cand.append((best_sc, round(a0 + best_off, 2)))
            cand.sort(key=lambda x: x[0], reverse=True)
            for idx, (_, st_sec) in enumerate(cand[:max_results]):
                suggestions.append({
                    "start": st_sec,
                    "duration": 12.5,
                    "opening_line": "",
                    "preview_text": f"Scene {idx + 1} ({int(st_sec // 60)}:{int(st_sec % 60):02d} – {int((st_sec + 12.5) // 60)}:{int((st_sec + 12.5) % 60):02d})",
                    "reason": "Active speech window (no transcript)",
                })

    if not suggestions:
        suggestions.append({
            "start": 0.0,
            "duration": round(min(12.0, max(3.0, dur * 0.5)), 2),
            "opening_line": "",
            "preview_text": "Default opening hook",
            "reason": "Fallback hook window",
        })
    return suggestions[:max_results]


def _grab_small_rgb(video_path: Path, ts: float, w: int = 160, h: int = 90) -> np.ndarray | None:
    """Grab a single tiny 160x90 RGB frame via FFmpeg (< 50 KB RAM)."""
    cmd = [
        _ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{max(0.0, ts):.3f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", f"scale={w}:{h}:flags=fast_bilinear",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    try:
        raw = subprocess.check_output(cmd, timeout=12)
        if len(raw) != w * h * 3:
            return None
        return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
    except Exception:
        return None


def _score_cinematic_frame(rgb: np.ndarray) -> tuple[float, np.ndarray]:
    """Compute a fast Visual Cinema Score + 24-bin color signature for deduplication."""
    f = rgb.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    mean_l = float(np.mean(luma))
    std_l = float(np.std(luma))

    # Reject black fades, white flashes, and flat solid frames
    if mean_l < 22.0 or mean_l > 238.0 or std_l < 16.0:
        return -1.0, np.zeros(24, dtype=np.float32)

    # Color vibrancy / saturation
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    sat = float(np.mean((cmax - cmin) / np.maximum(cmax, 1.0)))

    # Edge sharpness (anime line-art / scenic detail density)
    gx = np.abs(luma[:, 1:] - luma[:, :-1])
    gy = np.abs(luma[1:, :] - luma[:-1, :])
    edge = float(np.mean(gx) + np.mean(gy))

    # Penalize heavy bright text blocks along the very bottom strip (subtitles / credits)
    bottom = luma[int(luma.shape[0] * 0.80) :, :]
    bottom_white_ratio = float(np.mean(bottom > 225.0))
    sub_penalty = 1.6 if bottom_white_ratio > 0.16 else 0.0

    # Ideal cinema luminance (not pitch-dark, not washed out)
    luma_balance = max(0.0, 1.0 - abs(mean_l - 118.0) / 110.0)
    contrast_sc = min(1.5, std_l / 46.0)
    edge_sc = min(1.5, edge / 22.0)
    sat_sc = min(1.5, sat / 0.36)

    score = (
        contrast_sc * 2.2
        + sat_sc * 2.0
        + edge_sc * 1.6
        + luma_balance * 1.4
        - sub_penalty
    )

    # 24-bin normalized RGB color histogram signature for visual diversity
    sig = np.concatenate([
        np.histogram(r, bins=8, range=(0, 256))[0],
        np.histogram(g, bins=8, range=(0, 256))[0],
        np.histogram(b, bins=8, range=(0, 256))[0],
    ]).astype(np.float32)
    sig /= float(np.sum(sig) + 1e-6)
    return round(float(score), 3), sig


def _rgb_to_thumb_b64(rgb: np.ndarray) -> str:
    im = Image.fromarray(rgb)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=68, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def scan_cinematic_shots(
    sources: list[dict],
    target_shots: int = 24,
    beat_sec: float = 0.50,
    exclude_window: tuple[str, str, float, float] | None = None,
    thumb_preview: bool = True,
    seed_offset: int = 0,
    pacing_mode: str = "rapid_beats",
) -> list[dict]:
    """Scan 1-10 episodes/clips and auto-select `target_shots` visually rich, distinct shots."""
    if not sources:
        return []
    target_shots = max(6, min(36, int(target_shots or 24)))
    shot_dur = round(max(0.35, min(1.25, float(beat_sec or 0.50))), 3)

    # Total candidate budget kept Render-friendly (~54 fast single-frame grabs -> ~3-5s)
    total_candidates = max(target_shots * 2, min(64, target_shots * 2 + 12))
    per_src = max(4, math.ceil(total_candidates / len(sources)))

    candidates: list[dict] = []
    for s_idx, src in enumerate(sources):
        dur = float(src["duration"])
        # Skip anime OP/ED on full episodes (>180s)
        lo = dur * 0.09 if dur > 180 else min(0.4, dur * 0.05)
        hi = (dur * 0.89 if dur > 180 else max(lo + 0.5, dur - shot_dur - 0.2))
        span = max(0.5, hi - lo)
        # Small deterministic jitter when user clicks "Rescan" (seed_offset > 0)
        jitter = ((seed_offset * 0.37 + s_idx * 0.19) % 1.0) * (span / max(per_src, 1)) * 0.75

        for k in range(per_src):
            frac = (k + 0.5) / per_src
            ts = lo + frac * span + jitter
            if ts > hi - shot_dur:
                ts = max(lo, hi - shot_dur - 0.1)
            # Avoid overlapping Act 1 speech hook on the exact same source when we have plenty of video
            if exclude_window and dur > 35.0:
                ex_type, ex_id, ex_s, ex_e = exclude_window
                if src["source_type"] == ex_type and src["source_id"] == ex_id:
                    if ex_s - 1.0 <= ts <= ex_e + 1.0:
                        continue
            rgb = _grab_small_rgb(src["path"], ts)
            if rgb is None:
                continue
            score, sig = _score_cinematic_frame(rgb)
            if score < 0:
                continue
            candidates.append({
                "src_idx": s_idx,
                "source_type": src["source_type"],
                "source_id": src["source_id"],
                "source_name": src["name"],
                "start": round(ts, 2),
                "duration": shot_dur,
                "score": score,
                "sig": sig,
                "rgb": rgb,
            })

    if not candidates:
        # Emergency fallback: evenly spaced shots if every frame was unusually dark
        fallback = []
        for i in range(target_shots):
            src = sources[i % len(sources)]
            dur = float(src["duration"])
            ts = round(((i + 0.5) / target_shots) * max(0.5, dur - shot_dur - 0.2), 2)
            fallback.append({
                "source_type": src["source_type"],
                "source_id": src["source_id"],
                "source_name": src["name"],
                "start": ts,
                "duration": shot_dur,
                "score": 1.0,
                "thumb": "",
            })
        return fallback

    # Greedy diversity-aware selection: pick high-scoring frames while avoiding near-duplicate scenes
    ranked = sorted(candidates, key=lambda c: c["score"], reverse=True)
    picked: list[dict] = []
    min_gap = 2.0
    for relax in (0.14, 0.08, 0.0):
        for c in ranked:
            if len(picked) >= target_shots:
                break
            if any(
                p["source_id"] == c["source_id"]
                and p["source_type"] == c["source_type"]
                and abs(p["start"] - c["start"]) < min_gap
                for p in picked
            ):
                continue
            if relax > 0 and any(float(np.sum(np.abs(p["sig"] - c["sig"]))) < relax for p in picked):
                continue
            picked.append(c)
        if len(picked) >= target_shots:
            break

    # If still short (e.g. a single short 10s clip), allow closer spacing to fill target_shots
    if len(picked) < target_shots:
        picked_obj_ids = {id(p) for p in picked}
        for c in ranked:
            if len(picked) >= target_shots:
                break
            if id(c) not in picked_obj_ids:
                picked.append(c)
                picked_obj_ids.add(id(c))

    # Order cleanly: preserve story arc progression across sources (or chronological within 1 source)
    if len(sources) == 1:
        picked.sort(key=lambda c: c["start"])
    else:
        # Interleave sources smoothly while progressing chronologically within each source
        buckets: dict[int, list[dict]] = {}
        for c in picked:
            buckets.setdefault(c["src_idx"], []).append(c)
        for b in buckets.values():
            b.sort(key=lambda c: c["start"])
        ordered: list[dict] = []
        idx_order = sorted(buckets.keys())
        while len(ordered) < len(picked):
            progressed = False
            for s_i in idx_order:
                if buckets[s_i]:
                    ordered.append(buckets[s_i].pop(0))
                    progressed = True
            if not progressed:
                break
        picked = ordered

    # Linger slightly longer on the final emotional payoff shot (+0.55s) or ride major drop bars
    major_pattern = (3, 2, 2, 1, 2, 2, 1, 1, 2)
    use_major = str(pacing_mode or "").strip().lower() == "major_drops"
    result = []
    for idx, c in enumerate(picked):
        if use_major:
            mult = 2 if idx == len(picked) - 1 else major_pattern[idx % len(major_pattern)]
            dur_i = round(max(0.45, min(2.20, shot_dur * mult)), 3)
        else:
            dur_i = round(shot_dur + 0.55, 3) if idx == len(picked) - 1 else shot_dur
        result.append({
            "source_type": c["source_type"],
            "source_id": c["source_id"],
            "source_name": c["source_name"],
            "start": c["start"],
            "duration": dur_i,
            "score": c["score"],
            "thumb": _rgb_to_thumb_b64(c["rgb"]) if thumb_preview else "",
        })
    return result


def _render_beauty_reflection_intro(
    *,
    ffmpeg: str,
    resolved_shots: list[tuple[dict, float, float]],
    title_text: str,
    out_path: Path,
    out_w: int,
    out_h: int,
    fps: int,
    enc_args: list[str],
    threads: str,
    intro_dur: float = 4.80,
) -> float:
    """Render the @vandal.fxx rotating glossy chrome-glass blade reflection intro (0 -> 4.80s)
    using PIL + numpy + FFmpeg (Render 512MB RAM-safe, zero OpenCV dependency):
    - Curved liquid-chrome blade rotating diagonally (-27 deg -> +23 deg) with luminous HDR rim glow
    - Up to 16 rapid memory flashes reflected inside the metallic glass surface
    - Dead-center glowing Gothic/Cinzel title smoothly zooming toward camera into a golden HDR burst
    """
    n_frames = max(24, int(round(intro_dur * fps)))
    n_flashes = min(16, max(4, len(resolved_shots)))

    # 1. Grab crisp vertical HDR memory frames from selected shots
    flash_imgs: list[np.ndarray] = []
    for i in range(n_flashes):
        src_obj, ts, _ = resolved_shots[i % len(resolved_shots)]
        vf_f = (
            f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={out_w}:{out_h},setsar=1,cas=0.48,"
            "curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.92 1/1',"
            "eq=contrast=1.14:saturation=1.22"
        )
        cmd_f = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{ts:.3f}", "-i", str(src_obj["path"]),
            "-frames:v", "1", "-vf", vf_f,
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ]
        try:
            raw = subprocess.check_output(cmd_f, timeout=20)
            if len(raw) >= out_w * out_h * 3:
                arr = np.frombuffer(raw[:out_w * out_h * 3], dtype=np.uint8).reshape(out_h, out_w, 3)
                flash_imgs.append(arr.copy())
        except Exception:
            continue
    if not flash_imgs:
        flash_imgs.append(np.full((out_h, out_w, 3), 24, dtype=np.uint8))

    # 2. Pre-build glossy chrome blade mask + luminous champagne-white HDR rim bevel (scaled to out_w)
    bw, bh = int(round(out_w * 2.04)), int(round(out_h * 0.52))
    pad_y = int(round(bh * 0.19))
    rad = int(round(bh * 0.31))
    outer_pil = Image.new("L", (bw, bh), 0)
    ImageDraw.Draw(outer_pil).rounded_rectangle([int(bw * 0.11), pad_y, bw + 180, bh - pad_y], radius=rad, fill=255)
    outer_pil = outer_pil.filter(ImageFilter.GaussianBlur(radius=2))

    rim_core = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    dc = ImageDraw.Draw(rim_core)
    gx0, gy0, gx1, gy1 = int(bw * 0.20), pad_y + int(bh * 0.135), bw + 140, bh - pad_y - int(bh * 0.135)
    dc.rounded_rectangle([int(bw * 0.11) + 2, pad_y + 2, bw + 170, bh - pad_y - 2], radius=rad - 2, outline=(255, 250, 232, 255), width=max(6, int(out_w * 0.011)))
    dc.rounded_rectangle([gx0, gy0, gx1, gy1], radius=max(20, int(bh * 0.175)), outline=(255, 248, 230, 240), width=max(4, int(out_w * 0.007)))

    rim_halo = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    dh = ImageDraw.Draw(rim_halo)
    dh.rounded_rectangle([int(bw * 0.11) + 4, pad_y + 4, bw + 170, bh - pad_y - 4], radius=rad - 4, outline=(255, 212, 145, 210), width=max(12, int(out_w * 0.022)))
    dh.rounded_rectangle([gx0, gy0, gx1, gy1], radius=max(20, int(bh * 0.175)), outline=(255, 220, 165, 185), width=max(8, int(out_w * 0.014)))

    rim_combined = Image.alpha_composite(
        rim_halo.filter(ImageFilter.GaussianBlur(radius=max(10, int(out_w * 0.022)))),
        rim_core.filter(ImageFilter.GaussianBlur(radius=max(2, int(out_w * 0.004)))),
    )

    # 3. Pre-build centered Gothic/Cinzel glowing title logo
    fonts_dir = Path(__file__).resolve().parent / "fonts"
    goth_ttf = fonts_dir / "UnifrakturMaguntia.ttf"
    cinzel_ttf = fonts_dir / "Cinzel-Bold.ttf"
    font_path = goth_ttf if goth_ttf.is_file() else (cinzel_ttf if cinzel_ttf.is_file() else None)

    clean_title = re.sub(r"[^\x20-\x7E]", "", str(title_text or "")).strip().upper()
    if not clean_title:
        clean_title = "CINEMA"
    words = clean_title.split()
    if len(words) >= 2:
        mid = max(1, len(words) // 2)
        lines = [" ".join(words[:mid]), " ".join(words[mid:])]
    else:
        lines = [clean_title[:16]]

    lw, lh = int(round(out_w * 0.92)), int(round(out_h * 0.34))
    base_fs = max(38, int(round(out_w * (0.175 if max(len(x) for x in lines) <= 7 else 0.125))))
    try:
        font = ImageFont.truetype(str(font_path), base_fs) if font_path else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()

    logo_shadow = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    logo_glow = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    logo_fg = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    ds, dg, df = ImageDraw.Draw(logo_shadow), ImageDraw.Draw(logo_glow), ImageDraw.Draw(logo_fg)
    line_step = int(base_fs * 1.05)
    start_y = max(10, (lh - line_step * len(lines)) // 2)
    for li, txt in enumerate(lines):
        bb = df.textbbox((0, 0), txt, font=font)
        tx = (lw - (bb[2] - bb[0])) // 2 - bb[0]
        ty = start_y + li * line_step
        ds.text((tx, ty + 4), txt, font=font, fill=(6, 1, 1, 245))
        dg.text((tx, ty), txt, font=font, fill=(245, 58, 32, 185))
        df.text((tx, ty), txt, font=font, fill=(242, 76, 48, 255))

    logo_rgba = Image.alpha_composite(
        Image.alpha_composite(
            logo_shadow.filter(ImageFilter.GaussianBlur(radius=10)),
            logo_glow.filter(ImageFilter.GaussianBlur(radius=18)),
        ),
        logo_fg,
    )

    # 4. Pre-compute warm blurred dark backdrops & vignette
    dark_bgs = []
    for arr in flash_imgs:
        sm = Image.fromarray(arr).resize((max(32, out_w // 8), max(32, out_h // 8)), Image.Resampling.BILINEAR)
        sm = sm.filter(ImageFilter.GaussianBlur(radius=5)).resize((out_w, out_h), Image.Resampling.BILINEAR)
        b_np = np.asarray(sm, dtype=np.float32) * (1.0 / 255.0)
        b_np[:, :, 0] *= 0.28
        b_np[:, :, 1] *= 0.21
        b_np[:, :, 2] *= 0.16
        dark_bgs.append(b_np)

    first_shot_f32 = flash_imgs[0].astype(np.float32) * (1.0 / 255.0)

    # 5. Stream intro frames straight into FFmpeg
    ff_cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{out_w}x{out_h}", "-r", str(fps), "-i", "pipe:0",
        *enc_args, "-pix_fmt", "yuv420p", "-r", str(fps), "-video_track_timescale", "30000",
        "-threads", threads, "-an", str(out_path),
    ]
    proc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None

    try:
        for fi in range(n_frames):
            p = fi / max(1, n_frames - 1)
            pe = p * p * (3.0 - 2.0 * p)
            fidx = min(len(flash_imgs) - 1, int(p * len(flash_imgs)))
            mem = flash_imgs[fidx].astype(np.float32) * (1.0 / 255.0)
            bg = dark_bgs[fidx]

            angle = 27.0 - 50.0 * pe
            b_scale = 0.88 + 0.44 * pe + (0.60 * max(0.0, (p - 0.88) / 0.12) ** 2)
            rw, rh = max(16, int(round(bw * b_scale))), max(16, int(round(bh * b_scale)))

            m_rot = outer_pil.resize((rw, rh), Image.Resampling.BILINEAR).rotate(angle, resample=Image.Resampling.BILINEAR, expand=True)
            r_rot = rim_combined.resize((rw, rh), Image.Resampling.BILINEAR).rotate(angle, resample=Image.Resampling.BILINEAR, expand=True)

            # Center-paste mask & rim onto out_w x out_h canvas
            m_canvas = Image.new("L", (out_w, out_h), 0)
            r_canvas = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
            ox = (out_w - m_rot.width) // 2 + int(out_w * 0.06)
            oy = (out_h - m_rot.height) // 2
            m_canvas.paste(m_rot, (ox, oy))
            r_canvas.paste(r_rot, (ox, oy))

            m_np = (np.asarray(m_canvas, dtype=np.float32) * (1.0 / 255.0))[:, :, None]
            r_np = np.asarray(r_canvas, dtype=np.float32) * (1.0 / 255.0)
            r_add = r_np[:, :, :3] * r_np[:, :, 3:4]

            # Liquid chrome reflection inside blade + luminous rim flare
            mem_refl = np.clip(mem * 0.78 + 0.11, 0.0, 1.0)
            comp = np.clip(bg * (1.0 - m_np) + mem_refl * m_np + r_add * 0.95, 0.0, 1.0)

            # Zooming Gothic/Cinzel center title
            l_scale = 0.46 + 0.72 * (p ** 1.35)
            tlw, tlh = max(16, int(round(lw * l_scale))), max(16, int(round(lh * l_scale)))
            l_res = np.asarray(logo_rgba.resize((tlw, tlh), Image.Resampling.BILINEAR), dtype=np.float32) * (1.0 / 255.0)
            l_alpha_mul = min(1.0, p / 0.06) * (1.0 - max(0.0, (p - 0.92) / 0.08))
            x0, y0 = (out_w - tlw) // 2, (out_h - tlh) // 2
            sx0, sy0 = max(0, -x0), max(0, -y0)
            dx0, dy0 = max(0, x0), max(0, y0)
            cwl, chl = min(tlw - sx0, out_w - dx0), min(tlh - sy0, out_h - dy0)
            if cwl > 0 and chl > 0:
                patch = l_res[sy0:sy0 + chl, sx0:sx0 + cwl]
                al = patch[:, :, 3:4] * l_alpha_mul
                comp[dy0:dy0 + chl, dx0:dx0 + cwl] = comp[dy0:dy0 + chl, dx0:dx0 + cwl] * (1.0 - al) + patch[:, :, :3] * al

            # Final golden HDR bloom burst into Shot 1
            if p > 0.92:
                bp = (p - 0.92) / 0.08
                bp_e = bp * bp * (3.0 - 2.0 * bp)
                comp = np.clip(comp * (1.0 - bp_e) + first_shot_f32 * bp_e + math.sin(bp * math.pi) * 0.34, 0.0, 1.0)

            proc.stdin.write(np.clip(comp * 255.0, 0, 255).astype(np.uint8).tobytes())
    finally:
        proc.stdin.close()
        rc = proc.wait(timeout=120)
    if rc != 0 or not out_path.is_file():
        raise ValueError(f"Beauty Reflection intro render failed (rc={rc})")
    return round(n_frames / fps, 3)


_WHIP_TRANSITION_POOL = (
    "slideup",
    "slidedown",
    "smoothup",
    "smoothdown",
    "slideleft",
    "slideright",
    "zoomin",
    "rectcrop",
    "vuslice",
    "vdslice",
    "fadewhite",
    "hblur",
)
_VERTICAL_WHIPS = frozenset({"slideup", "slidedown", "smoothup", "smoothdown", "vuslice", "vdslice"})
_HORIZONTAL_WHIPS = frozenset({"slideleft", "slideright", "smoothleft", "smoothright", "hblur", "hlslice", "hrslice"})

# Style-curated randomized xfade transition pools so EVERY render across ALL presets feels uniquely edited
_STYLE_TRANSITION_POOLS: dict[str, tuple[str, ...]] = {
    "viral_glow_loop": (
        "slideup", "slideup", "slidedown", "slidedown",
        "smoothup", "smoothdown",
        "slideleft", "slideright",
        "zoomin", "rectcrop", "vuslice", "fadewhite", "hblur",
    ),
    "electric_flash_amv": (
        "fadewhite", "fadewhite", "fadewhite",
        "rectcrop", "rectcrop",
        "vuslice", "vdslice",
        "hblur", "hblur",
        "zoomin", "slideup", "slidedown", "slideleft", "slideright",
    ),
    "noisy_cinema": (
        "zoomin", "zoomin", "fadewhite", "slideup", "slidedown",
        "hblur", "rectcrop", "smoothup", "smoothdown", "slideleft",
    ),
    "aura_blackout": (
        "fadeblack", "fadeblack", "fadewhite", "zoomin",
        "vuslice", "rectcrop", "slideup", "slidedown", "hblur",
    ),
    "square_cinema": (
        "rectcrop", "rectcrop", "fadewhite", "fadewhite",
        "vuslice", "hblur", "slideup", "slidedown", "zoomin", "slideleft", "slideright",
    ),
    "dark_aura": (
        "fadeblack", "fadeblack", "fadewhite", "zoomin",
        "hblur", "slideleft", "slideright", "slideup", "slidedown", "rectcrop",
    ),
    "velocity_drop": (
        "slideup", "slidedown", "slideleft", "slideright",
        "zoomin", "hblur", "vuslice", "rectcrop", "fadewhite",
    ),
    "hopecore_cinema": (
        "smoothup", "smoothdown", "smoothleft", "smoothright",
        "fadewhite", "hblur", "dissolve", "zoomin",
    ),
    "beauty_reflection": (
        "smoothup", "smoothdown", "dissolve", "dissolve",
        "fadewhite", "hblur", "horzopen", "vertopen",
    ),
}

# Style-curated per-shot randomized AE micro-FX pools (exposure flash decay, manga ink hit, chromatic snap, punch zoom, velocity blur)
_STYLE_SHOT_FX_POOLS: dict[str, tuple[str, ...]] = {
    "viral_glow_loop": ("punch_zoom", "punch_zoom", "exposure_flash", "chromatic_hit", "manga_ink", "velocity_blur", "clean"),
    "electric_flash_amv": ("exposure_flash", "exposure_flash", "manga_ink", "manga_ink", "punch_zoom", "chromatic_hit", "velocity_blur", "clean"),
    "noisy_cinema": ("punch_zoom", "punch_zoom", "exposure_flash", "chromatic_hit", "clean", "clean"),
    "aura_blackout": ("blackout_snap", "blackout_snap", "exposure_flash", "manga_ink", "chromatic_hit", "punch_zoom"),
    "square_cinema": ("exposure_flash", "manga_ink", "punch_zoom", "velocity_blur", "chromatic_hit", "clean"),
    "dark_aura": ("blackout_snap", "chromatic_hit", "manga_ink", "exposure_flash", "punch_zoom", "clean"),
    "velocity_drop": ("velocity_blur", "velocity_blur", "punch_zoom", "exposure_flash", "chromatic_hit", "clean"),
    "hopecore_cinema": ("exposure_flash", "clean", "clean", "clean", "velocity_blur"),
    "beauty_reflection": ("exposure_flash", "velocity_blur", "clean", "clean", "clean"),
}


def _pick_randomized_transitions(style_id: str, count: int, rng: random.Random | None = None) -> list[str]:
    """Generate a fresh per-render randomized sequence of AE-style xfade transitions tailored to the preset.
    Never repeats the same transition twice in a row.
    """
    r = rng or random.SystemRandom()
    if count <= 0:
        return []
    pool = _STYLE_TRANSITION_POOLS.get(style_id, _WHIP_TRANSITION_POOL)
    chosen: list[str] = []
    for i in range(count):
        prev = chosen[-1] if chosen else ""
        if i == 0 and style_id in ("viral_glow_loop", "electric_flash_amv", "aura_blackout"):
            # Make the Act 1 -> Act 2 drop cut punchy & iconic
            drop_pool = ("fadewhite", "vuslice", "zoomin", "slideup", "rectcrop")
            cands = [t for t in drop_pool if t != prev]
        elif i == count - 1 and style_id == "viral_glow_loop":
            cands = [t for t in ("slideup", "slidedown", "zoomin", "smoothup") if t != prev]
        else:
            cands = [t for t in pool if t != prev]
        chosen.append(r.choice(cands or list(pool)))
    return chosen


def _pick_randomized_whip_transitions(count: int, rng: random.Random | None = None) -> list[str]:
    """Backward-compatible wrapper for Viral Glow Loop randomized transitions."""
    return _pick_randomized_transitions("viral_glow_loop", count, rng=rng)


def _pick_randomized_shot_fx(style_id: str, count: int, rng: random.Random | None = None) -> list[str]:
    """Roll a fresh per-shot AE impact micro-FX sequence for Act 2 so no two renders feel identical."""
    r = rng or random.SystemRandom()
    if count <= 0:
        return []
    pool = _STYLE_SHOT_FX_POOLS.get(style_id, ("punch_zoom", "exposure_flash", "clean"))
    chosen: list[str] = []
    for i in range(count):
        prev = chosen[-1] if chosen else ""
        if i == 0:
            # First beat drop shot always hits hard
            if style_id == "electric_flash_amv":
                fx = r.choice(("exposure_flash", "manga_ink", "chromatic_hit"))
            elif style_id in ("hopecore_cinema", "beauty_reflection"):
                fx = "exposure_flash"
            else:
                fx = r.choice(("punch_zoom", "exposure_flash", "chromatic_hit"))
            chosen.append(fx)
            continue
        # Avoid back-to-back heavy ink/chromatic spam
        heavy = {"manga_ink", "chromatic_hit", "exposure_flash"}
        cands = [fx for fx in pool if not (prev in heavy and fx == prev)]
        chosen.append(r.choice(cands or list(pool)))
    return chosen


def _build_electric_typewriter_filters(
    *,
    clean_cap: str,
    td: Path,
    out_w: int,
    out_h: int,
    h_dur: float,
    cap_style: str,
    is_square: bool = False,
) -> list[str]:
    """Build Kashimo-style opening typewriter pill caption (0..whip_t) + giant center serif impact word (whip_t..h_dur)."""
    filters: list[str] = []
    if not clean_cap:
        return filters
    try:
        from caption_styles import font_for_style
        dt_font = font_for_style(cap_style) or font_for_style("doom_editorial") or font_for_style("cinema_serif")
        if not dt_font or not dt_font.is_file():
            return filters
        font_copy = td / "elec-cap-font.ttf"
        shutil.copyfile(dt_font, font_copy)
        esc_font = str(font_copy).replace("\\", "/").replace(":", "\\:")
        scale_f = out_w / 1080.0
        whip_t = round(max(0.85, h_dur * 0.66), 3)

        # Phase 1 (0..whip_t): compact bottom-center letter-by-letter typewriter inside a tight black pill
        tw_text = clean_cap[:48]
        n_chars = len(tw_text)
        step = 1 if n_chars <= 16 else max(2, n_chars // 12)
        prefixes = [tw_text[:k] for k in range(1, n_chars + 1, step)]
        if prefixes and prefixes[-1] != tw_text:
            prefixes.append(tw_text)
        n_steps = max(1, len(prefixes))
        type_span = max(0.35, whip_t * 0.68)
        tw_fs = max(18, round(30 * scale_f))
        tw_pad = max(5, round(8 * scale_f))
        tw_y = round(out_h * (0.725 if is_square else 0.785))
        for si, ptxt in enumerate(prefixes):
            t0 = round((si / n_steps) * type_span, 3)
            t1 = round(((si + 1) / n_steps) * type_span, 3) if si < n_steps - 1 else whip_t
            tf = td / f"tw_{si}.txt"
            tf.write_text(ptxt, encoding="utf-8")
            esc_tf = str(tf).replace("\\", "/").replace(":", "\\:")
            filters.append(
                f"drawtext=fontfile='{esc_font}':textfile='{esc_tf}':expansion=none:"
                f"fontsize={tw_fs}:fontcolor=white:box=1:boxcolor=black@0.88:boxborderw={tw_pad}:"
                f"x=(w-text_w)/2:y={tw_y}-(text_h/2):enable='between(t,{t0:.3f},{t1:.3f})'"
            )

        # Phase 2 (whip_t..h_dur): giant bold uppercase center impact word slam right before the beat drop
        words = [w for w in clean_cap.split() if w.strip()]
        impact_word = (words[-1] if len(words) >= 2 else clean_cap).upper()[:18]
        if impact_word:
            itf = td / "tw_impact.txt"
            itf.write_text(impact_word, encoding="utf-8")
            esc_itf = str(itf).replace("\\", "/").replace(":", "\\:")
            imp_fs = max(46, min(round(126 * scale_f), round((out_w * 0.82) / max(3, len(impact_word) * 0.56))))
            bw = max(3, round(6 * scale_f))
            filters.append(
                f"drawtext=fontfile='{esc_font}':textfile='{esc_itf}':expansion=none:"
                f"fontsize={imp_fs}:fontcolor=white@0.96:borderw={bw}:bordercolor=black@0.95:"
                f"shadowcolor=0xA855F7@0.85:shadowx=0:shadowy=0:"
                f"x=(w-text_w)/2:y=(h-text_h)/2:enable='gte(t,{whip_t:.3f})'"
            )
    except Exception:
        return []
    return filters


def _join_parts_with_xfade(
    *,
    ffmpeg: str,
    part_specs: list[tuple[Path, float]],
    transitions: list[str],
    out_path: Path,
    fps: int,
    enc_args: list[str],
    threads: str,
    td: Path,
    xf_dur: float = 0.14,
    wm_png: dict | None = None,
    blackout_tail_sec: float = 0.0,
    square_mask: bool = False,
) -> tuple[Path, float]:
    """Join rendered video parts using overlapping FFmpeg xfade transitions in low-RAM batches (<=4 inputs per pass).
    Pins optional wm_png stationary on the final pass and optionally appends a hard pure-black reverb outro via tpad.
    Returns (merged_video_path, exact_duration_sec).
    """
    if not part_specs:
        raise ValueError("No video parts to join.")
    if len(part_specs) == 1 and not wm_png and blackout_tail_sec <= 0.0:
        shutil.copyfile(part_specs[0][0], out_path)
        return out_path, float(part_specs[0][1])

    def _merge_batch(
        batch_specs: list[tuple[Path, float]],
        batch_trs: list[str],
        dest: Path,
        apply_wm: dict | None = None,
        tail_black: float = 0.0,
        apply_sq_mask: bool = False,
    ) -> tuple[Path, float]:
        if len(batch_specs) == 1 and not apply_wm and tail_black <= 0.0 and not apply_sq_mask:
            return batch_specs[0]
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        for p, _ in batch_specs:
            cmd += ["-i", str(p)]
        wm_idx = None
        if apply_wm:
            wm_idx = len(batch_specs)
            cmd += ["-loop", "1", "-i", str(apply_wm["path"])]
        fc: list[str] = []
        for i in range(len(batch_specs)):
            fc.append(f"[{i}:v]settb=1/30000,fps={fps},format=yuv420p,setsar=1[v{i}]")
        cur_lbl = "[v0]"
        cur_dur = float(batch_specs[0][1])
        for i in range(1, len(batch_specs)):
            nxt_dur = float(batch_specs[i][1])
            tr = batch_trs[i - 1] if (i - 1) < len(batch_trs) else "slideup"
            d_xf = round(max(0.06, min(xf_dur, cur_dur * 0.35, nxt_dur * 0.35)), 3)
            offset = round(max(0.04, cur_dur - d_xf), 3)
            out_lbl = f"[vx{i}]"
            fc.append(
                f"{cur_lbl}[v{i}]xfade=transition={tr}:duration={d_xf:.3f}:offset={offset:.3f}{out_lbl}"
            )
            cur_lbl = out_lbl
            cur_dur = round(offset + nxt_dur, 3)
        if apply_sq_mask:
            fc.append(
                f"{cur_lbl}drawbox=x=0:y=0:w=iw:h=(ih-iw)/2:color=black:t=fill,"
                "drawbox=x=0:y=(ih+iw)/2:w=iw:h=(ih-iw)/2:color=black:t=fill[vsq]"
            )
            cur_lbl = "[vsq]"
        pad_op = f"tpad=stop_mode=add:stop_duration={tail_black:.3f}:color=black," if tail_black > 0.02 else ""
        if wm_idx is not None:
            fc.append(f"{cur_lbl}[{wm_idx}:v]overlay=0:0:shortest=1,{pad_op}format=yuv420p[vout]")
        else:
            fc.append(f"{cur_lbl}{pad_op}format=yuv420p[vout]")
        if tail_black > 0.02:
            cur_dur = round(cur_dur + tail_black, 3)
        cmd += [
            "-filter_complex", ";".join(fc),
            "-map", "[vout]",
            *enc_args,
            "-r", str(fps), "-video_track_timescale", "30000",
            "-threads", threads, "-an", str(dest),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if res.returncode != 0 or not dest.is_file():
            raise ValueError(f"Transition merge failed: {(res.stderr or '')[:220]}")
        return dest, cur_dur

    # Hierarchical low-RAM batch merge (max 4 inputs decoded simultaneously)
    cur_specs = list(part_specs)
    cur_trs = list(transitions)
    level = 0
    while len(cur_specs) > 1 or (level == 0 and (wm_png or blackout_tail_sec > 0.02)):
        next_specs: list[tuple[Path, float]] = []
        next_trs: list[str] = []
        batch_size = 4
        for start_i in range(0, len(cur_specs), batch_size):
            end_i = min(len(cur_specs), start_i + batch_size)
            sub_specs = cur_specs[start_i:end_i]
            sub_trs = cur_trs[start_i : max(start_i, end_i - 1)]
            is_final_merge = (start_i == 0 and end_i == len(cur_specs))
            dest = out_path if is_final_merge else (td / f"xf_l{level}_{start_i}.mp4")
            merged_p, merged_d = _merge_batch(
                sub_specs,
                sub_trs,
                dest,
                apply_wm=(wm_png if is_final_merge else None),
                tail_black=(blackout_tail_sec if is_final_merge else 0.0),
                apply_sq_mask=(square_mask if is_final_merge else False),
            )
            next_specs.append((merged_p, merged_d))
            if end_i < len(cur_specs) and (end_i - 1) < len(cur_trs):
                next_trs.append(cur_trs[end_i - 1])
        cur_specs = next_specs
        cur_trs = next_trs
        level += 1
        if len(cur_specs) == 1:
            break
    return cur_specs[0][0], cur_specs[0][1]


def _build_shot_micro_fx(
    *,
    shot_fx: str,
    transition_in: str,
    transition_out: str,
    shot_dur: float,
    is_hook: bool,
) -> list[str]:
    """Build per-shot randomized AE micro-FX (milky white exposure decay, 2-frame manga ink hit,
    chromatic RGB hit, directional swipe motion blur, blackout snap).
    """
    fx_list: list[str] = []
    if not is_hook:
        if transition_in in _VERTICAL_WHIPS:
            fx_list.append("avgblur=sizeX=1:sizeY=22:enable='lt(t,0.12)'")
        elif transition_in in _HORIZONTAL_WHIPS:
            fx_list.append("avgblur=sizeX=22:sizeY=1:enable='lt(t,0.12)'")

        if shot_fx == "exposure_flash":
            # Signature Kashimo milky white exposure blowout decaying smoothly over ~0.18s
            fx_list.append("fade=t=in:st=0:d=0.18:color=white")
        elif shot_fx == "manga_ink":
            # Signature 2-frame stark black-on-white manga ink-threshold impact frame
            fx_list.append("lutyuv=y='if(gt(val,128),248,14)':u=128:v=128:enable='lt(t,0.068)'")
            fx_list.append("fade=t=in:st=0.065:d=0.10:color=white")
        elif shot_fx == "chromatic_hit":
            # Signature Gojo 2-frame chromatic negate + RGB shift hit
            fx_list.append("negate=enable='lt(t,0.055)'")
            fx_list.append("rgbashift=rh=-10:bh=10:enable='lt(t,0.095)'")
        elif shot_fx == "velocity_blur":
            fx_list.append("avgblur=sizeX=18:sizeY=18:enable='lt(t,0.10)'")
        elif shot_fx == "blackout_snap":
            fx_list.append("drawbox=x=0:y=0:w=iw:h=ih:color=black@1.0:t=fill:enable='lt(t,0.055)'")
        elif shot_fx == "punch_zoom":
            fx_list.append("fade=t=in:st=0:d=0.09:color=white")

    if transition_out and shot_dur > 0.24:
        out_st = round(max(0.08, shot_dur - 0.11), 3)
        if transition_out in _VERTICAL_WHIPS:
            fx_list.append(f"avgblur=sizeX=1:sizeY=20:enable='gte(t,{out_st:.3f})'")
        elif transition_out in _HORIZONTAL_WHIPS:
            fx_list.append(f"avgblur=sizeX=20:sizeY=1:enable='gte(t,{out_st:.3f})'")
    return fx_list


def _shot_video_filter(
    style_id: str,
    src_w: int,
    src_h: int,
    out_w: int,
    out_h: int,
    fps: int,
    seg_idx: int = 0,
    is_hook: bool = False,
    fade_in: float = 0.0,
    fade_out_st: float | None = None,
    fade_out_d: float = 0.70,
    shot_dur: float = 1.20,
    aspect_mode: str = "full_916",
    transition_in: str = "",
    transition_out: str = "",
    shot_fx: str = "",
    speed_override: float | None = None,
    camera_shift: dict | None = None,
    adaptive_grade: tuple[str, float] | None = None,
) -> tuple[str, bool]:
    """Build Studio HDR-Enhanced FFmpeg video filter for Act 1 hook or Act 2 shots.
    Every preset applies AMD CAS Contrast-Adaptive Sharpening + HDR dynamic-range tone curve +
    per-render randomized AE impact micro-FX & directional motion blur.
    Returns (filter_string, needs_filter_complex).
    """
    is_landscape = src_w > src_h
    hdr_core = "cas=0.48,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.92 1/1'"
    micro_fx = _build_shot_micro_fx(
        shot_fx=shot_fx,
        transition_in=transition_in,
        transition_out=transition_out,
        shot_dur=shot_dur,
        is_hook=is_hook,
    )

    if style_id == "adaptive_dynamic":
        # Non-template Adaptive Engine: auto-calibrated high-contrast grade + audio-accustomed camera shifts
        from transition_engine import compile_camera_shift_filter
        fw = (out_w // 2) * 2
        fh = (out_h // 2) * 2
        if camera_shift and not is_hook:
            frame_op, shift_fx = compile_camera_shift_filter(camera_shift, fw, fh, shot_dur)
        else:
            if is_hook:
                zw = (int(round(fw * 1.08)) // 2) * 2
                zh = (int(round(fh * 1.08)) // 2) * 2
                z_d = round(max(0.5, shot_dur), 3)
                frame_op = (
                    f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop=w='max(2,trunc({fw}*(1.06-0.06*min(t/{z_d:.3f},1))/2)*2)':"
                    f"h='max(2,trunc({fh}*(1.06-0.06*min(t/{z_d:.3f},1))/2)*2)':"
                    f"x='(iw-ow)/2':y='(ih-oh)/2',scale={fw}:{fh}:flags=lanczos,setsar=1"
                )
            else:
                frame_op = f"scale={fw}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,crop={fw}:{fh},setsar=1"
            shift_fx = []
        grade_str, bloom_op = adaptive_grade or (
            "cas=0.58,curves=master='0/0 0.15/0.07 0.50/0.51 0.82/0.92 1/1',"
            "eq=contrast=1.22:saturation=1.18:brightness=0.008:gamma=1.02,unsharp=5:5:0.78:5:5:0.0",
            0.30,
        )
        all_fx = list(shift_fx) + [f for f in micro_fx if f not in shift_fx]
        if is_hook and shot_dur > 0.45:
            imp_a = round(max(0.10, shot_dur - 0.085), 3)
            all_fx.append(f"rgbashift=rh=-9:bh=9:enable='gte(t,{imp_a:.3f})'")
        fx_tail = ("," + ",".join(all_fx)) if all_fx else ""
        base = (
            f"{frame_op},{grade_str},"
            f"split=2[adb][adh];[adh]scale=iw/4:ih/4:flags=fast_bilinear,lutyuv=y='if(gt(val,155),(val-155)*2.2,0)':u=128:v=128,gblur=sigma=5.0,scale={fw}:{fh}:flags=bilinear[adg];"
            f"[adb][adg]blend=c0_mode=screen:c0_opacity={bloom_op:.2f}:c1_mode=normal:c2_mode=normal{fx_tail},vignette=PI/4.6"
        )
        use_fc = True
    elif style_id == "viral_glow_loop":
        # High-contrast luminous HDR light-bloom + chromatic drop impact + randomized whip/box/flash FX!
        fw = (out_w // 2) * 2
        fh = (out_h // 2) * 2
        zw = (int(round(fw * 1.18)) // 2) * 2
        zh = (int(round(fh * 1.18)) // 2) * 2
        if not is_hook and (shot_fx == "punch_zoom" or transition_in == "zoomin" or seg_idx == 0):
            shake_x = f"(iw-ow)/2+if(lt(t,0.16),10*sin(56*t)*exp(-14*t),0)"
            shake_y = f"(ih-oh)/2+if(lt(t,0.16),8*cos(50*t)*exp(-14*t),0)"
            frame_op = (
                f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=w='if(lt(t,0.18),{fw}*(1.16-0.16*t/0.18),{fw})':"
                f"h='if(lt(t,0.18),{fh}*(1.16-0.16*t/0.18),{fh})':"
                f"x='clip({shake_x},0,iw-ow)':y='clip({shake_y},0,ih-oh)',"
                f"scale={fw}:{fh}:flags=lanczos,setsar=1"
            )
        else:
            frame_op = f"scale={fw}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,crop={fw}:{fh},setsar=1"

        mb_filters = list(micro_fx)
        # Signature 2-frame chromatic impact flash right on the Act 1 -> Act 2 beat drop!
        if is_hook and shot_dur > 0.45:
            imp_a = round(max(0.10, shot_dur - 0.095), 3)
            imp_b = round(max(0.10, shot_dur - 0.030), 3)
            mb_filters.append(f"negate=enable='between(t,{imp_a:.3f},{imp_b:.3f})'")
            mb_filters.append(f"rgbashift=rh=-10:bh=10:enable='gte(t,{imp_a:.3f})'")

        mb_tail = ("," + ",".join(mb_filters)) if mb_filters else ""
        glow_curve = "cas=0.58,curves=master='0/0 0.14/0.06 0.50/0.50 0.80/0.91 1/1'"
        base = (
            f"{frame_op},{glow_curve},"
            "eq=contrast=1.20:saturation=1.22:brightness=0.006:gamma=1.03,unsharp=5:5:0.75:5:5:0.0,"
            f"split=2[hb][hh];[hh]scale=iw/4:ih/4:flags=fast_bilinear,lutyuv=y='if(gt(val,155),(val-155)*2.3,0)':u=128:v=128,gblur=sigma=5.0,scale={fw}:{fh}:flags=bilinear[hg];"
            f"[hb][hg]blend=c0_mode=screen:c0_opacity=0.32:c1_mode=normal:c2_mode=normal{mb_tail},vignette=PI/4.5"
        )
        use_fc = True
    elif style_id == "electric_flash_amv":
        # Kashimo-inspired AE Flash Mix:
        # - Full 9:16 OR crisp 1:1 Square on pure black (when aspect_mode == cinema_43)
        # - Act 1: Clean raw anime intro with gentle zoom-in -> violent electric silver/cyan-violet grade whiplash!
        # - Act 2: Crushed deep ink blacks, cold silver midtones, selective electric bloom + milky exposure decay & manga ink hits!
        is_sq = str(aspect_mode or "full_916").strip().lower() == "cinema_43"
        fw = (min(out_w, out_h) // 2) * 2 if is_sq else (out_w // 2) * 2
        fh = fw if is_sq else (out_h // 2) * 2
        y_pad = max(0, (out_h - fh) // 2) if is_sq else 0
        pad_tail = f",pad={out_w}:{out_h}:(ow-iw)/2:{y_pad}:color=black,setsar=1" if is_sq else ""

        elec_curve = "cas=0.62,curves=master='0/0 0.18/0.04 0.50/0.48 0.78/0.92 1/1'"
        elec_grade = (
            f"{elec_curve},colorbalance=bs=0.04:bm=0.05:bh=0.10:rs=-0.03:rm=-0.02:rh=0.04,"
            "eq=contrast=1.28:saturation=0.58:brightness=0.01:gamma=1.02,unsharp=5:5:0.85:5:5:0.0"
        )

        if is_hook:
            whip_t = round(max(0.85, shot_dur * 0.66), 3)
            zw = (int(round(fw * 1.14)) // 2) * 2
            zh = (int(round(fh * 1.14)) // 2) * 2
            z_dur = round(max(0.5, shot_dur), 3)
            zoom_in = (
                f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=w='if(lt(t,{z_dur:.3f}),{fw}*(1.12-0.12*t/{z_dur:.3f}),{fw})':"
                f"h='if(lt(t,{z_dur:.3f}),{fh}*(1.12-0.12*t/{z_dur:.3f}),{fh})':"
                f"x='(iw-ow)/2':y='(ih-oh)/2',scale={fw}:{fh}:flags=lanczos,setsar=1"
            )
            mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
            base = (
                f"{zoom_in},split=2[eraw][eel];"
                f"[eraw]cas=0.35,eq=contrast=1.06:saturation=1.05[eraw1];"
                f"[eel]{elec_grade},split=2[ehb][ehh];"
                f"[ehh]scale=iw/4:ih/4:flags=fast_bilinear,lutyuv=y='if(gt(val,148),(val-148)*2.5,0)':u=128:v=128,gblur=sigma=5.5,scale={fw}:{fh}:flags=bilinear[ehg];"
                f"[ehb][ehg]blend=c0_mode=screen:c0_opacity=0.38:c1_mode=normal:c2_mode=normal,"
                f"rgbashift=rh=-8:bh=8:enable='between(t,{whip_t:.3f},{whip_t + 0.14:.3f})'[eel1];"
                f"[eraw1][eel1]overlay=0:0:enable='gte(t,{whip_t:.3f})'{mb_tail},vignette=PI/4.6{pad_tail}"
            )
        else:
            zw = (int(round(fw * 1.20)) // 2) * 2
            zh = (int(round(fh * 1.20)) // 2) * 2
            if shot_fx in ("punch_zoom", "manga_ink", "chromatic_hit") or transition_in == "zoomin" or seg_idx == 0:
                shake_x = f"(iw-ow)/2+if(lt(t,0.16),11*sin(58*t)*exp(-14*t),0)"
                shake_y = f"(ih-oh)/2+if(lt(t,0.16),9*cos(52*t)*exp(-14*t),0)"
                frame_op = (
                    f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop=w='if(lt(t,0.17),{fw}*(1.17-0.17*t/0.17),{fw})':"
                    f"h='if(lt(t,0.17),{fh}*(1.17-0.17*t/0.17),{fh})':"
                    f"x='clip({shake_x},0,iw-ow)':y='clip({shake_y},0,ih-oh)',"
                    f"scale={fw}:{fh}:flags=lanczos,setsar=1"
                )
            else:
                frame_op = f"scale={fw}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,crop={fw}:{fh},setsar=1"
            mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
            base = (
                f"{frame_op},{elec_grade},"
                f"split=2[ehb][ehh];[ehh]scale=iw/4:ih/4:flags=fast_bilinear,lutyuv=y='if(gt(val,148),(val-148)*2.5,0)':u=128:v=128,gblur=sigma=5.5,scale={fw}:{fh}:flags=bilinear[ehg];"
                f"[ehb][ehg]blend=c0_mode=screen:c0_opacity=0.38:c1_mode=normal:c2_mode=normal{mb_tail},vignette=PI/4.5{pad_tail}"
            )
        use_fc = True
    elif style_id == "noisy_cinema":
        # Full 9:16 edge-to-edge (default) OR Prestige 4:3 cinema frame on pure black:
        # Natural 1.00x playback + randomized punch-in zoom, shake & impact micro-FX!
        use_full = str(aspect_mode or "full_916").strip().lower() != "cinema_43"
        fw = (out_w // 2) * 2
        fh = (out_h // 2) * 2 if use_full else (int(round(out_w * 0.84)) // 2) * 2
        y_pad = 0 if use_full else max(0, (out_h - fh) // 2)
        pad_tail = "" if use_full else f",pad={out_w}:{out_h}:(ow-iw)/2:{y_pad}:color=black,setsar=1"
        mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
        if is_hook:
            base = (
                f"scale={fw}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,crop={fw}:{fh},setsar=1,"
                f"{hdr_core},"
                "colorbalance=bs=0.04:bm=0.02:gs=0.02:rs=-0.02:rh=0.03,"
                f"eq=contrast=1.15:saturation=1.16:brightness=0.005,unsharp=5:5:0.70:5:5:0.0,vignette=PI/4.8{mb_tail}{pad_tail}"
            )
        else:
            is_impact = (seg_idx == 0) or (shot_fx in ("punch_zoom", "chromatic_hit", "exposure_flash"))
            zw = (int(round(fw * 1.20)) // 2) * 2
            zh = (int(round(fh * 1.20)) // 2) * 2
            if is_impact:
                shake_x = f"(iw-ow)/2+if(lt(t,0.16),12*sin(58*t)*exp(-14*t),0)"
                shake_y = f"(ih-oh)/2+if(lt(t,0.16),9*cos(52*t)*exp(-14*t),0)"
            else:
                shake_x = "(iw-ow)/2"
                shake_y = "(ih-oh)/2"
            punch_expr = (
                f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=w='if(lt(t,0.18),{fw}*(1.16-0.16*t/0.18),{fw})':"
                f"h='if(lt(t,0.18),{fh}*(1.16-0.16*t/0.18),{fh})':"
                f"x='clip({shake_x},0,iw-ow)':y='clip({shake_y},0,ih-oh)',"
                f"scale={fw}:{fh}:flags=lanczos,setsar=1"
            )
            base = (
                f"{punch_expr},{hdr_core},"
                "colorbalance=bs=0.04:bm=0.02:gs=0.02:rs=-0.02:rh=0.03,"
                "eq=contrast=1.15:saturation=1.16:brightness=0.005,unsharp=5:5:0.70:5:5:0.0,vignette=PI/4.8"
                f"{mb_tail}{pad_tail}"
            )
        use_fc = False
    elif style_id == "beauty_reflection":
        # Painterly HDR-Enhanced full-screen vertical shots + randomized dreamy motion-blur transitions (luma-only bloom!)
        crop_part = f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={out_w}:{out_h},setsar=1"
        zoom_w = int(round(out_w * 1.06))
        zoom_h = int(round(out_h * 1.06))
        kb = (
            f"scale={zoom_w}:{zoom_h}:flags=lanczos,"
            f"crop=w={out_w}:h={out_h}:x='(iw-{out_w})/2':y='(ih-{out_h})/2',setsar=1"
        )
        mb_tail = ("," + ",".join(micro_fx)) if micro_fx else (",avgblur=sizeX=1:sizeY=20:enable='lt(t,0.13)'" if seg_idx > 0 else "")
        base = (
            f"{crop_part},{kb},{hdr_core},"
            "colorbalance=rs=0.03:rm=0.02:rh=0.03:bs=0.02:bm=0.01,"
            "eq=contrast=1.15:saturation=1.24:brightness=0.008,unsharp=5:5:0.65:5:5:0.0,"
            f"split=2[hb][hh];[hh]scale=iw/4:ih/4:flags=fast_bilinear,lutyuv=y='if(gt(val,154),(val-154)*2.4,0)':u=128:v=128,gblur=sigma=4,scale={out_w}:{out_h}:flags=bilinear[hg];"
            f"[hb][hg]blend=c0_mode=screen:c0_opacity=0.28:c1_mode=normal:c2_mode=normal{mb_tail},vignette=PI/4.8"
        )
        use_fc = True
    elif style_id == "square_cinema":
        sq = (min(out_w, out_h) // 2) * 2
        y_pad = max(0, (out_h - sq) // 2)
        mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
        base = (
            f"scale={sq}:{sq}:force_original_aspect_ratio=increase:flags=lanczos,crop={sq}:{sq},setsar=1,"
            f"{hdr_core},"
            "colorbalance=bs=0.06:bm=0.04:bh=0.05:gs=0.01:rs=-0.04:rm=-0.02,"
            f"eq=contrast=1.16:saturation=1.12,unsharp=5:5:0.75:5:5:0.0{mb_tail},vignette=PI/4.6,"
            f"pad={out_w}:{out_h}:(ow-iw)/2:{y_pad}:color=black,setsar=1"
        )
        use_fc = False
    elif style_id == "hopecore_cinema":
        if is_landscape:
            crop_part = f"crop=iw*0.66:ih:(iw-iw*0.66)/2:0,scale={out_w}:{out_h}:flags=lanczos,setsar=1"
        else:
            crop_part = f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={out_w}:{out_h},setsar=1"
        mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
        base = (
            f"{crop_part},{hdr_core},"
            "colorbalance=rs=0.04:rm=0.05:rh=0.06:gs=0.01:gm=0.02:bs=-0.03:bm=-0.02,"
            "eq=contrast=1.12:saturation=1.22:brightness=0.012,unsharp=5:5:0.65:5:5:0.0,"
            f"split=2[hb][hh];[hh]scale=iw/4:ih/4:flags=fast_bilinear,lutyuv=y='if(gt(val,154),(val-154)*2.3,0)':u=128:v=128,gblur=sigma=4,scale={out_w}:{out_h}:flags=bilinear[hg];"
            f"[hb][hg]blend=c0_mode=screen:c0_opacity=0.27:c1_mode=normal:c2_mode=normal{mb_tail}"
        )
        use_fc = True
    elif style_id == "aura_blackout":
        if is_landscape:
            crop_part = f"crop=iw*0.54:ih:(iw-iw*0.54)/2:0"
        else:
            crop_part = f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={out_w}:{out_h}"
        mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
        if is_hook:
            base = (
                f"{crop_part},scale={out_w}:{out_h}:flags=lanczos,setsar=1,{hdr_core},"
                f"eq=contrast=1.16:saturation=1.18:brightness=0.01,unsharp=5:5:0.80:5:5:0.0{mb_tail}"
            )
        else:
            zoom_w = int(round(out_w * 1.24))
            zoom_h = int(round(out_h * 1.24))
            if shot_fx == "clean":
                zoom_expr = f"scale={zoom_w}:{zoom_h}:flags=lanczos,crop={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})*0.42,setsar=1"
            else:
                zoom_expr = (
                    f"scale={zoom_w}:{zoom_h}:flags=lanczos,"
                    f"crop=w='if(lt(t,0.22),{out_w}*(1.20-0.20*t/0.22),{out_w})':"
                    f"h='if(lt(t,0.22),{out_h}*(1.20-0.20*t/0.22),{out_h})':"
                    f"x='(iw-ow)/2':y='(ih-oh)*0.42',"
                    f"scale={out_w}:{out_h}:flags=lanczos,setsar=1"
                )
            if seg_idx % 2 == 0:
                grade = f"{hdr_core},colorbalance=bs=0.05:bm=0.03:gs=0.01:rs=-0.04:rm=-0.02,eq=contrast=1.22:saturation=1.02:brightness=-0.03"
            else:
                grade = f"{hdr_core},eq=contrast=1.18:saturation=1.22:brightness=0.01"
            base = f"{crop_part},{zoom_expr},{grade},unsharp=5:5:0.85:5:5:0.0{mb_tail}"
        use_fc = False
    elif style_id == "dark_aura":
        mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
        base = (
            f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={out_w}:{out_h},setsar=1,"
            f"{hdr_core},"
            f"eq=contrast=1.20:saturation=0.98:brightness=-0.03,unsharp=5:5:0.70:5:5:0.0{mb_tail},vignette=PI/3.8"
        )
        use_fc = False
    else:  # velocity_drop
        mb_tail = ("," + ",".join(micro_fx)) if micro_fx else ""
        base = (
            f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={out_w}:{out_h},setsar=1,"
            f"{hdr_core},"
            f"eq=contrast=1.14:saturation=1.20,unsharp=5:5:0.65:5:5:0.0{mb_tail}"
        )
        use_fc = False

    # Randomized velocity speed-ramp for square_cinema / velocity_drop Act 2 shots (never speed up noisy_cinema!)
    speed_prefix = ""
    if not is_hook and style_id in ("square_cinema", "velocity_drop"):
        speed = float(speed_override) if speed_override else (0.74 if (seg_idx % 2 == 0) else 1.32)
        speed_prefix = f"setpts=PTS/{speed:.3f},"

    tail = [f"fps={fps}"]
    if fade_in > 0:
        tail.append(f"fade=t=in:st=0:d={fade_in:.2f}")
    if fade_out_st is not None and fade_out_st > 0:
        tail.append(f"fade=t=out:st={fade_out_st:.2f}:d={fade_out_d:.2f}")
    tail.append("format=yuv420p")
    return speed_prefix + base + "," + ",".join(tail), use_fc


def _ensure_hook_cues(hook_src: dict, store, data_dir: Path, vault=None, prog_cb=None) -> list[dict]:
    """Ensure Act 1 hook source has word-timed transcript cues (on-demand for Library clips or untranscribed Studio sources)."""
    existing = hook_src.get("cues") or hook_src.get("transcript") or []
    if existing:
        return existing
    vpath = Path(hook_src.get("path") or "")
    if not vpath.is_file():
        return []
    if callable(prog_cb):
        try:
            prog_cb(8, "Transcribing Act 1 dialogue...")
        except Exception:
            pass
    try:
        with tempfile.TemporaryDirectory(prefix="cutvelo_hook_tr_") as tmp:
            t_dir = Path(tmp)
            if hook_src.get("source_type") == "clip":
                clip = store.get(str(hook_src.get("source_id") or ""))
                if clip:
                    from thumbnail_selection import transcript_cues
                    cues, origin = transcript_cues(clip, store, t_dir, vault=vault)
                    if cues:
                        hook_src["cues"] = cues
                        try:
                            clip["library_transcript"] = cues
                            clip["library_transcript_origin"] = origin
                            store.save(clip)
                        except Exception:
                            pass
                        return cues
            from transcript_quality import build_whisper_prompt
            from studio import normalized_cues
            prompt_hint = build_whisper_prompt(filename=str(hook_src.get("name") or vpath.name))
            used_groq = False
            out_tr = t_dir / "tr"
            if vault is not None:
                try:
                    from groq_ai import transcribe_via_groq
                    used_groq = bool(transcribe_via_groq(vault, vpath, out_tr, prompt_hint=prompt_hint))
                except Exception:
                    used_groq = False
            if not used_groq:
                from local_transcription import transcription_command
                cmd = transcription_command(
                    vpath, out_tr, data_dir=data_dir, voyager_path=shutil.which("voyager"), prompt_hint=prompt_hint
                )
                if cmd:
                    subprocess.run(cmd, capture_output=True, timeout=240, check=False)
            tr_json = out_tr / "transcript.json"
            if tr_json.is_file():
                cues = normalized_cues(
                    json.loads(tr_json.read_text(encoding="utf-8-sig")),
                    float(hook_src.get("duration") or 60.0),
                    keep_word_times=True,
                )
                if cues:
                    hook_src["cues"] = cues
                    return cues
    except Exception:
        pass
    return []


def render_montage(
    *,
    store,
    data_dir: Path,
    out_video: Path,
    style: str = "hopecore_cinema",
    hook_source_type: str,
    hook_source_id: str,
    hook_start: float = 0.0,
    hook_duration: float = 12.0,
    shots: list[dict],
    track_id: str | None = None,
    song_drop_sec: float | None = None,
    hook_music_volume: float = 14.0,
    edit_music_volume: float = 112.0,
    isolate_vocals: bool = True,
    hook_caption: str = "",
    hook_caption_duration: float | None = None,
    hook_caption_style: str = "doom_editorial",
    aspect_mode: str = "full_916",
    keep_hook_speech: bool = True,
    burn_hook_transcript: bool = True,
    caption_density: str | None = None,
    snap_hook_to_dialogue: bool = False,
    channel_tag: str = "",
    channel_tag_mode: str = "both",
    vault=None,
    on_progress=None,
) -> dict:
    """Render a complete multi-clip beat-synced Montage MP4 from Act 1 hook + Act 2 shots + Music track."""
    def prog(pct: int, step: str):
        if callable(on_progress):
            try:
                on_progress(int(pct), str(step))
            except Exception:
                pass

    ffmpeg = _ffmpeg()
    style_id = str(style or "adaptive_dynamic").strip().lower()
    if style_id not in VALID_MONTAGE_STYLES:
        raise ValueError("Choose a valid Montage style.")
    eff_cap_density = str(caption_density or ("keywords" if style_id == "adaptive_dynamic" else "full")).strip().lower()
    if eff_cap_density not in ("full", "keywords"):
        eff_cap_density = "keywords" if style_id == "adaptive_dynamic" else "full"
    eff_aspect = str(aspect_mode or "full_916").strip().lower()
    if eff_aspect not in ("full_916", "cinema_43"):
        eff_aspect = "full_916"
    cap_style = str(hook_caption_style or ("doom_editorial" if style_id in ("noisy_cinema", "adaptive_dynamic") else "cinema_serif")).strip().lower()
    clean_tag = re.sub(r"[^\x20-\x7E]", "", str(channel_tag or "")).strip()[:28]
    tag_mode = str(channel_tag_mode or "both").strip().lower()
    if tag_mode not in ("both", "in_video", "end_card", "off"):
        tag_mode = "both"

    hook_src = resolve_input_source(store, hook_source_type, hook_source_id)
    if not hook_src:
        raise ValueError("Selected Act 1 speech source was not found.")
    clean_cap_preview = re.sub(r"[^\x20-\x7E]", "", str(hook_caption or "")).strip()[:96]
    need_hook_transcript = bool(
        snap_hook_to_dialogue
        or (burn_hook_transcript and not clean_cap_preview and style_id != "beauty_reflection")
    )
    if need_hook_transcript and not (hook_src.get("cues") or hook_src.get("transcript")):
        _ensure_hook_cues(hook_src, store, data_dir, vault=vault, prog_cb=prog)

    h_start = max(0.0, float(hook_start or 0.0))
    h_dur = max(3.0, min(26.0, float(hook_duration or 12.0)))
    if snap_hook_to_dialogue:
        cues = hook_src.get("cues") or []
        win_end = h_start + h_dur
        # Find cues inside the requested dialogue window (with 0.5s tolerance for a trailing word)
        in_win = [
            float(c.get("end") or 0.0)
            for c in cues
            if isinstance(c, dict)
            and str(c.get("text") or "").strip()
            and float(c.get("end") or 0.0) > h_start + 0.3
            and float(c.get("start") or 0.0) <= win_end + 0.5
        ]
        if in_win:
            snapped_end = max(in_win) + 0.18
            h_dur = round(max(2.5, min(26.0, snapped_end - h_start)), 2)
    if h_start + h_dur > hook_src["duration"]:
        h_dur = max(2.5, hook_src["duration"] - h_start)
    if h_dur < 2.5:
        raise ValueError("Act 1 speech window is too short (need at least 2.5s).")

    if not shots or not isinstance(shots, list):
        raise ValueError("Add at least 4 montage shots for Act 2.")
    resolved_shots = []
    cache: dict[tuple[str, str], dict | None] = {}
    for sh in shots[:36]:
        key = (str(sh.get("source_type") or ""), str(sh.get("source_id") or ""))
        if key not in cache:
            cache[key] = resolve_input_source(store, key[0], key[1])
        src_obj = cache[key]
        if not src_obj:
            continue
        s0 = max(0.0, float(sh.get("start") or 0.0))
        sd = max(0.32, min(2.5, float(sh.get("duration") or 0.50)))
        if s0 + sd > src_obj["duration"]:
            s0 = max(0.0, src_obj["duration"] - sd - 0.05)
        resolved_shots.append((src_obj, round(s0, 3), round(sd, 3)))

    if len(resolved_shots) < 2:
        raise ValueError("Could not resolve enough valid Act 2 montage shots.")

    hook_mvol = max(0.0, min(60.0, float(hook_music_volume if hook_music_volume is not None else 14.0)))
    edit_mvol = max(10.0, min(130.0, float(edit_music_volume if edit_music_volume is not None else 112.0)))

    # Resolve optional Music Library track & drop offset
    track = None
    track_path = None
    eff_song_drop = 0.0
    if track_id and str(track_id).strip():
        from background_music import get_track
        track = get_track(data_dir, str(track_id).strip())
        if not track or not track.get("path") or not Path(track["path"]).is_file():
            raise ValueError("Selected music track was not found in CutVelo Music Library.")
        track_path = Path(track["path"])
        prog(6, "Analyzing song drop & BPM...")
        sa = detect_song_drop(track_path)
        if song_drop_sec is None or str(song_drop_sec).strip() == "":
            eff_song_drop = float(sa["song_drop_sec"])
        else:
            eff_song_drop = max(0.0, float(song_drop_sec))

    # Render-friendly 720x1280 @ 30fps on free 512MB tier; crisp 1080x1920 @ 60fps on dedicated worker!
    if _is_render_constrained():
        out_w, out_h, fps = 720, 1280, 30
    else:
        out_w, out_h, fps = 1080, 1920, _target_fps()
    in_threads, enc_args, threads = _encode_args(fps)

    out_video.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        parts: list[Path] = []

        # Optional Goku-style channel watermark (in-video) and spaced glowing end-card PNGs
        wm_png = None
        end_png = None
        is_square_frame = (style_id == "square_cinema") or (style_id == "electric_flash_amv" and eff_aspect == "cinema_43")
        if clean_tag and tag_mode != "off":
            from caption_styles import render_channel_watermark_png, render_channel_endcard_png
            is_boxed = is_square_frame or (style_id == "noisy_cinema" and eff_aspect == "cinema_43")
            wm_y = 0.815 if is_square_frame else (0.775 if is_boxed else 0.865)
            if tag_mode in ("in_video", "both"):
                wm_png = render_channel_watermark_png(clean_tag, td / "channel_wm.png", width=out_w, height=out_h, caption_style=cap_style, y_ratio=wm_y)
            if tag_mode in ("end_card", "both"):
                end_png = render_channel_endcard_png(clean_tag, td / "channel_end.png", width=out_w, height=out_h, caption_style=cap_style)

        # Optional styled opening-line caption PNG (electric_flash_amv uses animated typewriter + giant serif impact smash instead!)
        clean_cap = re.sub(r"[^\x20-\x7E]", "", str(hook_caption or "")).strip()[:96]
        use_electric_typewriter = (style_id == "electric_flash_amv") and bool(clean_cap)
        cap_png = _render_hook_caption_png(
            clean_cap, td / "hook_cap.png", width=out_w, height=out_h, caption_style=cap_style
        ) if (clean_cap and not use_electric_typewriter) else None
        try:
            cap_dur = float(hook_caption_duration) if (hook_caption_duration is not None and str(hook_caption_duration).strip() != "") else min(5.5, max(2.0, h_dur * 0.40))
        except (TypeError, ValueError):
            cap_dur = min(5.5, max(2.0, h_dur * 0.40))
        cap_dur = round(max(1.2, min(h_dur - 0.15, cap_dur)), 2)

        # Universal per-render randomization & loop-bridge offset BEFORE computing Act 1 caption timings!
        rng = random.SystemRandom()
        is_viral_loop = style_id == "viral_glow_loop"
        is_electric_amv = style_id == "electric_flash_amv"
        use_xfade = True
        xf_dur = (
            0.14 if is_viral_loop
            else (0.13 if is_electric_amv
                  else (0.18 if style_id in ("hopecore_cinema", "beauty_reflection") else 0.12))
        )
        loop_dur = 0.44 if is_viral_loop else 0.0
        blackout_tail_sec = 0.85 if is_electric_amv else 0.0
        actual_h_start = h_start
        loop_tail_start = h_start
        part_specs: list[tuple[Path, float]] = []

        if is_viral_loop:
            # Carve the 0.44s immediately BEFORE Act 1 as the closing loop-bridge so frame N flows seamlessly into frame 0!
            if hook_src["duration"] >= h_start + h_dur + loop_dur + 0.06:
                loop_tail_start = round(h_start, 3)
                actual_h_start = round(h_start + loop_dur, 3)
            elif h_start >= loop_dur:
                loop_tail_start = round(h_start - loop_dur, 3)
                actual_h_start = round(h_start, 3)

        # Build optional Act 1 caption filters (Electric Flash typewriter/impact smash OR word-synced transcript locked to actual_h_start)
        hook_dt_filters: list[str] = []
        hook_cues = hook_src.get("cues") or hook_src.get("transcript") or []
        if use_electric_typewriter:
            hook_dt_filters = _build_electric_typewriter_filters(
                clean_cap=clean_cap,
                td=td,
                out_w=out_w,
                out_h=out_h,
                h_dur=h_dur,
                cap_style=cap_style,
                is_square=is_square_frame,
            )
        elif burn_hook_transcript and not cap_png and style_id != "beauty_reflection" and hook_cues:
            try:
                from caption_styles import (
                    reveal_cues,
                    preset_appearance,
                    font_for_style,
                    build_ass_captions,
                    ACTIVE_HIGHLIGHT_STYLES,
                    MIXED_CASE_STYLES,
                    FONTS_DIR,
                )
                from transcript_quality import low_ram_environment
                dt_font = font_for_style(cap_style)
                if dt_font and dt_font.is_file():
                    cap_end_t = min(float(hook_src["duration"]), actual_h_start + h_dur - 0.08)
                    if eff_cap_density == "keywords":
                        from caption_styles import keyword_cues
                        v_cues = keyword_cues(hook_cues, actual_h_start, cap_end_t, preserve_case=(cap_style in MIXED_CASE_STYLES))
                    else:
                        v_cues = reveal_cues(hook_cues, actual_h_start, cap_end_t, preserve_case=(cap_style in MIXED_CASE_STYLES))
                    if v_cues:
                        if low_ram_environment() or len(v_cues) > 36:
                            ass_file = td / "hook_captions.ass"
                            ass_file.write_text(build_ass_captions(v_cues, cap_style, out_w, out_h), encoding="utf-8")
                            fonts_dir = FONTS_DIR if FONTS_DIR.is_dir() else dt_font.parent
                            esc_ass = str(ass_file).replace("\\", "/").replace(":", "\\:")
                            esc_fdir = str(fonts_dir).replace("\\", "/").replace(":", "\\:")
                            hook_dt_filters.append(f"subtitles='{esc_ass}':fontsdir='{esc_fdir}'")
                        else:
                            font_copy = td / "hook-cap-font.ttf"
                            shutil.copyfile(dt_font, font_copy)
                            esc_font = str(font_copy).replace("\\", "/").replace(":", "\\:")
                            canvas_scale = out_w / 1080.0
                            f_cache = {}
                            for ci, cue in enumerate(v_cues[:80]):
                                tf = td / f"hcap_{ci}.txt"
                                tf.write_text(cue["text"], encoding="utf-8")
                                esc_tf = str(tf).replace("\\", "/").replace(":", "\\:")
                                preset = preset_appearance(cap_style, cue["text"], out_w, out_h)
                                if preset:
                                    app_str = preset["filter"]
                                    f_sz = preset["size"]
                                else:
                                    f_sz = min(58, 900 / max(1, len(cue["text"])) / 0.65) * canvas_scale
                                    app_str = (
                                        f"fontsize={f_sz}:fontcolor=white:borderw={max(2, round(4 * canvas_scale))}:"
                                        f"bordercolor=black@0.95:shadowcolor=black@0.75:shadowx=2:shadowy=3:box=0:"
                                        f"x=(w-text_w)/2:y={out_h * 0.72}-(text_h/2)"
                                    )
                                hook_dt_filters.append(
                                    f"drawtext=fontfile='{esc_font}':textfile='{esc_tf}':expansion=none:{app_str}:enable='gte(t,{cue['start']:.3f})*lt(t,{cue['end']:.3f})'"
                                )
                                if cap_style in ACTIVE_HIGHLIGHT_STYLES and cue.get("active_text"):
                                    from PIL import ImageFont as _IF
                                    atf = td / f"hcap_a_{ci}.txt"
                                    atf.write_text(cue["active_text"], encoding="utf-8")
                                    esc_atf = str(atf).replace("\\", "/").replace(":", "\\:")
                                    pt_sz = max(12, round(f_sz))
                                    face = f_cache.get(pt_sz)
                                    if face is None:
                                        face = _IF.truetype(str(dt_font), pt_sz)
                                        f_cache[pt_sz] = face
                                    ax = out_w / 2 - float(face.getlength(cue["text"])) / 2 + float(face.getlength(cue.get("prefix", "")))
                                    ay = preset["y"] if preset else f"{out_h * 0.72}-(text_h/2)"
                                    acol = (preset["active_color"] if preset and preset.get("active_color") else "0x50F0A4")
                                    abw = max(1, round(3 * canvas_scale))
                                    hook_dt_filters.append(
                                        f"drawtext=fontfile='{esc_font}':textfile='{esc_atf}':expansion=none:fontsize={f_sz}:fontcolor={acol}:borderw={abw}:bordercolor=black@0.92:shadowcolor=black@0.75:shadowx=2:shadowy=3:box=0:x={ax:.1f}:y={ay}:enable='gte(t,{cue['start']:.3f})*lt(t,{cue['end']:.3f})'"
                                    )
            except Exception:
                hook_dt_filters = []

        # Randomize Act 2 shot timestamps & subtle beat rhythm per render on ALL presets
        jittered: list[tuple[dict, float, float]] = []
        for src_obj, s0, sd in resolved_shots:
            jsd = round(max(0.36, min(2.20, sd + rng.uniform(-0.035, 0.035))), 3)
            max_s0 = max(0.0, float(src_obj["duration"]) - jsd - xf_dur - 0.08)
            js0 = round(max(0.0, min(max_s0, s0 + rng.uniform(-0.26, 0.26))), 3)
            jittered.append((src_obj, js0, jsd))
        resolved_shots = jittered

        n_transitions = len(resolved_shots) + (1 if is_viral_loop else 0)
        adaptive_plan = None
        adaptive_grade = None
        camera_shift_plan: list[dict | None] = [None] * len(resolved_shots)
        overlay_plan: list[dict | None] = [None] * len(resolved_shots)
        if style_id == "adaptive_dynamic":
            from transition_engine import (
                analyze_audio_cut_energies,
                build_adaptive_grade_filter,
                plan_adaptive_sequence,
                profile_clip_visuals,
            )
            prog(10, "Analyzing background audio beats & clip lighting...")
            cut_offsets = []
            acc_t = h_dur
            for _, _, sd_i in resolved_shots:
                cut_offsets.append(round(acc_t, 3))
                acc_t += sd_i
            audio_src_for_energy = track_path if (track_path is not None and track_path.is_file()) else Path(hook_src["path"])
            audio_seek = max(0.0, float(eff_song_drop) - h_dur) if (track_path is not None and eff_song_drop >= h_dur) else 0.0
            cut_energies = analyze_audio_cut_energies(audio_src_for_energy, audio_seek, cut_offsets, total_dur=acc_t)
            vis_profile = profile_clip_visuals(resolved_shots)
            adaptive_grade = build_adaptive_grade_filter(vis_profile)
            adaptive_plan = plan_adaptive_sequence(data_dir, cut_energies, len(resolved_shots), rng=rng)
            edit_transitions = adaptive_plan["transitions"]
            camera_shift_plan = adaptive_plan["shifts"]
            overlay_plan = adaptive_plan["overlays"]
            shot_fx_plan = ["clean"] * len(resolved_shots)
        else:
            edit_transitions = _pick_randomized_transitions(style_id, n_transitions, rng=rng)
            shot_fx_plan = _pick_randomized_shot_fx(style_id, len(resolved_shots), rng=rng)
        speed_plan = [
            round(rng.uniform(0.68, 0.80) if (i % 2 == 0 or rng.random() < 0.45) else rng.uniform(1.24, 1.40), 3)
            for i in range(len(resolved_shots))
        ]

        # 1. Render Act 1: either Rotating Glossy Blade Reflection Intro (beauty_reflection) or Speech/Visual Hook
        p0 = td / "part_000.mp4"
        if style_id == "beauty_reflection":
            prog(12, "Rendering glossy HDR reflection intro...")
            fallback_title = re.sub(r"[_.\-]+", " ", Path(str(hook_src.get("name") or "CINEMA")).stem)
            fallback_title = " ".join(fallback_title.split()[:3]) or "CINEMA"
            intro_title = clean_cap if clean_cap else fallback_title
            h_dur = _render_beauty_reflection_intro(
                ffmpeg=ffmpeg,
                resolved_shots=resolved_shots,
                title_text=intro_title,
                out_path=p0,
                out_w=out_w,
                out_h=out_h,
                fps=fps,
                enc_args=enc_args,
                threads=threads,
                intro_dur=4.80,
            )
            parts.append(p0)
            part_specs.append((p0, h_dur))
        else:
            intro_label = (
                "Rendering adaptive high-contrast intro..." if style_id == "adaptive_dynamic"
                else ("Rendering high-contrast luminous intro..." if is_viral_loop
                      else ("Rendering raw -> electric whiplash intro..." if is_electric_amv else "Rendering Act 1 speech hook..."))
            )
            prog(12, intro_label)
            h_render_dur = round(h_dur + xf_dur, 3)
            if actual_h_start + h_render_dur > hook_src["duration"]:
                h_render_dur = round(max(2.0, hook_src["duration"] - actual_h_start - 0.02), 3)
            hook_vf, use_fc_hook = _shot_video_filter(
                style_id, hook_src["width"], hook_src["height"], out_w, out_h, fps,
                seg_idx=0, is_hook=True,
                fade_in=(0.0 if style_id in ("adaptive_dynamic", "viral_glow_loop", "electric_flash_amv", "noisy_cinema", "aura_blackout") else 0.35),
                shot_dur=h_render_dur,
                aspect_mode=eff_aspect,
                transition_out=(edit_transitions[0] if edit_transitions else ""),
                adaptive_grade=adaptive_grade,
            )
            if hook_dt_filters:
                hook_vf = hook_vf + "," + ",".join(hook_dt_filters) + ",format=yuv420p"
            cmd0 = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads, "-ss", f"{actual_h_start:.3f}", "-t", f"{h_render_dur + 0.12:.3f}", "-i", str(hook_src["path"]),
            ]
            # Watermark is pinned stationary on the final xfade merge pass so it never slides during swipes!
            part_wm = None if use_xfade else wm_png
            if cap_png or part_wm:
                fc_parts0 = [f"[0:v]{hook_vf}[vcur0]"]
                cur_lbl = "[vcur0]"
                in_idx0 = 1
                if cap_png:
                    fade_out_c = max(0.3, round(cap_dur - 0.25, 3))
                    cmd0 += ["-loop", "1", "-i", str(cap_png["path"])]
                    cap_st = 0.0 if style_id in ("adaptive_dynamic", "noisy_cinema", "viral_glow_loop", "electric_flash_amv") else 0.12
                    cap_in = 0.05 if style_id in ("adaptive_dynamic", "noisy_cinema", "viral_glow_loop", "electric_flash_amv") else 0.20
                    fc_parts0.append(
                        f"[{in_idx0}:v]format=rgba,trim=0:{cap_dur + 0.15:.3f},setpts=PTS-STARTPTS,"
                        f"fade=t=in:st={cap_st:.2f}:d={cap_in:.2f}:alpha=1,fade=t=out:st={fade_out_c:.3f}:d=0.25:alpha=1[hcap]"
                    )
                    fc_parts0.append(f"{cur_lbl}[hcap]overlay=0:0:enable='between(t,{cap_st:.2f},{cap_dur:.3f})':shortest=0[vcur1]")
                    cur_lbl = "[vcur1]"
                    in_idx0 += 1
                if part_wm:
                    cmd0 += ["-loop", "1", "-i", str(part_wm["path"])]
                    fc_parts0.append(f"{cur_lbl}[{in_idx0}:v]overlay=0:0:shortest=1[vcur2]")
                    cur_lbl = "[vcur2]"
                fc_parts0.append(f"{cur_lbl}format=yuv420p[vout]")
                cmd0 += ["-filter_complex", ";".join(fc_parts0), "-map", "[vout]"]
            elif use_fc_hook:
                cmd0 += ["-filter_complex", f"[0:v]{hook_vf}[vout]", "-map", "[vout]"]
            else:
                cmd0 += ["-vf", hook_vf]
            cmd0 += [
                "-t", f"{h_render_dur:.3f}", *enc_args,
                "-r", str(fps), "-video_track_timescale", "30000",
                "-threads", threads, "-an", str(p0),
            ]
            r0 = subprocess.run(cmd0, capture_output=True, text=True, timeout=180)
            if r0.returncode != 0 or not p0.is_file():
                raise ValueError(f"Montage Act 1 render failed: {(r0.stderr or '')[:220]}")
            parts.append(p0)
            part_specs.append((p0, h_render_dur))

        # 2. Render Act 2 beat-synced shots with adaptive camera shifts & downloaded/recorded VFX overlays
        n_shots = len(resolved_shots)
        for idx, (src_obj, s0, sd) in enumerate(resolved_shots):
            pct = 18 + int((idx / max(1, n_shots)) * 58)
            prog(pct, f"Rendering adaptive shot {idx + 1}/{n_shots}..." if style_id == "adaptive_dynamic" else f"Rendering HDR shot {idx + 1}/{n_shots}...")
            pi = td / f"part_{idx + 1:03d}.mp4"
            is_last = idx == n_shots - 1
            # Ending Rule: NO slow fade-out on seamless loops OR hard-cut blackout AMV!
            want_fade_out = is_last and style_id not in ("adaptive_dynamic", "noisy_cinema", "viral_glow_loop", "electric_flash_amv")
            has_trailing_xf = (not is_last) or is_viral_loop
            render_sd = round(sd + (xf_dur if has_trailing_xf else 0.0), 3)
            if s0 + render_sd > src_obj["duration"]:
                s0 = round(max(0.0, src_obj["duration"] - render_sd - 0.02), 3)
            tr_in = edit_transitions[idx] if idx < len(edit_transitions) else ""
            tr_out = edit_transitions[idx + 1] if (has_trailing_xf and (idx + 1) < len(edit_transitions)) else ""
            fx_i = shot_fx_plan[idx] if idx < len(shot_fx_plan) else ""
            spd_i = speed_plan[idx] if idx < len(speed_plan) else None
            cam_shift_i = camera_shift_plan[idx] if idx < len(camera_shift_plan) else None
            ov_item_i = overlay_plan[idx] if idx < len(overlay_plan) else None
            vf_i, use_fc_i = _shot_video_filter(
                style_id, src_obj["width"], src_obj["height"], out_w, out_h, fps,
                seg_idx=(0 if (is_last and style_id == "noisy_cinema") else idx),
                is_hook=False,
                fade_out_st=(max(0.1, render_sd - 0.65) if want_fade_out else None),
                fade_out_d=0.65,
                shot_dur=render_sd,
                aspect_mode=eff_aspect,
                transition_in=tr_in,
                transition_out=tr_out,
                shot_fx=fx_i,
                speed_override=spd_i,
                camera_shift=cam_shift_i,
                adaptive_grade=adaptive_grade,
            )
            read_dur = round(render_sd * 1.50, 3) if style_id in ("square_cinema", "velocity_drop") else round(render_sd + 0.14, 3)
            cmd_i = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads, "-ss", f"{s0:.3f}", "-t", f"{read_dur:.3f}", "-i", str(src_obj["path"]),
            ]
            want_end_card = is_last and (end_png is not None) and (not is_viral_loop) and (not is_electric_amv)
            shot_wm = None if use_xfade else wm_png
            has_vfx_ov = bool(ov_item_i and Path(str(ov_item_i.get("file_path") or "")).is_file())
            if shot_wm or want_end_card or has_vfx_ov:
                fc_pi = [f"[0:v]{vf_i},format=yuv420p[vs0]"]
                cur_s = "[vs0]"
                in_si = 1
                if has_vfx_ov:
                    ov_dur = min(render_sd, float(ov_item_i.get("duration") or 0.35))
                    ov_mode = str(ov_item_i.get("blend_mode") or "screen")
                    ov_op = max(0.15, min(0.95, float(ov_item_i.get("opacity") or 0.55)))
                    cmd_i += ["-i", str(ov_item_i["file_path"])]
                    fc_pi.append(
                        f"[{in_si}:v]scale={out_w}:{out_h}:flags=bilinear,fps={fps},format=yuv420p,"
                        f"tpad=stop_mode=add:stop_duration={max(0.05, render_sd):.3f}:color=black,"
                        f"trim=0:{render_sd:.3f},setpts=PTS-STARTPTS[vfxov]"
                    )
                    fc_pi.append(
                        f"{cur_s}[vfxov]blend=all_mode={ov_mode}:all_opacity={ov_op:.2f}:"
                        f"enable='lt(t,{ov_dur:.3f})':shortest=1[vsov]"
                    )
                    cur_s = "[vsov]"
                    in_si += 1
                if shot_wm:
                    cmd_i += ["-loop", "1", "-i", str(shot_wm["path"])]
                    fc_pi.append(f"{cur_s}[{in_si}:v]overlay=0:0:shortest=1[vs1]")
                    cur_s = "[vs1]"
                    in_si += 1
                if want_end_card:
                    cmd_i += ["-loop", "1", "-i", str(end_png["path"])]
                    ec_in = min(0.18, max(0.06, render_sd * 0.25))
                    ec_fade_out = f",fade=t=out:st={max(0.1, render_sd - 0.45):.3f}:d=0.45:alpha=1" if want_fade_out else ""
                    fc_pi.append(
                        f"[{in_si}:v]format=rgba,trim=0:{render_sd + 0.1:.3f},setpts=PTS-STARTPTS,"
                        f"fade=t=in:st=0:d={ec_in:.2f}:alpha=1{ec_fade_out}[ec]"
                    )
                    fc_pi.append(f"{cur_s}[ec]overlay=0:0:shortest=0[vs2]")
                    cur_s = "[vs2]"
                fc_pi.append(f"{cur_s}format=yuv420p[vout]")
                cmd_i += ["-filter_complex", ";".join(fc_pi), "-map", "[vout]"]
            elif use_fc_i:
                cmd_i += ["-filter_complex", f"[0:v]{vf_i}[vout]", "-map", "[vout]"]
            else:
                cmd_i += ["-vf", vf_i]
            cmd_i += [
                "-t", f"{render_sd:.3f}", *enc_args,
                "-r", str(fps), "-video_track_timescale", "30000",
                "-threads", threads, "-an", str(pi),
            ]
            ri = subprocess.run(cmd_i, capture_output=True, text=True, timeout=120)
            if ri.returncode != 0 or not pi.is_file():
                raise ValueError(f"Montage shot {idx + 1} render failed: {(ri.stderr or '')[:220]}")
            parts.append(pi)
            part_specs.append((pi, render_sd))

        # 2b. Render True Seamless End-to-Start Loop Bridge for viral_glow_loop (leads right back into Frame 0!)
        if is_viral_loop:
            prog(78, "Building seamless end-to-start loop bridge...")
            p_loop = td / "part_loop.mp4"
            loop_render_dur = round(loop_dur + xf_dur, 3)
            tr_loop_in = edit_transitions[-1] if edit_transitions else "slideup"
            vf_loop, _ = _shot_video_filter(
                style_id, hook_src["width"], hook_src["height"], out_w, out_h, fps,
                seg_idx=999,
                is_hook=False,
                shot_dur=loop_render_dur,
                aspect_mode=eff_aspect,
                transition_in=tr_loop_in,
                transition_out="",
                shot_fx="clean",
            )
            cmd_lp = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads, "-ss", f"{loop_tail_start:.3f}", "-t", f"{loop_render_dur + 0.12:.3f}", "-i", str(hook_src["path"]),
                "-filter_complex", f"[0:v]{vf_loop}[vout]", "-map", "[vout]",
                "-t", f"{loop_render_dur:.3f}", *enc_args,
                "-r", str(fps), "-video_track_timescale", "30000",
                "-threads", threads, "-an", str(p_loop),
            ]
            rlp = subprocess.run(cmd_lp, capture_output=True, text=True, timeout=120)
            if rlp.returncode == 0 and p_loop.is_file():
                parts.append(p_loop)
                part_specs.append((p_loop, loop_render_dur))

        merged_video_path: Path | None = None
        if use_xfade and len(part_specs) > 1:
            prog(82, "Blending randomized AE transitions & swipes...")
            merged_video_path, total_dur = _join_parts_with_xfade(
                ffmpeg=ffmpeg,
                part_specs=part_specs,
                transitions=edit_transitions,
                out_path=td / "xfaded_video.mp4",
                fps=fps,
                enc_args=enc_args,
                threads=threads,
                td=td,
                xf_dur=xf_dur,
                wm_png=wm_png,
                blackout_tail_sec=blackout_tail_sec,
                square_mask=is_square_frame,
            )
            video_in_args = ["-i", str(merged_video_path)]
        else:
            concat_txt = td / "concat.txt"
            concat_txt.write_text("\n".join(f"file '{p}'" for p in parts), encoding="utf-8")
            act2_dur = sum(x[2] for x in resolved_shots)
            total_dur = round(h_dur + act2_dur, 3)
            video_in_args = ["-f", "concat", "-safe", "0", "-i", str(concat_txt)]

        # 3. Isolate Act 1 speech vocals (RNNoise sh.rnnn + dialoguenhance + gate) & mux beat-synced music drop
        prog(87, "Isolating speech & mixing exact-speed Noisy drop..." if style_id == "noisy_cinema" else "Mixing beat-synced drop & transitions audio...")
        has_hook_audio = (style_id != "beauty_reflection") and bool(keep_hook_speech) and _has_audio_stream(hook_src["path"])
        audio_inputs = list(video_in_args)
        next_idx = 1
        hook_a_idx = None
        song_a_idx = None

        if has_hook_audio:
            hook_a_idx = next_idx
            audio_inputs += ["-ss", f"{actual_h_start:.3f}", "-t", f"{h_dur:.3f}", "-i", str(hook_src["path"])]
            next_idx += 1

        song_delay_ms = 0
        if track_path is not None:
            song_a_idx = next_idx
            if eff_song_drop >= h_dur:
                song_seek = round(eff_song_drop - h_dur, 3)
            else:
                song_seek = 0.0
                song_delay_ms = int(round((h_dur - eff_song_drop) * 1000))
            audio_inputs += ["-stream_loop", "-1", "-ss", f"{song_seek:.3f}", "-i", str(track_path)]
            next_idx += 1

        af_parts = []
        mix_labels = []
        if hook_a_idx is not None:
            rnnoise_model = Path(__file__).resolve().parent / "models" / "sh.rnnn"
            iso_chain = ""
            if isolate_vocals:
                rnn_part = ""
                if rnnoise_model.is_file():
                    esc_m = str(rnnoise_model).replace("\\", "/").replace(":", "\\:")
                    rnn_part = f"arnndn=m='{esc_m}':mix=0.88,"
                iso_chain = (
                    "dialoguenhance=original=0.85:enhance=2.0:voice=2.2,"
                    "pan=mono|c0=0.5*c0+0.5*c1,highpass=f=95,lowpass=f=7600,"
                    f"{rnn_part}afftdn=nr=12:nf=-40:tn=1,"
                    "agate=threshold=-42dB:ratio=6:attack=6:release=140,"
                    "equalizer=f=2600:t=q:w=1.2:g=2.5,"
                    "dynaudnorm=f=150:g=15:p=0.75:m=7,volume=0.96,"
                )
            af_parts.append(
                f"[{hook_a_idx}:a]atrim=0:{h_dur:.3f},asetpts=PTS-STARTPTS,"
                f"aresample=48000,{iso_chain}aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.10,afade=t=out:st={max(0.1, h_dur - 0.22):.3f}:d=0.22,"
                f"apad=whole_dur={total_dur:.3f}[va]"
            )
            mix_labels.append("[va]")

        if song_a_idx is not None:
            delay_f = f"adelay={song_delay_ms}|{song_delay_ms}," if song_delay_ms > 0 else ""
            hook_gain = round(hook_mvol / 100.0, 4)
            drop_gain = round(edit_mvol / 100.0, 4)
            if style_id in ("adaptive_dynamic", "noisy_cinema", "viral_glow_loop"):
                # Crisp full-energy seamless-loop song mix (micro 0.05s tail de-click so TikTok/Reels loops cleanly!)
                full_g = min(1.18, max(0.90, drop_gain))
                if hook_a_idx is not None:
                    duck_g = max(0.32, min(0.65, hook_gain if hook_gain > 0.05 else 0.48))
                    ramp_st = max(0.2, h_dur - 0.45)
                    vol_expr = (
                        f"if(lt(t,{ramp_st:.3f}),{duck_g:.4f},"
                        f"if(lt(t,{h_dur:.3f}),{duck_g:.4f}+({full_g - duck_g:.4f})*(t-{ramp_st:.3f})/{max(0.1, h_dur - ramp_st):.3f},{full_g:.4f}))"
                    )
                    af_parts.append(
                        f"[{song_a_idx}:a]{delay_f}atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                        "aresample=48000,aformat=channel_layouts=stereo,"
                        f"volume='{vol_expr}':eval=frame,"
                        f"afade=t=in:st=0:d=0.05,afade=t=out:st={max(0.1, total_dur - 0.05):.3f}:d=0.05[sa]"
                    )
                else:
                    af_parts.append(
                        f"[{song_a_idx}:a]{delay_f}atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                        "aresample=48000,aformat=channel_layouts=stereo,"
                        f"volume={full_g:.4f},"
                        f"afade=t=in:st=0:d=0.05,afade=t=out:st={max(0.1, total_dur - 0.05):.3f}:d=0.05[sa]"
                    )
            elif style_id == "electric_flash_amv":
                # Kashimo-style -6 dB raw intro -> +6 dB full beat slam -> hard-blackout reverb decay tail!
                full_g = min(1.22, max(0.95, drop_gain))
                duck_g = max(0.35, min(0.62, hook_gain if hook_gain > 0.05 else 0.48))
                vol_expr = f"if(lt(t,{max(0.05, h_dur - 0.04):.3f}),{duck_g:.4f},{full_g:.4f})"
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_f}atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                    "aresample=48000,aformat=channel_layouts=stereo,"
                    f"volume='{vol_expr}':eval=frame,"
                    f"afade=t=in:st=0:d=0.05,afade=t=out:st={max(0.2, total_dur - 0.90):.3f}:d=0.90[sa]"
                )
            elif style_id == "beauty_reflection":
                # Smooth lush atmospheric swell across the 4.80s glossy reflection intro -> full bloom on Shot 1!
                intro_g = max(0.58, min(0.85, hook_gain if hook_gain > 0.25 else 0.68))
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_f}atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                    "aresample=48000,aformat=channel_layouts=stereo,"
                    "aecho=0.84:0.86:48|88:0.20|0.12,"
                    f"volume='if(lt(t,{h_dur:.3f}),{intro_g:.4f}+({drop_gain - intro_g:.4f})*t/{max(0.1, h_dur):.3f},{drop_gain:.4f})':eval=frame,"
                    f"afade=t=in:st=0:d=0.35,afade=t=out:st={max(0.2, total_dur - 0.85):.3f}:d=0.85[sa]"
                )
            elif hook_a_idx is None:
                # Music-only edit (e.g., Noisy dance/AMV): crisp full-spectrum music from frame 1, surging cleanly on drop!
                full_g = min(1.18, max(0.90, drop_gain))
                intro_g = max(0.72, min(full_g, hook_gain if hook_gain > 0.35 else full_g * 0.88))
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_f}atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                    "aresample=48000,aformat=channel_layouts=stereo,"
                    f"volume='if(lt(t,{h_dur:.3f}),{intro_g:.4f}+({full_g - intro_g:.4f})*t/{max(0.1, h_dur):.3f},{full_g:.4f})':eval=frame,"
                    f"afade=t=in:st=0:d=0.06,afade=t=out:st={max(0.2, total_dur - 0.65):.3f}:d=0.65[sa]"
                )
            elif hook_gain <= 0.001:
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_f}atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                    f"aresample=48000,aformat=channel_layouts=stereo,"
                    f"volume='if(lt(t,{max(0.0, h_dur - 0.02):.3f}),0.0,{drop_gain:.4f})':eval=frame,"
                    f"afade=t=out:st={max(0.2, total_dur - 0.90):.3f}:d=0.90[sa]"
                )
            else:
                rise_v = min(drop_gain * 0.42, round(hook_gain * 1.45, 4))
                post_dur = max(0.2, total_dur - h_dur)
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_f}atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                    f"aresample=48000,aformat=channel_layouts=stereo,asplit=2[sp_pre][sp_post];"
                    f"[sp_pre]atrim=0:{h_dur:.3f},asetpts=PTS-STARTPTS,lowpass=f=3000,"
                    f"volume='{hook_gain:.4f}+({rise_v - hook_gain:.4f})*t/{max(0.1, h_dur):.3f}':eval=frame,"
                    f"afade=t=in:st=0:d=0.50,afade=t=out:st={max(0.0, h_dur - 0.14):.3f}:d=0.14[sa_pre];"
                    f"[sp_post]atrim={h_dur:.3f}:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                    f"volume={drop_gain:.4f},afade=t=in:st=0:d=0.08,"
                    f"afade=t=out:st={max(0.1, post_dur - 0.95):.3f}:d=0.95[sa_post];"
                    "[sa_pre][sa_post]concat=n=2:v=0:a=1[sa]"
                )
            mix_labels.append("[sa]")

        mux_cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *audio_inputs]
        if mix_labels:
            if len(mix_labels) == 2:
                af_parts.append(
                    f"{''.join(mix_labels)}amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                    "alimiter=limit=0.94:attack=4:release=60[aout]"
                )
            else:
                af_parts.append(f"{mix_labels[0]}alimiter=limit=0.94:attack=4:release=60[aout]")
            mux_cmd += [
                "-filter_complex", ";".join(af_parts),
                "-map", "0:v:0", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
            ]
        else:
            mux_cmd += ["-map", "0:v:0", "-c:v", "copy", "-an"]
        mux_cmd += ["-movflags", "+faststart", "-shortest", str(out_video)]

        rm = subprocess.run(mux_cmd, capture_output=True, text=True, timeout=180)
        if rm.returncode != 0 or not out_video.is_file():
            raise ValueError(f"Montage final mux failed: {(rm.stderr or '')[:220]}")

    prog(96, "Saving montage to Library...")
    return {
        "style": style_id,
        "hook_duration": round(h_dur, 2),
        "shot_count": len(resolved_shots),
        "duration": total_dur,
        "width": out_w,
        "height": out_h,
        "fps": fps,
        "track_id": track["id"] if track else None,
        "track_name": (track.get("title") or track.get("name")) if track else None,
        "isolate_vocals": bool(isolate_vocals),
        "hook_caption": clean_cap,
        "caption_density": eff_cap_density,
        "adaptive_summary": (adaptive_plan.get("summary") or "") if adaptive_plan else "",
        "channel_tag": clean_tag,
        "channel_tag_mode": tag_mode,
    }


def install_montage(app, store, data: Path, persist_clip, public_clip, vault=None):
    """Install CutVelo Multi-Clip Montage Builder API routes onto the Flask app."""
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="montage")
    jobs: dict[str, dict] = {}
    jobs_lock = threading.RLock()

    @app.get("/api/montage/sources")
    def montage_sources_route():
        from background_music import list_tracks
        inputs = list_montage_inputs(store)
        tracks = [
            {
                "id": t["id"],
                "name": t.get("title") or t.get("name") or t["id"],
                "duration": t.get("duration", 0),
                "category": t.get("category", "Music"),
            }
            for t in list_tracks(data)
        ]
        return jsonify(
            ok=True,
            studio=inputs["studio"],
            clips=inputs["clips"],
            tracks=tracks,
            styles=MONTAGE_STYLES,
        )

    @app.post("/api/montage/plan")
    def montage_plan_route():
        body = request.get_json(silent=True) or {}
        hook_ref = body.get("hook_source") or {}
        montage_refs = body.get("montage_sources") or []
        track_id = str(body.get("track_id") or "").strip() or None
        style_id = str(body.get("style") or "adaptive_dynamic").strip().lower()
        default_n = (
            15 if style_id == "adaptive_dynamic"
            else (14 if style_id == "viral_glow_loop"
                  else (16 if style_id in ("electric_flash_amv", "noisy_cinema", "square_cinema", "velocity_drop")
                        else (11 if style_id == "beauty_reflection" else 18)))
        )
        target_shots = int(body.get("target_shots") or default_n)
        seed_offset = int(body.get("seed_offset") or 0)

        hook_src = resolve_input_source(store, hook_ref.get("source_type", ""), hook_ref.get("source_id", ""))
        montage_srcs = []
        for ref in montage_refs[:10]:
            s_obj = resolve_input_source(store, ref.get("source_type", ""), ref.get("source_id", ""))
            if s_obj:
                montage_srcs.append(s_obj)
        if not montage_srcs and hook_src:
            montage_srcs = [hook_src]
        if not hook_src and montage_srcs:
            hook_src = montage_srcs[0]
        if not hook_src:
            raise ValueError("Select at least one Studio video or Library clip first.")

        song_info = None
        beat_sec = (
            0.48 if style_id in ("adaptive_dynamic", "viral_glow_loop")
            else (0.43 if style_id == "electric_flash_amv"
                  else (0.52 if style_id == "noisy_cinema"
                        else (1.20 if style_id == "beauty_reflection" else 0.50)))
        )
        if track_id:
            from background_music import get_track
            t = get_track(data, track_id)
            if t and t.get("path") and Path(t["path"]).is_file():
                sa = detect_song_drop(Path(t["path"]))
                bpm = float(sa.get("bpm") or 120.0)
                if style_id == "beauty_reflection":
                    beat_sec = 1.20
                elif style_id == "electric_flash_amv":
                    beat_sec = round(max(0.38, min(0.48, 60.0 / max(115.0, min(160.0, bpm)))), 3)
                elif style_id in ("adaptive_dynamic", "noisy_cinema", "viral_glow_loop"):
                    beat_sec = round(max(0.40, min(0.56, 60.0 / max(95.0, min(160.0, bpm)))), 3)
                else:
                    beat_sec = round(max(0.38, min(0.75, 60.0 / max(75.0, min(160.0, bpm)))), 3)
                song_info = {
                    "track_id": t["id"],
                    "name": t.get("title") or t.get("name") or t["id"],
                    "song_drop_sec": sa["song_drop_sec"],
                    "bpm": round(bpm, 1),
                    "beat_sec": beat_sec,
                    "reason": sa.get("reason", ""),
                }

        hooks = suggest_speech_hooks(hook_src, max_results=3)
        best_h = hooks[0]
        exclude_win = (
            hook_src["source_type"],
            hook_src["source_id"],
            float(best_h["start"]),
            float(best_h["start"] + best_h["duration"]),
        )
        pacing_mode = str(body.get("pacing_mode") or ("major_drops" if style_id == "noisy_cinema" else "rapid_beats")).strip().lower()
        shots = scan_cinematic_shots(
            montage_srcs,
            target_shots=target_shots,
            beat_sec=beat_sec,
            exclude_window=exclude_win,
            thumb_preview=True,
            seed_offset=seed_offset,
            pacing_mode=pacing_mode,
        )
        return jsonify(
            ok=True,
            hook_suggestions=hooks,
            shots=shots,
            song_info=song_info,
            beat_sec=beat_sec,
            pacing_mode=pacing_mode,
        )

    def _run_job(job_id: str, payload: dict):
        def update(pct: int, step: str, **extra):
            with jobs_lock:
                j = jobs.get(job_id)
                if j:
                    j["progress"] = pct
                    j["step"] = step
                    j.update(extra)

        clip_id = uuid.uuid4().hex
        folder = data / "clips" / clip_id
        folder.mkdir(parents=True, exist_ok=True)
        out_mp4 = folder / "video.mp4"
        try:
            update(4, "Preparing sources...")
            hook_ref = payload.get("hook_source") or {}
            shots = payload.get("shots") or []
            style_id = str(payload.get("style") or "adaptive_dynamic").strip().lower()
            track_id = str(payload.get("track_id") or "").strip() or None
            pacing_mode = str(payload.get("pacing_mode") or ("major_drops" if style_id == "noisy_cinema" else "rapid_beats")).strip().lower()

            # Auto-plan shots if caller passed montage_sources with fewer than 2 explicit shots
            if len(shots) < 2:
                m_srcs = []
                for ref in (payload.get("montage_sources") or [])[:10]:
                    s_obj = resolve_input_source(store, ref.get("source_type", ""), ref.get("source_id", ""))
                    if s_obj:
                        m_srcs.append(s_obj)
                if not m_srcs:
                    h_obj = resolve_input_source(store, hook_ref.get("source_type", ""), hook_ref.get("source_id", ""))
                    if h_obj:
                        m_srcs = [h_obj]
                update(8, "Scanning cinematic montage shots...")
                beat_sec = float(payload.get("beat_sec") or 0.52)
                shots = scan_cinematic_shots(
                    m_srcs,
                    target_shots=int(payload.get("target_shots") or 20),
                    beat_sec=beat_sec,
                    thumb_preview=False,
                    pacing_mode=pacing_mode,
                )

            montage_meta = render_montage(
                store=store,
                data_dir=data,
                out_video=out_mp4,
                style=style_id,
                hook_source_type=hook_ref.get("source_type", ""),
                hook_source_id=hook_ref.get("source_id", ""),
                hook_start=float(payload.get("hook_start") or 0.0),
                hook_duration=float(payload.get("hook_duration") or 12.0),
                shots=shots,
                track_id=track_id,
                song_drop_sec=payload.get("song_drop_sec"),
                hook_music_volume=float(payload.get("hook_music_volume") if payload.get("hook_music_volume") is not None else 14.0),
                edit_music_volume=float(payload.get("edit_music_volume") if payload.get("edit_music_volume") is not None else 112.0),
                isolate_vocals=True if payload.get("isolate_vocals") is None else bool(payload.get("isolate_vocals")),
                hook_caption=str(payload.get("hook_caption") or ""),
                hook_caption_duration=payload.get("hook_caption_duration"),
                hook_caption_style=str(payload.get("hook_caption_style") or ("doom_editorial" if style_id == "noisy_cinema" else "cinema_serif")),
                aspect_mode=str(payload.get("aspect_mode") or "full_916"),
                keep_hook_speech=True if payload.get("keep_hook_speech") is None else bool(payload.get("keep_hook_speech")),
                burn_hook_transcript=True if payload.get("burn_hook_transcript") is None else bool(payload.get("burn_hook_transcript")),
                caption_density=payload.get("caption_density"),
                snap_hook_to_dialogue=bool(payload.get("snap_hook_to_dialogue")),
                channel_tag=str(
                    payload.get("channel_tag")
                    if payload.get("channel_tag") is not None and str(payload.get("channel_tag")).strip()
                    else (store.settings().get("brand_channel_tag") or "")
                ),
                channel_tag_mode=str(
                    payload.get("channel_tag_mode")
                    or store.settings().get("brand_channel_tag_mode")
                    or "both"
                ),
                vault=vault,
                on_progress=lambda p, s: update(p, s),
            )

            with out_mp4.open("rb") as fp:
                digest = hashlib.file_digest(fp, "sha256").hexdigest()
            info = probe(out_mp4)
            raw_title = str(payload.get("title") or "").strip()
            if not raw_title:
                cap_hint = str(payload.get("hook_caption") or "").strip()
                style_label = next((s["name"] for s in MONTAGE_STYLES if s["id"] == style_id), "Cinema Montage")
                raw_title = (f"{cap_hint[:60]} | {style_label}" if cap_hint else f"CutVelo {style_label} Edit")
            safe_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_title).strip("_")[:48] or f"Montage_{clip_id[:6]}"
            filename = f"{safe_slug}_{clip_id[:6]}.mp4"
            meta = metadata(raw_title[:95], "", "", raw_title[:95])
            cover_time = make_cover(out_mp4, folder, info, meta["cover_text"])
            cover = folder / "cover.jpg"
            platforms = list(store.settings().get("platforms", ["youtube", "instagram"]))
            vis = "unlisted" if store.settings().get("youtube_unlisted_for_studio") else "public"
            clip = {
                "id": clip_id,
                "hash": digest,
                "backend": "direct",
                "state": "ready" if platforms else "manual_ready",
                "filename": filename,
                "metadata": meta,
                "info": info,
                "video": str(out_mp4),
                "cover": str(cover),
                "cover_time": cover_time,
                "platforms": platforms,
                "request_id": "mtg-" + clip_id,
                "visibility": vis,
                "auto_requested": False,
                "scheduled_at": None,
                "made_for_kids": False,
                "ai_generated": False,
                "paid_promotion": False,
                "own_brand": False,
                "results": {},
                "error": "",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "origin": "montage-builder",
                "montage": montage_meta,
            }
            store.add(clip)
            persist_clip(clip)
            update(100, "Ready in Library!", status="done", clip_id=clip_id, clip=public_clip(clip))
        except Exception as exc:
            shutil.rmtree(folder, ignore_errors=True)
            update(100, "Failed", status="error", error=str(exc) or "Montage render failed.")

    @app.post("/api/montage/render")
    def montage_render_route():
        body = request.get_json(silent=True) or {}
        hook_ref = body.get("hook_source") or {}
        if not hook_ref.get("source_id"):
            raise ValueError("Choose an Act 1 speech source first.")
        job_id = uuid.uuid4().hex[:12]
        with jobs_lock:
            # Prune old finished jobs (>30 entries)
            if len(jobs) > 30:
                oldest = list(jobs.keys())[: len(jobs) - 20]
                for k in oldest:
                    if jobs[k].get("status") != "running":
                        jobs.pop(k, None)
            jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "progress": 2,
                "step": "Queued...",
                "clip_id": None,
                "clip": None,
                "error": "",
                "created_at": time.time(),
            }
        pool.submit(_run_job, job_id, body)
        return jsonify(ok=True, job_id=job_id), 202

    @app.get("/api/montage/jobs/<job_id>")
    def montage_job_status_route(job_id):
        with jobs_lock:
            j = jobs.get(job_id)
            if not j:
                return jsonify(ok=False, error="Montage job not found."), 404
            return jsonify(ok=True, **j)

    @app.post("/api/montage/ai-direct")
    def montage_ai_direct_route():
        """AI Director: turn a plain-English edit prompt into a complete Montage plan (and optional auto-render)."""
        from background_music import list_tracks, get_track
        from groq_ai import plan_edit_from_prompt

        body = request.get_json(silent=True) or {}
        user_prompt = str(body.get("prompt") or "").strip()
        auto_render = bool(body.get("auto_render", False))
        influences = body.get("influences") if isinstance(body.get("influences"), list) else []

        inputs_map = list_montage_inputs(store)
        all_inputs = list(inputs_map.get("studio") or []) + list(inputs_map.get("clips") or [])
        if not all_inputs:
            raise ValueError("Upload at least one video in Studio or Library first so AI Director has footage.")

        # Build compact timestamped transcript excerpts for Groq so it can pick exact dialogue windows
        snippets: dict[str, str] = {}
        for item in all_inputs[:10]:
            if not item.get("has_transcript"):
                continue
            resolved = resolve_input_source(store, item["source_type"], item["source_id"])
            cues = (resolved or {}).get("cues") or []
            if cues:
                parts_txt = []
                for c in cues[:24]:
                    if isinstance(c, dict) and str(c.get("text") or "").strip():
                        parts_txt.append(f"[{float(c.get('start') or 0):.1f}s] {str(c.get('text')).strip()}")
                if parts_txt:
                    snippets[f"{item['source_type']}:{item['source_id']}"] = " ".join(parts_txt)[:380]

        tracks = [
            {
                "id": t["id"],
                "name": t.get("title") or t.get("name") or t["id"],
                "duration": t.get("duration", 0),
                "category": t.get("category", "Music"),
            }
            for t in list_tracks(data)
        ]

        # If Gemini is configured, sample a fast timestamped 3x2 contact sheet from up to 2 source videos
        # + fetch up to 3 Scout influence thumbnails so AI Director actually SEES the footage & references.
        visual_parts: list[dict] = []
        try:
            import gemini_ai as _gem
            if _gem.get_config(vault).get("api_key"):
                import base64
                import io
                import requests as _req
                from PIL import Image, ImageDraw

                ff = _ffmpeg()
                for item in all_inputs[:2]:
                    resolved = resolve_input_source(store, item["source_type"], item["source_id"])
                    if not resolved or not Path(resolved["path"]).is_file():
                        continue
                    dur = max(1.0, float(resolved.get("duration") or 10.0))
                    # 6 evenly-spaced timestamps (5%..90%)
                    stamps = [round(dur * f, 1) for f in (0.04, 0.16, 0.32, 0.50, 0.70, 0.88)]
                    tiles = []
                    with tempfile.TemporaryDirectory() as vtmp:
                        for ti, ts in enumerate(stamps):
                            fp = Path(vtmp) / f"f_{ti}.jpg"
                            proc = subprocess.run(
                                [
                                    ff, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                                    "-ss", f"{ts:.2f}", "-i", str(resolved["path"]),
                                    "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "7", str(fp),
                                ],
                                capture_output=True,
                                timeout=12,
                            )
                            if proc.returncode == 0 and fp.is_file():
                                try:
                                    im = Image.open(fp).convert("RGB")
                                    tiles.append((ts, im))
                                except Exception:
                                    pass
                    if tiles:
                        tw, th = 240, min(260, max(135, tiles[0][1].height))
                        cols, rows = 3, 2
                        sheet = Image.new("RGB", (tw * cols, th * rows), (12, 12, 16))
                        draw = ImageDraw.Draw(sheet)
                        for idx_t, (ts, im) in enumerate(tiles[:6]):
                            im_r = im.resize((tw, th), Image.Resampling.BILINEAR)
                            gx = (idx_t % cols) * tw
                            gy = (idx_t // cols) * th
                            sheet.paste(im_r, (gx, gy))
                            draw.rectangle([gx + 4, gy + 4, gx + 68, gy + 22], fill=(0, 0, 0))
                            draw.text((gx + 8, gy + 7), f"{ts:.1f}s", fill=(110, 231, 183))
                        buf = io.BytesIO()
                        sheet.save(buf, format="JPEG", quality=76)
                        visual_parts.append({
                            "label": f"Timestamped frames from source {item['source_type']}:{item['source_id']} ({item.get('name', 'video')}, dur={dur:.1f}s):",
                            "mime_type": "image/jpeg",
                            "b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                        })

                for inf in (influences or [])[:3]:
                    if not isinstance(inf, dict):
                        continue
                    turl = str(inf.get("thumbnail") or "").strip()
                    if not turl.startswith(("http://", "https://")):
                        continue
                    try:
                        r_img = _req.get(turl, timeout=6, headers={"User-Agent": "CutVelo/1.0"})
                        if r_img.ok and 1024 <= len(r_img.content) <= 2 * 1024 * 1024:
                            im = Image.open(io.BytesIO(r_img.content)).convert("RGB")
                            im.thumbnail((360, 360))
                            buf = io.BytesIO()
                            im.save(buf, format="JPEG", quality=78)
                            visual_parts.append({
                                "label": f"Scout style/source influence thumbnail: \"{str(inf.get('title') or '')[:90]}\"",
                                "mime_type": "image/jpeg",
                                "b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                            })
                    except Exception:
                        pass
        except Exception:
            visual_parts = []

        plan = plan_edit_from_prompt(
            vault=vault,
            user_prompt=user_prompt,
            inputs=all_inputs,
            tracks=tracks,
            styles=MONTAGE_STYLES,
            transcript_snippets=snippets,
            influences=influences,
            visual_parts=visual_parts,
        )

        # Resolve song drop & scan cinematic shots right away so the plan is immediately render-ready
        style_id = plan["style"]
        pacing_mode = plan["pacing_mode"]
        hook_ref = plan["hook_source"]
        hook_src = resolve_input_source(store, hook_ref["source_type"], hook_ref["source_id"])
        montage_srcs = []
        for ref in plan["montage_sources"][:10]:
            s_obj = resolve_input_source(store, ref["source_type"], ref["source_id"])
            if s_obj:
                montage_srcs.append(s_obj)
        if not montage_srcs and hook_src:
            montage_srcs = [hook_src]

        song_info = None
        beat_sec = (
            0.43 if style_id == "electric_flash_amv"
            else (0.48 if style_id == "viral_glow_loop"
                  else (0.52 if style_id == "noisy_cinema"
                        else (1.20 if style_id == "beauty_reflection" else 0.50)))
        )
        if plan.get("track_id"):
            t = get_track(data, plan["track_id"])
            if t and t.get("path") and Path(t["path"]).is_file():
                sa = detect_song_drop(Path(t["path"]))
                bpm = float(sa.get("bpm") or 120.0)
                if style_id == "beauty_reflection":
                    beat_sec = 1.20
                elif style_id == "electric_flash_amv":
                    beat_sec = round(max(0.38, min(0.48, 60.0 / max(115.0, min(160.0, bpm)))), 3)
                elif style_id == "viral_glow_loop":
                    beat_sec = round(max(0.40, min(0.54, 60.0 / max(105.0, min(155.0, bpm)))), 3)
                elif style_id == "noisy_cinema":
                    beat_sec = round(max(0.38, min(0.55, 60.0 / max(95.0, min(160.0, bpm)))), 3)
                else:
                    beat_sec = round(max(0.38, min(0.75, 60.0 / max(75.0, min(160.0, bpm)))), 3)
                song_info = {
                    "track_id": t["id"],
                    "name": t.get("title") or t.get("name") or t["id"],
                    "song_drop_sec": sa["song_drop_sec"],
                    "bpm": round(bpm, 1),
                    "beat_sec": beat_sec,
                    "reason": sa.get("reason", ""),
                }

        exclude_win = (
            hook_src["source_type"],
            hook_src["source_id"],
            float(plan["hook_start"]),
            float(plan["hook_start"]) + float(plan["hook_duration"]),
        ) if hook_src else None
        shots = scan_cinematic_shots(
            montage_srcs,
            target_shots=int(plan["target_shots"]),
            beat_sec=beat_sec,
            exclude_window=exclude_win,
            thumb_preview=(not auto_render and not _is_render_constrained()),
            pacing_mode=pacing_mode,
        )

        resp = {
            "ok": True,
            "plan": plan,
            "shots": shots,
            "song_info": song_info,
            "beat_sec": beat_sec,
        }

        if auto_render:
            render_payload = {
                **plan,
                "shots": [
                    {
                        "source_type": s["source_type"],
                        "source_id": s["source_id"],
                        "start": s["start"],
                        "duration": s["duration"],
                    }
                    for s in shots
                ],
                "song_drop_sec": song_info["song_drop_sec"] if song_info else None,
                "beat_sec": beat_sec,
            }
            job_id = uuid.uuid4().hex[:12]
            with jobs_lock:
                jobs[job_id] = {
                    "job_id": job_id,
                    "status": "running",
                    "progress": 2,
                    "step": "AI Director queued render...",
                    "clip_id": None,
                    "clip": None,
                    "error": "",
                    "created_at": time.time(),
                }
            pool.submit(_run_job, job_id, render_payload)
            resp["job_id"] = job_id
            return jsonify(resp), 202

        return jsonify(resp), 200

    @app.post("/api/montage/analyze-frames")
    def montage_analyze_frames_route():
        """AI Frame Analyst: visually inspect candidate frames via Gemini Vision (or local cohesive clustering)
        to curate a cohesive 1-2 scene arc (or multi-source mix) with editable runner-up swap frames.
        """
        from frame_analyst import analyze_frames_for_edit

        body = request.get_json(silent=True) or {}
        hook_ref = body.get("hook_source") or {}
        montage_refs = body.get("montage_sources") or []
        track_id = str(body.get("track_id") or "").strip() or None
        style_id = str(body.get("style") or "viral_glow_loop").strip().lower()
        focus_prompt = str(body.get("focus_prompt") or "").strip()
        scope_mode = str(body.get("scope_mode") or "cohesive_arc").strip().lower()
        seed_offset = int(body.get("seed_offset") or 0)

        default_n = (
            14 if style_id == "viral_glow_loop"
            else (16 if style_id in ("electric_flash_amv", "noisy_cinema", "square_cinema", "velocity_drop")
                  else (11 if style_id == "beauty_reflection" else 16))
        )
        target_shots = int(body.get("target_shots") or default_n)

        hook_src = resolve_input_source(store, hook_ref.get("source_type", ""), hook_ref.get("source_id", ""))
        montage_srcs = []
        for ref in montage_refs[:10]:
            s_obj = resolve_input_source(store, ref.get("source_type", ""), ref.get("source_id", ""))
            if s_obj:
                montage_srcs.append(s_obj)
        if not montage_srcs and hook_src:
            montage_srcs = [hook_src]
        if not hook_src and montage_srcs:
            hook_src = montage_srcs[0]
        if not montage_srcs:
            raise ValueError("Select at least one Studio video or Library clip first.")

        song_info = None
        beat_sec = (
            0.43 if style_id == "electric_flash_amv"
            else (0.48 if style_id == "viral_glow_loop"
                  else (0.52 if style_id == "noisy_cinema"
                        else (1.20 if style_id == "beauty_reflection" else 0.50)))
        )
        if track_id:
            from background_music import get_track
            t = get_track(data, track_id)
            if t and t.get("path") and Path(t["path"]).is_file():
                sa = detect_song_drop(Path(t["path"]))
                bpm = float(sa.get("bpm") or 120.0)
                if style_id == "beauty_reflection":
                    beat_sec = 1.20
                elif style_id == "electric_flash_amv":
                    beat_sec = round(max(0.38, min(0.48, 60.0 / max(115.0, min(160.0, bpm)))), 3)
                elif style_id in ("noisy_cinema", "viral_glow_loop"):
                    beat_sec = round(max(0.40, min(0.54, 60.0 / max(95.0, min(160.0, bpm)))), 3)
                else:
                    beat_sec = round(max(0.38, min(0.75, 60.0 / max(75.0, min(160.0, bpm)))), 3)
                song_info = {
                    "track_id": t["id"],
                    "name": t.get("title") or t.get("name") or t["id"],
                    "song_drop_sec": sa["song_drop_sec"],
                    "bpm": round(bpm, 1),
                    "beat_sec": beat_sec,
                    "reason": sa.get("reason", ""),
                }

        hooks = suggest_speech_hooks(hook_src, max_results=3) if hook_src else []
        best_h = hooks[0] if hooks else None
        exclude_win = (
            (
                hook_src["source_type"],
                hook_src["source_id"],
                float(best_h["start"]),
                float(best_h["start"] + best_h["duration"]),
            )
            if (hook_src and best_h)
            else None
        )
        pacing_mode = str(body.get("pacing_mode") or ("major_drops" if style_id == "noisy_cinema" else "rapid_beats")).strip().lower()

        result = analyze_frames_for_edit(
            vault=vault,
            sources=montage_srcs,
            target_shots=target_shots,
            beat_sec=beat_sec,
            focus_prompt=focus_prompt,
            scope_mode=scope_mode,
            pacing_mode=pacing_mode,
            exclude_window=exclude_win,
            seed_offset=seed_offset,
        )
        return jsonify(
            ok=True,
            hook_suggestions=hooks,
            song_info=song_info,
            pacing_mode=pacing_mode,
            **result,
        )

    @app.get("/api/montage/scene-packs")
    def montage_scene_packs_route():
        """Scout viral clips first, then search YouTube for varied strictly HD (720p+/1080p+/4K) raw scene packs."""
        from frame_analyst import search_scene_packs_with_scout

        q = str(request.args.get("q") or "").strip()
        if len(q) < 2:
            raise ValueError("Type a character, fight, or movie scene to search (e.g. 'Gojo vs Toji').")
        try:
            limit = max(3, min(14, int(request.args.get("limit") or 10)))
        except (TypeError, ValueError):
            limit = 10
        res = search_scene_packs_with_scout(q, limit=limit, include_scout=True)
        return jsonify(
            ok=True,
            query=q,
            items=res.get("items") or [],
            scout_refs=res.get("scout_refs") or [],
            scout_angles=res.get("scout_angles") or [],
            min_quality=res.get("min_quality") or "720p+ HD (1080p+ preferred)",
        )


