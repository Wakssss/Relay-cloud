"""Lightweight local scene-cut-aware hybrid (tight 9:16 + wide-action punch-out) reframing using FFmpeg + NumPy."""

import os
import subprocess
import numpy as np


def _frame_profile(rgb, prev_gray=None):
    """Compute horizontal salience profile, subject center (0..100%), active spread (0..1), and gray frame."""
    h, w, _ = rgb.shape
    r = rgb[:, :, 0].astype(np.float32)
    g = rgb[:, :, 1].astype(np.float32)
    b = rgb[:, :, 2].astype(np.float32)
    gray = 0.299 * r + 0.587 * g + 0.114 * b

    # 1. Edge / detail energy
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edges = gx + gy

    # 2. YCbCr skin-tone prior weighted toward upper 75% where faces/speakers sit
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    skin = ((cb >= 77) & (cb <= 127) & (cr >= 133) & (cr <= 173)).astype(np.float32)
    y_weight = np.linspace(1.35, 0.40, h, dtype=np.float32)[:, None]
    skin_score = (skin * y_weight).mean(axis=0)

    # 3. Frame-to-frame motion energy
    if prev_gray is not None:
        motion_score = np.abs(gray - prev_gray).mean(axis=0) / 255.0
    else:
        motion_score = np.zeros(w, dtype=np.float32)

    edge_score = edges.mean(axis=0) / 255.0
    xs = np.linspace(0.0, 100.0, w, dtype=np.float32)
    center_bias = 0.05 * np.exp(-0.5 * ((xs - 50.0) / 28.0) ** 2)

    profile = skin_score * 2.6 + motion_score * 2.1 + edge_score * 0.85 + center_bias
    active = skin_score * 2.6 + motion_score * 2.1

    # Estimate horizontal spread of significant subject/action peaks (0..1 of frame width)
    act_peak = float(active.max()) if active.size else 0.0
    if act_peak > 0.04:
        strong = np.where(active >= act_peak * 0.42)[0]
        spread = float((strong[-1] - strong[0]) / max(1, w - 1)) if strong.size >= 2 else 0.0
    else:
        spread = 0.0

    total = float(profile.sum())
    if total <= 1e-6:
        return 50.0, spread, gray, profile

    win = max(5, w // 5)
    kernel = np.ones(win, dtype=np.float32) / win
    smooth = np.convolve(profile, kernel, mode="same")
    peak_idx = int(np.argmax(smooth))
    lo = max(0, peak_idx - win)
    hi = min(w, peak_idx + win + 1)
    local_sum = float(profile[lo:hi].sum())
    if local_sum > 1e-6:
        cx = float((xs[lo:hi] * profile[lo:hi]).sum() / local_sum)
    else:
        cx = float((xs * profile).sum() / total)
    return max(8.0, min(92.0, cx)), spread, gray, profile


def _frame_subject_x(rgb, prev_gray=None):
    """Backwards-compatible helper returning (cx_percent, gray)."""
    cx, _, gray, _ = _frame_profile(rgb, prev_gray)
    return cx, gray


def _color_hist(rgb):
    """Lightweight 4x4x4 RGB histogram normalized to unit length for fast cut detection."""
    q = (rgb >> 6).astype(np.int32)
    bins = q[:, :, 0] * 16 + q[:, :, 1] * 4 + q[:, :, 2]
    h = np.bincount(bins.ravel(), minlength=64).astype(np.float32)
    norm = float(np.linalg.norm(h))
    return h / norm if norm > 1e-6 else h


def analyze_crop(video_path, start, end, sample_interval=0.25):
    """Sample frames in [start, end], detect hard camera cuts, and return shot-snapped crop + wide-action tags."""
    duration = max(0.5, float(end) - float(start))
    w, h = 160, 90
    # Cap sample count <= 220 frames to keep Render 512MB RAM & CPU fast even on 60s clips
    fps = max(1.0, min(4.0, 1.0 / max(0.25, float(sample_interval))))
    if duration * fps > 220:
        fps = max(1.0, 220.0 / duration)

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{float(start):.3f}", "-i", str(video_path),
        "-t", f"{duration:.3f}",
        "-vf", f"fps={fps:.3f},scale={w}:{h}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        timeout=35,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    frame_bytes = w * h * 3
    raw = proc.stdout
    count = len(raw) // frame_bytes if proc.returncode == 0 else 0
    if count == 0:
        default_shot = {"t0": 0.0, "t1": round(duration, 3), "x": 50.0, "mode": "tight"}
        return {"crop_x": 50.0, "keyframes": [{"t": 0.0, "x": 50.0}], "shots": [default_shot]}

    samples = []
    prev_gray = None
    prev_hist = None
    for i in range(count):
        buf = raw[i * frame_bytes : (i + 1) * frame_bytes]
        rgb = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3))
        hist = _color_hist(rgb)
        cx, spread, gray, profile = _frame_profile(rgb, prev_gray)

        is_cut = False
        if prev_gray is not None and prev_hist is not None:
            mad = float(np.abs(gray - prev_gray).mean())
            sim = float(np.dot(hist, prev_hist))
            if sim < 0.80 or (sim < 0.90 and mad > 28.0) or mad > 44.0:
                is_cut = True

        t = min(duration, i / fps)
        samples.append({
            "t": t,
            "x": cx,
            "spread": spread,
            "profile": profile,
            "is_cut": is_cut,
        })
        prev_gray = gray
        prev_hist = hist

    # Group samples into discrete continuous camera shots (avoid splitting micro-flashes < 0.4s)
    groups = []
    cur = [samples[0]]
    for s in samples[1:]:
        if s["is_cut"] and (s["t"] - cur[0]["t"]) >= 0.40:
            groups.append(cur)
            cur = [s]
        else:
            cur.append(s)
    if cur:
        groups.append(cur)

    xs_grid = np.linspace(0.0, 100.0, w, dtype=np.float32)
    shots = []
    for idx, grp in enumerate(groups):
        t0 = 0.0 if idx == 0 else round(grp[0]["t"], 3)
        t1 = round(groups[idx + 1][0]["t"], 3) if idx + 1 < len(groups) else round(duration, 3)

        # Average salience profile across the shot for rock-steady framing inside each continuous camera angle
        avg_prof = np.mean([s["profile"] for s in grp], axis=0)
        win = max(5, w // 4)
        smooth = np.convolve(avg_prof, np.ones(win, dtype=np.float32) / win, mode="same")
        peak_idx = int(np.argmax(smooth))
        lo, hi = max(0, peak_idx - win), min(w, peak_idx + win + 1)
        local_sum = float(avg_prof[lo:hi].sum())
        if local_sum > 1e-6:
            shot_x = float((xs_grid[lo:hi] * avg_prof[lo:hi]).sum() / local_sum)
        else:
            shot_x = float(np.median([s["x"] for s in grp]))
        shot_x = round(max(12.0, min(88.0, shot_x)), 1)

        # Wide-action detection: when active subjects/motion span >= 54% of the 16:9 width across the shot,
        # tag as wide-action punch-out so swings/2-sided reveals/group reactions are never cropped off while
        # tight closeups stay full-bleed 9:16.
        med_spread = float(np.median([s["spread"] for s in grp]))
        p75_spread = float(np.percentile([s["spread"] for s in grp], 75))
        is_wide = (t1 - t0) >= 0.75 and (med_spread >= 0.54 or p75_spread >= 0.62)
        if is_wide:
            # Center wide window between leftmost & rightmost strong activity
            strong = np.where(avg_prof >= float(avg_prof.max()) * 0.45)[0]
            if strong.size >= 2:
                mid = float((xs_grid[strong[0]] + xs_grid[strong[-1]]) * 0.5)
                shot_x = round(max(25.0, min(75.0, mid)), 1)

        shots.append({
            "t0": t0,
            "t1": t1,
            "x": shot_x,
            "mode": "wide" if is_wide else "tight",
        })

    # Merge adjacent shots with the same mode and nearly identical X (< 4%)
    merged = [shots[0]]
    for sh in shots[1:]:
        if sh["mode"] == merged[-1]["mode"] and abs(sh["x"] - merged[-1]["x"]) < 4.0:
            merged[-1]["t1"] = sh["t1"]
        else:
            merged.append(sh)

    # Cap total shot expressions cleanly (<= 24) to keep FFmpeg filter expressions compact
    while len(merged) > 24:
        # Merge shortest adjacent pair
        best_i = min(range(len(merged) - 1), key=lambda k: (merged[k]["t1"] - merged[k]["t0"]) + (merged[k + 1]["t1"] - merged[k + 1]["t0"]))
        merged[best_i]["t1"] = merged[best_i + 1]["t1"]
        merged.pop(best_i + 1)

    keyframes = [{"t": sh["t0"], "x": sh["x"]} for sh in merged]
    median_x = round(float(np.median([sh["x"] for sh in merged])), 1)
    return {
        "crop_x": median_x,
        "keyframes": keyframes,
        "shots": merged,
    }


def _x_pct_to_frac(x_pct, window_ratio):
    """Map desired frame center X (0..100%) into FFmpeg (iw-ow)*frac in [0, 1]."""
    half = window_ratio * 50.0
    clamped = max(half, min(100.0 - half, float(x_pct)))
    denom = max(1e-6, 100.0 - 2.0 * half)
    return max(0.0, min(1.0, (clamped - half) / denom))


def _shot_step_expr(shots, window_ratio):
    """Frame-accurate cut-snapping piecewise step expression (zero slow pan lag across hard cuts)."""
    if len(shots) <= 1:
        x_val = shots[0]["x"] if shots else 50.0
        return f"{_x_pct_to_frac(x_val, window_ratio):.4f}"
    expr = f"{_x_pct_to_frac(shots[-1]['x'], window_ratio):.4f}"
    for sh in reversed(shots[:-1]):
        frac = _x_pct_to_frac(sh["x"], window_ratio)
        expr = f"if(lt(t,{float(sh['t1']):.3f}),{frac:.4f},{expr})"
    return expr


def dynamic_crop_filter(width, height, keyframes, default_crop_x=50, shots=None, allow_wide_overlay=True):
    """
    Build an FFmpeg scale+crop filtergraph.
    - When shot-cut metadata (`shots`) is supplied: snaps cleanly on camera cuts, and uses a sleek
      hybrid wide-action punch-out (74% width crisp window over fast dark-blurred bokeh fill) on
      wide multi-subject action shots so nothing important is ever cropped out.
    - Falls back cleanly to legacy keyframe panning when called without `shots`.
    """
    shot_list = [
        sh for sh in (shots or [])
        if isinstance(sh, dict) and "t0" in sh and "t1" in sh and "x" in sh
    ]
    if shot_list:
        tight_ratio = (width / float(max(1, height))) / (16.0 / 9.0)
        tight_expr = _shot_step_expr(shot_list, tight_ratio)
        wide_shots = [sh for sh in shot_list if sh.get("mode") == "wide"] if allow_wide_overlay else []

        if not wide_shots:
            if len(shot_list) <= 1:
                return f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height}:(iw-ow)*{tight_expr}:(ih-oh)/2,setsar=1"
            return f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height}:'(iw-ow)*({tight_expr})':(ih-oh)/2,setsar=1"

        # Hybrid tight 9:16 + cinematic wide-action punch-out (74% of 16:9 width -> crisp window at y=22.9%)
        wide_ratio = 0.74
        wide_expr = _shot_step_expr(shot_list, wide_ratio)
        wide_h = max(2, int(round((width * (9.0 / 16.0) / wide_ratio) / 2.0)) * 2)  # ~822px on 1080w
        wide_y = round(height * 0.229)  # ~440px on 1920h: cleanly below y=280 banner & above y=1305 captions
        blur_w = max(90, round(width / 6) * 2 // 2)
        blur_h = max(160, round(height / 6) * 2 // 2)
        wide_enable = "+".join(f"between(t,{float(sh['t0']):.3f},{float(sh['t1']):.3f})" for sh in wide_shots)

        return (
            f"[0:v]split=3[ar_t][ar_wb][ar_wf];"
            f"[ar_t]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height}:'(iw-ow)*({tight_expr})':(ih-oh)/2,setsar=1[ar_tight];"
            f"[ar_wb]scale={blur_w}:{blur_h}:force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={blur_w}:{blur_h}:(iw-ow)/2:(ih-oh)/2,gblur=sigma=8,"
            f"eq=brightness=-0.14:saturation=0.95,scale={width}:{height}:flags=bilinear,setsar=1[ar_bg];"
            f"[ar_wf]crop=trunc(iw*{wide_ratio}/2)*2:ih:'(iw-ow)*({wide_expr})':0,"
            f"scale={width}:{wide_h}:flags=lanczos,setsar=1[ar_fg];"
            f"[ar_bg][ar_fg]overlay=0:{wide_y}[ar_wide];"
            f"[ar_tight][ar_wide]overlay=0:0:enable='{wide_enable}',setsar=1"
        )

    # Legacy keyframe-only fallback
    pts = [
        (float(k["t"]), max(0.0, min(100.0, float(k["x"]))))
        for k in (keyframes or [])
        if isinstance(k, dict) and "t" in k and "x" in k
    ]
    pts.sort(key=lambda item: item[0])
    if len(pts) <= 1 or max(x for _, x in pts) - min(x for _, x in pts) < 2.0:
        x_val = pts[0][1] if pts else float(default_crop_x)
        return f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}:(iw-ow)*{x_val/100:.4f}:(ih-oh)/2,setsar=1"

    expr = f"{pts[-1][1]/100:.4f}"
    for (t0, x0), (t1, x1) in reversed(list(zip(pts, pts[1:]))):
        dt = max(0.05, t1 - t0)
        f0, f1 = x0 / 100.0, x1 / 100.0
        seg = f"({f0:.4f}+({f1-f0:.4f})*(t-{t0:.2f})/{dt:.2f})"
        expr = f"if(lt(t,{t1:.2f}),{seg},{expr})"
    expr = f"if(lt(t,{pts[0][0]:.2f}),{pts[0][1]/100:.4f},{expr})"
    return f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}:'(iw-ow)*({expr})':(ih-oh)/2,setsar=1"


