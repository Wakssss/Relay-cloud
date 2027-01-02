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
from media_tools import ensure_media_tools, filter_complex_script_flag
from music_beats import detect_beats as detect_music_beats

MINI_EDIT_STYLES = [
    {
        "id": "beat_drop",
        "name": "Beat Drop Punch",
        "badge": "Recommended",
        "summary": "Raw hook, then white impact flash into beat-synced character/subject hero cuts with whip, zoom & diagonal transitions.",
        "default_clip_vol": 35,
        "default_music_vol": 85,
    },
    {
        "id": "focal_zoom",
        "name": "Keyframe Zoom-Through",
        "badge": "Eye / Mask / Hole",
        "summary": "Locks onto the character's eye, mask eye lens (e.g. Spider-Man), or dark hole/portal — dives straight through it, then zooms out into the next scene.",
        "default_clip_vol": 15,
        "default_music_vol": 92,
    },
    {
        "id": "whip_pan_kinetic",
        "name": "Whip-Pan & Match-Zoom",
        "badge": "Kinetic Flow",
        "summary": "High-speed directional whip-pans paired with focal keyframe zoom-throughs across the entire video.",
        "default_clip_vol": 15,
        "default_music_vol": 92,
    },
    {
        "id": "portal_warp",
        "name": "Portal Vortex Warp",
        "badge": "VFX / 3D",
        "summary": "Deep keyframe tunnel-zooms into radial, circle & squeeze vortex transitions with elastic snap-out reveals.",
        "default_clip_vol": 15,
        "default_music_vol": 95,
    },
    {
        "id": "glitch_flash_cut",
        "name": "Glitch Strobe Zoom",
        "badge": "AMV / Hard",
        "summary": "Sharp keyframe strobe zoom-ins into glitch pixelize, slice & exposure flash cuts with hard bass shake.",
        "default_clip_vol": 15,
        "default_music_vol": 95,
    },
    {
        "id": "velocity_drop",
        "name": "Velocity Ramp",
        "badge": "TikTok Edit",
        "summary": "Raw hook, then alternating slow-mo (0.68x) & speed-ramp (1.42x) character hero cuts with kinetic whip & squeeze transitions.",
        "default_clip_vol": 15,
        "default_music_vol": 92,
    },
    {
        "id": "dark_aura",
        "name": "Dark Aura / Phonk",
        "badge": "Hard Edit",
        "summary": "Raw hook, then moody dark grade, bass-shake character cuts & glitch/pixelize/radial flash transitions on every beat.",
        "default_clip_vol": 20,
        "default_music_vol": 90,
    },
    {
        "id": "square_cinema",
        "name": "Square Cinema 1:1",
        "badge": "Anime Edit",
        "summary": "1:1 square on pure black canvas, cold silver-cyan CC, sharp line-art & beat-synced character montage with whip/slash transitions.",
        "default_clip_vol": 0,
        "default_music_vol": 100,
        "default_hook_music_vol": 14,
    },
    {
        "id": "hopecore_cinema",
        "name": "Hopecore Cinema",
        "badge": "Emotional",
        "summary": "Tall full-screen framing, warm golden halation glow, smooth emotional transitions & beat-locked character highlight montage.",
        "default_clip_vol": 0,
        "default_music_vol": 115,
        "default_hook_music_vol": 14,
    },
    {
        "id": "clean_punch",
        "name": "Clean Punch",
        "badge": "Brand Safe",
        "summary": "Zero flash — crisp beat-synced subject hero cuts with smooth whip, zoom & dissolve transitions.",
        "default_clip_vol": 45,
        "default_music_vol": 75,
    },
]

VALID_STYLE_IDS = frozenset(s["id"] for s in MINI_EDIT_STYLES)

# Selectable transition choreography presets (combinable with ANY Mini-Edit style!)
TRANSITION_PRESETS = [
    {
        "id": "auto",
        "name": "Style Default",
        "summary": "Uses the selected Mini-Edit style's signature transition mix.",
    },
    {
        "id": "focal_zoom",
        "name": "Keyframe Zoom-Through (Eye / Mask / Hole)",
        "summary": "Dives straight through the character's eye, mask lens (e.g. Spider-Man), or dark hole/portal, then zooms out into the next scene.",
    },
    {
        "id": "whip_pan_kinetic",
        "name": "Whip-Pan & Match-Zoom",
        "summary": "Alternates directional whip sweeps (left/right/up/down) with keyframe zoom-ins & snap-outs.",
    },
    {
        "id": "portal_warp",
        "name": "Portal Vortex Zoom",
        "summary": "Tunnel-zooms into the focal keyframe through radial, circle & squeeze vortex warps.",
    },
    {
        "id": "glitch_flash_cut",
        "name": "Glitch Flash & Slice Zoom",
        "summary": "Strobe keyframe zoom-ins into pixelize, split-slice & white exposure flash transitions.",
    },
    {
        "id": "smooth_cinema",
        "name": "Smooth Cinema Drift",
        "summary": "Gentle focal push-ins bridged by silky dissolves and smooth directional glides.",
    },
]

VALID_TRANSITION_PRESETS = frozenset(t["id"] for t in TRANSITION_PRESETS)

# Curated FFmpeg xfade transition palettes (index 0 = Hook -> Beat Drop impact; 1..N = post-drop beat transitions)
STYLE_TRANSITIONS: dict[str, list[str]] = {
    "beat_drop": [
        "fadewhite", "zoomin", "slideleft", "slideright", "diagtl",
        "slideup", "circleopen", "smoothleft", "diagbr", "slidedown",
        "hblur", "smoothright", "diagtr", "coverleft",
    ],
    "focal_zoom": [
        "zoomin", "hblur", "zoomin", "circleopen", "zoomin",
        "radial", "hblur", "zoomin", "fadewhite", "circleclose",
        "zoomin", "hblur", "radial", "zoomin",
    ],
    "whip_pan_kinetic": [
        "fadewhite", "slideleft", "zoomin", "slideright", "hblur",
        "slideup", "diagtl", "slidedown", "zoomin", "smoothleft",
        "diagbr", "smoothright", "hblur", "slideleft",
    ],
    "portal_warp": [
        "fadewhite", "circleopen", "radial", "zoomin", "circleclose",
        "squeezeh", "radial", "squeezev", "circleopen", "pixelize",
        "zoomin", "radial", "squeezeh", "circleopen",
    ],
    "glitch_flash_cut": [
        "fadewhite", "pixelize", "vuslice", "hblur", "vdslice",
        "zoomin", "rectcrop", "fadewhite", "pixelize", "radial",
        "vuslice", "hblur", "diagtl", "vdslice",
    ],
    "velocity_drop": [
        "fadewhite", "zoomin", "smoothleft", "smoothright", "diagbr",
        "slidedown", "squeezeh", "slideleft", "circleopen", "diagtl",
        "slideup", "hblur", "slideright", "squeezev",
    ],
    "dark_aura": [
        "fadewhite", "pixelize", "zoomin", "diagtl", "radial",
        "slideleft", "hblur", "slideright", "diagbr", "squeezev",
        "pixelize", "circleclose", "slideup", "radial",
    ],
    "square_cinema": [
        "fadewhite", "slideleft", "zoomin", "slideright", "diagtl",
        "slideup", "diagbr", "smoothleft", "circleopen", "slidedown",
        "smoothright", "hblur", "diagtr", "slideleft",
    ],
    "hopecore_cinema": [
        "fade", "smoothleft", "dissolve", "smoothright", "circleopen",
        "fade", "smoothup", "dissolve", "smoothdown", "fade",
    ],
    "clean_punch": [
        "smoothleft", "zoomin", "smoothright", "slideup", "dissolve",
        "smoothdown", "circleopen", "slideleft", "smoothright", "zoomin",
    ],
}

TRANSITION_PRESET_PALETTES: dict[str, list[str]] = {
    "focal_zoom": STYLE_TRANSITIONS["focal_zoom"],
    "whip_pan_kinetic": STYLE_TRANSITIONS["whip_pan_kinetic"],
    "portal_warp": STYLE_TRANSITIONS["portal_warp"],
    "glitch_flash_cut": STYLE_TRANSITIONS["glitch_flash_cut"],
    "smooth_cinema": STYLE_TRANSITIONS["hopecore_cinema"],
}

KEYFRAME_ZOOM_PRESETS = frozenset({"focal_zoom", "whip_pan_kinetic", "portal_warp", "glitch_flash_cut"})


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
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        )
        return bool(raw.get("streams"))
    except Exception:
        return True


