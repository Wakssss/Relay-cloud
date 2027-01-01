"""Hook -> Beat Drop Mini-Edit engine (on-top post-hook beat cuts, zoom punches, flash/shake, velocity & Noisy song drop sync)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import numpy as np

from content import probe
from media_tools import ensure_media_tools
from music_beats import detect_beats as detect_music_beats

MINI_EDIT_STYLES = [
    {
        "id": "beat_drop",
        "name": "Beat Drop Punch",
        "badge": "Recommended",
        "summary": "Raw hook, then white impact flash, beat-synced zoom punches & crisp contrast on the drop.",
        "default_clip_vol": 35,
        "default_music_vol": 85,
    },
    {
        "id": "velocity_drop",
        "name": "Velocity Ramp",
        "badge": "TikTok Edit",
        "summary": "Raw hook, then alternating slow-mo (0.65x) & speed-ramp (1.42x) cuts locked to song beats.",
        "default_clip_vol": 15,
        "default_music_vol": 92,
    },
    {
        "id": "dark_aura",
        "name": "Dark Aura / Phonk",
        "badge": "Hard Edit",
        "summary": "Raw hook, then moody dark grade, vignette, bass-shake & heavy flash hits on every beat.",
        "default_clip_vol": 20,
        "default_music_vol": 90,
    },
    {
        "id": "square_cinema",
        "name": "Square Cinema 1:1",
        "badge": "Anime Edit",
        "summary": "1:1 square on pure black canvas, cold silver-cyan CC, sharp line-art, soft speech bed & beat-synced velocity drop.",
        "default_clip_vol": 0,
        "default_music_vol": 100,
        "default_hook_music_vol": 14,
    },
    {
        "id": "hopecore_cinema",
        "name": "Hopecore Cinema",
        "badge": "Emotional",
        "summary": "Tall full-screen framing, warm golden halation glow, whisper-soft music under speech & loud clean-cut drop montage.",
        "default_clip_vol": 0,
        "default_music_vol": 115,
        "default_hook_music_vol": 14,
    },
    {
        "id": "clean_punch",
        "name": "Clean Punch",
        "badge": "Brand Safe",
        "summary": "Zero flash — crisp beat-synced zoom punches & subtle color pop after the hook.",
        "default_clip_vol": 45,
        "default_music_vol": 75,
    },
]

VALID_STYLE_IDS = frozenset(s["id"] for s in MINI_EDIT_STYLES)


def _ffmpeg():
    ensure_media_tools()
    path = shutil.which("ffmpeg")
    if not path:
        raise ValueError("FFmpeg is required for Mini-Edit.")
    return path


def _is_cloud():
    if os.name == "nt":
        return False
    if str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes"):
        return False
    return bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))


def _has_audio_stream(video_path):
    try:
        raw = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "a",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "json",
                    str(video_path),
                ],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
        )
        return bool(raw.get("streams"))
    except Exception:
        return True


def _decode_mono_f32(media_path, sr=11025, start=0.0, max_seconds=65.0):
    ffmpeg = _ffmpeg()
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if start and start > 0:
        cmd += ["-ss", f"{float(start):.3f}"]
    cmd += ["-i", str(media_path)]
    if max_seconds and max_seconds > 0:
        cmd += ["-t", f"{float(max_seconds):.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode != 0 or not proc.stdout:
        return np.array([], dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def detect_clip_hook_drop(video_path, cues=None, clip_start=0.0, clip_duration=None):
    """Auto-detect the ideal post-hook drop second (typically 3.0s–6.5s) from cues or audio energy."""
    if clip_duration is None:
        info = probe(video_path)
        clip_duration = float(info.get("duration") or 12.0)
    dur = max(3.0, float(clip_duration))
    lo = min(2.4, max(1.2, dur * 0.20))
    hi = min(6.8, max(lo + 1.0, dur * 0.55))
    if dur - hi < 2.2:
        hi = max(lo + 0.5, dur - 2.2)

    # 1. Prefer natural sentence/hook boundary in transcript cues if available
    if cues:
        rel_cues = []
        for c in cues:
            cs = float(c.get("start", 0.0)) - float(clip_start)
            ce = float(c.get("end", 0.0)) - float(clip_start)
            txt = str(c.get("text") or "").strip()
            if ce > 0.2 and cs < dur and txt:
                rel_cues.append((max(0.0, cs), min(dur, ce), txt))
        rel_cues.sort(key=lambda x: x[0])

        best_cand = None
        best_score = -1.0
        for i, (cs, ce, txt) in enumerate(rel_cues):
            if not (lo <= ce <= hi):
                continue
            gap = (rel_cues[i + 1][0] - ce) if (i + 1 < len(rel_cues)) else 0.35
            punct_bonus = 1.6 if re.search(r"[.!?]$", txt) else 0.0
            gap_bonus = min(1.5, max(0.0, gap) * 3.0)
            # Sweet spot around 3.6s - 5.2s
            dist_penalty = abs(ce - 4.2) * 0.28
            score = 2.0 + punct_bonus + gap_bonus - dist_penalty
            if score > best_score:
                best_score = score
                best_cand = round(ce + min(0.08, max(0.0, gap * 0.4)), 2)
        if best_cand is not None:
            return {
                "drop_time": best_cand,
                "reason": f"Hook sentence ends cleanly at {best_cand:.1f}s",
                "duration": round(dur, 2),
            }

    # 2. Fallback: find strongest audio transition / energy jump inside [lo, hi]
    sr = 11025
    samples = _decode_mono_f32(video_path, sr=sr, start=clip_start, max_seconds=min(dur, hi + 2.0))
    hop = int(sr * 0.10)  # 100ms windows
    if len(samples) >= hop * 25:
        n_win = len(samples) // hop
        rms = np.sqrt(np.mean(samples[: n_win * hop].reshape(n_win, hop) ** 2, axis=1) + 1e-10)
        # Look for local dip -> spike (natural pause right before punchline / impact)
        best_t = None
        best_val = -1e9
        idx_lo = max(4, int(lo / 0.10))
        idx_hi = min(n_win - 5, int(hi / 0.10))
        for idx in range(idx_lo, idx_hi + 1):
            pre_pause = float(np.mean(rms[max(0, idx - 3) : idx]))
            post_hit = float(np.mean(rms[idx : min(n_win, idx + 4)]))
            t_sec = idx * 0.10
            ratio = (post_hit + 1e-4) / (pre_pause + 1e-4)
            center_bias = max(0.0, 1.0 - abs(t_sec - 4.0) / 3.0) * 0.45
            score = math.log1p(max(0.0, ratio - 1.0)) + post_hit * 2.5 + center_bias
            if score > best_val:
                best_val = score
                best_t = round(t_sec, 2)
        if best_t is not None:
            return {
                "drop_time": best_t,
                "reason": f"Audio impact / hook transition at {best_t:.1f}s",
                "duration": round(dur, 2),
            }

    fallback = round(min(max(lo, 3.8), hi), 2)
    return {
        "drop_time": fallback,
        "reason": f"Standard viral hook window ({fallback:.1f}s)",
        "duration": round(dur, 2),
    }


def detect_song_drop(audio_path):
    """Detect the song's musical beat drop / chorus hit (seconds), BPM, and post-drop beat grid."""
    sr = 11025
    samples = _decode_mono_f32(audio_path, sr=sr, start=0.0, max_seconds=65.0)
    if len(samples) < sr * 3:
        return {
            "song_drop_sec": 0.0,
            "bpm": 124.0,
            "beats": [round(i * 0.484, 3) for i in range(40)],
            "duration": round(len(samples) / sr, 2),
            "reason": "Short track — dropping from start",
        }

    dur = len(samples) / sr
    beat_info = detect_music_beats(samples, rate=sr)
    raw_beats = [float(b) for b in (beat_info.get("beats") or [])]
    bpm = float(beat_info.get("bpm") or 124.0)
    if not raw_beats:
        step = 60.0 / max(80.0, min(175.0, bpm))
        raw_beats = [round(t, 4) for t in np.arange(0.0, dur, step)]

    # Compute 0.25s window full RMS + bass energy (<200 Hz) to locate the real drop
    win = int(sr * 0.25)
    n_win = len(samples) // win
    drop_sec = raw_beats[0] if raw_beats else 0.0
    reason = "Strong opening beat"

    if n_win >= 20:
        frames = samples[: n_win * win].reshape(n_win, win)
        rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-10)
        spec = np.abs(np.fft.rfft(frames * np.hanning(win), axis=1))
        freqs = np.fft.rfftfreq(win, d=1.0 / sr)
        bass_mask = (freqs >= 35.0) & (freqs <= 190.0)
        bass = np.mean(spec[:, bass_mask], axis=1) if np.any(bass_mask) else rms
        bass_norm = bass / (np.percentile(bass, 90) + 1e-6)
        rms_norm = rms / (np.percentile(rms, 90) + 1e-6)
        punch = 0.6 * bass_norm + 0.4 * rms_norm

        # Search 2.0s -> min(42s, dur - 8s) for the strongest low-to-high bass/energy drop
        start_i = max(8, int(2.0 / 0.25))
        end_i = min(n_win - 12, int(min(42.0, max(6.0, dur - 8.0)) / 0.25))
        best_i = None
        best_jump = 0.22  # minimum meaningful jump to count as a drop
        for i in range(start_i, end_i):
            pre = float(np.mean(punch[max(0, i - 8) : i]))
            post = float(np.mean(punch[i : min(n_win, i + 10)]))
            jump = (post - pre) * (0.75 + 0.5 * min(1.5, post))
            if post >= 0.72 and jump > best_jump:
                best_jump = jump
                best_i = i

        if best_i is not None:
            cand = best_i * 0.25
            # Snap to closest detected beat within 0.35s so the drop hits right on the transient
            closest = min(raw_beats, key=lambda b: abs(b - cand))
            drop_sec = round(closest if abs(closest - cand) <= 0.35 else cand, 3)
            reason = f"Detected bass/chorus drop at {drop_sec:.1f}s ({round(bpm)} BPM)"
        else:
            # Pick highest-energy beat in the first 12s
            early_beats = [b for b in raw_beats if 0.0 <= b <= min(12.0, max(2.0, dur - 8.0))]
            if early_beats:
                best_b = max(
                    early_beats,
                    key=lambda b: float(punch[min(n_win - 1, int(b / 0.25))]),
                )
                drop_sec = round(best_b, 3)
                reason = f"Peak downbeat at {drop_sec:.1f}s ({round(bpm)} BPM)"

    # Relative beats starting from drop_sec
    rel_beats = [round(b - drop_sec, 4) for b in raw_beats if b >= drop_sec - 0.02]
    if not rel_beats or rel_beats[0] > 0.15:
        rel_beats.insert(0, 0.0)
    else:
        rel_beats[0] = 0.0

    return {
        "song_drop_sec": round(float(drop_sec), 3),
        "bpm": round(float(bpm), 1),
        "beats": rel_beats,
        "duration": round(float(dur), 2),
        "reason": reason,
    }