def detect_burned_edge_text(video_path, start, end):
    """Detect high-contrast burned-in text/graphics near the left/right edges of a landscape video
    that would get sliced in half by a 9:16 center crop (e.g. podcast side captions/watermarks)."""
    duration = max(0.5, float(end) - float(start))
    w, h = 240, 135
    n_samples = min(10, max(4, int(round(duration / 2.2))))
    fps = max(0.35, min(1.5, n_samples / duration))
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-threads", "1",
        "-ss", f"{float(start):.3f}", "-i", str(video_path),
        "-t", f"{duration:.3f}",
        "-vf", f"fps={fps:.3f},scale={w}:{h}",
        "-frames:v", "10",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=25,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except Exception:
        return {"has_edge_text": False, "edge_score": 0.0, "reason": ""}

    frame_bytes = w * h * 3
    raw = proc.stdout if proc.returncode == 0 else b""
    count = len(raw) // frame_bytes
    if count < 2:
        return {"has_edge_text": False, "edge_score": 0.0, "reason": ""}

    # A 9:16 center crop of 16:9 keeps only the middle ~31.6% of width (x in [34%, 66%]).
    # Inspect the boundary bands [18%..36%] and [64%..82%] in the caption/graphic zone (y in [12%..92%])
    # where burned-in subtitles or side callouts get clipped in half.
    y0, y1 = int(h * 0.12), int(h * 0.92)
    l0, l1 = int(w * 0.16), int(w * 0.36)
    r0, r1 = int(w * 0.64), int(w * 0.84)

    hit_frames = 0
    scores = []
    for i in range(count):
        buf = raw[i * frame_bytes : (i + 1) * frame_bytes]
        rgb = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3)).astype(np.float32)
        rr, gg, bb = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
        gray = 0.299 * rr + 0.587 * gg + 0.114 * bb
        gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
        gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
        sharp = (gx + gy) > 68.0

        # Text/captions are typically bright white/yellow/cyan high-contrast glyphs with sharp outlines
        bright_white = (rr > 215) & (gg > 215) & (bb > 200)
        bright_yellow = (rr > 210) & (gg > 185) & (bb < 115)
        vivid_accent = ((np.maximum(np.maximum(rr, gg), bb) - np.minimum(np.minimum(rr, gg), bb)) > 110) & (gray > 145)
        glyph_px = sharp & (bright_white | bright_yellow | vivid_accent)

        # Look for concentrated horizontal text rows in the left/right crop-seam bands
        band_scores = []
        for x0, x1 in ((l0, l1), (r0, r1)):
            sub = glyph_px[y0:y1, x0:x1]
            # Count rows that have multiple crisp glyph strokes (typical of text lines, not smooth bokeh/lights)
            row_hits = sub.sum(axis=1)
            text_rows = int((row_hits >= 3).sum())
            density = float(sub.mean())
            if text_rows >= 4 and density >= 0.012:
                band_scores.append(density * 100.0 + text_rows * 0.25)
            else:
                band_scores.append(0.0)

        frame_score = max(band_scores)
        scores.append(frame_score)
        if frame_score >= 2.2:
            hit_frames += 1

    ratio = hit_frames / max(1, count)
    avg_score = round(float(np.mean(scores)), 2) if scores else 0.0
    has_text = ratio >= 0.35 or (hit_frames >= 3 and avg_score >= 2.0)
    return {
        "has_edge_text": bool(has_text),
        "edge_score": avg_score,
        "hit_ratio": round(ratio, 2),
        "reason": "Detected pre-existing text/graphics near the 9:16 crop edges — auto-switched to Full Screen + Blended Background." if has_text else "",
    }

