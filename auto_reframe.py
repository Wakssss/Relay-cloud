"""Lightweight local subject/speaker auto-reframe using FFmpeg + NumPy."""

import os
import subprocess
import numpy as np


def _frame_subject_x(rgb, prev_gray=None):
    """Estimate horizontal subject center (0..100%) using skin, edge, and motion cues."""
    h, w, _ = rgb.shape
    r = rgb[:, :, 0].astype(np.float32)
    g = rgb[:, :, 1].astype(np.float32)
    b = rgb[:, :, 2].astype(np.float32)
    gray = 0.299 * r + 0.587 * g + 0.114 * b

    # 1. Edge / detail energy
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edges = gx + gy

    # 2. YCbCr skin-tone prior (weighted toward upper 75% where faces/speakers sit)
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    skin = ((cb >= 77) & (cb <= 127) & (cr >= 133) & (cr <= 173)).astype(np.float32)
    y_weight = np.linspace(1.3, 0.45, h, dtype=np.float32)[:, None]
    skin_score = (skin * y_weight).mean(axis=0)

    # 3. Frame-to-frame motion energy
    if prev_gray is not None:
        motion_score = np.abs(gray - prev_gray).mean(axis=0) / 255.0
    else:
        motion_score = np.zeros(w, dtype=np.float32)

    edge_score = edges.mean(axis=0) / 255.0

    # Gentle center bias so flat/empty frames stay centered
    xs = np.linspace(0.0, 100.0, w, dtype=np.float32)
    center_bias = 0.05 * np.exp(-0.5 * ((xs - 50.0) / 28.0) ** 2)

    profile = skin_score * 2.5 + motion_score * 2.0 + edge_score * 0.9 + center_bias
    total = float(profile.sum())
    if total <= 1e-6:
        return 50.0, gray
    # Focus around the peak region so two distant background objects don't pull to dead center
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
    return max(5.0, min(95.0, cx)), gray


def analyze_crop(video_path, start, end, sample_interval=1.0):
    """Sample frames in [start, end] and return smoothed crop_x + keyframes."""
    duration = max(0.5, float(end) - float(start))
    w, h = 160, 90
    fps = max(0.25, min(2.0, 1.0 / max(0.5, sample_interval)))
    if duration > 45:
        fps = min(fps, 0.5)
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
        timeout=30,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    frame_bytes = w * h * 3
    raw = proc.stdout
    count = len(raw) // frame_bytes if proc.returncode == 0 else 0
    if count == 0:
        return {"crop_x": 50.0, "keyframes": [{"t": 0.0, "x": 50.0}]}

    samples = []
    prev_gray = None
    for i in range(count):
        buf = raw[i * frame_bytes : (i + 1) * frame_bytes]
        rgb = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3))
        cx, prev_gray = _frame_subject_x(rgb, prev_gray)
        t = min(duration, i / fps)
        samples.append((t, cx))

    # Smooth with a 3-point moving average + pan-speed damping (max ~18% per second)
    xs = [x for _, x in samples]
    smoothed = []
    for i, (t, _) in enumerate(samples):
        lo = max(0, i - 1)
        hi = min(len(xs), i + 2)
        val = sum(xs[lo:hi]) / (hi - lo)
        if smoothed:
            dt = max(0.25, t - smoothed[-1][0])
            max_step = 18.0 * dt
            prev_x = smoothed[-1][1]
            val = max(prev_x - max_step, min(prev_x + max_step, val))
        smoothed.append((round(t, 2), round(val, 1)))

    # Reduce to clean keyframes (keep start, end, and points moving >= 3%)
    keyframes = [smoothed[0]]
    for pt in smoothed[1:-1]:
        if abs(pt[1] - keyframes[-1][1]) >= 3.0:
            keyframes.append(pt)
    if len(smoothed) > 1 and smoothed[-1][0] > keyframes[-1][0]:
        keyframes.append(smoothed[-1])
    if len(keyframes) > 20:
        step = max(1, len(keyframes) // 20)
        keyframes = keyframes[::step]
        if keyframes[-1] != smoothed[-1]:
            keyframes.append(smoothed[-1])

    median_x = round(float(np.median([x for _, x in smoothed])), 1)
    return {
        "crop_x": median_x,
        "keyframes": [{"t": t, "x": x} for t, x in keyframes],
    }


def dynamic_crop_filter(width, height, keyframes, default_crop_x=50):
    """Build an FFmpeg scale+crop filter that smoothly pans along keyframes."""
    pts = [
        (float(k["t"]), max(0.0, min(100.0, float(k["x"]))))
        for k in (keyframes or [])
        if isinstance(k, dict) and "t" in k and "x" in k
    ]
    pts.sort(key=lambda item: item[0])
    if len(pts) <= 1 or max(x for _, x in pts) - min(x for _, x in pts) < 2.0:
        x_val = pts[0][1] if pts else float(default_crop_x)
        return f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}:(iw-ow)*{x_val/100:.4f}:(ih-oh)/2,setsar=1"

    # Nested piecewise-linear interpolation expression over t (in seconds)
    expr = f"{pts[-1][1]/100:.4f}"
    for (t0, x0), (t1, x1) in reversed(list(zip(pts, pts[1:]))):
        dt = max(0.05, t1 - t0)
        f0, f1 = x0 / 100.0, x1 / 100.0
        seg = f"({f0:.4f}+({f1-f0:.4f})*(t-{t0:.2f})/{dt:.2f})"
        expr = f"if(lt(t,{t1:.2f}),{seg},{expr})"
    expr = f"if(lt(t,{pts[0][0]:.2f}),{pts[0][1]/100:.4f},{expr})"
    return f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}:'(iw-ow)*({expr})':(ih-oh)/2,setsar=1"