def _select_cut_beats(rel_beats, edit_duration, style_id="beat_drop", bpm=124.0):
    """Pick clean, punchy beat-hit intervals across the post-drop section (never jittery or over-cut)."""
    edit_dur = max(1.0, float(edit_duration))
    # Target rhythmic spacing: every 2 beats (~0.85s–1.35s) for punchy edits, max 11 segments for fast Render speed
    min_gap = 0.48 if style_id == "hopecore_cinema" else (0.72 if style_id in ("velocity_drop", "dark_aura", "square_cinema") else 0.85)
    max_gap = 0.85 if style_id == "hopecore_cinema" else (1.15 if style_id == "square_cinema" else (1.45 if style_id in ("velocity_drop", "dark_aura") else 1.75))

    beats = [0.0]
    for b in rel_beats:
        if b <= 0.05 or b >= edit_dur - 0.45:
            continue
        if b - beats[-1] >= min_gap:
            beats.append(round(b, 3))
            if len(beats) >= 11:
                break

    # If song beats were sparse or missing, synthesize crisp tempo grid
    if len(beats) < 2 and edit_dur >= 1.8:
        beat_step = (60.0 / max(80.0, min(170.0, bpm or 124.0))) * 2.0
        beat_step = max(min_gap, min(max_gap, beat_step))
        t = beat_step
        while t < edit_dur - 0.45 and len(beats) < 11:
            beats.append(round(t, 3))
            t += beat_step

    # Subdivide any overly long gaps
    refined = [beats[0]]
    for b in beats[1:]:
        while b - refined[-1] > max_gap * 1.35 and len(refined) < 11:
            refined.append(round(refined[-1] + max_gap, 3))
        if b - refined[-1] >= 0.45:
            refined.append(b)
    if edit_dur - refined[-1] > max_gap * 1.4 and len(refined) < 11:
        t = refined[-1] + max_gap
        while t < edit_dur - 0.45 and len(refined) < 11:
            refined.append(round(t, 3))
            t += max_gap

    refined.append(round(edit_dur, 3))
    return refined


