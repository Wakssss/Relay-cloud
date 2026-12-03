"""Fast local FFmpeg + NumPy audio loudness & reaction-spike detector."""

import os
import shutil
import subprocess
import numpy as np


def analyze_audio_energy(video_path):
    """Return per-second dB profile and baseline loudness for reaction-spike scoring."""
    from media_tools import ensure_media_tools
    ensure_media_tools()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    sr = 8000
    chunk_bytes = sr * 4
    rms_vals = []
    proc = None
    try:
        proc = subprocess.Popen(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-i", str(video_path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        buf = bytearray()
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            buf.extend(data)
            while len(buf) >= chunk_bytes:
                sec = np.frombuffer(bytes(buf[:chunk_bytes]), dtype=np.float32)
                rms_vals.append(float(np.sqrt(float(np.mean(sec * sec)) + 1e-12)))
                del buf[:chunk_bytes]
        proc.wait(timeout=30)
    except Exception:
        if proc is not None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
        return None
    if proc.returncode != 0 or len(rms_vals) < 3:
        return None
    rms = np.asarray(rms_vals, dtype=np.float32)
    db = np.clip(20.0 * np.log10(rms), -60.0, 0.0)
    active = db[db > -50.0]
    baseline = float(np.median(active)) if len(active) else float(np.median(db))
    p90 = float(np.percentile(active, 90)) if len(active) else baseline + 5.0
    spike_floor = max(baseline + 5.0, p90)
    return {
        "baseline_db": round(baseline, 2),
        "spike_db": round(spike_floor, 2),
        "db_per_sec": [round(float(v), 1) for v in db],
    }


def window_energy_score(profile, start, end):
    """Score a candidate [start, end] clip for reaction spikes and opening energy."""
    if not profile or not profile.get("db_per_sec"):
        return {"bonus": 0.0, "quiet_penalty": 0.0, "spikes": 0, "peak_above_db": 0.0, "opening_hot": False}
    arr = profile["db_per_sec"]
    baseline = float(profile.get("baseline_db", -25.0))
    spike_db = float(profile.get("spike_db", baseline + 5.0))
    lo = max(0, int(start))
    hi = min(len(arr), max(lo + 1, int(end + 0.99)))
    window = arr[lo:hi]
    if not window:
        return {"bonus": 0.0, "quiet_penalty": 0.0, "spikes": 0, "peak_above_db": 0.0, "opening_hot": False}

    # Adaptive reaction spikes: seconds at or above the track's 90th-percentile peak
    rel = [v - baseline for v in window]
    peak_above = max(rel)
    spikes = sum(1 for v in window if v >= spike_db)
    strong_spikes = sum(1 for v in window if v >= spike_db + 3.0)

    # Opening energy (first 2 seconds)
    opening_hot = max(window[:2]) >= spike_db - 1.5

    # Payoff energy (last 35% of clip)
    tail_start = max(0, int(len(window) * 0.65))
    tail_peak = max(window[tail_start:]) if window[tail_start:] else baseline

    # Quiet / dead-air fraction
    quiet_frac = sum(1 for v in window if v < baseline - 12.0) / len(window)
    quiet_penalty = round(min(6.0, quiet_frac * 10.0), 2)

    bonus = 0.0
    if opening_hot:
        bonus += 4.0
    bonus += min(8.0, spikes * 2.0 + strong_spikes * 1.5)
    if tail_peak >= spike_db:
        bonus += 4.0
    elif peak_above >= 4.0:
        bonus += 1.5

    return {
        "bonus": round(min(16.0, bonus), 2),
        "quiet_penalty": quiet_penalty,
        "spikes": spikes,
        "peak_above_db": round(peak_above, 1),
        "opening_hot": opening_hot,
    }