def _probe_any_duration(video_path) -> float:
    """Probe duration of any video (landscape, portrait, or square) without portrait-only validation."""
    try:
        raw = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "json",
                    str(video_path),
                ],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=20,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        )
        return float((raw.get("format") or {}).get("duration") or 0.0)
    except Exception:
        return 0.0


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
    """Auto-detect when the character finishes their opening quote / hook so the beat drop hits right after."""
    if clip_duration is None:
        clip_duration = _probe_any_duration(video_path) or 12.0
    dur = max(3.0, float(clip_duration))
    lo = min(2.2, max(1.1, dur * 0.16))
    # Leave enough runway (at least 36% or 2.4s) for the post-drop full-video montage edit
    hi = min(8.8, max(lo + 1.0, dur * 0.58))
    if dur - hi < max(2.4, dur * 0.36):
        hi = max(lo + 0.5, dur - max(2.4, dur * 0.36))

    # 1. Prefer natural end of the character's spoken quote in transcript cues if available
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
            gap = (rel_cues[i + 1][0] - ce) if (i + 1 < len(rel_cues)) else 0.45
            punct_bonus = 2.4 if re.search(r"[.!?\"'”]$", txt) else (0.5 if re.search(r"[,;:\u2014-]$", txt) else 0.0)
            gap_bonus = min(1.8, max(0.0, gap) * 3.5)
            # Sweet spot around 3.4s - 6.0s so the full quote finishes cleanly before the edit erupts
            dist_penalty = abs(ce - 4.6) * 0.22
            score = 2.0 + punct_bonus + gap_bonus - dist_penalty
            if score > best_score:
                best_score = score
                best_cand = round(ce + min(0.08, max(0.0, gap * 0.35)), 2)
        if best_cand is not None:
            return {
                "drop_time": best_cand,
                "reason": f"Character quote finishes cleanly at {best_cand:.1f}s",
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
    max_segs = 9 if _is_cloud() else 13
    # Target rhythmic spacing: snappy beat hits with room for clean xfade transitions
    min_gap = 0.52 if style_id == "hopecore_cinema" else (0.64 if style_id in ("velocity_drop", "dark_aura", "square_cinema") else 0.72)
    max_gap = 0.92 if style_id == "hopecore_cinema" else (1.10 if style_id == "square_cinema" else (1.30 if style_id in ("velocity_drop", "dark_aura") else 1.55))

    beats = [0.0]
    for b in rel_beats:
        if b <= 0.05 or b >= edit_dur - 0.45:
            continue
        if b - beats[-1] >= min_gap:
            beats.append(round(b, 3))
            if len(beats) >= max_segs:
                break

    # If song beats were sparse or missing, synthesize crisp tempo grid
    if len(beats) < 2 and edit_dur >= 1.5:
        beat_step = (60.0 / max(80.0, min(170.0, bpm or 124.0))) * 2.0
        beat_step = max(min_gap, min(max_gap, beat_step))
        t = beat_step
        while t < edit_dur - 0.45 and len(beats) < max_segs:
            beats.append(round(t, 3))
            t += beat_step

    # Subdivide any overly long gaps so every beat feels alive with transitions
    refined = [beats[0]]
    for b in beats[1:]:
        while b - refined[-1] > max_gap * 1.30 and len(refined) < max_segs:
            refined.append(round(refined[-1] + max_gap, 3))
        if b - refined[-1] >= 0.46:
            refined.append(b)
    if edit_dur - refined[-1] > max_gap * 1.35 and len(refined) < max_segs:
        t = refined[-1] + max_gap
        while t < edit_dur - 0.45 and len(refined) < max_segs:
            refined.append(round(t, 3))
            t += max_gap

    refined.append(round(edit_dur, 3))
    return refined


_HAAR_CACHE: dict[str, object] = {}


def _get_haar_cascades():
    """Lazily load OpenCV Haar face + upper-body cascades (optional; graceful None if cv2 unavailable)."""
    if "loaded" in _HAAR_CACHE:
        return _HAAR_CACHE.get("cascades") or []
    _HAAR_CACHE["loaded"] = True
    cascades = []
    try:
        import cv2
        base = Path(cv2.data.haarcascades)
        for name, weight in (
            ("haarcascade_frontalface_default.xml", 1.0),
            ("haarcascade_profileface.xml", 0.85),
            ("haarcascade_upperbody.xml", 0.65),
        ):
            p = base / name
            if p.is_file():
                clf = cv2.CascadeClassifier(str(p))
                if not clf.empty():
                    cascades.append((clf, weight))
    except Exception:
        cascades = []
    _HAAR_CACHE["cascades"] = cascades
    return cascades


def _get_eye_cascades():
    """Lazily load OpenCV Haar eye cascades (optional; graceful empty list if unavailable)."""
    if "eyes_loaded" in _HAAR_CACHE:
        return _HAAR_CACHE.get("eye_cascades") or []
    _HAAR_CACHE["eyes_loaded"] = True
    eyes = []
    try:
        import cv2
        base = Path(cv2.data.haarcascades)
        for name in ("haarcascade_eye.xml", "haarcascade_eye_tree_eyeglasses.xml"):
            p = base / name
            if p.is_file():
                clf = cv2.CascadeClassifier(str(p))
                if not clf.empty():
                    eyes.append(clf)
    except Exception:
        eyes = []
    _HAAR_CACHE["eye_cascades"] = eyes
    return eyes


def _subject_rgb_hist(rgb: np.ndarray, cx: float, cy: float) -> np.ndarray:
    """Compute L2-normalized 8x8x8 RGB histogram around the detected character/subject region."""
    h, w = rgb.shape[:2]
    rx = max(12, int(w * 0.28))
    ry = max(12, int(h * 0.30))
    px = int(max(0, min(w - 1, round(cx * w))))
    py = int(max(0, min(h - 1, round(cy * h))))
    x0, x1 = max(0, px - rx), min(w, px + rx)
    y0, y1 = max(0, py - ry), min(h, py + ry)
    crop = rgb[y0:y1, x0:x1]
    if crop.size == 0:
        crop = rgb
    bins = (crop.astype(np.uint16) >> 5)
    idx = (bins[:, :, 0] << 6) | (bins[:, :, 1] << 3) | bins[:, :, 2]
    hist = np.bincount(idx.ravel(), minlength=512).astype(np.float32)
    norm = float(np.linalg.norm(hist)) + 1e-6
    return hist / norm


def _analyze_frame_subject(rgb: np.ndarray, hook_hist: np.ndarray | None = None, next_rgb: np.ndarray | None = None) -> dict:
    """Score a frame for character / main-subject presence, sharpness, action, and subject center (cx, cy)."""
    h, w = rgb.shape[:2]
    gray = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]).astype(np.float32)
    mean_luma = float(np.mean(gray))
    if mean_luma < 15.0 or mean_luma > 243.0:
        return {"score": -5.0, "cx": 0.5, "cy": 0.45, "has_face": False, "face_box": None}

    # Gradient / edge energy map (catches anime characters, silhouettes, game heroes & sharp details)
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edge = gx + gy
    sharpness = float(np.mean(edge))

    # Color richness / saturation energy (character foregrounds pop vs flat walls/sky)
    cmax = np.max(rgb, axis=2).astype(np.float32)
    cmin = np.min(rgb, axis=2).astype(np.float32)
    sat = (cmax - cmin) / (cmax + 1.0)
    sal_map = edge * (0.7 + 0.9 * sat)

    # Soft center-upper prior so background corners don't steal focus
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    prior = np.exp(-(((xx - 0.5) / 0.42) ** 2 + ((yy - 0.43) / 0.42) ** 2))
    weighted = sal_map * (0.45 + 0.55 * prior)
    tot_w = float(np.sum(weighted)) + 1e-6
    sal_cx = float(np.sum(weighted * xx) / tot_w)
    sal_cy = float(np.sum(weighted * yy) / tot_w)

    # Foreground vs border contrast ratio
    inner = sal_map[int(h * 0.14):int(h * 0.86), int(w * 0.14):int(w * 0.86)]
    fg_ratio = float(np.mean(inner) / (float(np.mean(sal_map)) + 1e-4)) if inner.size else 1.0

    # OpenCV Haar face + upper-body detection for exact character / person lock-on
    face_score = 0.0
    cx, cy = sal_cx, sal_cy
    has_face = False
    face_box = None
    cascades = _get_haar_cascades()
    if cascades:
        try:
            g8 = np.clip(gray, 0, 255).astype(np.uint8)
            best_area = 0.0
            for clf, wt in cascades:
                boxes = clf.detectMultiScale(g8, scaleFactor=1.18, minNeighbors=3, minSize=(22, 22))
                for (bx, by, bw, bh) in boxes:
                    area = float(bw * bh) / float(max(1, w * h))
                    cand_score = wt * (1.2 + min(1.8, area * 9.0))
                    if cand_score > face_score or (cand_score == face_score and area > best_area):
                        face_score = cand_score
                        best_area = area
                        cx = (bx + bw * 0.5) / float(w)
                        cy = (by + bh * 0.40) / float(h)
                        has_face = True
                        if wt >= 0.8:  # true face (frontal or profile), not broad upperbody
                            face_box = (int(bx), int(by), int(bw), int(bh))
                if has_face and face_score >= 1.3:
                    break
        except Exception:
            pass

    cx = max(0.20, min(0.80, float(cx)))
    cy = max(0.22, min(0.74, float(cy)))

    # Hook subject color-signature match (prioritizes the SAME character / main subject!)
    hist_sim = 0.5
    if hook_hist is not None:
        h_cur = _subject_rgb_hist(rgb, cx, cy)
        hist_sim = float(np.clip(np.dot(h_cur, hook_hist), 0.0, 1.0))

    # Motion energy against a nearby frame (active pose/expression/action > static freeze)
    motion = 0.0
    if next_rgb is not None and next_rgb.shape == rgb.shape:
        motion = float(np.mean(np.abs(next_rgb.astype(np.float32) - rgb.astype(np.float32)))) / 255.0

    # Combined viral hero score
    score = (
        face_score * 2.4
        + hist_sim * 2.2
        + min(2.0, sharpness / 18.0) * 1.15
        + min(1.6, fg_ratio) * 0.85
        + min(1.4, motion * 9.0) * 1.10
        + float(np.mean(sat)) * 0.65
    )
    return {"score": round(score, 4), "cx": round(cx, 3), "cy": round(cy, 3), "has_face": has_face, "face_box": face_box}