def _render_impact_title_png(text, out_path, width=1080):
    """Render a bold, ultra-clean single-line CapCut-style drop impact title PNG (transparent RGBA)."""
    clean = re.sub(r"[^\x20-\x7E]", "", str(text or "")).strip().upper()[:32]
    if not clean:
        return None
    from PIL import Image, ImageDraw, ImageFont

    font_candidates = [
        Path("C:/Windows/Fonts/ariblk.ttf"),
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
    ]
    font_path = next((p for p in font_candidates if p.exists()), None)
    if not font_path:
        return None

    scale = width / 1080.0
    max_w = int(width * 0.86)
    fsize = int(round(92 * scale))
    font = ImageFont.truetype(str(font_path), fsize)
    while fsize > int(42 * scale):
        bbox = font.getbbox(clean)
        if (bbox[2] - bbox[0]) <= max_w:
            break
        fsize -= 4
        font = ImageFont.truetype(str(font_path), fsize)

    bbox = font.getbbox(clean)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x = int(round(36 * scale))
    pad_y = int(round(28 * scale))
    img_w = tw + pad_x * 2
    img_h = th + pad_y * 2
    img = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    stroke = max(3, int(round(8 * scale)))
    tx = pad_x - bbox[0]
    ty = pad_y - bbox[1]
    # Hard drop shadow + crisp black stroke + bright white fill
    draw.text((tx + int(4 * scale), ty + int(6 * scale)), clean, font=font, fill=(0, 0, 0, 210))
    draw.text(
        (tx, ty),
        clean,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=stroke,
        stroke_fill=(0, 0, 0, 245),
    )
    img.save(str(out_path), "PNG")
    return {"path": str(out_path), "width": img_w, "height": img_h, "text": clean}


