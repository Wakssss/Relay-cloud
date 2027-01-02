"""Dynamic Audio- & Clip-Accustomed Transition and Camera-Shift Library for CutVelo.

Minimizes rigid hardcoded templates by maintaining a persistent library of:
- Built-in slick transitions & parametric camera shifts (tagged by audio energy: drop/high/mid/low)
- Downloadable / user-imported transition overlay packs (MP4 mattes screen-blended onto beat cuts)
- User-recorded custom camera shifts (zoom, whip-pan, shake, flash, chromatic snap)

At render time, inspects the actual background audio/music energy at each cut and the visual
brightness/contrast of the clips being edited, then randomly places transitions, camera shifts,
and overlay packs accustomed to each exact moment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

import numpy as np
import requests
from flask import jsonify, request

VALID_ENERGIES = ("drop", "high", "mid", "low")
VALID_BLEND_MODES = ("screen", "addition", "lighten")
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm", ".mkv")

_LOCK = threading.RLock()

# Built-in modular transitions & camera shifts (always available, toggleable per user)
BUILTIN_TRANSITIONS: list[dict] = [
    # ---- xfade transitions ----
    {"id": "xf_zoomin", "name": "Drop Zoom Slam", "kind": "xfade", "xfade": "zoomin", "energy": "drop", "duration": 0.14, "builtin": True, "enabled": True},
    {"id": "xf_fadewhite", "name": "Exposure White Flash", "kind": "xfade", "xfade": "fadewhite", "energy": "drop", "duration": 0.13, "builtin": True, "enabled": True},
    {"id": "xf_vuslice", "name": "Vertical Impact Slice", "kind": "xfade", "xfade": "vuslice", "energy": "drop", "duration": 0.14, "builtin": True, "enabled": True},
    {"id": "xf_rectcrop", "name": "Box-Expand Cut", "kind": "xfade", "xfade": "rectcrop", "energy": "drop", "duration": 0.14, "builtin": True, "enabled": True},
    {"id": "xf_slideup", "name": "Whip Up", "kind": "xfade", "xfade": "slideup", "energy": "high", "duration": 0.13, "builtin": True, "enabled": True},
    {"id": "xf_slidedown", "name": "Whip Down", "kind": "xfade", "xfade": "slidedown", "energy": "high", "duration": 0.13, "builtin": True, "enabled": True},
    {"id": "xf_slideleft", "name": "Whip Left", "kind": "xfade", "xfade": "slideleft", "energy": "high", "duration": 0.13, "builtin": True, "enabled": True},
    {"id": "xf_slideright", "name": "Whip Right", "kind": "xfade", "xfade": "slideright", "energy": "high", "duration": 0.13, "builtin": True, "enabled": True},
    {"id": "xf_hblur", "name": "Speed Motion Blur", "kind": "xfade", "xfade": "hblur", "energy": "high", "duration": 0.15, "builtin": True, "enabled": True},
    {"id": "xf_vdslice", "name": "Down Split Slice", "kind": "xfade", "xfade": "vdslice", "energy": "high", "duration": 0.14, "builtin": True, "enabled": True},
    {"id": "xf_smoothup", "name": "Slick Glide Up", "kind": "xfade", "xfade": "smoothup", "energy": "mid", "duration": 0.16, "builtin": True, "enabled": True},
    {"id": "xf_smoothdown", "name": "Slick Glide Down", "kind": "xfade", "xfade": "smoothdown", "energy": "mid", "duration": 0.16, "builtin": True, "enabled": True},
    {"id": "xf_smoothleft", "name": "Slick Glide Left", "kind": "xfade", "xfade": "smoothleft", "energy": "mid", "duration": 0.16, "builtin": True, "enabled": True},
    {"id": "xf_smoothright", "name": "Slick Glide Right", "kind": "xfade", "xfade": "smoothright", "energy": "mid", "duration": 0.16, "builtin": True, "enabled": True},
    {"id": "xf_fadeblack", "name": "Blackout Pulse", "kind": "xfade", "xfade": "fadeblack", "energy": "mid", "duration": 0.14, "builtin": True, "enabled": True},
    {"id": "xf_dissolve", "name": "Soft Cinema Blend", "kind": "xfade", "xfade": "dissolve", "energy": "low", "duration": 0.20, "builtin": True, "enabled": True},
    {"id": "xf_horzopen", "name": "Cinema Curtain Open", "kind": "xfade", "xfade": "horzopen", "energy": "low", "duration": 0.18, "builtin": True, "enabled": True},
    {"id": "xf_radial", "name": "Radial Vortex Spin", "kind": "xfade", "xfade": "radial", "energy": "drop", "duration": 0.14, "builtin": True, "enabled": True},
    {"id": "xf_circleopen", "name": "Portal Iris Open", "kind": "xfade", "xfade": "circleopen", "energy": "high", "duration": 0.14, "builtin": True, "enabled": True},
    {"id": "xf_pixelize", "name": "Glitch Pixelize Warp", "kind": "xfade", "xfade": "pixelize", "energy": "drop", "duration": 0.13, "builtin": True, "enabled": True},

    # ---- camera shifts (parametric motion curves) ----
    {
        "id": "sh_keyframe_zoom_through", "name": "Keyframe Zoom-Through (Eye / Mask / Hole)", "kind": "camera_shift", "energy": "drop",
        "zoom_start": 1.68, "zoom_end": 1.02, "pan_x": 0.0, "pan_y": -0.04, "shake_px": 7.0,
        "flash": 0.24, "chromatic": 8, "blur_px": 18, "duration": 0.22, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_whip_match_zoom", "name": "Whip-Pan Match-Zoom", "kind": "camera_shift", "energy": "high",
        "zoom_start": 1.48, "zoom_end": 1.04, "pan_x": -0.10, "pan_y": 0.0, "shake_px": 6.0,
        "flash": 0.16, "chromatic": 8, "blur_px": 18, "duration": 0.18, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_portal_vortex_zoom", "name": "Portal Vortex Snap-Out", "kind": "camera_shift", "energy": "drop",
        "zoom_start": 1.72, "zoom_end": 1.00, "pan_x": 0.02, "pan_y": -0.03, "shake_px": 9.0,
        "flash": 0.30, "chromatic": 12, "blur_px": 16, "duration": 0.20, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_glitch_strobe_zoom", "name": "Glitch Strobe Keyframe Slam", "kind": "camera_shift", "energy": "drop",
        "zoom_start": 1.56, "zoom_end": 1.02, "pan_x": 0.0, "pan_y": 0.04, "shake_px": 13.0,
        "flash": 0.38, "chromatic": 15, "blur_px": 14, "duration": 0.17, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_punch_slam", "name": "Punch Zoom + Impact Shake", "kind": "camera_shift", "energy": "drop",
        "zoom_start": 1.20, "zoom_end": 1.00, "pan_x": 0.0, "pan_y": 0.0, "shake_px": 11.0,
        "flash": 0.34, "chromatic": 10, "blur_px": 14, "duration": 0.18, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_chromatic_snap", "name": "Chromatic Drop Snap", "kind": "camera_shift", "energy": "drop",
        "zoom_start": 1.16, "zoom_end": 1.00, "pan_x": 0.0, "pan_y": -0.05, "shake_px": 9.0,
        "flash": 0.24, "chromatic": 14, "blur_px": 10, "duration": 0.17, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_whip_left", "name": "Whip Pan Left", "kind": "camera_shift", "energy": "high",
        "zoom_start": 1.12, "zoom_end": 1.06, "pan_x": -0.08, "pan_y": 0.0, "shake_px": 5.0,
        "flash": 0.12, "chromatic": 6, "blur_px": 16, "duration": 0.16, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_whip_right", "name": "Whip Pan Right", "kind": "camera_shift", "energy": "high",
        "zoom_start": 1.12, "zoom_end": 1.06, "pan_x": 0.08, "pan_y": 0.0, "shake_px": 5.0,
        "flash": 0.12, "chromatic": 6, "blur_px": 16, "duration": 0.16, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_vert_drop", "name": "Vertical Slam Shift", "kind": "camera_shift", "energy": "high",
        "zoom_start": 1.15, "zoom_end": 1.02, "pan_x": 0.0, "pan_y": 0.07, "shake_px": 7.0,
        "flash": 0.18, "chromatic": 5, "blur_px": 14, "duration": 0.17, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_drift_push", "name": "Smooth Kinetic Push-In", "kind": "camera_shift", "energy": "mid",
        "zoom_start": 1.08, "zoom_end": 1.00, "pan_x": 0.03, "pan_y": 0.0, "shake_px": 2.0,
        "flash": 0.08, "chromatic": 0, "blur_px": 6, "duration": 0.24, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_pull_back", "name": "Slick Pull-Out Drift", "kind": "camera_shift", "energy": "mid",
        "zoom_start": 1.00, "zoom_end": 1.09, "pan_x": -0.03, "pan_y": 0.02, "shake_px": 0.0,
        "flash": 0.06, "chromatic": 0, "blur_px": 0, "duration": 0.26, "builtin": True, "enabled": True,
    },
    {
        "id": "sh_calm_breathe", "name": "Subtle Cinema Breathe", "kind": "camera_shift", "energy": "low",
        "zoom_start": 1.04, "zoom_end": 1.00, "pan_x": 0.0, "pan_y": 0.0, "shake_px": 0.0,
        "flash": 0.0, "chromatic": 0, "blur_px": 0, "duration": 0.35, "builtin": True, "enabled": True,
    },
]

# Starter procedural VFX transition overlay mattes (generated/cached on disk via FFmpeg on demand)
STARTER_OVERLAY_PACK: list[dict] = [
    {
        "id": "ov_light_leak_gold",
        "name": "Gold Light Leak Sweep",
        "energy": "high",
        "blend_mode": "screen",
        "opacity": 0.55,
        "duration": 0.36,
        "lavfi": "gradients=s=360x640:d=0.36:speed=0.14:x0=0:y0=0:x1=360:y1=640:nb_colors=4:seed=11:c0=0x000000:c1=0xffb74d:c2=0xffe082:c3=0x000000",
        "vf": "fade=t=in:st=0:d=0.08,fade=t=out:st=0.18:d=0.18,format=yuv420p",
    },
    {
        "id": "ov_white_flash_sweep",
        "name": "Milky Exposure Strobe",
        "energy": "drop",
        "blend_mode": "screen",
        "opacity": 0.68,
        "duration": 0.30,
        "lavfi": "gradients=s=360x640:d=0.30:speed=0.22:x0=180:y0=0:x1=180:y1=640:nb_colors=3:seed=22:c0=0xffffff:c1=0xdbeafe:c2=0x000000",
        "vf": "fade=t=out:st=0.05:d=0.25,format=yuv420p",
    },
    {
        "id": "ov_neon_prism_wipe",
        "name": "Neon Lime-Cyan Prism Sweep",
        "energy": "high",
        "blend_mode": "screen",
        "opacity": 0.48,
        "duration": 0.34,
        "lavfi": "gradients=s=360x640:d=0.34:speed=0.18:x0=0:y0=640:x1=360:y1=0:nb_colors=4:seed=33:c0=0x000000:c1=0xb6e86b:c2=0x38bdf8:c3=0x000000",
        "vf": "fade=t=in:st=0:d=0.06,fade=t=out:st=0.16:d=0.18,format=yuv420p",
    },
    {
        "id": "ov_glitch_scan_burst",
        "name": "Chromatic Glitch Burst",
        "energy": "drop",
        "blend_mode": "screen",
        "opacity": 0.44,
        "duration": 0.28,
        "lavfi": "gradients=s=360x640:d=0.28:speed=0.30:x0=0:y0=320:x1=360:y1=320:nb_colors=4:seed=44:c0=0x000000:c1=0xf43f5e:c2=0x22d3ee:c3=0x000000",
        "vf": "noise=alls=45:allf=t+u,rgbashift=rh=-14:bh=14,fade=t=out:st=0.06:d=0.22,format=yuv420p",
    },
    {
        "id": "ov_soft_bloom_glow",
        "name": "Soft Cinema Glow Pulse",
        "energy": "mid",
        "blend_mode": "screen",
        "opacity": 0.36,
        "duration": 0.40,
        "lavfi": "gradients=s=360x640:d=0.40:speed=0.08:x0=180:y0=160:x1=180:y1=640:nb_colors=3:seed=55:c0=0x000000:c1=0x93c5fd:c2=0x000000",
        "vf": "fade=t=in:st=0:d=0.12,fade=t=out:st=0.20:d=0.20,format=yuv420p",
    },
]


def _lib_root(data_dir: Path) -> Path:
    d = Path(data_dir) / "transition-library"
    d.mkdir(parents=True, exist_ok=True)
    (d / "assets").mkdir(parents=True, exist_ok=True)
    return d


def _lib_file(data_dir: Path) -> Path:
    return _lib_root(data_dir) / "library.json"


def load_transition_library(data_dir: Path) -> dict:
    """Return merged built-in + custom/downloaded transitions & camera shifts."""
    with _LOCK:
        fp = _lib_file(data_dir)
        saved: dict = {"disabled_builtins": [], "custom": []}
        if fp.is_file():
            try:
                raw = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    saved["disabled_builtins"] = list(raw.get("disabled_builtins") or [])
                    saved["custom"] = [c for c in (raw.get("custom") or []) if isinstance(c, dict)]
            except Exception:
                pass

        disabled_set = set(saved["disabled_builtins"])
        items: list[dict] = []
        for b in BUILTIN_TRANSITIONS:
            row = dict(b)
            row["enabled"] = row["id"] not in disabled_set
            items.append(row)

        valid_custom: list[dict] = []
        for c in saved["custom"]:
            row = dict(c)
            if row.get("kind") == "overlay_pack":
                ap = Path(str(row.get("file_path") or ""))
                if not ap.is_file():
                    continue
            row.setdefault("enabled", True)
            row["builtin"] = False
            valid_custom.append(row)
            items.append(row)

        counts = {
            "total": len(items),
            "enabled": sum(1 for x in items if x.get("enabled")),
            "xfade": sum(1 for x in items if x.get("kind") == "xfade" and x.get("enabled")),
            "camera_shift": sum(1 for x in items if x.get("kind") == "camera_shift" and x.get("enabled")),
            "overlay_pack": sum(1 for x in items if x.get("kind") == "overlay_pack" and x.get("enabled")),
            "custom": len(valid_custom),
        }
        return {"items": items, "counts": counts}


def _save_state(data_dir: Path, disabled_builtins: list[str], custom: list[dict]) -> None:
    fp = _lib_file(data_dir)
    fp.write_text(
        json.dumps({"disabled_builtins": sorted(set(disabled_builtins)), "custom": custom}, indent=2),
        encoding="utf-8",
    )


def _read_raw_state(data_dir: Path) -> tuple[list[str], list[dict]]:
    fp = _lib_file(data_dir)
    if not fp.is_file():
        return [], []
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        return list(raw.get("disabled_builtins") or []), [c for c in (raw.get("custom") or []) if isinstance(c, dict)]
    except Exception:
        return [], []


def ensure_starter_overlay_pack(data_dir: Path) -> list[dict]:
    """Generate/cache lightweight procedural VFX transition mattes (light leaks, flash, prism, glitch)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("FFmpeg is missing; cannot build VFX transition pack.")
    assets_dir = _lib_root(data_dir) / "assets"
    created: list[dict] = []
    with _LOCK:
        disabled, custom = _read_raw_state(data_dir)
        by_id = {c.get("id"): c for c in custom}
        for spec in STARTER_OVERLAY_PACK:
            out_mp4 = assets_dir / f"{spec['id']}.mp4"
            if not out_mp4.is_file() or out_mp4.stat().st_size < 1024:
                cmd = [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-f", "lavfi", "-i", spec["lavfi"],
                    "-vf", spec["vf"],
                    "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                    "-an", "-movflags", "+faststart", str(out_mp4),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
                if proc.returncode != 0 or not out_mp4.is_file():
                    continue
            entry = {
                "id": spec["id"],
                "name": spec["name"],
                "kind": "overlay_pack",
                "energy": spec["energy"],
                "blend_mode": spec["blend_mode"],
                "opacity": spec["opacity"],
                "duration": spec["duration"],
                "file_path": str(out_mp4),
                "source": "starter_vfx_pack",
                "builtin": False,
                "enabled": True,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            by_id[entry["id"]] = entry
            created.append(entry)
        _save_state(data_dir, disabled, list(by_id.values()))
    return created


def record_camera_shift(data_dir: Path, payload: dict) -> dict:
    """Save a user-recorded custom camera shift curve into the persistent Transition Library."""
    name = " ".join(str(payload.get("name") or "").split()).strip()[:48] or "Custom Camera Shift"
    energy = str(payload.get("energy") or "high").strip().lower()
    if energy not in VALID_ENERGIES:
        energy = "high"

    def _f(key: str, default: float, lo: float, hi: float, alias: str | None = None) -> float:
        raw = payload.get(key)
        if raw is None and alias:
            raw = payload.get(alias)
        try:
            v = float(raw if raw is not None else default)
        except (TypeError, ValueError):
            v = default
        return round(max(lo, min(hi, v)), 3)

    entry = {
        "id": "rec_" + uuid.uuid4().hex[:10],
        "name": name,
        "kind": "camera_shift",
        "energy": energy,
        "zoom_start": _f("zoom_start", 1.16, 1.0, 1.32),
        "zoom_end": _f("zoom_end", 1.00, 1.0, 1.32),
        "pan_x": _f("pan_x", 0.0, -0.14, 0.14),
        "pan_y": _f("pan_y", 0.0, -0.14, 0.14),
        "shake_px": _f("shake_px", 8.0, 0.0, 18.0, alias="shake_amp"),
        "flash": _f("flash", 0.18, 0.0, 0.55, alias="flash_peak"),
        "chromatic": int(round(_f("chromatic", 6.0, 0.0, 18.0))),
        "blur_px": int(round(_f("blur_px", 10.0, 0.0, 24.0))),
        "duration": _f("duration", 0.18, 0.08, 0.60),
        "source": "recorded",
        "builtin": False,
        "enabled": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with _LOCK:
        disabled, custom = _read_raw_state(data_dir)
        custom.append(entry)
        _save_state(data_dir, disabled, custom[-80:])
    return entry


def _normalize_overlay_clip(src_path: Path, dest_path: Path) -> float:
    """Normalize an uploaded/downloaded transition clip to lightweight 360x640 30fps MP4 (<=1.5s)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("FFmpeg is missing.")
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-threads", "1", "-i", str(src_path), "-t", "1.50",
        "-vf", "scale=360:640:force_original_aspect_ratio=increase,crop=360:640,fps=30,format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-an",
        "-movflags", "+faststart", str(dest_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0 or not dest_path.is_file() or dest_path.stat().st_size < 1024:
        raise ValueError("Could not process transition clip. Upload a valid MP4/MOV/WebM video.")
    # Probe duration
    ffprobe = shutil.which("ffprobe")
    dur = 0.40
    if ffprobe:
        pr = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(dest_path)],
            capture_output=True, text=True, timeout=15,
        )
        try:
            dur = max(0.15, min(1.50, float((pr.stdout or "").strip() or 0.40)))
        except ValueError:
            dur = 0.40
    return round(dur, 3)


def import_transition_from_url(data_dir: Path, url: str, name: str = "", energy: str = "high", blend_mode: str = "screen", opacity: float = 0.55) -> dict:
    """Download a public HTTPS transition overlay MP4/MOV/WebM clip into the Transition Library."""
    u = str(url or "").strip()
    p = urlsplit(u)
    if p.scheme != "https" or not p.hostname:
        raise ValueError("Enter a direct HTTPS video URL (.mp4/.mov/.webm) for the transition pack.")
    host = (p.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "0.0.0.0") or host.endswith((".local", ".internal")):
        raise ValueError("Private/local URLs are not allowed.")

    energy_c = str(energy or "high").strip().lower()
    if energy_c not in VALID_ENERGIES:
        energy_c = "high"
    blend_c = str(blend_mode or "screen").strip().lower()
    if blend_c not in VALID_BLEND_MODES:
        blend_c = "screen"
    op_c = round(max(0.15, min(1.0, float(opacity or 0.55))), 2)

    tid = "dl_" + uuid.uuid4().hex[:10]
    assets_dir = _lib_root(data_dir) / "assets"
    raw_tmp = assets_dir / f"{tid}_raw.mp4"
    final_mp4 = assets_dir / f"{tid}.mp4"
    try:
        with requests.get(u, headers={"User-Agent": "CutVelo/1.0"}, stream=True, timeout=(10, 45), allow_redirects=True) as r:
            r.raise_for_status()
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                raise ValueError("URL returned a webpage instead of a direct video file.")
            total = 0
            with raw_tmp.open("wb") as fp:
                for chunk in r.iter_content(131072):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > 35 * 1024 * 1024:
                        raise ValueError("Transition clip exceeds 35 MB limit.")
                    fp.write(chunk)
        dur = _normalize_overlay_clip(raw_tmp, final_mp4)
    finally:
        raw_tmp.unlink(missing_ok=True)

    clean_name = " ".join(str(name or "").split()).strip()[:48] or Path(p.path).stem[:40] or "Downloaded Transition"
    entry = {
        "id": tid,
        "name": clean_name,
        "kind": "overlay_pack",
        "energy": energy_c,
        "blend_mode": blend_c,
        "opacity": op_c,
        "duration": dur,
        "file_path": str(final_mp4),
        "source": "downloaded",
        "source_url": u[:300],
        "builtin": False,
        "enabled": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with _LOCK:
        disabled, custom = _read_raw_state(data_dir)
        custom.append(entry)
        _save_state(data_dir, disabled, custom[-80:])
    return entry


def save_uploaded_transition(data_dir: Path, file_storage, name: str = "", energy: str = "high", blend_mode: str = "screen", opacity: float = 0.55) -> dict:
    """Save an uploaded/recorded transition video file into the Transition Library."""
    tid = "up_" + uuid.uuid4().hex[:10]
    assets_dir = _lib_root(data_dir) / "assets"
    raw_tmp = assets_dir / f"{tid}_raw.mp4"
    final_mp4 = assets_dir / f"{tid}.mp4"
    try:
        file_storage.save(str(raw_tmp))
        if raw_tmp.stat().st_size > 35 * 1024 * 1024:
            raise ValueError("Transition clip exceeds 35 MB limit.")
        dur = _normalize_overlay_clip(raw_tmp, final_mp4)
    finally:
        raw_tmp.unlink(missing_ok=True)

    energy_c = str(energy or "high").strip().lower()
    if energy_c not in VALID_ENERGIES:
        energy_c = "high"
    blend_c = str(blend_mode or "screen").strip().lower()
    if blend_c not in VALID_BLEND_MODES:
        blend_c = "screen"
    clean_name = " ".join(str(name or "").split()).strip()[:48] or Path(str(getattr(file_storage, "filename", "") or "Recorded Shift")).stem[:40]
    entry = {
        "id": tid,
        "name": clean_name,
        "kind": "overlay_pack",
        "energy": energy_c,
        "blend_mode": blend_c,
        "opacity": round(max(0.15, min(1.0, float(opacity or 0.55))), 2),
        "duration": dur,
        "file_path": str(final_mp4),
        "source": "uploaded",
        "builtin": False,
        "enabled": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with _LOCK:
        disabled, custom = _read_raw_state(data_dir)
        custom.append(entry)
        _save_state(data_dir, disabled, custom[-80:])
    return entry


def toggle_transition_item(data_dir: Path, item_id: str, enabled: bool | None = None) -> dict:
    builtin_ids = {b["id"] for b in BUILTIN_TRANSITIONS}
    with _LOCK:
        disabled, custom = _read_raw_state(data_dir)
        if item_id in builtin_ids:
            is_en = item_id not in disabled
            next_en = (not is_en) if enabled is None else bool(enabled)
            if next_en and item_id in disabled:
                disabled.remove(item_id)
            elif not next_en and item_id not in disabled:
                disabled.append(item_id)
            _save_state(data_dir, disabled, custom)
            return {"id": item_id, "enabled": next_en}
        for c in custom:
            if c.get("id") == item_id:
                c["enabled"] = (not c.get("enabled", True)) if enabled is None else bool(enabled)
                _save_state(data_dir, disabled, custom)
                return c
    raise ValueError("Transition item not found.")


def delete_transition_item(data_dir: Path, item_id: str) -> None:
    with _LOCK:
        disabled, custom = _read_raw_state(data_dir)
        kept = []
        removed = None
        for c in custom:
            if c.get("id") == item_id:
                removed = c
            else:
                kept.append(c)
        if removed is None:
            raise ValueError("Only custom/downloaded transitions can be deleted (toggle built-ins off instead).")
        fp = Path(str(removed.get("file_path") or ""))
        if fp.is_file():
            fp.unlink(missing_ok=True)
        _save_state(data_dir, disabled, kept)


# ==============================================================================
# AUDIO ENERGY & CLIP VISUAL PROFILERS
# ==============================================================================

def analyze_audio_cut_energies(
    audio_path: Path | None,
    seek_sec: float,
    cut_offsets: list[float],
    total_dur: float,
) -> list[str]:
    """Measure real background audio RMS + sub-bass surge at each cut timestamp to classify:
    'drop' | 'high' | 'mid' | 'low'."""
    n = len(cut_offsets)
    if n == 0:
        return []
    if audio_path is None or not Path(audio_path).is_file():
        return ["drop" if i == 0 else ("high" if i % 2 == 1 else "mid") for i in range(n)]

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return ["drop" if i == 0 else "high" for i in range(n)]

    sr = 4000
    dur = max(1.0, min(90.0, float(total_dur) + 1.0))
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "1",
        "-ss", f"{max(0.0, float(seek_sec)):.3f}", "-t", f"{dur:.3f}", "-i", str(audio_path),
        "-vn", "-ac", "1", "-ar", str(sr),
        "-af", "lowpass=f=240",
        "-f", "f32le", "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=25)
        if proc.returncode != 0 or len(proc.stdout) < sr * 4:
            return ["drop" if i == 0 else ("high" if i % 2 == 1 else "mid") for i in range(n)]
        samples = np.frombuffer(proc.stdout, dtype=np.float32)
    except Exception:
        return ["drop" if i == 0 else ("high" if i % 2 == 1 else "mid") for i in range(n)]

    hop = sr // 20  # 50 ms frames
    n_frames = len(samples) // hop
    if n_frames < 4:
        return ["drop" if i == 0 else "high" for i in range(n)]
    env = np.sqrt(np.mean(samples[: n_frames * hop].reshape((n_frames, hop)) ** 2, axis=1) + 1e-10)
    p30 = float(np.percentile(env, 30))
    p65 = float(np.percentile(env, 65))
    p86 = float(np.percentile(env, 86))

    tiers: list[str] = []
    for idx, t in enumerate(cut_offsets):
        if idx == 0:
            tiers.append("drop")
            continue
        fi = int(round(max(0.0, float(t)) * 20))
        lo = max(0, fi - 2)
        hi = min(n_frames, fi + 4)
        local_peak = float(np.max(env[lo:hi])) if hi > lo else p65
        prev_lo = max(0, fi - 10)
        prev_avg = float(np.mean(env[prev_lo:max(prev_lo + 1, fi - 1)])) if fi > 1 else local_peak
        surge = local_peak / max(1e-6, prev_avg)
        if local_peak >= p86 or (local_peak >= p65 and surge >= 1.45):
            tiers.append("drop")
        elif local_peak >= p65:
            tiers.append("high")
        elif local_peak >= p30:
            tiers.append("mid")
        else:
            tiers.append("low")
    return tiers


def profile_clip_visuals(shot_specs: list[tuple[dict, float, float]]) -> dict:
    """Inspect brightness/contrast/saturation across selected clips to auto-calibrate the High-Contrast grade."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shot_specs:
        return {"mean_luma": 0.45, "contrast": 0.22, "saturation": 0.35, "tone": "balanced"}
    lumas, stds, sats = [], [], []
    step = max(1, len(shot_specs) // 5)
    for src_obj, s0, _ in shot_specs[::step][:5]:
        vpath = src_obj.get("path")
        if not vpath or not Path(vpath).is_file():
            continue
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "1",
            "-ss", f"{max(0.0, float(s0)):.2f}", "-i", str(vpath),
            "-frames:v", "1", "-vf", "scale=96:54", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        try:
            pr = subprocess.run(cmd, capture_output=True, timeout=10)
            if pr.returncode == 0 and len(pr.stdout) >= 96 * 54 * 3:
                arr = np.frombuffer(pr.stdout[: 96 * 54 * 3], dtype=np.uint8).reshape((54, 96, 3)).astype(np.float32) / 255.0
                y = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                lumas.append(float(y.mean()))
                stds.append(float(y.std()))
                cmax = np.max(arr, axis=2)
                cmin = np.min(arr, axis=2)
                sats.append(float(np.mean(cmax - cmin)))
        except Exception:
            continue
    if not lumas:
        return {"mean_luma": 0.45, "contrast": 0.22, "saturation": 0.35, "tone": "balanced"}
    ml = float(np.mean(lumas))
    ms = float(np.mean(stds))
    msat = float(np.mean(sats))
    tone = "dark" if ml < 0.30 else ("bright" if ml > 0.62 else "balanced")
    return {
        "mean_luma": round(ml, 3),
        "contrast": round(ms, 3),
        "saturation": round(msat, 3),
        "tone": tone,
    }


def build_adaptive_grade_filter(visual_profile: dict) -> tuple[str, float]:
    """Return (grade_filter, bloom_opacity) auto-calibrated to the clips' actual brightness & contrast."""
    tone = visual_profile.get("tone", "balanced")
    sat_in = float(visual_profile.get("saturation", 0.35))
    sat_boost = 1.24 if sat_in < 0.25 else (1.10 if sat_in > 0.45 else 1.18)
    if tone == "dark":
        # Lift dark anime/night footage cleanly before applying crisp high-contrast S-curve
        curve = "cas=0.56,curves=master='0/0 0.15/0.11 0.50/0.54 0.80/0.92 1/1'"
        eq = f"eq=contrast=1.18:saturation={sat_boost:.2f}:brightness=0.025:gamma=1.08"
        return f"{curve},{eq},unsharp=5:5:0.75:5:5:0.0", 0.34
    if tone == "bright":
        # Protect highlights on bright daylight/studio footage while deepening shadows for punch
        curve = "cas=0.54,curves=master='0/0 0.18/0.08 0.52/0.50 0.86/0.93 1/1'"
        eq = f"eq=contrast=1.22:saturation={sat_boost:.2f}:brightness=-0.015:gamma=0.98"
        return f"{curve},{eq},unsharp=5:5:0.70:5:5:0.0", 0.24
    curve = "cas=0.58,curves=master='0/0 0.15/0.07 0.50/0.51 0.82/0.92 1/1'"
    eq = f"eq=contrast=1.22:saturation={sat_boost:.2f}:brightness=0.008:gamma=1.02"
    return f"{curve},{eq},unsharp=5:5:0.78:5:5:0.0", 0.30


def compile_camera_shift_filter(shift: dict, fw: int, fh: int, shot_dur: float) -> tuple[str, list[str]]:
    """Compile a built-in or user-recorded camera shift into FFmpeg (frame_op, micro_fx_filters)."""
    z0 = max(1.0, min(1.32, float(shift.get("zoom_start", 1.12))))
    z1 = max(1.0, min(1.32, float(shift.get("zoom_end", 1.00))))
    pan_x = max(-0.14, min(0.14, float(shift.get("pan_x", 0.0))))
    pan_y = max(-0.14, min(0.14, float(shift.get("pan_y", 0.0))))
    shake = max(0.0, min(18.0, float(shift.get("shake_px", 0.0))))
    dur = max(0.08, min(max(0.10, shot_dur * 0.9), float(shift.get("duration", 0.18))))
    flash = max(0.0, min(0.55, float(shift.get("flash", 0.0))))
    chroma = int(max(0, min(18, int(shift.get("chromatic", 0) or 0))))
    blur = int(max(0, min(24, int(shift.get("blur_px", 0) or 0))))

    min_headroom = max(1.0, 1.0 + abs(pan_x) * 2.1, 1.0 + abs(pan_y) * 2.1, 1.0 + (shake * 2.2 / max(1, fw)))
    z0_eff = max(z0, min_headroom)
    z1_eff = max(z1, min_headroom)
    max_z = max(z0_eff, z1_eff)
    if max_z > 1.01 or shake > 0.5:
        # Cover-scale to headroom resolution once so zooming never upscales a downscaled frame,
        # then animate zoom smoothly per-frame via scale(eval=frame) + per-frame pan/shake crop!
        zw = (int(round(fw * max_z)) // 2) * 2
        zh = (int(round(fh * max_z)) // 2) * 2
        dz = z1_eff - z0_eff
        scale_expr = f"({z0_eff:.3f}+({dz:.3f})*min(t/{dur:.3f},1))"
        sw_expr = f"max({fw},trunc({fw}*{scale_expr}/2)*2)"
        sh_expr = f"max({fh},trunc({fh}*{scale_expr}/2)*2)"
        px_expr = f"({pan_x:.3f})*(1-min(t/{dur:.3f},1))*iw"
        py_expr = f"({pan_y:.3f})*(1-min(t/{dur:.3f},1))*ih"
        sh_x = f"+if(lt(t,{dur:.3f}),{shake:.1f}*sin(56*t)*exp(-14*t),0)" if shake > 0.5 else ""
        sh_y = f"+if(lt(t,{dur:.3f}),{shake * 0.8:.1f}*cos(50*t)*exp(-14*t),0)" if shake > 0.5 else ""
        frame_op = (
            f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,crop={zw}:{zh},"
            f"scale=w='{sw_expr}':h='{sh_expr}':eval=frame:flags=bilinear,"
            f"crop={fw}:{fh}:"
            f"x='clip((iw-{fw})/2+{px_expr}{sh_x},0,iw-{fw})':"
            f"y='clip((ih-{fh})/2+{py_expr}{sh_y},0,ih-{fh})',setsar=1"
        )
    else:
        frame_op = f"scale={fw}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,crop={fw}:{fh},setsar=1"

    fx: list[str] = []
    if flash >= 0.05:
        f_d = round(min(0.22, dur), 3)
        fx.append(f"eq=brightness='{flash:.2f}*exp(-11*t)':gamma='1+{flash * 0.65:.2f}*exp(-11*t)':eval=frame:enable='lt(t,{f_d:.3f})'")
    if chroma >= 2:
        c_d = round(min(0.14, dur), 3)
        fx.append(f"rgbashift=rh=-{chroma}:bh={chroma}:enable='lt(t,{c_d:.3f})'")
    if blur >= 3:
        b_d = round(min(0.11, dur * 0.65), 3)
        if abs(pan_y) > abs(pan_x):
            fx.append(f"avgblur=sizeX=1:sizeY={blur}:enable='lt(t,{b_d:.3f})'")
        else:
            fx.append(f"avgblur=sizeX={blur}:sizeY=1:enable='lt(t,{b_d:.3f})'")
    return frame_op, fx


def plan_adaptive_sequence(
    data_dir: Path,
    cut_energies: list[str],
    num_shots: int,
    rng: random.Random | None = None,
) -> dict:
    """Randomly assemble audio-energy-accustomed transitions, camera shifts, and downloaded/recorded overlays."""
    r = rng or random.SystemRandom()
    lib = load_transition_library(data_dir)
    active = [it for it in lib["items"] if it.get("enabled")]

    xfades = [it for it in active if it.get("kind") == "xfade"]
    shifts = [it for it in active if it.get("kind") == "camera_shift"]
    overlays = [it for it in active if it.get("kind") == "overlay_pack" and Path(str(it.get("file_path") or "")).is_file()]

    fallback_xf = [b for b in BUILTIN_TRANSITIONS if b["kind"] == "xfade"]
    fallback_sh = [b for b in BUILTIN_TRANSITIONS if b["kind"] == "camera_shift"]
    if not xfades:
        xfades = fallback_xf
    if not shifts:
        shifts = fallback_sh

    def _pick_for_energy(pool: list[dict], energy: str, prev_id: str) -> dict:
        # Match exact energy first, then adjacent energy, preferring user-custom/recorded items with 2x weight
        adj = {
            "drop": ("drop", "high"),
            "high": ("high", "drop", "mid"),
            "mid": ("mid", "high", "low"),
            "low": ("low", "mid"),
        }.get(energy, ("mid", "high"))
        cands = []
        for tier in adj:
            cands = [p for p in pool if p.get("energy") == tier and p.get("id") != prev_id]
            if cands:
                break
        if not cands:
            cands = [p for p in pool if p.get("id") != prev_id] or pool
        weighted = []
        for c in cands:
            weighted.append(c)
            if not c.get("builtin", True):
                weighted.append(c)  # Boost user-recorded / downloaded items so they visibly show up!
        return r.choice(weighted)

    chosen_xfades: list[str] = []
    chosen_xf_ids: list[str] = []
    chosen_overlays: list[dict | None] = []
    prev_xf = ""
    prev_ov = ""
    for i, eng in enumerate(cut_energies):
        xf_item = _pick_for_energy(xfades, eng, prev_xf)
        prev_xf = xf_item["id"]
        chosen_xfades.append(str(xf_item.get("xfade") or "zoomin"))
        chosen_xf_ids.append(xf_item["id"])

        # Place downloaded/recorded VFX overlay clips selectively on drop & high-energy cuts (never spam every cut)
        ov_pick = None
        if overlays and (eng == "drop" or (eng == "high" and r.random() < 0.45) or (eng == "mid" and r.random() < 0.18)):
            ov_pick = _pick_for_energy(overlays, eng, prev_ov)
            prev_ov = ov_pick["id"]
        chosen_overlays.append(ov_pick)

    chosen_shifts: list[dict] = []
    prev_sh = ""
    for i in range(num_shots):
        eng = cut_energies[i] if i < len(cut_energies) else "mid"
        sh_item = _pick_for_energy(shifts, eng, prev_sh)
        prev_sh = sh_item["id"]
        chosen_shifts.append(sh_item)

    tier_counts = {e: cut_energies.count(e) for e in VALID_ENERGIES}
    custom_sh_used = sum(1 for s in chosen_shifts if not s.get("builtin", True))
    ov_used = sum(1 for o in chosen_overlays if o is not None)
    summary = (
        f"Adaptive Audio-Sync: {tier_counts['drop']} drop · {tier_counts['high']} high · "
        f"{tier_counts['mid']} mid · {tier_counts['low']} calm cuts"
        + (f" · {ov_used} VFX overlay(s)" if ov_used else "")
        + (f" · {custom_sh_used} recorded shift(s)" if custom_sh_used else "")
    )
    return {
        "transitions": chosen_xfades,
        "transition_ids": chosen_xf_ids,
        "shifts": chosen_shifts,
        "overlays": chosen_overlays,
        "energies": cut_energies,
        "summary": summary,
    }


def install_transitions(app, store, data_dir):
    """Register REST endpoints for the downloadable & recordable Transition & Camera-Shift Library."""
    root_dir = Path(data_dir)

    @app.get("/api/transitions")
    def list_transitions():
        return jsonify(ok=True, **load_transition_library(root_dir))

    @app.post("/api/transitions/download-pack")
    def download_starter_pack():
        created = ensure_starter_overlay_pack(root_dir)
        lib = load_transition_library(root_dir)
        return jsonify(ok=True, added=len(created), **lib)

    @app.post("/api/transitions/import-url")
    def import_transition_url():
        body = request.get_json(silent=True) or {}
        entry = import_transition_from_url(
            root_dir,
            url=body.get("url", ""),
            name=body.get("name", ""),
            energy=body.get("energy", "high"),
            blend_mode=body.get("blend_mode", "screen"),
            opacity=body.get("opacity", 0.55),
        )
        return jsonify(ok=True, item=entry, **load_transition_library(root_dir)), 201

    @app.post("/api/transitions/upload")
    def upload_transition():
        f = request.files.get("file") or request.files.get("video")
        if not f:
            raise ValueError("Choose a transition video clip (.mp4/.mov/.webm) to upload.")
        entry = save_uploaded_transition(
            root_dir,
            f,
            name=request.form.get("name", ""),
            energy=request.form.get("energy", "high"),
            blend_mode=request.form.get("blend_mode", "screen"),
            opacity=float(request.form.get("opacity") or 0.55),
        )
        return jsonify(ok=True, item=entry, **load_transition_library(root_dir)), 201

    @app.post("/api/transitions/record")
    def record_shift_route():
        body = request.get_json(silent=True) or {}
        entry = record_camera_shift(root_dir, body)
        return jsonify(ok=True, item=entry, **load_transition_library(root_dir)), 201

    @app.post("/api/transitions/<item_id>/toggle")
    def toggle_transition_route(item_id):
        body = request.get_json(silent=True) or {}
        en = body.get("enabled") if "enabled" in body else None
        item = toggle_transition_item(root_dir, item_id, enabled=en)
        return jsonify(ok=True, item=item, **load_transition_library(root_dir))

    @app.delete("/api/transitions/<item_id>")
    def delete_transition_route(item_id):
        delete_transition_item(root_dir, item_id)
        return jsonify(ok=True, **load_transition_library(root_dir))