def _box_mean_map(arr: np.ndarray, r: int) -> np.ndarray:
    """Fast O(H*W) 2D box-filter mean of radius `r` using pure NumPy integral images."""
    r = max(1, int(r))
    padded = np.pad(arr.astype(np.float32), ((r, r), (r, r)), mode="edge")
    cs = np.pad(padded, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
    cs = np.cumsum(np.cumsum(cs, axis=0), axis=1)
    k = 2 * r + 1
    h, w = arr.shape[:2]
    sums = cs[k : k + h, k : k + w] - cs[0:h, k : k + w] - cs[k : k + h, 0:w] + cs[0:h, 0:w]
    return sums / float(k * k)


def _extract_top_peaks(score_map: np.ndarray, n_peaks: int = 8, min_dist: int = 10, thresh: float = 20.0) -> list[tuple[float, int, int]]:
    """Greedy non-maximum suppression returning [(val, y, x), ...] above `thresh`."""
    work = score_map.copy()
    h, w = work.shape[:2]
    peaks: list[tuple[float, int, int]] = []
    for _ in range(n_peaks):
        flat_idx = int(np.argmax(work))
        val = float(work.ravel()[flat_idx])
        if val < thresh:
            break
        py, px = divmod(flat_idx, w)
        peaks.append((val, py, px))
        y0, y1 = max(0, py - min_dist), min(h, py + min_dist + 1)
        x0, x1 = max(0, px - min_dist), min(w, px + min_dist + 1)
        work[y0:y1, x0:x1] = -1e9
    return peaks


def _detect_eye_or_portal_target(rgb: np.ndarray) -> dict:
    """Lock onto a character's eye, masked hero eye lens (e.g. Spider-Man), or dark hole/portal for zoom-through transitions.

    Priority:
      1. Eye inside detected face (OpenCV eye cascade or anatomical left/right eye-band contrast lock).
      2. Symmetric high-contrast eye-lens pair (catches Spider-Man white mask eyes, Iron Man, Deadpool, Batman, anime eyes).
      3. High-contrast circular dark hole / tunnel / doorway / glowing portal aperture.
      4. Upper-subject focal fallback.
    """
    h, w = rgb.shape[:2]
    an = _analyze_frame_subject(rgb)
    gray = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]).astype(np.float32)

    # Multi-scale center-vs-surround Difference-of-Boxes (fast ~2ms)
    bright_blob = np.zeros((h, w), dtype=np.float32)
    dark_blob = np.zeros((h, w), dtype=np.float32)
    for r in (4, 8, 13, 20):
        if r * 3 >= min(h, w):
            continue
        inner = _box_mean_map(gray, r)
        outer_full = _box_mean_map(gray, r * 2)
        # Ring mean excluding inner core
        ring = (outer_full * ((4 * r + 1) ** 2) - inner * ((2 * r + 1) ** 2)) / float(max(1, (4 * r + 1) ** 2 - (2 * r + 1) ** 2))
        diff = inner - ring
        bright_blob = np.maximum(bright_blob, diff)
        dark_blob = np.maximum(dark_blob, -diff)

    # 1. If a face bounding box was detected, lock directly onto one of the character's EYES!
    fbox = an.get("face_box")
    if fbox is not None:
        bx, by, bw, bh = fbox
        ey0 = max(0, by + int(bh * 0.15))
        ey1 = min(h, by + int(bh * 0.54))
        ex0 = max(0, bx + int(bw * 0.10))
        ex1 = min(w, bx + int(bw * 0.90))
        # 1A: Try OpenCV eye cascades inside upper face ROI when available
        eye_clfs = _get_eye_cascades()
        if eye_clfs and (ey1 - ey0) >= 12 and (ex1 - ex0) >= 16:
            roi8 = np.clip(gray[ey0:ey1, ex0:ex1], 0, 255).astype(np.uint8)
            best_eye = None
            for eclf in eye_clfs:
                try:
                    eboxes = eclf.detectMultiScale(roi8, scaleFactor=1.12, minNeighbors=3, minSize=(8, 8))
                except Exception:
                    eboxes = ()
                for (rx, ry, rw, rh) in eboxes:
                    ecx_px = ex0 + rx + rw * 0.5
                    ecy_px = ey0 + ry + rh * 0.5
                    c_val = float(max(dark_blob[int(min(h - 1, ecy_px)), int(min(w - 1, ecx_px))], bright_blob[int(min(h - 1, ecy_px)), int(min(w - 1, ecx_px))]))
                    if best_eye is None or c_val > best_eye[0]:
                        pol = "bright" if bright_blob[int(min(h - 1, ecy_px)), int(min(w - 1, ecx_px))] > dark_blob[int(min(h - 1, ecy_px)), int(min(w - 1, ecx_px))] else "dark"
                        best_eye = (c_val, ecx_px / float(w), ecy_px / float(h), pol)
                if best_eye is not None:
                    break
            if best_eye is not None:
                return {
                    "cx": round(max(0.14, min(0.86, best_eye[1])), 3),
                    "cy": round(max(0.14, min(0.82, best_eye[2])), 3),
                    "kind": "eye",
                    "polarity": best_eye[3],
                }
        # 1B: Anatomical left/right eye-zone radial contrast lock (works even without eye XML cascades!)
        best_e = None
        for lx0_f, lx1_f in ((0.18, 0.45), (0.55, 0.82)):
            zx0 = max(0, min(w - 2, bx + int(bw * lx0_f)))
            zx1 = max(zx0 + 2, min(w, bx + int(bw * lx1_f)))
            zy0 = max(0, min(h - 2, by + int(bh * 0.24)))
            zy1 = max(zy0 + 2, min(h, by + int(bh * 0.48)))
            sub_d = dark_blob[zy0:zy1, zx0:zx1]
            sub_b = bright_blob[zy0:zy1, zx0:zx1]
            sub_max = np.maximum(sub_d, sub_b)
            if sub_max.size:
                idx = int(np.argmax(sub_max))
                val = float(sub_max.ravel()[idx])
                sy, sx = divmod(idx, sub_max.shape[1])
                py, px = zy0 + sy, zx0 + sx
                pol = "bright" if float(sub_b[sy, sx]) > float(sub_d[sy, sx]) else "dark"
                if best_e is None or val > best_e[0]:
                    best_e = (val, px / float(w), py / float(h), pol)
        if best_e is not None:
            return {
                "cx": round(max(0.14, min(0.86, best_e[1])), 3),
                "cy": round(max(0.14, min(0.82, best_e[2])), 3),
                "kind": "eye",
                "polarity": best_e[3],
            }

    # Restrict non-face eye/portal search to interior framing so black bars/corners never trigger
    mask_roi = np.zeros((h, w), dtype=np.float32)
    mask_roi[int(h * 0.12) : int(h * 0.72), int(w * 0.14) : int(w * 0.86)] = 1.0
    # Slight bias toward the detected main subject region
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    subj_prox = 0.60 + 0.40 * np.exp(-(((xx - an["cx"]) / 0.34) ** 2 + ((yy - an["cy"]) / 0.34) ** 2))

    def _patch_mean(cy_p: int, cx_p: int, rad: int = 2) -> float:
        y0p, y1p = max(0, cy_p - rad), min(h, cy_p + rad + 1)
        x0p, x1p = max(0, cx_p - rad), min(w, cx_p + rad + 1)
        return float(gray[y0p:y1p, x0p:x1p].mean())

    def _is_isolated_eye_blob(cy_p: int, cx_p: int, center_lum: float, pol: str) -> bool:
        """True eyes/mask lenses contrast against the face/mask both ABOVE and BELOW (rejects flat walls flanking a hole)."""
        for step in (max(5, int(h * 0.045)), max(9, int(h * 0.085)), max(14, int(h * 0.13))):
            if cy_p - step < 0 or cy_p + step >= h:
                continue
            up_l = _patch_mean(cy_p - step, cx_p, 2)
            dn_l = _patch_mean(cy_p + step, cx_p, 2)
            if pol == "bright":
                if (center_lum - up_l) >= 18.0 and (center_lum - dn_l) >= 18.0:
                    return True
            else:
                if (up_l - center_lum) >= 18.0 and (dn_l - center_lum) >= 18.0:
                    return True
        return False

    # 2. Symmetric eye-lens pair detection (Spider-Man white mask eyes, Iron Man, Deadpool, Batman, anime eyes!)
    best_pair = None
    min_sep_x = max(8, int(w * 0.06))
    max_sep_x = max(min_sep_x + 8, int(w * 0.38))
    max_dy = max(5, int(h * 0.07))
    for pol, blob_map in (("bright", bright_blob), ("dark", dark_blob)):
        scored_map = blob_map * mask_roi * subj_prox
        peaks = _extract_top_peaks(scored_map, n_peaks=10, min_dist=max(7, int(w * 0.045)), thresh=22.0)
        valid_peaks = []
        for v, py_k, px_k in peaks:
            lum_k = _patch_mean(py_k, px_k, 2)
            if _is_isolated_eye_blob(py_k, px_k, lum_k, pol):
                valid_peaks.append((v, py_k, px_k, lum_k))
        for i in range(len(valid_peaks)):
            v1, y1, x1, l1 = valid_peaks[i]
            for j in range(i + 1, len(valid_peaks)):
                v2, y2, x2, l2 = valid_peaks[j]
                dx = abs(x1 - x2)
                dy = abs(y1 - y2)
                if min_sep_x <= dx <= max_sep_x and dy <= max_dy:
                    # True eyes MUST have a nose bridge of opposite contrast between them (rejects single holes/blobs!)
                    mid_l = _patch_mean((y1 + y2) // 2, (x1 + x2) // 2, 2)
                    bridge_sep = (min(l1, l2) - mid_l) if pol == "bright" else (mid_l - max(l1, l2))
                    if bridge_sep < 24.0:
                        continue
                    # Pair score rewards strong, balanced, horizontally aligned eyes
                    balance = min(v1, v2) / max(1.0, max(v1, v2))
                    pair_score = (v1 + v2) * (0.65 + 0.35 * balance)
                    if best_pair is None or pair_score > best_pair[0]:
                        # Pick the sharper / more prominent eye to dive right through!
                        if v1 >= v2:
                            tx, ty = x1 / float(w), y1 / float(h)
                        else:
                            tx, ty = x2 / float(w), y2 / float(h)
                        best_pair = (pair_score, tx, ty, pol)
    if best_pair is not None:
        return {
            "cx": round(max(0.14, min(0.86, best_pair[1])), 3),
            "cy": round(max(0.14, min(0.76, best_pair[2])), 3),
            "kind": "mask_eye",
            "polarity": best_pair[3],
        }

    # 3. High-contrast dark hole / tunnel / doorway / circular portal aperture!
    portal_roi = np.zeros((h, w), dtype=np.float32)
    portal_roi[int(h * 0.14) : int(h * 0.84), int(w * 0.14) : int(w * 0.86)] = 1.0

    def _refine_core_centroid(py0: int, px0: int, core_bool: np.ndarray) -> tuple[float, float]:
        win = max(14, int(min(h, w) * 0.16))
        ry0, ry1 = max(0, py0 - win), min(h, py0 + win + 1)
        rx0, rx1 = max(0, px0 - win), min(w, px0 + win + 1)
        sub = core_bool[ry0:ry1, rx0:rx1]
        ys, xs = np.nonzero(sub)
        if xs.size >= 8:
            return (rx0 + float(xs.mean())) / float(w), (ry0 + float(ys.mean())) / float(h)
        return px0 / float(w), py0 / float(h)

    def _is_enclosed_aperture(py0: int, px0: int, center_lum: float, pol: str) -> bool:
        """True dark hole or bright portal contrasts against its rim on at least 3 of 4 sides (rejects wall edge halos)."""
        for step in (max(8, int(min(h, w) * 0.09)), max(15, int(min(h, w) * 0.17)), max(24, int(min(h, w) * 0.25))):
            hits = 0
            for dy_s, dx_s in ((-step, 0), (step, 0), (0, -step), (0, step)):
                ny_s, nx_s = py0 + dy_s, px0 + dx_s
                if 0 <= ny_s < h and 0 <= nx_s < w:
                    rim_l = _patch_mean(ny_s, nx_s, 2)
                    if pol == "dark" and (rim_l - center_lum) >= 24.0:
                        hits += 1
                    elif pol == "bright" and (center_lum - rim_l) >= 24.0:
                        hits += 1
            if hits >= 3:
                return True
        return False

    # Compare enclosed dark hole/tunnel vs glowing bright portal and pick strongest true aperture
    best_portal = None
    dark_core_bool = gray < 68.0
    hole_map = dark_blob * dark_core_bool.astype(np.float32) * portal_roi * subj_prox
    for v_h, py, px in _extract_top_peaks(hole_map, n_peaks=5, min_dist=12, thresh=28.0):
        hx, hy = _refine_core_centroid(py, px, dark_core_bool)
        cpy, cpx = int(min(h - 1, max(0, round(hy * h)))), int(min(w - 1, max(0, round(hx * w))))
        if _is_enclosed_aperture(cpy, cpx, _patch_mean(cpy, cpx, 2), "dark"):
            best_portal = (v_h * 1.15, hx, hy, "dark")  # slight preference for dark holes/tunnels
            break

    bright_core_bool = gray > 180.0
    glow_map = bright_blob * bright_core_bool.astype(np.float32) * portal_roi * subj_prox
    for v_g, py, px in _extract_top_peaks(glow_map, n_peaks=5, min_dist=12, thresh=34.0):
        gx, gy = _refine_core_centroid(py, px, bright_core_bool)
        cpy, cpx = int(min(h - 1, max(0, round(gy * h)))), int(min(w - 1, max(0, round(gx * w))))
        if _is_enclosed_aperture(cpy, cpx, _patch_mean(cpy, cpx, 2), "bright"):
            if best_portal is None or v_g > best_portal[0]:
                best_portal = (v_g, gx, gy, "bright")
            break

    if best_portal is not None:
        return {
            "cx": round(max(0.14, min(0.86, best_portal[1])), 3),
            "cy": round(max(0.14, min(0.82, best_portal[2])), 3),
            "kind": "portal_hole",
            "polarity": best_portal[3],
        }

    # 4. Fallback: upper-subject head/eye-biased focal point
    return {
        "cx": round(max(0.18, min(0.82, float(an["cx"]))), 3),
        "cy": round(max(0.20, min(0.72, float(an["cy"]) - 0.05)), 3),
        "kind": "subject",
        "polarity": "dark",
    }


def _sample_video_rgb_frames(video_path: Path, timestamps: list[float], target_w: int = 224) -> dict[float, np.ndarray]:
    """Fast batch frame extractor (OpenCV direct seek, with FFmpeg fallback) returning {t: RGB ndarray}."""
    out: dict[float, np.ndarray] = {}
    if not timestamps or not video_path.is_file():
        return out
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        if cap.isOpened():
            for t in timestamps:
                cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000.0)
                ok, bgr = cap.read()
                if ok and bgr is not None and bgr.size > 0:
                    oh, ow = bgr.shape[:2]
                    if ow > target_w:
                        nh = max(16, int(round(oh * (target_w / float(ow)))))
                        bgr = cv2.resize(bgr, (target_w, nh), interpolation=cv2.INTER_AREA)
                    out[t] = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            cap.release()
            if len(out) >= max(1, len(timestamps) // 2):
                return out
    except Exception:
        pass

    # Pure FFmpeg single-pass fallback when OpenCV isn't installed (e.g. slim Render container)
    try:
        from PIL import Image
        ffmpeg = _ffmpeg()
        me_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            for idx, t in enumerate(timestamps[:48]):
                img_p = td_p / f"f_{idx:03d}.jpg"
                subprocess.run(
                    [
                        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                        "-ss", f"{max(0.0, float(t)):.3f}", "-i", str(video_path),
                        "-frames:v", "1", "-vf", f"scale={target_w}:-2", "-q:v", "5", str(img_p),
                    ],
                    capture_output=True, timeout=6, creationflags=me_flags,
                )
                if img_p.is_file():
                    with Image.open(img_p) as im:
                        out[t] = np.asarray(im.convert("RGB"))
    except Exception:
        pass
    return out


def _map_chapter_timestamps(intervals: list[tuple[float, float]], n_chapters: int, cands_per_chapter: int) -> list[list[float]]:
    """Map `n_chapters` evenly across `intervals` (covering the ENTIRE video), returning candidate timestamps per chapter."""
    clean_ivs = [(float(a), float(b)) for a, b in intervals if b - a >= 0.4]
    total_span = sum(b - a for a, b in clean_ivs)
    if total_span <= 0.1 or n_chapters <= 0:
        return []

    def _pos_to_time(u: float) -> float:
        target = max(0.0, min(total_span - 0.01, u * total_span))
        acc = 0.0
        for a, b in clean_ivs:
            seg = b - a
            if target <= acc + seg or (a, b) == clean_ivs[-1]:
                return round(min(b - 0.05, a + (target - acc)), 2)
            acc += seg
        return round(clean_ivs[-1][0], 2)

    chapters: list[list[float]] = []
    for ch in range(n_chapters):
        u0 = ch / float(n_chapters)
        u1 = (ch + 1) / float(n_chapters)
        pts = []
        for k in range(max(1, cands_per_chapter)):
            frac = (k + 0.5) / float(max(1, cands_per_chapter))
            ts = _pos_to_time(u0 + (u1 - u0) * frac)
            if ts not in pts:
                pts.append(ts)
        chapters.append(pts)
    return chapters


def _has_cv2() -> bool:
    try:
        import cv2  # noqa: F401
        return True
    except Exception:
        return False


def _select_subject_beat_sections(
    src_path: Path,
    duration: float,
    drop_sec: float,
    beat_durs: list[float],
    full_source_video: Path | None = None,
    clip_start: float = 0.0,
    clip_end: float | None = None,
) -> list[dict]:
    """Build a true post-quote / post-drop montage of small character sections from across the ENTIRE video.

    1. Learns the main character / subject from the Hook quote (`0 -> drop_sec`).
    2. When `full_source_video` is available, EXCLUDES the transcribed talking clip window
       `[clip_start - 1.5, clip_end + 1.5]` and splits the ENTIRE rest of the video into N
       chapters (start -> middle -> climax -> end), picking the sharpest, highest-action
       character hero snippet from EVERY chapter so 100% of the post-drop edit is fresh
       montage footage from across the whole video (never reusing the transcribed talking clip!).
    3. Places the #1 hero moment from the entire video right on Beat 0 (the beat drop / quote end)
       and sequences the remaining whole-video chapters across Beats 1..N with tight `(cx, cy)` lock.
    """
    n_beats = len(beat_durs)
    if n_beats <= 0:
        return []

    # Default fallback plan (used only if frame scanning yields nothing at all)
    linear_plan = []
    rel = 0.0
    for d in beat_durs:
        linear_plan.append({
            "source": src_path,
            "start": min(max(0.0, duration - 0.35), drop_sec + rel),
            "cx": 0.5,
            "cy": 0.45,
            "is_full_src": False,
            "score": 0.0,
        })
        rel += d

    try:
        # 1. Learn Hook's main character/subject color signature from the spoken quote section
        hook_ts = [round(max(0.15, min(drop_sec - 0.15, drop_sec * frac)), 2) for frac in (0.25, 0.55, 0.82)]
        hook_frames = _sample_video_rgb_frames(src_path, sorted(set(hook_ts)))
        hook_hists = []
        for rgb in hook_frames.values():
            an = _analyze_frame_subject(rgb)
            if an["score"] > 0:
                hook_hists.append(_subject_rgb_hist(rgb, an["cx"], an["cy"]))
        hook_hist = None
        if hook_hists:
            avg_h = np.mean(hook_hists, axis=0)
            hook_hist = avg_h / (float(np.linalg.norm(avg_h)) + 1e-6)

        max_seg_tail = max(1.8, max(beat_durs) * 1.55 + 0.55)
        use_motion_pairs = _has_cv2()

        # 2. PRIMARY MODE: Full-Video Chapter Montage (pulls 100% of post-drop edits from across the ENTIRE source video!)
        if full_source_video and Path(full_source_video).is_file():
            fsp = Path(full_source_video)
            try:
                same_file = fsp.resolve() == src_path.resolve()
            except Exception:
                same_file = False
            fs_dur = _probe_any_duration(fsp) if not same_file else duration
            if (not same_file and fs_dur >= max(6.0, duration + 1.5)) or (same_file and fs_dur >= max(16.0, drop_sec + 8.0)):
                lo_fs = min(2.0, fs_dur * 0.025)
                hi_fs = max(lo_fs + 2.0, fs_dur - max_seg_tail)
                c_start = max(0.0, float(clip_start or 0.0))
                c_end = float(clip_end) if (clip_end is not None and float(clip_end) > c_start) else (c_start + duration)
                excl_lo = max(lo_fs, c_start - 1.5)
                excl_hi = min(hi_fs, c_end + 1.5)

                # Build valid intervals covering the ENTIRE source video OUTSIDE the transcribed clip
                valid_ivs: list[tuple[float, float]] = []
                if excl_lo - lo_fs >= 1.2:
                    valid_ivs.append((lo_fs, excl_lo))
                if hi_fs - excl_hi >= 1.2:
                    valid_ivs.append((excl_hi, hi_fs))

                # If source is barely longer than the transcribed clip, narrow exclusion to just the spoken hook quote
                min_needed_span = max(3.0, n_beats * 0.65)
                if sum(b - a for a, b in valid_ivs) < min_needed_span:
                    hook_lo = max(lo_fs, c_start - 0.5)
                    hook_hi = min(hi_fs, c_start + drop_sec + 0.8)
                    valid_ivs = []
                    if hook_lo - lo_fs >= 0.8:
                        valid_ivs.append((lo_fs, hook_lo))
                    if hi_fs - hook_hi >= 0.8:
                        valid_ivs.append((hook_hi, hi_fs))
                if sum(b - a for a, b in valid_ivs) < 2.0:
                    valid_ivs = [(lo_fs, hi_fs)]

                cands_per_ch = 2 if _is_cloud() else 3
                chapters = _map_chapter_timestamps(valid_ivs, n_beats, cands_per_ch)
                flat_ts = sorted({ts for ch in chapters for ts in ch})
                if flat_ts:
                    if use_motion_pairs:
                        sample_ts = sorted(set(flat_ts + [round(min(fs_dur - 0.3, x + 0.18), 2) for x in flat_ts]))
                    else:
                        sample_ts = flat_ts
                    fs_frames = _sample_video_rgb_frames(fsp, sample_ts)

                    chapter_winners: list[dict] = []
                    for ch_idx, ch_pts in enumerate(chapters):
                        best_cand = None
                        for ct in ch_pts:
                            rgb = fs_frames.get(ct)
                            if rgb is None:
                                continue
                            nxt = fs_frames.get(round(min(fs_dur - 0.3, ct + 0.18), 2)) if use_motion_pairs else None
                            an = _analyze_frame_subject(rgb, hook_hist=hook_hist, next_rgb=nxt)
                            if best_cand is None or an["score"] > best_cand["score"]:
                                best_cand = {
                                    "source": fsp,
                                    "file_dur": fs_dur,
                                    "start": ct,
                                    "cx": an["cx"],
                                    "cy": an["cy"],
                                    "is_full_src": not same_file,
                                    "score": an["score"],
                                    "has_face": an["has_face"],
                                    "chapter": ch_idx,
                                }
                        if best_cand is not None:
                            chapter_winners.append(best_cand)
                        elif ch_pts:
                            chapter_winners.append({
                                "source": fsp,
                                "file_dur": fs_dur,
                                "start": ch_pts[len(ch_pts) // 2],
                                "cx": 0.5,
                                "cy": 0.45,
                                "is_full_src": not same_file,
                                "score": 0.0,
                                "has_face": False,
                                "chapter": ch_idx,
                            })

                    if len(chapter_winners) >= max(2, n_beats // 2):
                        # Beat 0 (THE BEAT DROP / RIGHT WHEN QUOTE ENDS) = #1 highest-scoring hero shot from the entire video!
                        hero_idx = max(range(len(chapter_winners)), key=lambda i: chapter_winners[i]["score"])
                        hero0 = chapter_winners[hero_idx]
                        rest = [c for i, c in enumerate(chapter_winners) if i != hero_idx]
                        # Interleave early/late chapters for high-energy montage pacing across the entire video
                        half = len(rest) // 2
                        early_r, late_r = rest[:half], rest[half:]
                        paced: list[dict] = []
                        while early_r or late_r:
                            if early_r:
                                paced.append(early_r.pop(0))
                            if late_r:
                                paced.append(late_r.pop(0))
                        ordered = [hero0] + paced
                        result = [ordered[i % len(ordered)] for i in range(n_beats)]
                        return result

        # 3. STANDALONE CLIP FALLBACK (no separate full source video):
        # Still never linearly replay the talking clip — jump-cut best character/action chapters across the clip!
        post_lo = min(duration - 0.8, drop_sec + 0.35)
        post_hi = max(post_lo + 0.6, duration - max(0.65, min(1.2, max(beat_durs) * 0.7)))
        cands_per_ch = 2 if _is_cloud() else 3
        chapters = _map_chapter_timestamps([(post_lo, post_hi)], n_beats, cands_per_ch)
        flat_ts = sorted({ts for ch in chapters for ts in ch})
        if not flat_ts:
            return linear_plan

        sample_ts = (
            sorted(set(flat_ts + [round(min(duration - 0.25, x + 0.18), 2) for x in flat_ts]))
            if use_motion_pairs
            else flat_ts
        )
        frames = _sample_video_rgb_frames(src_path, sample_ts)
        chapter_winners = []
        for ch_idx, ch_pts in enumerate(chapters):
            best_cand = None
            for ct in ch_pts:
                rgb = frames.get(ct)
                if rgb is None:
                    continue
                nxt = frames.get(round(min(duration - 0.25, ct + 0.18), 2)) if use_motion_pairs else None
                an = _analyze_frame_subject(rgb, hook_hist=hook_hist, next_rgb=nxt)
                if best_cand is None or an["score"] > best_cand["score"]:
                    best_cand = {
                        "source": src_path,
                        "file_dur": duration,
                        "start": ct,
                        "cx": an["cx"],
                        "cy": an["cy"],
                        "is_full_src": False,
                        "score": an["score"],
                        "has_face": an["has_face"],
                        "chapter": ch_idx,
                    }
            if best_cand is not None:
                chapter_winners.append(best_cand)

        if not chapter_winners:
            return linear_plan

        hero_idx = max(range(len(chapter_winners)), key=lambda i: chapter_winners[i]["score"])
        hero0 = chapter_winners[hero_idx]
        rest = [c for i, c in enumerate(chapter_winners) if i != hero_idx]
        # Reverse-interleave so the edit immediately jumps across different moments instead of playing straight through
        half = len(rest) // 2
        early_r, late_r = rest[:half], rest[half:]
        paced = []
        while early_r or late_r:
            if late_r:
                paced.append(late_r.pop(0))
            if early_r:
                paced.append(early_r.pop(0))
        ordered = [hero0] + paced
        return [ordered[i % len(ordered)] for i in range(n_beats)]
    except Exception:
        return linear_plan


def _resolve_transition_preset(style_id: str, transition_preset: str | None) -> str:
    """Resolve effective transition choreography preset from explicit override or style default."""
    tp = str(transition_preset or "auto").strip().lower()
    if tp in TRANSITION_PRESET_PALETTES:
        return tp
    if style_id in KEYFRAME_ZOOM_PRESETS:
        return style_id
    return "auto"


def _detect_focal_keyframe_at(video_path: Path, t_sec: float) -> dict:
    """Detect the best pass-through visual keyframe (eye, mask eye lens, dark hole/portal, or upper subject) at `t_sec`."""
    try:
        t_clean = round(max(0.05, float(t_sec)), 2)
        frames = _sample_video_rgb_frames(video_path, [t_clean])
        rgb = frames.get(t_clean)
        if rgb is not None:
            res = _detect_eye_or_portal_target(rgb)
            res["aspect"] = round(float(rgb.shape[1]) / max(1.0, float(rgb.shape[0])), 4)
            return res
    except Exception:
        pass
    return {"cx": 0.5, "cy": 0.42, "kind": "subject", "polarity": "dark", "aspect": 0.0}


def _map_point_after_cover_crop(
    px: float,
    py: float,
    crop_cx: float,
    crop_cy: float,
    src_aspect: float,
    out_aspect: float,
) -> tuple[float, float]:
    """Map normalized source point (px, py) into output frame after scale(increase)+crop centered at (crop_cx, crop_cy)."""
    if src_aspect <= 0.05 or out_aspect <= 0.05:
        return max(0.08, min(0.92, px)), max(0.08, min(0.92, py))
    if src_aspect > out_aspect * 1.01:
        scale_w = src_aspect / out_aspect
        x0 = max(0.0, min(scale_w - 1.0, scale_w * crop_cx - 0.5))
        nx = max(0.08, min(0.92, scale_w * px - x0))
        return nx, max(0.08, min(0.92, py))
    if src_aspect < out_aspect * 0.99:
        scale_h = out_aspect / src_aspect
        y0 = max(0.0, min(scale_h - 1.0, scale_h * crop_cy - 0.5))
        ny = max(0.08, min(0.92, scale_h * py - y0))
        return max(0.08, min(0.92, px)), ny
    return max(0.08, min(0.92, px)), max(0.08, min(0.92, py))


def _pick_beat_transitions(style_id: str, n_transitions: int, transition_preset: str = "auto") -> list[str]:
    """Return `n_transitions` diverse FFmpeg xfade names tailored to `transition_preset` or `style_id`."""
    eff_tp = _resolve_transition_preset(style_id, transition_preset)
    palette = TRANSITION_PRESET_PALETTES.get(eff_tp) or STYLE_TRANSITIONS.get(style_id) or STYLE_TRANSITIONS["beat_drop"]
    out = []
    for i in range(max(0, n_transitions)):
        name = palette[i % len(palette)]
        if out and name == out[-1] and len(palette) > 1:
            name = palette[(i + 1) % len(palette)]
        out.append(name)
    return out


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


def _segment_vf(
    width,
    height,
    fps,
    style_id,
    seg_idx,
    speed=1.0,
    impact_png=None,
    already_sized=False,
    subject_cx=0.5,
    subject_cy=0.45,
    seg_dur=1.0,
    transition_preset="auto",
    zoom_out_next=False,
    out_cx=None,
    out_cy=None,
    logical_dur=None,
    out_polarity="dark",
    src_aspect=0.0,
):
    """Build subject-centered, kinetic per-frame FFmpeg filter with eye / mask-lens / hole zoom-through transitions."""
    is_drop = seg_idx == 0
    direction = 1 if (seg_idx % 2 == 0) else -1
    cx = max(0.10, min(0.90, float(subject_cx)))
    cy = max(0.10, min(0.88, float(subject_cy)))
    ocx = max(0.10, min(0.90, float(out_cx if out_cx is not None else cx)))
    ocy = max(0.10, min(0.88, float(out_cy if out_cy is not None else cy)))
    dur_safe = max(0.35, float(seg_dur))
    log_d = max(0.35, float(logical_dur if logical_dur is not None else dur_safe))
    eff_tp = _resolve_transition_preset(style_id, transition_preset)
    is_kf_zoom = eff_tp in KEYFRAME_ZOOM_PRESETS
    # Deep pass-through dive into the eye / mask lens / dark hole (~2.20x on 1080p Local PC, ~1.83x on 4K/Cloud)
    if eff_tp in ("focal_zoom", "portal_warp"):
        z_dive = 0.78 if (_is_cloud() or width >= 2160) else 1.15
    else:
        z_dive = 0.56 if (_is_cloud() or width >= 2160) else 0.78
    out_win = min(0.32, max(0.18, log_d * 0.38))
    t_out0 = max(0.16, log_d - out_win)
    out_span = max(0.14, dur_safe - t_out0)
    p_out_expr = f"clip((t-{t_out0:.3f})/{out_span:.3f},0,1)"
    # Polarity-matched pass-through plunge: bright white lens bloom (Spider-Man mask eye) vs dark pupil/hole tunnel!
    pol_plunge = (
        (f"+0.24*pow({p_out_expr},4)" if str(out_polarity) == "bright" else f"-0.22*pow({p_out_expr},5)")
        if (zoom_out_next and eff_tp in ("focal_zoom", "portal_warp"))
        else ""
    )
    move_kind = 0 if is_drop else (1 + ((seg_idx - 1) % 4))  # 0=drop_slam, 1=push_in, 2=pull_reveal, 3=whip_left, 4=whip_right

    if style_id == "square_cinema":
        sq = (min(width, height) // 2) * 2
        y_pad = max(0, (height - sq) // 2)
        base_z = 1.06
        z_amp = 0.28 if is_drop else 0.18
        z_decay = 9.0 if is_drop else 12.0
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
        parts.append(
            f"scale={sq}:{sq}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={sq}:{sq}:'clip(iw*{cx:.3f}-{sq}/2,0,iw-{sq})':'clip(ih*{cy:.3f}-{sq}/2,0,ih-{sq})',setsar=1"
        )
        tail_sq = (int(sq * base_z) // 2) * 2
        if is_kf_zoom:
            sq_zcx, sq_zcy = _map_point_after_cover_crop(cx, cy, cx, cy, float(src_aspect), 1.0)
            sq_ozcx, sq_ozcy = _map_point_after_cover_crop(ocx, ocy, cx, cy, float(src_aspect), 1.0)
            sq_ax = f"({sq_zcx:.3f}+({sq_ozcx - sq_zcx:.3f})*{p_out_expr})" if zoom_out_next else f"{sq_zcx:.3f}"
            sq_ay = f"({sq_zcy:.3f}+({sq_ozcy - sq_zcy:.3f})*{p_out_expr})" if zoom_out_next else f"{sq_zcy:.3f}"
            out_term = f"+{z_dive:.3f}*pow({p_out_expr},3)" if zoom_out_next else ""
            z_expr = f"({base_z:.3f}+{z_dive:.3f}*exp(-9.5*t){out_term})"
            sq_x_expr = f"clip(iw*{sq_ax}-{sq}/2+if(lt(t,0.34),{sx}*sin(44*t)*exp(-12*t),0),0,iw-{sq})"
            sq_y_expr = f"clip(ih*{sq_ay}-{sq}/2+if(lt(t,0.34),{sy}*cos(40*t)*exp(-12*t),0),0,ih-{sq})"
        else:
            if move_kind == 1:
                z_expr = f"({base_z:.3f}+0.11*min(1,t/{dur_safe:.3f}))"
            elif move_kind == 2:
                z_expr = f"({base_z + 0.14:.3f}-0.11*min(1,t/{dur_safe:.3f}))"
            else:
                z_expr = f"if(lt(t,0.44),{base_z:.3f}+{z_amp:.3f}*exp(-{z_decay:.1f}*t),{base_z:.3f})"
            sq_x_expr = f"clip((iw-{sq})/2+if(lt(t,0.38),{sx}*sin(44*t)*exp(-11*t),0),0,iw-{sq})"
            sq_y_expr = f"clip((ih-{sq})/2+if(lt(t,0.38),{sy}*cos(40*t)*exp(-11*t),0),0,ih-{sq})"
        parts.append(
            f"scale=w='max({tail_sq},trunc({sq}*{z_expr}/2)*2)':"
            f"h='max({tail_sq},trunc({sq}*{z_expr}/2)*2)':eval=frame:flags=fast_bilinear"
        )
        parts.append(f"crop={sq}:{sq}:'{sq_x_expr}':'{sq_y_expr}'")
        parts.append(
            f"cas=0.45,"
            f"curves=master='0/0 0.14/0.10 0.50/0.52 0.85/0.91 1/1',"
            f"colorbalance=bs=0.06:bm=0.04:bh=0.05:gs=0.01:rs=-0.04:rm=-0.02,"
            f"eq=contrast=1.16:saturation=1.14:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.01,-0.01){pol_plunge}':eval=frame,"
            f"unsharp=5:5:0.75:5:5:0.0,vignette=PI/4.6"
        )
        parts.append(f"pad={width}:{height}:(ow-iw)/2:{y_pad}:color=black,setsar=1")
        parts.append(f"fps={fps}")
        if is_drop and impact_png:
            png_escaped = str(impact_png["path"]).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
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
        out_asp = float(width) / max(1.0, float(height))
        if is_kf_zoom:
            hc_zcx, hc_zcy = _map_point_after_cover_crop(cx, cy, cx, cy, float(src_aspect), out_asp)
            hc_ozcx, hc_ozcy = _map_point_after_cover_crop(ocx, ocy, cx, cy, float(src_aspect), out_asp)
            hc_ax = f"({hc_zcx:.3f}+({hc_ozcx - hc_zcx:.3f})*{p_out_expr})" if zoom_out_next else f"{hc_zcx:.3f}"
            hc_ay = f"({hc_zcy:.3f}+({hc_ozcy - hc_zcy:.3f})*{p_out_expr})" if zoom_out_next else f"{hc_zcy:.3f}"
            out_term = f"+{z_dive * 0.72:.3f}*pow({p_out_expr},3)" if zoom_out_next else ""
            hc_z = f"(1.04+{z_dive * 0.72:.3f}*exp(-8.5*t){out_term})"
            hc_crop = f"crop={width}:{height}:'clip(iw*{hc_ax}-{width}/2,0,iw-{width})':'clip(ih*{hc_ay}-{height}/2,0,ih-{height})'"
        else:
            hc_z = f"(1.03+0.07*min(1,t/{dur_safe:.3f}))" if (seg_idx % 2 == 0) else f"(1.10-0.07*min(1,t/{dur_safe:.3f}))"
            hc_crop = f"crop={width}:{height}:(iw-{width})/2:(ih-{height})/2"
        return (
            f"setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height}:'clip(iw*{cx:.3f}-{width}/2,0,iw-{width})':'clip(ih*{cy:.3f}-{height}/2,0,ih-{height})',setsar=1,"
            f"scale=w='max({width},trunc({width}*{hc_z}/2)*2)':h='max({height},trunc({height}*{hc_z}/2)*2)':eval=frame:flags=fast_bilinear,"
            f"{hc_crop},"
            "cas=0.45,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',"
            "colorbalance=rs=0.04:rm=0.05:rh=0.05:gs=0.01:gm=0.02:bs=-0.03:bm=-0.02,"
            f"eq=contrast=1.12:saturation=1.22:brightness='0.012{pol_plunge}':eval=frame,unsharp=5:5:0.55:5:5:0.0,"
            "split=2[hbase][hhi];"
            "[hhi]lutyuv=y='if(gt(val,156),(val-156)*2.3,0)',gblur=sigma=14[hglow];"
            f"[hbase][hglow]blend=all_mode=screen:all_opacity=0.26,fps={fps},format=yuv420p"
        )

    if style_id == "dark_aura":
        base_z = 1.05
        z_amp = 0.20 if is_drop else 0.12
        z_decay = 9.5 if is_drop else 13.5
        sx = (18 if is_drop else 11) * direction
        sy = 12 if is_drop else 7
        flash = 0.44 if is_drop else 0.16
        f_decay = 16.0 if is_drop else 22.0
        grade = f"cas=0.45,curves=master='0/0 0.15/0.09 0.50/0.51 0.85/0.92 1/1',eq=contrast=1.20:saturation=0.92:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.05,-0.05){pol_plunge}':eval=frame,unsharp=5:5:0.60:5:5:0.0,vignette=PI/3.8"
    elif style_id == "focal_zoom":
        base_z = 1.05
        z_amp = z_dive
        z_decay = 9.5
        sx = (12 if is_drop else 7) * direction
        sy = 8 if is_drop else 5
        flash = 0.30 if is_drop else 0.12
        f_decay = 16.0 if is_drop else 21.0
        grade = f"cas=0.48,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',eq=contrast=1.15:saturation=1.22:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t),0){pol_plunge}':eval=frame,unsharp=5:5:0.60:5:5:0.0"
    elif style_id == "whip_pan_kinetic":
        base_z = 1.05
        z_amp = z_dive * 0.72
        z_decay = 10.5
        sx = (20 if is_drop else 14) * direction
        sy = 12 if is_drop else 8
        flash = 0.34 if is_drop else 0.14
        f_decay = 16.0 if is_drop else 22.0
        grade = f"cas=0.46,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',eq=contrast=1.14:saturation=1.20:brightness='if(lt(t,0.32),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.01,-0.01)':eval=frame,unsharp=5:5:0.55:5:5:0.0"
    elif style_id == "portal_warp":
        base_z = 1.05
        z_amp = z_dive
        z_decay = 9.0
        sx = (14 if is_drop else 8) * direction
        sy = 10 if is_drop else 6
        flash = 0.36 if is_drop else 0.15
        f_decay = 15.0 if is_drop else 20.0
        grade = f"cas=0.46,curves=master='0/0 0.14/0.09 0.50/0.52 0.84/0.92 1/1',colorbalance=bs=0.05:bm=0.03:rs=0.02:rh=0.04,eq=contrast=1.17:saturation=1.22:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.02,-0.02){pol_plunge}':eval=frame,unsharp=5:5:0.62:5:5:0.0,vignette=PI/4.2"
    elif style_id == "glitch_flash_cut":
        base_z = 1.05
        z_amp = z_dive * 0.88
        z_decay = 11.0
        sx = (24 if is_drop else 15) * direction
        sy = 16 if is_drop else 10
        flash = 0.46 if is_drop else 0.22
        f_decay = 18.0 if is_drop else 24.0
        out_glow = f"+0.18*pow({p_out_expr},3)" if zoom_out_next else ""
        grade = f"cas=0.50,curves=master='0/0 0.15/0.09 0.50/0.52 0.85/0.93 1/1',eq=contrast=1.22:saturation=1.16:brightness='if(lt(t,0.30),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.02,-0.02){out_glow}':eval=frame,unsharp=5:5:0.70:5:5:0.0,vignette=PI/4.4"
    elif style_id == "velocity_drop":
        base_z = 1.05
        z_amp = 0.19 if is_drop else 0.12
        z_decay = 9.0 if is_drop else 12.5
        sx = (15 if is_drop else 9) * direction
        sy = 9 if is_drop else 6
        flash = 0.40 if is_drop else 0.15
        f_decay = 16.0 if is_drop else 22.0
        grade = f"cas=0.45,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',eq=contrast=1.14:saturation=1.22:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.01,-0.01)':eval=frame,unsharp=5:5:0.55:5:5:0.0"
    elif style_id == "clean_punch":
        base_z = 1.04
        z_amp = 0.12 if is_drop else 0.08
        z_decay = 11.0 if is_drop else 14.5
        sx = (6 if is_drop else 4) * direction
        sy = 4 if is_drop else 2
        grade = "cas=0.42,curves=master='0/0 0.14/0.11 0.50/0.52 0.85/0.91 1/1',eq=contrast=1.10:saturation=1.16,unsharp=5:5:0.50:5:5:0.0"
    else:  # beat_drop (default)
        base_z = 1.05
        z_amp = 0.18 if is_drop else 0.11
        z_decay = 10.5 if is_drop else 13.5
        sx = (16 if is_drop else 9) * direction
        sy = 10 if is_drop else 6
        flash = 0.40 if is_drop else 0.14
        f_decay = 17.0 if is_drop else 22.0
        grade = f"cas=0.45,curves=master='0/0 0.14/0.10 0.50/0.52 0.84/0.91 1/1',eq=contrast=1.14:saturation=1.20:brightness='if(lt(t,0.34),{flash:.2f}*exp(-{f_decay:.1f}*t)-0.01,-0.01)':eval=frame,unsharp=5:5:0.55:5:5:0.0"

    parts = []
    if abs(speed - 1.0) > 0.02:
        parts.append(f"setpts=(PTS-STARTPTS)/{speed:.4f}")
    else:
        parts.append("setpts=PTS-STARTPTS")

    out_asp = float(width) / max(1.0, float(height))
    # Frame tightly around the detected main character / subject (handles both vertical & landscape source pulls!)
    if not already_sized:
        parts.append(
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height}:'clip(iw*{cx:.3f}-{width}/2,0,iw-{width})':'clip(ih*{cy:.3f}-{height}/2,0,ih-{height})',setsar=1"
        )
        # Map incoming & outgoing eye/mask/hole coordinates exactly into the cropped output frame!
        if float(src_aspect) > 0.05:
            zcx, zcy = _map_point_after_cover_crop(cx, cy, cx, cy, float(src_aspect), out_asp)
            ozcx, ozcy = _map_point_after_cover_crop(ocx, ocy, cx, cy, float(src_aspect), out_asp)
        else:
            zcx, zcy = 0.5, cy
            ozcx = max(0.12, min(0.88, 0.5 + (ocx - cx) * 0.85))
            ozcy = max(0.12, min(0.88, ocy))
    else:
        parts.append("setsar=1")
        zcx, zcy = cx, cy
        ozcx, ozcy = ocx, ocy

    if is_kf_zoom:
        # TRUE VISUAL KEYFRAME MATCH-ZOOM CHOREOGRAPHY (pixel-centered on eye / mask lens / hole):
        # 1. Incoming Head (0 -> 0.32s): opens zoomed tight on the new scene's eye/mask/hole and whips OUT!
        # 2. Outgoing Tail (last ~0.32s): accelerates cubically straight THROUGH the outgoing eye/mask/hole!
        if eff_tp == "whip_pan_kinetic":
            in_amp = z_dive * 0.72
            out_amp = z_dive * 0.72 if zoom_out_next else 0.0
            whip_px = int(width * 0.09) * direction
            whip_exit = f"+{whip_px}*pow({p_out_expr},3)" if zoom_out_next else ""
            z_expr = f"({base_z:.3f}+{in_amp:.3f}*exp(-10.5*t)+{out_amp:.3f}*pow({p_out_expr},3))"
            ax_expr = f"({zcx:.3f}+({ozcx - zcx:.3f})*{p_out_expr})" if zoom_out_next else f"{zcx:.3f}"
            ay_expr = f"({zcy:.3f}+({ozcy - zcy:.3f})*{p_out_expr})" if zoom_out_next else f"{zcy:.3f}"
            x_expr = f"clip(iw*{ax_expr}-{width}/2-{whip_px}*exp(-10*t){whip_exit},0,iw-{width})"
            y_expr = f"clip(ih*{ay_expr}-{height}/2+if(lt(t,0.34),{sy}*cos(44*t)*exp(-13*t),0),0,ih-{height})"
        elif eff_tp == "glitch_flash_cut":
            in_amp = z_dive * 0.88
            out_amp = z_dive * 0.88 if zoom_out_next else 0.0
            z_expr = f"({base_z:.3f}+{in_amp:.3f}*exp(-11.0*t)+{out_amp:.3f}*pow({p_out_expr},3))"
            ax_expr = f"({zcx:.3f}+({ozcx - zcx:.3f})*{p_out_expr})" if zoom_out_next else f"{zcx:.3f}"
            ay_expr = f"({zcy:.3f}+({ozcy - zcy:.3f})*{p_out_expr})" if zoom_out_next else f"{zcy:.3f}"
            x_expr = f"clip(iw*{ax_expr}-{width}/2+if(lt(t,0.36),{sx}*sin(60*t)*exp(-13*t),0),0,iw-{width})"
            y_expr = f"clip(ih*{ay_expr}-{height}/2+if(lt(t,0.36),{sy}*cos(54*t)*exp(-13*t),0),0,ih-{height})"
        elif eff_tp == "portal_warp":
            in_amp = z_dive
            out_amp = z_dive if zoom_out_next else 0.0
            z_expr = f"({base_z:.3f}+{in_amp:.3f}*exp(-9.0*t)+0.04*sin(18*t)*exp(-6*t)+{out_amp:.3f}*pow({p_out_expr},3))"
            ax_expr = f"({zcx:.3f}+({ozcx - zcx:.3f})*{p_out_expr})" if zoom_out_next else f"{zcx:.3f}"
            ay_expr = f"({zcy:.3f}+({ozcy - zcy:.3f})*{p_out_expr})" if zoom_out_next else f"{zcy:.3f}"
            x_expr = f"clip(iw*{ax_expr}-{width}/2+if(lt(t,0.34),{sx}*sin(42*t)*exp(-12*t),0),0,iw-{width})"
            y_expr = f"clip(ih*{ay_expr}-{height}/2+if(lt(t,0.34),{sy}*cos(42*t)*exp(-12*t),0),0,ih-{height})"
        else:  # focal_zoom (Eye / Mask-Eye / Portal Hole Pass-Through!)
            in_amp = z_dive
            out_amp = z_dive if zoom_out_next else 0.0
            z_expr = f"({base_z:.3f}+{in_amp:.3f}*exp(-9.5*t)+{out_amp:.3f}*pow({p_out_expr},3))"
            ax_expr = f"({zcx:.3f}+({ozcx - zcx:.3f})*{p_out_expr})" if zoom_out_next else f"{zcx:.3f}"
            ay_expr = f"({zcy:.3f}+({ozcy - zcy:.3f})*{p_out_expr})" if zoom_out_next else f"{zcy:.3f}"
            x_expr = f"clip(iw*{ax_expr}-{width}/2+if(lt(t,0.32),{sx}*sin(48*t)*exp(-14*t),0),0,iw-{width})"
            y_expr = f"clip(ih*{ay_expr}-{height}/2+if(lt(t,0.32),{sy}*cos(44*t)*exp(-14*t),0),0,ih-{height})"
    else:
        # Rotate across 5 dynamic kinetic camera moves per beat locked onto the character!
        if move_kind == 1:
            z_expr = f"({base_z:.3f}+0.11*min(1,t/{dur_safe:.3f})+0.06*exp(-14*t))"
            x_expr = f"clip(iw*{zcx:.3f}-{width}/2+if(lt(t,0.36),{sx}*sin(46*t)*exp(-13*t),0),0,iw-{width})"
            y_expr = f"clip(ih*{zcy:.3f}-{height}/2+if(lt(t,0.36),{sy}*cos(42*t)*exp(-13*t),0),0,ih-{height})"
        elif move_kind == 2:
            z_expr = f"({base_z + 0.14:.3f}-0.10*min(1,t/{dur_safe:.3f})+0.05*exp(-15*t))"
            x_expr = f"clip(iw*{zcx:.3f}-{width}/2,0,iw-{width})"
            y_expr = f"clip(ih*{zcy:.3f}-{height}/2+if(lt(t,0.34),{sy}*sin(44*t)*exp(-14*t),0),0,ih-{height})"
        elif move_kind == 3:
            z_expr = f"({base_z + 0.05:.3f}+if(lt(t,0.38),{z_amp:.3f}*exp(-{z_decay:.1f}*t),0))"
            x_expr = f"clip(iw*{zcx:.3f}-{width}/2-if(lt(t,0.35),{int(width * 0.045)}*exp(-11*t),0),0,iw-{width})"
            y_expr = f"clip(ih*{zcy:.3f}-{height}/2+if(lt(t,0.34),{sy}*cos(46*t)*exp(-14*t),0),0,ih-{height})"
        elif move_kind == 4:
            z_expr = f"({base_z + 0.05:.3f}+if(lt(t,0.38),{z_amp:.3f}*exp(-{z_decay:.1f}*t),0))"
            x_expr = f"clip(iw*{zcx:.3f}-{width}/2+if(lt(t,0.35),{int(width * 0.045)}*exp(-11*t),0),0,iw-{width})"
            y_expr = f"clip(ih*{zcy:.3f}-{height}/2-if(lt(t,0.34),{sy}*sin(46*t)*exp(-14*t),0),0,ih-{height})"
        else:
            z_expr = f"if(lt(t,0.42),{base_z:.3f}+{z_amp:.3f}*exp(-{z_decay:.1f}*t),{base_z:.3f})"
            x_expr = f"clip(iw*{zcx:.3f}-{width}/2+if(lt(t,0.38),{sx}*sin(52*t)*exp(-14*t),0),0,iw-{width})"
            y_expr = f"clip(ih*{zcy:.3f}-{height}/2+if(lt(t,0.38),{sy}*cos(46*t)*exp(-14*t),0),0,ih-{height})"

    min_w = (int(width * base_z) // 2) * 2
    min_h = (int(height * base_z) // 2) * 2
    parts.append(
        f"scale=w='max({min_w},trunc({width}*{z_expr}/2)*2)':"
        f"h='max({min_h},trunc({height}*{z_expr}/2)*2)':eval=frame:flags=fast_bilinear"
    )
    parts.append(f"crop={width}:{height}:'{x_expr}':'{y_expr}'")
    parts.append(grade)
    parts.append(f"fps={fps}")

    if is_drop and impact_png:
        # Pop-in centered impact title for 0.85s right on the drop
        png_escaped = str(impact_png["path"]).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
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
    clip_end=None,
    source_clip_start=None,
    source_clip_end=None,
    audio_source_video=None,
    full_source_video=None,
    transition_preset="auto",
):
    """Apply a Hook -> Beat Drop Mini-Edit with character/subject hero cuts & visual keyframe transitions."""
    ffmpeg = _ffmpeg()
    src_path = Path(src_video)
    if not src_path.is_file():
        raise ValueError("Source clip video file is missing.")

    style_id = str(style or "beat_drop").strip().lower()
    if style_id not in VALID_STYLE_IDS:
        raise ValueError("Choose a valid Mini-Edit style.")
    req_tp = str(transition_preset or "auto").strip().lower()
    if req_tp not in VALID_TRANSITION_PRESETS:
        req_tp = "auto"
    eff_tp = _resolve_transition_preset(style_id, req_tp)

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
    beat_durs = [max(0.38, round(cut_points[i + 1] - cut_points[i], 3)) for i in range(len(cut_points) - 1)]

    # Select main character / subject hero sections from across the ENTIRE video for every post-drop beat!
    full_src_path = Path(full_source_video) if (full_source_video and Path(full_source_video).is_file()) else None
    eff_src_start = float(source_clip_start) if source_clip_start is not None else float(clip_start or 0.0)
    eff_src_end = float(source_clip_end) if source_clip_end is not None else (float(clip_end) if clip_end is not None else None)
    subject_plan = _select_subject_beat_sections(
        src_path=src_path,
        duration=duration,
        drop_sec=drop_sec,
        beat_durs=beat_durs,
        full_source_video=full_src_path,
        clip_start=eff_src_start,
        clip_end=eff_src_end,
    )

    # Plan beat-locked stylistic xfade transitions between Hook -> Beat 0 -> Beat 1 -> ... -> Beat N
    n_transitions = len(beat_durs)  # 1 transition for Hook->Beat0 + (len(beat_durs)-1) between post-drop beats
    transitions = _pick_beat_transitions(style_id, n_transitions, transition_preset=eff_tp)
    base_td_drop = 0.22 if (style_id == "hopecore_cinema" or eff_tp == "smooth_cinema") else (0.14 if eff_tp in KEYFRAME_ZOOM_PRESETS else 0.16)
    base_td_beat = 0.20 if (style_id == "hopecore_cinema" or eff_tp == "smooth_cinema") else (0.12 if eff_tp in KEYFRAME_ZOOM_PRESETS else 0.14)
    trans_durs: list[float] = []
    for t_i in range(n_transitions):
        prev_d = drop_sec if t_i == 0 else beat_durs[t_i - 1]
        next_d = beat_durs[t_i]
        raw_td = base_td_drop if t_i == 0 else base_td_beat
        trans_durs.append(round(max(0.08, min(raw_td, 0.32 * min(prev_d, next_d))), 3))

    in_threads, enc_args, threads = _encode_args(fps)
    # Fast intermediate encoding for pre-xfade segments (final pass does full quality encode once!)
    inter_enc = [
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "15", "-profile:v", "high",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
    ]
    out_file = Path(out_video)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    audio_src = Path(audio_source_video) if (audio_source_video and Path(audio_source_video).is_file()) else src_path
    has_clip_audio = _has_audio_stream(audio_src)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        part_files: list[Path] = []
        part_logical_durs: list[float] = []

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

        # Part 0: Raw, clean Hook (0 -> drop_sec + trans_durs[0] overlap tail for drop xfade)
        # When a keyframe zoom preset is active, the final 0.32s dives straight through the character's eye / mask eye / hole!
        hook_part = tmp_dir / "part_000.mp4"
        hook_tail = trans_durs[0] if trans_durs else 0.0
        hook_render_dur = round(drop_sec + hook_tail + (0.04 if hook_tail > 0 else 0.0), 3)
        use_fc_hook = False
        hook_kf_dive = ""
        focal_targets: list[str] = []
        if eff_tp in KEYFRAME_ZOOM_PRESETS and drop_sec >= 1.2:
            htgt = _detect_focal_keyframe_at(src_path, max(0.2, drop_sec - 0.18))
            h_cx, h_cy = float(htgt["cx"]), float(htgt["cy"])
            h_asp = float(htgt.get("aspect") or 0.0)
            if style_id == "square_cinema":
                sq_h = (min(width, height) // 2) * 2
                yp_h = max(0, (height - sq_h) // 2)
                sx_h, sy_h = _map_point_after_cover_crop(h_cx, h_cy, 0.5, 0.5, h_asp, 1.0)
                h_cx = sx_h
                h_cy = max(0.08, min(0.92, (yp_h + sy_h * sq_h) / max(1.0, float(height))))
            elif (not already_sized) and h_asp > 0.05:
                h_cx, h_cy = _map_point_after_cover_crop(h_cx, h_cy, 0.5, 0.5, h_asp, float(width) / max(1.0, float(height)))
            h_pol = str(htgt.get("polarity") or "dark")
            focal_targets.append(str(htgt.get("kind") or "subject"))
            if eff_tp in ("focal_zoom", "portal_warp"):
                hz_dive = 0.76 if (_is_cloud() or width >= 2160) else 1.12
            else:
                hz_dive = 0.54 if (_is_cloud() or width >= 2160) else 0.76
            ht0 = max(0.25, round(drop_sec - 0.32, 3))
            hspan = max(0.16, round(hook_render_dur - ht0, 3))
            hp = f"clip((t-{ht0:.3f})/{hspan:.3f},0,1)"
            hz_expr = f"(1.0+{hz_dive:.3f}*pow({hp},3))"
            h_plunge_filter = ""
            if eff_tp in ("focal_zoom", "portal_warp"):
                h_br = f"0.22*pow({hp},4)" if h_pol == "bright" else f"-0.20*pow({hp},5)"
                h_plunge_filter = f",eq=brightness='{h_br}':eval=frame"
            hook_kf_dive = (
                f",scale=w='max({width},trunc({width}*{hz_expr}/2)*2)':"
                f"h='max({height},trunc({height}*{hz_expr}/2)*2)':eval=frame:flags=fast_bilinear,"
                f"crop={width}:{height}:'clip(iw*{h_cx:.3f}-{width}/2,0,iw-{width})':'clip(ih*{h_cy:.3f}-{height}/2,0,ih-{height})'"
                f"{h_plunge_filter}"
            )
        if style_id == "square_cinema":
            sq = (min(width, height) // 2) * 2
            y_pad = max(0, (height - sq) // 2)
            hook_vf = (
                f"scale={sq}:{sq}:force_original_aspect_ratio=increase,crop={sq}:{sq},setsar=1,"
                f"colorbalance=bs=0.06:bm=0.04:bh=0.05:gs=0.01:rs=-0.04:rm=-0.02,"
                f"eq=contrast=1.13:saturation=1.06,unsharp=5:5:0.70:5:5:0.0,vignette=PI/4.6,"
                f"pad={width}:{height}:(ow-iw)/2:{y_pad}:color=black,setsar=1{hook_kf_dive},tpad=stop_mode=clone:stop_duration=0.35,fps={fps}"
            )
        elif style_id == "hopecore_cinema":
            use_fc_hook = True
            hook_vf = (
                f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,"
                "colorbalance=rs=0.04:rm=0.05:rh=0.05:gs=0.01:gm=0.02:bs=-0.03:bm=-0.02,"
                "eq=contrast=1.07:saturation=1.16:brightness=0.015,unsharp=5:5:0.45:5:5:0.0,"
                "split=2[hb][hh];[hh]lutyuv=y='if(gt(val,158),(val-158)*2.2,0)',gblur=sigma=14[hg];"
                f"[hb][hg]blend=all_mode=screen:all_opacity=0.24{hook_kf_dive},tpad=stop_mode=clone:stop_duration=0.35,fps={fps}"
            )
        else:
            hook_vf = (
                f"setsar=1{hook_kf_dive},tpad=stop_mode=clone:stop_duration=0.35,fps={fps}"
                if already_sized
                else f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1{hook_kf_dive},tpad=stop_mode=clone:stop_duration=0.35,fps={fps}"
            )

        hook_cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            *in_threads,
            "-ss", "0.000", "-i", str(src_path), "-t", f"{min(duration, hook_render_dur + 0.15):.3f}",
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
            "-t", f"{hook_render_dur:.3f}",
            *inter_enc,
            "-r", str(fps), "-video_track_timescale", "30000",
            "-threads", threads, "-an", str(hook_part),
        ]
        me_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        me_timeout = 600 if width >= 2160 else 240
        p0 = subprocess.run(hook_cmd, capture_output=True, text=True, timeout=me_timeout, creationflags=me_flags)
        if p0.returncode != 0 or not hook_part.is_file():
            raise ValueError(f"Mini-Edit hook render failed: {(p0.stderr or '')[:220]}")
        part_files.append(hook_part)
        part_logical_durs.append(drop_sec)

        # Parts 1..N: Beat-synced character / main-subject hero sections with eye / mask-lens / hole transitions
        actual_edit_dur = 0.0
        full_src_cuts = 0
        for idx, seg_dur in enumerate(beat_durs):
            pick = subject_plan[idx] if idx < len(subject_plan) else {
                "source": src_path, "start": drop_sec + cut_points[idx], "cx": 0.5, "cy": 0.45, "is_full_src": False
            }
            seg_src = Path(pick["source"])
            seg_start = float(pick["start"])
            seg_cx = float(pick.get("cx", 0.5))
            seg_cy = float(pick.get("cy", 0.45))
            seg_already_sized = already_sized and (not pick.get("is_full_src"))
            if pick.get("is_full_src"):
                full_src_cuts += 1

            # Add outgoing overlap tail for xfade to the next beat cut (last beat has 0 tail)
            out_tail = trans_durs[idx + 1] if (idx + 1) < len(trans_durs) else 0.0
            render_seg_dur = round(seg_dur + out_tail + (0.04 if out_tail > 0 else 0.0), 3)
            has_next_cut = idx < (len(beat_durs) - 1)

            if style_id == "velocity_drop":
                speed = 0.68 if (idx % 2 == 0) else 1.42
            elif style_id == "square_cinema":
                speed = 1.14
            else:
                speed = 1.0
            read_dur = max(0.35, render_seg_dur * speed + 0.25)

            # Lock incoming zoom-out & outgoing zoom-through directly onto the eye, mask lens, or dark hole/portal!
            out_cx, out_cy, out_pol = seg_cx, seg_cy, "dark"
            seg_src_aspect = 0.0
            if eff_tp in KEYFRAME_ZOOM_PRESETS:
                in_tgt = _detect_focal_keyframe_at(seg_src, seg_start + 0.06)
                seg_src_aspect = float(in_tgt.get("aspect") or 0.0)
                if in_tgt.get("kind") in ("eye", "mask_eye", "portal_hole"):
                    seg_cx, seg_cy = float(in_tgt["cx"]), float(in_tgt["cy"])
                if has_next_cut:
                    tail_sample_t = seg_start + max(0.18, seg_dur * speed - 0.14)
                    out_tgt = _detect_focal_keyframe_at(seg_src, tail_sample_t)
                    out_cx, out_cy = float(out_tgt["cx"]), float(out_tgt["cy"])
                    out_pol = str(out_tgt.get("polarity") or "dark")
                    if seg_src_aspect <= 0.05:
                        seg_src_aspect = float(out_tgt.get("aspect") or 0.0)
                    focal_targets.append(str(out_tgt.get("kind") or "subject"))

            seg_file = tmp_dir / f"part_{idx + 1:03d}.mp4"
            vf_spec = _segment_vf(
                width, height, fps, style_id, idx,
                speed=speed,
                impact_png=(impact_png if idx == 0 else None),
                already_sized=seg_already_sized,
                subject_cx=seg_cx,
                subject_cy=seg_cy,
                seg_dur=render_seg_dur,
                transition_preset=eff_tp,
                zoom_out_next=has_next_cut,
                out_cx=out_cx,
                out_cy=out_cy,
                logical_dur=seg_dur,
                out_polarity=out_pol,
                src_aspect=seg_src_aspect,
            )
            cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads,
                "-ss", f"{seg_start:.3f}", "-i", str(seg_src), "-t", f"{read_dur:.3f}",
            ]
            if (idx == 0 and impact_png) or style_id == "hopecore_cinema":
                if style_id == "hopecore_cinema":
                    cmd += ["-filter_complex", f"[0:v]{vf_spec},tpad=stop_mode=clone:stop_duration=0.35[vout]", "-map", "[vout]"]
                else:
                    vf_padded = vf_spec.replace(",format=yuv420p[vout]", ",tpad=stop_mode=clone:stop_duration=0.35,format=yuv420p[vout]")
                    cmd += ["-filter_complex", vf_padded, "-map", "[vout]"]
            else:
                vf_padded = vf_spec.replace(",format=yuv420p", ",tpad=stop_mode=clone:stop_duration=0.35,format=yuv420p")
                cmd += ["-vf", vf_padded]
            cmd += [
                "-t", f"{render_seg_dur:.3f}",
                *inter_enc,
                "-r", str(fps), "-video_track_timescale", "30000",
                "-threads", threads, "-an", str(seg_file),
            ]
            pr = subprocess.run(cmd, capture_output=True, text=True, timeout=me_timeout, creationflags=me_flags)
            if pr.returncode != 0 or not seg_file.is_file():
                raise ValueError(f"Mini-Edit beat segment {idx + 1} failed: {(pr.stderr or '')[:220]}")
            part_files.append(seg_file)
            part_logical_durs.append(seg_dur)
            actual_edit_dur += seg_dur

        total_out_dur = round(drop_sec + actual_edit_dur, 3)

        # Build reusable audio filtergraph parts (indexed relative to clip_a_idx & song_a_idx)
        def _build_audio_graph(clip_a_idx, song_a_idx):
            af_parts = []
            mix_labels = []
            fade_out_st = max(0.0, round(total_out_dur - 0.42, 3))
            # Once the character's quote finishes and the edit switches to fresh full-video montage footage
            # with a beat-drop song, cleanly fade out the old talking clip voice so it doesn't ramble over the edit!
            if full_src_cuts > 0 and song_a_idx is not None and clip_vol <= 45.0:
                clip_post_gain = 0.0
            else:
                clip_post_gain = round(clip_vol / 100.0, 4)
            music_post_gain = round(music_vol / 100.0, 4)

            if clip_a_idx is not None:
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
                    f"[{clip_a_idx}:a]apad,atrim=0:{total_out_dur:.3f},asetpts=PTS-STARTPTS,"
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

            if len(mix_labels) == 2:
                af_parts.append(
                    f"{''.join(mix_labels)}amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                    f"alimiter=limit=0.92:level=false[aout]"
                )
            elif len(mix_labels) == 1:
                af_parts.append(f"{mix_labels[0]}alimiter=limit=0.92:level=false[aout]")
            return af_parts, bool(mix_labels)

        song_seek = 0.0
        song_delay_ms = 0
        if track_path is not None:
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

        temp_out = out_file.parent / f"{out_file.stem}.miniedit.tmp.mp4"
        transitions_applied: list[str] = []
        xfade_ok = False

        # Primary final pass: Beat-locked stylistic multi-transition xfade chain + final audio mix!
        if len(part_files) >= 2:
            xf_inputs = []
            for pf in part_files:
                xf_inputs += ["-i", str(pf)]
            next_idx = len(part_files)
            clip_a_idx = None
            song_a_idx = None
            if has_clip_audio:
                xf_inputs += ["-i", str(audio_src)]
                clip_a_idx = next_idx
                next_idx += 1
            if track_path is not None:
                xf_inputs += ["-stream_loop", "-1", "-ss", f"{song_seek:.3f}", "-i", str(track_path)]
                song_a_idx = next_idx
                next_idx += 1

            fc_lines = []
            for i in range(len(part_files)):
                fc_lines.append(f"[{i}:v]fps={fps},format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v{i}]")

            prev_lbl = "[v0]"
            cum_offset = 0.0
            used_xf = []
            for i in range(len(part_files) - 1):
                cum_offset = round(cum_offset + part_logical_durs[i], 3)
                tr_name = transitions[i] if i < len(transitions) else "zoomin"
                td = trans_durs[i] if i < len(trans_durs) else 0.14
                out_lbl = "[vfinal]" if i == (len(part_files) - 2) else f"[xf{i + 1}]"
                fc_lines.append(
                    f"{prev_lbl}[v{i + 1}]xfade=transition={tr_name}:duration={td:.3f}:offset={cum_offset:.3f}{out_lbl}"
                )
                prev_lbl = out_lbl
                used_xf.append(tr_name)

            af_parts, has_mix = _build_audio_graph(clip_a_idx, song_a_idx)
            fc_lines.extend(af_parts)
            fc_script = tmp_dir / "xfade_graph.txt"
            fc_script.write_text(";\n".join(fc_lines), encoding="utf-8")

            fc_flag = filter_complex_script_flag(ffmpeg)
            xf_cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads,
                *xf_inputs,
                fc_flag, str(fc_script),
                "-map", "[vfinal]",
            ]
            if has_mix:
                xf_cmd += [
                    "-map", "[aout]",
                    *enc_args, "-r", str(fps), "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    "-shortest", "-threads", threads, "-movflags", "+faststart", str(temp_out),
                ]
            else:
                xf_cmd += [
                    *enc_args, "-r", str(fps), "-pix_fmt", "yuv420p",
                    "-an", "-threads", threads, "-movflags", "+faststart", str(temp_out),
                ]
            px = subprocess.run(xf_cmd, capture_output=True, text=True, timeout=me_timeout, creationflags=me_flags)
            if px.returncode == 0 and temp_out.is_file() and temp_out.stat().st_size > 1024:
                xfade_ok = True
                transitions_applied = used_xf
            else:
                temp_out.unlink(missing_ok=True)

        # Safe fallback: clean concat + audio mix if xfade wasn't applicable or hit an edge case
        if not xfade_ok:
            concat_txt = tmp_dir / "concat.txt"
            concat_txt.write_text(
                "\n".join(f"file '{str(p).replace(chr(92), '/')}'" for p in part_files),
                encoding="utf-8",
            )
            mux_cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            ]
            next_idx = 1
            clip_a_idx = None
            song_a_idx = None
            if has_clip_audio:
                mux_cmd += ["-i", str(audio_src)]
                clip_a_idx = next_idx
                next_idx += 1
            if track_path is not None:
                mux_cmd += ["-stream_loop", "-1", "-ss", f"{song_seek:.3f}", "-i", str(track_path)]
                song_a_idx = next_idx
                next_idx += 1
            af_parts, has_mix = _build_audio_graph(clip_a_idx, song_a_idx)
            if has_mix:
                mux_cmd += [
                    "-filter_complex", ";".join(af_parts),
                    "-map", "0:v:0", "-map", "[aout]",
                    *enc_args, "-r", str(fps), "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    "-shortest", "-threads", threads, "-movflags", "+faststart", str(temp_out),
                ]
            else:
                mux_cmd += ["-map", "0:v:0", *enc_args, "-r", str(fps), "-pix_fmt", "yuv420p", "-an", "-threads", threads, "-movflags", "+faststart", str(temp_out)]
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
        "beat_cuts": max(1, len(beat_durs)),
        "transition_preset": eff_tp,
        "transitions_used": transitions_applied,
        "focal_targets": focal_targets,
        "subject_sections_used": len(subject_plan),
        "full_source_hero_cuts": full_src_cuts,
        "montage_mode": "full_video" if full_src_cuts > 0 else "clip_highlights",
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


def _resolve_clip_parent_context(clip, data_dir) -> dict:
    """Resolve full parent source video + transcribed [clip_start, clip_end] + cues for Library clips from Studio."""
    ctx = {"video": None, "clip_start": 0.0, "clip_end": None, "cues": None}
    if not data_dir or not isinstance(clip, dict):
        return ctx
    prov = clip.get("studio_provenance")
    if not isinstance(prov, dict):
        return ctx
    sid = str(prov.get("source_id") or "").strip()
    if not sid:
        return ctx
    data_root = Path(data_dir)
    studio_dir = data_root / "studio" / sid

    # 1. Primary source of truth: SQLite `studio` table in publisher.sqlite3
    sj = None
    db_path = data_root / "publisher.sqlite3"
    if db_path.is_file():
        try:
            import sqlite3
            conn = sqlite3.connect(str(db_path), timeout=10)
            try:
                row = conn.execute("SELECT body FROM studio WHERE id=?", (sid,)).fetchone()
                if row and row[0]:
                    sj = json.loads(row[0])
            finally:
                conn.close()
        except Exception:
            sj = None

    # 2. Legacy / test fallback: source.json inside studio/<sid>/
    if sj is None and studio_dir.is_dir():
        meta_file = studio_dir / "source.json"
        if meta_file.is_file():
            try:
                sj = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                sj = None

    if isinstance(sj, dict):
        try:
            raw_vp = str(sj.get("video") or "").strip()
            if raw_vp:
                vp = Path(raw_vp)
                if vp.is_file():
                    ctx["video"] = vp
                elif studio_dir.is_dir() and (studio_dir / vp.name).is_file():
                    ctx["video"] = studio_dir / vp.name
            if isinstance(sj.get("cues"), list) and sj["cues"]:
                ctx["cues"] = sj["cues"]
            mid = str(prov.get("moment_id") or "").strip()
            eid = str(prov.get("export_id") or "").strip()
            matched_m = None
            if eid and isinstance(sj.get("exports"), list):
                for ex in sj["exports"]:
                    if str(ex.get("id") or "") == eid and isinstance(ex.get("moment"), dict):
                        matched_m = ex["moment"]
                        break
            if matched_m is None and mid and isinstance(sj.get("moments"), list):
                for m in sj["moments"]:
                    if str(m.get("id") or "") == mid:
                        matched_m = m
                        break
            if isinstance(matched_m, dict):
                if matched_m.get("start") is not None:
                    ctx["clip_start"] = float(matched_m["start"])
                if matched_m.get("end") is not None:
                    ctx["clip_end"] = float(matched_m["end"])
        except Exception:
            pass

    # 3. Directory scan fallback: pick the largest top-level source video file in data/studio/<sid>/
    if ctx["video"] is None and studio_dir.is_dir():
        video_exts = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
        best_vid = None
        best_size = -1
        try:
            for item in studio_dir.iterdir():
                if not item.is_file() or item.suffix.lower() not in video_exts:
                    continue
                low = item.name.lower()
                if low.startswith("preview-") or low.startswith("trimmed-") or "-pre-" in low:
                    continue
                sz = item.stat().st_size
                if sz > best_size:
                    best_size = sz
                    best_vid = item
        except Exception:
            pass
        if best_vid is not None:
            ctx["video"] = best_vid
    return ctx


def _resolve_clip_parent_source(clip, data_dir) -> Path | None:
    """If a Library clip originated in Clip Studio, locate its full parent source video for full-video montage cuts."""
    return _resolve_clip_parent_context(clip, data_dir).get("video")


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
    parent_ctx = _resolve_clip_parent_context(clip, data_dir)
    full_src = kwargs.pop("full_source_video", None) or parent_ctx.get("video")
    if "clip_start" not in kwargs or kwargs.get("clip_start") is None:
        kwargs["clip_start"] = parent_ctx.get("clip_start", 0.0)
    if "clip_end" not in kwargs or kwargs.get("clip_end") is None:
        kwargs["clip_end"] = parent_ctx.get("clip_end")
    if not kwargs.get("cues") and parent_ctx.get("cues"):
        kwargs["cues"] = parent_ctx["cues"]

    meta, new_info = apply_mini_edit_to_file(
        src_video=backup_path,
        out_video=video_path,
        data_dir=data_dir,
        audio_source_video=audio_src,
        full_source_video=full_src,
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