def _render_hook_caption_png(text, out_path, width=1080, height=1920, caption_style="cinema_serif"):
    """Render styled opening-line caption PNG using CutVelo's bundled fonts and caption style palettes."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    from caption_styles import font_for_style, MIXED_CASE_STYLES

    raw = re.sub(r"[^\x20-\x7E]", "", str(text or "")).strip()[:96]
    if not raw:
        return None
    style_key = str(caption_style or "cinema_serif").strip().lower()
    font_path = font_for_style(style_key)
    if not font_path:
        return None

    # Style-specific hero glow & fill palettes
    palettes = {
        "doom_editorial": ((68, 235, 152, 235), (42, 200, 128, 235), (244, 253, 248, 255), (10, 32, 20, 220)),
        "gothic_aura": ((242, 76, 48, 240), (210, 42, 24, 240), (252, 238, 234, 255), (28, 8, 8, 225)),
        "editorial_italic": ((210, 228, 235, 175), (180, 205, 220, 175), (245, 247, 250, 255), (12, 16, 22, 215)),
        "mint_focus": ((110, 255, 185, 240), (70, 225, 155, 240), (240, 255, 248, 255), (10, 30, 20, 215)),
        "comic_punch": ((255, 218, 80, 240), (240, 185, 40, 240), (255, 238, 130, 255), (24, 18, 6, 230)),
        "highlight_reveal": ((255, 230, 60, 235), (235, 200, 20, 235), (255, 248, 180, 255), (24, 20, 6, 225)),
    }
    hero_glow, hero_stroke_glow, hero_fg, hero_fg_stroke = palettes.get(
        style_key,
        ((75, 225, 255, 240), (45, 200, 255, 240), (235, 252, 255, 255), (10, 26, 44, 210)),
    )

    scale = width / 1080.0
    f_small = ImageFont.truetype(str(font_path), max(22, int(round(40 * scale))))
    f_hero = ImageFont.truetype(str(font_path), max(30, int(round(58 * scale))))

    # Split cleanly into 2 balanced lines; preserve natural case for editorial_italic/cinema
    words = raw.split() if style_key in MIXED_CASE_STYLES else raw.upper().split()
    sep = " " if style_key in MIXED_CASE_STYLES else "  "
    if len(words) <= 3:
        line1, line2 = [], words
    else:
        split_at = max(1, (len(words) + 1) // 2)
        line1, line2 = words[:split_at], words[split_at:]
    hero_count = 2 if len(line2) >= 3 else 1
    lines = []
    if line1:
        lines.append([(sep.join(line1), "small")])
    if len(line2) > hero_count:
        prefix = sep.join(line2[:-hero_count]) + sep
        hero = sep.join(line2[-hero_count:])
        lines.append([(prefix, "small"), (hero, "hero")])
    else:
        lines.append([(sep.join(line2), "hero")])

    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    max_w_limit = int(width * 0.88)
    for _ in range(5):
        widths = [sum(int(dummy.textlength(t, font=(f_hero if st == "hero" else f_small))) for t, st in segs) for segs in lines]
        if max(widths) <= max_w_limit:
            break
        f_small = ImageFont.truetype(str(font_path), max(18, int(f_small.size * 0.88)))
        f_hero = ImageFont.truetype(str(font_path), max(24, int(f_hero.size * 0.88)))

    line_metrics = []
    for segs in lines:
        tot_w = sum(int(dummy.textlength(t, font=(f_hero if st == "hero" else f_small))) for t, st in segs)
        max_h = max((int(f_hero.size * 1.12) if st == "hero" else int(f_small.size * 1.15)) for _, st in segs)
        line_metrics.append((tot_w, max_h))
    max_w = max(w for w, _ in line_metrics)
    gap = int(round(16 * scale))
    block_h = sum(h for _, h in line_metrics) + gap * max(0, len(lines) - 1)

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    cx, cy = width // 2, int(height * 0.65)
    pad_x = max_w // 2 + int(round(84 * scale))
    pad_y = block_h // 2 + int(round(50 * scale))
    ImageDraw.Draw(shadow).ellipse([cx - pad_x, cy - pad_y, cx + pad_x, cy + pad_y], fill=(6, 10, 18, 178))
    canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(radius=max(12, int(round(44 * scale))))))

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    txt_l = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdr = ImageDraw.Draw(glow)
    tdr = ImageDraw.Draw(txt_l)

    y = cy - block_h // 2
    for (lw, lh), segs in zip(line_metrics, lines):
        x = cx - lw // 2
        for txt, st in segs:
            f = f_hero if st == "hero" else f_small
            y_adj = y + (lh - f.size) // 2
            if st == "hero":
                gdr.text((x, y_adj), txt, font=f, fill=hero_glow, stroke_width=max(2, int(round(6 * scale))), stroke_fill=hero_stroke_glow)
                tdr.text((x, y_adj), txt, font=f, fill=hero_fg, stroke_width=max(1, int(round(2 * scale))), stroke_fill=hero_fg_stroke)
            else:
                gdr.text((x, y_adj), txt, font=f, fill=(225, 238, 255, 130), stroke_width=max(1, int(round(2 * scale))), stroke_fill=(200, 225, 255, 130))
                tdr.text((x, y_adj), txt, font=f, fill=(248, 250, 255, 245), stroke_width=max(1, int(round(2 * scale))), stroke_fill=(12, 16, 26, 200))
            x += int(dummy.textlength(txt, font=f))
        y += lh + gap

    canvas = Image.alpha_composite(canvas, glow.filter(ImageFilter.GaussianBlur(radius=max(6, int(round(16 * scale))))))
    canvas = Image.alpha_composite(canvas, glow.filter(ImageFilter.GaussianBlur(radius=max(3, int(round(6 * scale))))))
    canvas = Image.alpha_composite(canvas, txt_l)
    canvas.save(str(out_path), "PNG")
    return {"path": str(out_path), "text": raw}


def _segment_vf(width, height, fps, style_id, seg_idx, speed=1.0, impact_png=None, already_sized=False):
    """Build fast, jitter-free per-frame FFmpeg video filter for a single post-drop beat segment."""
    is_drop = seg_idx == 0
    direction = 1 if (seg_idx % 2 == 0) else -1

    if style_id == "square_cinema":
        sq = (min(width, height) // 2) * 2
        y_pad = max(0, (height - sq) // 2)
        base_z = 1.05
        z_amp = 0.28 if is_drop else 0.17
        z_decay = 9.0 if is_drop else 12.5
        # Alternating directional whip-shift inside the 1:1 square viewport
        whip_axis = seg_idx % 4
        if whip_axis == 0:
            sx, sy = (34 if is_drop else 24) * direction, 12
        elif whip_axis == 1:
            sx, sy = -28, 10
        elif whip_axis == 2:
            sx, sy = 12, 26 * direction
        else:
            sx, sy = 26, -16
        flash = 0.44 if is_drop else 0.18
        f_decay = 14.0 if is_drop else 20.0
        parts = []
        if abs(speed - 1.0) > 0.02:
            parts.append(f"setpts=(PTS-STARTPTS)/{speed:.4f}")
        else:
            parts.append("setpts=PTS-STARTPTS")
        parts.append(f"scale={sq}:{sq}:force_original_aspect_ratio=increase,crop={sq}:{sq},setsar=1")
        tail_sq = (int(sq * base_z) // 2) * 2
        parts.append(
            f"scale=w='if(lt(t,0.42),trunc({sq}*({base_z:.3f}+{z_amp:.3f}*exp(-{z_decay:.1f}*t))/2)*2,{tail_sq})':"
            f"h='if(lt(t,0.42),trunc({sq}*({base_z:.3f}+{z_amp:.3f}*exp(-{z_decay:.1f}*t))/2)*2,{tail_sq})':eval=frame:flags=fast_bilinear"
        )
        parts.append(
            f"crop={sq}:{sq}:"
            f"'clip((iw-{sq})/2+if(lt(t,0.38),{sx}*sin(44*t)*exp(-11*t),0),0,iw-{sq})':"
            f"'clip((ih-{sq})/2+if(lt(t,0.38),{sy}*cos(40*t)*exp(-11*t),0),0,ih-{sq})'"
        )
        parts.append(
            f"cas=0.45,"
            f"curves=master='0/0 0.14/0.10 0.50/0.52 0.85/0.91 1/1',"
            f"colorbalance=bs=0.06:bm=0.04:bh=0.05:gs=0.01:rs=-0.04:rm=-0.02,"
            f"eq=contrast=1.16:saturation=1.14:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.01,-0.01)':eval=frame,"
            f"unsharp=5:5:0.75:5:5:0.0,vignette=PI/4.6"
        )
        parts.append(f"pad={width}:{height}:(ow-iw)/2:{y_pad}:color=black,setsar=1")
        parts.append(f"fps={fps}")
        if is_drop and impact_png:
            png_escaped = str(impact_png["path"]).replace("\\", "/").replace(":", "\\:")
            base_chain = ",".join(parts)
            return (
                f"[0:v]{base_chain}[vmain];"
                f"movie='{png_escaped}',loop=-1:size=1,setpts=N/({fps}*TB),format=rgba,"
                f"fade=t=out:st=0.58:d=0.27:alpha=1[itxt];"
                f"[vmain][itxt]overlay=(W-w)/2:(H-h)/2-H*0.04:shortest=1:enable='lte(t,0.88)',format=yuv420p[vout]"
            )
        parts.append("format=yuv420p")
        return ",".join(parts)

    if style_id == "hopecore_cinema":
        # Clean hard cuts (zero shake/flash) + HDR-enhanced dynamic range + warm golden-hour halation screen glow
        return (
            f"setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height},setsar=1,"
            "cas=0.45,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',"
            "colorbalance=rs=0.04:rm=0.05:rh=0.05:gs=0.01:gm=0.02:bs=-0.03:bm=-0.02,"
            "eq=contrast=1.12:saturation=1.22:brightness=0.012,unsharp=5:5:0.55:5:5:0.0,"
            "split=2[hbase][hhi];"
            "[hhi]lutyuv=y='if(gt(val,156),(val-156)*2.3,0)',gblur=sigma=14[hglow];"
            f"[hbase][hglow]blend=all_mode=screen:all_opacity=0.26,fps={fps},format=yuv420p"
        )

    if style_id == "dark_aura":
        base_z = 1.04
        z_amp = 0.18 if is_drop else 0.11
        z_decay = 10.0 if is_drop else 14.0
        sx = (16 if is_drop else 10) * direction
        sy = 11 if is_drop else 6
        flash = 0.44 if is_drop else 0.15
        f_decay = 16.0 if is_drop else 22.0
        grade = f"cas=0.45,curves=master='0/0 0.15/0.09 0.50/0.51 0.85/0.92 1/1',eq=contrast=1.20:saturation=0.92:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.05,-0.05)':eval=frame,unsharp=5:5:0.60:5:5:0.0,vignette=PI/3.8"
    elif style_id == "velocity_drop":
        base_z = 1.04
        z_amp = 0.17 if is_drop else 0.11
        z_decay = 9.0 if is_drop else 13.0
        sx = (13 if is_drop else 8) * direction
        sy = 8 if is_drop else 5
        flash = 0.40 if is_drop else 0.14
        f_decay = 16.0 if is_drop else 22.0
        grade = f"cas=0.45,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',eq=contrast=1.14:saturation=1.22:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.01,-0.01)':eval=frame,unsharp=5:5:0.55:5:5:0.0"
    elif style_id == "clean_punch":
        base_z = 1.03
        z_amp = 0.11 if is_drop else 0.075
        z_decay = 11.0 if is_drop else 15.0
        sx = (5 if is_drop else 3) * direction
        sy = 3 if is_drop else 2
        grade = "cas=0.42,curves=master='0/0 0.14/0.11 0.50/0.52 0.85/0.91 1/1',eq=contrast=1.10:saturation=1.16,unsharp=5:5:0.50:5:5:0.0"
    else:  # beat_drop (default)
        base_z = 1.035
        z_amp = 0.16 if is_drop else 0.10
        z_decay = 11.0 if is_drop else 14.0
        sx = (14 if is_drop else 8) * direction
        sy = 9 if is_drop else 5
        flash = 0.40 if is_drop else 0.13
        f_decay = 17.0 if is_drop else 22.0
        grade = f"cas=0.45,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',eq=contrast=1.14:saturation=1.20:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.01,-0.01)':eval=frame,unsharp=5:5:0.55:5:5:0.0"

    parts = []
    if abs(speed - 1.0) > 0.02:
        parts.append(f"setpts=(PTS-STARTPTS)/{speed:.4f}")
    else:
        parts.append("setpts=PTS-STARTPTS")

    # Skip redundant pre-scale when source is already exact target WxH
    if not already_sized:
        parts.append(f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height},setsar=1")
    else:
        parts.append("setsar=1")

    tail_w = (int(width * base_z) // 2) * 2
    tail_h = (int(height * base_z) // 2) * 2
    parts.append(
        f"scale=w='if(lt(t,0.40),trunc({width}*({base_z:.3f}+{z_amp:.3f}*exp(-{z_decay:.1f}*t))/2)*2,{tail_w})':"
        f"h='if(lt(t,0.40),trunc({height}*({base_z:.3f}+{z_amp:.3f}*exp(-{z_decay:.1f}*t))/2)*2,{tail_h})':eval=frame:flags=fast_bilinear"
    )
    parts.append(
        f"crop={width}:{height}:"
        f"'clip((iw-{width})/2+if(lt(t,0.38),{sx}*sin(52*t)*exp(-14*t),0),0,iw-{width})':"
        f"'clip((ih-{height})/2+if(lt(t,0.38),{sy}*cos(46*t)*exp(-14*t),0),0,ih-{height})'"
    )
    parts.append(grade)
    parts.append(f"fps={fps}")

    if is_drop and impact_png:
        # Pop-in centered impact title for 0.85s right on the drop
        png_escaped = str(impact_png["path"]).replace("\\", "/").replace(":", "\\:")
        base_chain = ",".join(parts)
        return (
            f"[0:v]{base_chain}[vmain];"
            f"movie='{png_escaped}',loop=-1:size=1,setpts=N/({fps}*TB),format=rgba,"
            f"fade=t=out:st=0.58:d=0.27:alpha=1[itxt];"
            f"[vmain][itxt]overlay=(W-w)/2:(H-h)/2-H*0.04:shortest=1:enable='lte(t,0.88)',format=yuv420p[vout]"
        )

    parts.append("format=yuv420p")
    return ",".join(parts)


def _encode_args(fps):
    cloud = _is_cloud()
    threads = "1" if cloud else "4"
    in_threads = ["-threads", "1"] if cloud else []
    bt709 = [
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
    ]
    enc = (
        [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-profile:v", "high",
            "-x264-params", "rc-lookahead=6:sync-lookahead=0:bframes=1:ref=1:threads=1",
            "-maxrate", "14M", "-bufsize", "18M",
            *bt709,
        ]
        if cloud
        else [
            "-c:v", "libx264", "-preset", "fast", "-crf", "17", "-profile:v", "high",
            *bt709,
        ]
    )
    return in_threads, enc, threads


def apply_mini_edit_to_file(
    src_video,
    out_video,
    data_dir=None,
    style="beat_drop",
    drop_time=None,
    track_id=None,
    song_drop_sec=None,
    song_mode="buildup",
    edit_music_volume=85,
    edit_clip_volume=35,
    hook_music_volume=None,
    isolate_vocals=None,
    hook_caption="",
    hook_caption_duration=None,
    impact_text="",
    cues=None,
    clip_start=0.0,
    audio_source_video=None,
):
    """Apply a Hook -> Beat Drop Mini-Edit onto an already-rendered vertical MP4."""
    ffmpeg = _ffmpeg()
    src_path = Path(src_video)
    if not src_path.is_file():
        raise ValueError("Source clip video file is missing.")

    style_id = str(style or "beat_drop").strip().lower()
    if style_id not in VALID_STYLE_IDS:
        raise ValueError("Choose a valid Mini-Edit style.")

    song_mode = "drop_only" if str(song_mode or "").strip().lower() == "drop_only" else "buildup"
    has_music_track = bool(track_id and str(track_id).strip())
    if isolate_vocals is None:
        use_vocal_iso = has_music_track or style_id in ("hopecore_cinema", "square_cinema")
    else:
        use_vocal_iso = bool(isolate_vocals)
    try:
        music_vol = float(edit_music_volume if edit_music_volume is not None else 85)
        clip_vol = float(edit_clip_volume if edit_clip_volume is not None else 35)
        if hook_music_volume is not None and str(hook_music_volume).strip() != "":
            hook_music_vol = float(hook_music_volume)
        else:
            hook_music_vol = 14.0 if style_id in ("square_cinema", "hopecore_cinema") else 18.0
    except (TypeError, ValueError):
        raise ValueError("Enter valid numbers for music and clip volume.") from None
    if not (0 <= music_vol <= 130) or not (0 <= clip_vol <= 100) or not (0 <= hook_music_vol <= 60):
        raise ValueError("Volumes out of range (music 0-130%, speech music 0-60%, clip 0-100%).")

    info = probe(src_path)
    duration = float(info.get("duration") or 0.0)
    if duration < 3.5:
        raise ValueError("Clip must be at least 3.5 seconds long for a post-hook Mini-Edit.")

    src_w = int(info.get("width") or 1080)
    src_h = int(info.get("height") or 1920)
    width = max(360, (src_w // 2) * 2)
    height = max(640, (src_h // 2) * 2)
    already_sized = (src_w == width and src_h == height)
    fps = 30
    if not _is_cloud():
        try:
            fr_raw = str(info.get("frame_rate") or "60/1")
            if "/" in fr_raw:
                num, den = fr_raw.split("/", 1)
                fr_val = float(num) / max(1.0, float(den))
            else:
                fr_val = float(fr_raw)
            fps = 60 if fr_val >= 50.0 else max(24, min(60, int(round(fr_val))))
        except Exception:
            fps = 60

    # Resolve drop_time (auto-detect if omitted)
    if drop_time is None or str(drop_time).strip() == "":
        det = detect_clip_hook_drop(src_path, cues=cues, clip_start=clip_start, clip_duration=duration)
        drop_sec = float(det["drop_time"])
    else:
        try:
            drop_sec = float(drop_time)
        except (TypeError, ValueError):
            raise ValueError("Enter a valid drop time in seconds.") from None
        if not math.isfinite(drop_sec) or drop_sec < 1.0 or drop_sec > duration - 1.5:
            raise ValueError(f"Drop time must be between 1.0s and {max(1.5, duration - 1.5):.1f}s.")
    drop_sec = round(drop_sec, 3)

    # Resolve optional Music Library / Noisy track + song drop timestamp
    track = None
    track_path = None
    song_analysis = None
    if track_id and str(track_id).strip() and data_dir is not None:
        from background_music import get_track

        track = get_track(data_dir, str(track_id).strip())
        if not track or not track.get("path") or not Path(track["path"]).is_file():
            raise ValueError("Selected music track was not found in CutVelo Music Library.")
        track_path = Path(track["path"])
        song_analysis = detect_song_drop(track_path)
        if song_drop_sec is None or str(song_drop_sec).strip() == "":
            eff_song_drop = float(song_analysis["song_drop_sec"])
        else:
            try:
                eff_song_drop = max(0.0, float(song_drop_sec))
            except (TypeError, ValueError):
                raise ValueError("Enter a valid song drop offset in seconds.") from None
            if track.get("duration") and eff_song_drop >= float(track["duration"]) - 1.0:
                eff_song_drop = 0.0
    else:
        eff_song_drop = 0.0

    # Determine beat cut timestamps across the post-drop section
    edit_span = max(1.0, duration - drop_sec)
    rel_beats = song_analysis["beats"] if song_analysis else []
    bpm = song_analysis["bpm"] if song_analysis else 124.0
    cut_points = _select_cut_beats(rel_beats, edit_span, style_id=style_id, bpm=bpm)

    in_threads, enc_args, threads = _encode_args(fps)
    out_file = Path(out_video)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    audio_src = Path(audio_source_video) if (audio_source_video and Path(audio_source_video).is_file()) else src_path
    has_clip_audio = _has_audio_stream(audio_src)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        part_files = []

        # Optional 1-line impact title PNG for the drop frame
        clean_impact = re.sub(r"[^\x20-\x7E]", "", str(impact_text or "")).strip()[:32]
        impact_png = _render_impact_title_png(clean_impact, tmp_dir / "impact.png", width=width) if clean_impact else None

        # Optional stylistic opening-line Cinzel serif caption (shown ONLY on the opening line, then clean!)
        clean_hook_cap = re.sub(r"[^\x20-\x7E]", "", str(hook_caption or "")).strip()[:96]
        hook_cap_png = _render_hook_caption_png(clean_hook_cap, tmp_dir / "hook_cap.png", width=width, height=height) if clean_hook_cap else None
        try:
            cap_dur = float(hook_caption_duration) if (hook_caption_duration is not None and str(hook_caption_duration).strip() != "") else min(6.0, max(1.6, drop_sec - 0.25))
        except (TypeError, ValueError):
            cap_dur = min(6.0, max(1.6, drop_sec - 0.25))
        cap_dur = round(max(1.2, min(drop_sec - 0.1, cap_dur)), 2)

        # Part 0: Raw, clean Hook (0 -> drop_sec)
        hook_part = tmp_dir / "part_000.mp4"
        use_fc_hook = False
        if style_id == "square_cinema":
            sq = (min(width, height) // 2) * 2
            y_pad = max(0, (height - sq) // 2)
            hook_vf = (
                f"scale={sq}:{sq}:force_original_aspect_ratio=increase,crop={sq}:{sq},setsar=1,"
                f"colorbalance=bs=0.06:bm=0.04:bh=0.05:gs=0.01:rs=-0.04:rm=-0.02,"
                f"eq=contrast=1.13:saturation=1.06,unsharp=5:5:0.70:5:5:0.0,vignette=PI/4.6,"
                f"pad={width}:{height}:(ow-iw)/2:{y_pad}:color=black,setsar=1,fps={fps}"
            )
        elif style_id == "hopecore_cinema":
            use_fc_hook = True
            hook_vf = (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,"
                "colorbalance=rs=0.04:rm=0.05:rh=0.05:gs=0.01:gm=0.02:bs=-0.03:bm=-0.02,"
                "eq=contrast=1.07:saturation=1.16:brightness=0.015,unsharp=5:5:0.45:5:5:0.0,"
                "split=2[hb][hh];[hh]lutyuv=y='if(gt(val,158),(val-158)*2.2,0)',gblur=sigma=14[hg];"
                f"[hb][hg]blend=all_mode=screen:all_opacity=0.24,fps={fps}"
            )
        else:
            hook_vf = (
                f"setsar=1,fps={fps}"
                if already_sized
                else f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps={fps}"
            )

        hook_cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            *in_threads,
            "-ss", "0.000", "-i", str(src_path), "-t", f"{drop_sec:.3f}",
        ]
        if hook_cap_png:
            fade_out_c = max(0.3, round(cap_dur - 0.24, 3))
            hook_cmd += ["-loop", "1", "-i", str(hook_cap_png["path"])]
            hook_fc = (
                f"[0:v]{hook_vf}[vhook];"
                f"[1:v]format=rgba,trim=0:{cap_dur + 0.1:.3f},setpts=PTS-STARTPTS,"
                f"fade=t=in:st=0:d=0.18:alpha=1,fade=t=out:st={fade_out_c:.3f}:d=0.24:alpha=1[hcap];"
                f"[vhook][hcap]overlay=0:0:enable='lte(t,{cap_dur:.3f})':shortest=0,format=yuv420p[vout]"
            )
            hook_cmd += ["-filter_complex", hook_fc, "-map", "[vout]"]
        elif use_fc_hook:
            hook_cmd += ["-filter_complex", f"[0:v]{hook_vf},format=yuv420p[vout]", "-map", "[vout]"]
        else:
            hook_cmd += ["-vf", f"{hook_vf},format=yuv420p"]
        hook_cmd += [
            "-t", f"{drop_sec:.3f}",
            *enc_args,
            "-r", str(fps), "-video_track_timescale", "30000",
            "-threads", threads, "-an", str(hook_part),
        ]
        me_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        me_timeout = 600 if width >= 2160 else 240
        p0 = subprocess.run(hook_cmd, capture_output=True, text=True, timeout=me_timeout, creationflags=me_flags)
        if p0.returncode != 0 or not hook_part.is_file():
            raise ValueError(f"Mini-Edit hook render failed: {(p0.stderr or '')[:220]}")
        part_files.append(hook_part)

        # Parts 1..N: Beat-synced post-drop edit segments
        actual_edit_dur = 0.0
        for idx in range(len(cut_points) - 1):
            seg_rel_s = cut_points[idx]
            seg_rel_e = cut_points[idx + 1]
            src_seg_dur = max(0.28, seg_rel_e - seg_rel_s)
            src_seg_start = drop_sec + seg_rel_s

            # Velocity style alternates slow-mo on strong beats (even idx) and snappy ramp on pickups (odd idx)
            if style_id == "velocity_drop":
                speed = 0.68 if (idx % 2 == 0) else 1.42
                # Trim output duration to match the beat window so the next cut STILL lands right on the song beat!
                out_seg_dur = src_seg_dur
                read_dur = min(duration - src_seg_start, src_seg_dur * speed + 0.12)
                if read_dur < 0.25:
                    break
            elif style_id == "square_cinema":
                speed = 1.15
                out_seg_dur = src_seg_dur
                read_dur = min(duration - src_seg_start, src_seg_dur * speed + 0.12)
                if read_dur < 0.25:
                    break
            else:
                speed = 1.0
                out_seg_dur = src_seg_dur
                read_dur = src_seg_dur

            seg_file = tmp_dir / f"part_{idx + 1:03d}.mp4"
            vf_spec = _segment_vf(
                width, height, fps, style_id, idx,
                speed=speed,
                impact_png=(impact_png if idx == 0 else None),
                already_sized=already_sized,
            )
            cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads,
                "-ss", f"{src_seg_start:.3f}", "-i", str(src_path), "-t", f"{read_dur:.3f}",
            ]
            if (idx == 0 and impact_png) or style_id == "hopecore_cinema":
                if style_id == "hopecore_cinema":
                    cmd += ["-filter_complex", f"[0:v]{vf_spec}[vout]", "-map", "[vout]"]
                else:
                    cmd += ["-filter_complex", vf_spec, "-map", "[vout]"]
            else:
                cmd += ["-vf", vf_spec]
            cmd += [
                "-t", f"{out_seg_dur:.3f}",
                *enc_args,
                "-r", str(fps), "-video_track_timescale", "30000",
                "-threads", threads, "-an", str(seg_file),
            ]
            pr = subprocess.run(cmd, capture_output=True, text=True, timeout=me_timeout, creationflags=me_flags)
            if pr.returncode != 0 or not seg_file.is_file():
                raise ValueError(f"Mini-Edit beat segment {idx + 1} failed: {(pr.stderr or '')[:220]}")
            part_files.append(seg_file)
            actual_edit_dur += out_seg_dur

        concat_txt = tmp_dir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{str(p).replace(chr(92), '/')}'" for p in part_files),
            encoding="utf-8",
        )
        total_out_dur = round(drop_sec + actual_edit_dur, 3)

        # Build audio mixgraph: raw/isolated speech -> ducked clip + song drop slammed right at drop_sec!
        mux_cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
        ]
        audio_inputs = []
        clip_a_idx = None
        song_a_idx = None
        next_idx = 1

        if has_clip_audio:
            audio_inputs += ["-i", str(audio_src)]
            clip_a_idx = next_idx
            next_idx += 1

        if track_path is not None:
            # Align song_drop_sec to hit at exact drop_sec!
            if song_mode == "drop_only":
                song_seek = eff_song_drop
                song_delay_ms = int(round(drop_sec * 1000))
            else:
                if eff_song_drop >= drop_sec:
                    song_seek = eff_song_drop - drop_sec
                    song_delay_ms = 0
                else:
                    song_seek = 0.0
                    song_delay_ms = int(round((drop_sec - eff_song_drop) * 1000))
            audio_inputs += ["-stream_loop", "-1", "-ss", f"{song_seek:.3f}", "-i", str(track_path)]
            song_a_idx = next_idx
            next_idx += 1

        mux_cmd += audio_inputs

        af_parts = []
        mix_labels = []
        fade_out_st = max(0.0, round(total_out_dur - 0.42, 3))
        clip_post_gain = round(clip_vol / 100.0, 4)
        music_post_gain = round(music_vol / 100.0, 4)

        if clip_a_idx is not None:
            # Optional neural vocal isolation (RNNoise sh.rnnn + dialoguenhance + noise gate) strips episode BGM & crowd noise!
            rnnoise_model = Path(__file__).resolve().parent / "models" / "sh.rnnn"
            iso_chain = ""
            if use_vocal_iso:
                rnn_part = ""
                if rnnoise_model.is_file():
                    esc_m = str(rnnoise_model).replace("\\", "/").replace(":", "\\:")
                    rnn_part = f"arnndn=m='{esc_m}':mix=0.88,"
                iso_chain = (
                    f"dialoguenhance=original=0.85:enhance=2.0:voice=2.2,"
                    f"pan=mono|c0=0.5*c0+0.5*c1,highpass=f=100,lowpass=f=7600,"
                    f"{rnn_part}afftdn=nr=14:nf=-38:tn=1,"
                    f"agate=threshold=-40dB:ratio=6:attack=8:release=140,"
                    f"equalizer=f=2800:t=q:w=1.2:g=2.5,"
                    f"acompressor=threshold=-22dB:ratio=2.8:attack=6:release=120,volume=1.65,"
                )
            duck_expr = (
                f"if(lt(t,{drop_sec:.3f}),1.0,"
                f"if(lt(t,{drop_sec + 0.14:.3f}),1.0-(1.0-{clip_post_gain:.4f})*(t-{drop_sec:.3f})/0.14,{clip_post_gain:.4f}))"
            )
            af_parts.append(
                f"[{clip_a_idx}:a]atrim=0:{total_out_dur:.3f},asetpts=PTS-STARTPTS,"
                f"aresample=48000,{iso_chain}aformat=channel_layouts=stereo,"
                f"volume='{duck_expr}':eval=frame,afade=t=out:st={fade_out_st:.3f}:d=0.40[va]"
            )
            mix_labels.append("[va]")

        if song_a_idx is not None:
            delay_filter = f"adelay={song_delay_ms}|{song_delay_ms}," if song_delay_ms > 0 else ""
            hook_gain = round(hook_music_vol / 100.0, 4)
            if song_mode == "drop_only" or hook_gain <= 0.001:
                song_env = f"if(lt(t,{max(0.0, drop_sec - 0.02):.3f}),0.0,{music_post_gain:.4f})"
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_filter}atrim=0:{total_out_dur:.3f},asetpts=PTS-STARTPTS,"
                    f"aresample=48000,aformat=channel_layouts=stereo,"
                    f"volume='{song_env}':eval=frame,afade=t=out:st={fade_out_st:.3f}:d=0.42[sa]"
                )
            elif style_id in ("square_cinema", "hopecore_cinema"):
                # Warm low-pass muffled soft music bed under isolated speech -> bursts full-spectrum & LOUD at drop_sec!
                rise_v = min(music_post_gain * 0.45, round(hook_gain * 1.35, 4))
                post_dur = max(0.2, total_out_dur - drop_sec)
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_filter}atrim=0:{total_out_dur:.3f},asetpts=PTS-STARTPTS,"
                    f"aresample=48000,aformat=channel_layouts=stereo,asplit=2[sp_pre][sp_post];"
                    f"[sp_pre]atrim=0:{drop_sec:.3f},asetpts=PTS-STARTPTS,lowpass=f=3200,"
                    f"volume='{hook_gain:.4f}+({rise_v - hook_gain:.4f})*t/{max(0.1, drop_sec):.3f}':eval=frame,"
                    f"afade=t=in:st=0:d=0.5,afade=t=out:st={max(0.0, drop_sec - 0.14):.3f}:d=0.14[sa_pre];"
                    f"[sp_post]atrim={drop_sec:.3f}:{total_out_dur:.3f},asetpts=PTS-STARTPTS,"
                    f"volume={music_post_gain:.4f},afade=t=in:st=0:d=0.10,"
                    f"afade=t=out:st={max(0.0, post_dur - 0.45):.3f}:d=0.45[sa_post];"
                    "[sa_pre][sa_post]concat=n=2:v=0:a=1[sa]"
                )
            else:
                pre_start = max(0.0, drop_sec - 2.6)
                low_v = round(hook_gain * 0.75, 4)
                rise_v = min(music_post_gain * 0.55, round(hook_gain * 1.45, 4))
                song_env = (
                    f"if(lt(t,{pre_start:.3f}),0.0,"
                    f"if(lt(t,{drop_sec:.3f}),{low_v:.4f}+({rise_v - low_v:.4f})*(t-{pre_start:.3f})/{max(0.1, drop_sec - pre_start):.3f},"
                    f"{music_post_gain:.4f}))"
                )
                af_parts.append(
                    f"[{song_a_idx}:a]{delay_filter}atrim=0:{total_out_dur:.3f},asetpts=PTS-STARTPTS,"
                    f"aresample=48000,aformat=channel_layouts=stereo,"
                    f"volume='{song_env}':eval=frame,afade=t=out:st={fade_out_st:.3f}:d=0.42[sa]"
                )
            mix_labels.append("[sa]")

        temp_out = out_file.parent / f"{out_file.stem}.miniedit.tmp.mp4"
        if mix_labels:
            if len(mix_labels) == 2:
                af_parts.append(
                    f"{''.join(mix_labels)}amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                    f"alimiter=limit=0.92:level=false[aout]"
                )
            else:
                af_parts.append(f"{mix_labels[0]}alimiter=limit=0.92:level=false[aout]")
            mux_cmd += [
                "-filter_complex", ";".join(af_parts),
                "-map", "0:v:0", "-map", "[aout]",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-shortest", "-movflags", "+faststart", str(temp_out),
            ]
        else:
            mux_cmd += ["-map", "0:v:0", "-c:v", "copy", "-an", "-movflags", "+faststart", str(temp_out)]

        pm = subprocess.run(mux_cmd, capture_output=True, text=True, timeout=me_timeout, creationflags=me_flags)
        if pm.returncode != 0 or not temp_out.is_file():
            temp_out.unlink(missing_ok=True)
            raise ValueError(f"Mini-Edit audio mux failed: {(pm.stderr or '')[:260]}")
        os.replace(temp_out, out_file)

    new_info = probe(out_file)
    style_meta = next((s for s in MINI_EDIT_STYLES if s["id"] == style_id), MINI_EDIT_STYLES[0])
    meta = {
        "enabled": True,
        "style": style_id,
        "style_name": style_meta["name"],
        "drop_time": round(drop_sec, 2),
        "track_id": track["id"] if track else None,
        "track_title": track["title"] if track else None,
        "song_drop_sec": round(eff_song_drop, 2) if track else None,
        "song_mode": song_mode,
        "bpm": round(float(bpm), 1),
        "beat_cuts": max(1, len(cut_points) - 1),
        "edit_music_volume": round(music_vol),
        "edit_clip_volume": round(clip_vol),
        "hook_music_volume": round(hook_music_vol),
        "isolate_vocals": bool(use_vocal_iso),
        "hook_caption": clean_hook_cap,
        "hook_caption_duration": cap_dur if clean_hook_cap else None,
        "impact_text": clean_impact,
        "applied_at": datetime.now(timezone.utc).isoformat(),
    }
    return meta, new_info


def apply_mini_edit_to_clip(clip, data_dir, **kwargs):
    """Apply a reversible Mini-Edit to a Library clip, preserving an untouched backup for instant revert."""
    video_path = Path(clip["video"])
    if not video_path.is_file():
        raise ValueError("Clip video file is missing.")

    backup_path = video_path.parent / "video-pre-miniedit.mp4"
    if not backup_path.is_file():
        shutil.copy2(video_path, backup_path)

    # If clip previously had background_music mixed and user is picking a Mini-Edit song, use clean voice source
    no_music_path = video_path.parent / "video-no-music.mp4"
    audio_src = no_music_path if (kwargs.get("track_id") and no_music_path.is_file()) else backup_path

    meta, new_info = apply_mini_edit_to_file(
        src_video=backup_path,
        out_video=video_path,
        data_dir=data_dir,
        audio_source_video=audio_src,
        **kwargs,
    )
    return meta, new_info


def remove_mini_edit_from_clip(clip):
    """Revert a Library clip back to its exact pre-Mini-Edit original video."""
    video_path = Path(clip["video"])
    backup_path = video_path.parent / "video-pre-miniedit.mp4"
    if backup_path.is_file():
        shutil.copy2(backup_path, video_path)
        backup_path.unlink(missing_ok=True)
    return probe(video_path)
