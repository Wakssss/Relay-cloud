"""1-Tap Beat-Sync Montage (Edits-Only Mode): chronological high-action cuts locked to music beats."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import numpy as np

from media_tools import ensure_media_tools


def _ffmpeg():
    ensure_media_tools()
    path = shutil.which("ffmpeg")
    if not path:
        raise ValueError("FFmpeg is required for Beat-Sync Montage.")
    return path


def detect_beats(audio_path, target_duration=22.0, min_cut=1.1, max_cut=2.6):
    """Detect clean musical onset timestamps (seconds) from an audio/video file."""
    ffmpeg = _ffmpeg()
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", str(audio_path), "-t", f"{target_duration + 2:.2f}",
            "-vn", "-ac", "1", "-ar", "11025", "-f", "f32le", "-",
        ],
        capture_output=True,
        timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode != 0 or not proc.stdout:
        # Fallback steady rhythmic grid (128 BPM -> ~1.875s per 4 beats)
        beats = []
        t = 0.0
        while t < target_duration:
            beats.append(round(t, 3))
            t += 1.65
        if not beats:
            beats = [0.0]
        if target_duration - beats[-1] >= 0.4:
            beats.append(round(target_duration, 3))
        elif len(beats) < 2:
            beats.append(round(max(target_duration, beats[-1] + 1.0), 3))
        else:
            beats[-1] = round(target_duration, 3)
        return beats

    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    hop = 512
    sr = 11025
    n_frames = len(samples) // hop
    if n_frames < 10:
        return [0.0, round(max(1.5, target_duration / 2.0), 3), round(max(3.0, target_duration), 3)]

    frames = samples[: n_frames * hop].reshape(n_frames, hop)
    energy = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    flux = np.maximum(0.0, np.diff(energy, prepend=energy[0]))
    threshold = float(np.mean(flux) + 1.15 * np.std(flux))

    beats = [0.0]
    for idx in range(1, len(flux)):
        t = (idx * hop) / sr
        if t >= target_duration:
            break
        if t - beats[-1] >= max_cut:
            beats.append(round(t, 3))
        elif flux[idx] >= threshold and (t - beats[-1]) >= min_cut:
            beats.append(round(t, 3))

    if target_duration - beats[-1] >= 0.8 or len(beats) < 2:
        beats.append(round(target_duration, 3))
    else:
        beats[-1] = round(target_duration, 3)
    return beats


def build_edits_only_montage(
    source_video,
    source_duration,
    output_path,
    music_path=None,
    fps=30,
    target_duration=22.0,
    keep_source_audio=False,
    progress_cb=None,
    cancel_check=None,
):
    """Render an Edits-Only chronological beat-synced 1080x1920 vertical montage (no forced story text)."""
    ffmpeg = _ffmpeg()
    fps = 60 if int(fps or 30) >= 60 else 30
    src_dur_f = max(3.0, float(source_duration or 22.0))
    target_duration = max(3.0, min(float(target_duration or 22.0), src_dur_f))
    beat_audio = music_path if (music_path and Path(music_path).is_file()) else source_video

    if cancel_check:
        cancel_check()
    if progress_cb:
        progress_cb(10, "Detecting music beats")
    beats = detect_beats(beat_audio, target_duration=target_duration)
    if len(beats) < 2:
        beats = [0.0, round(target_duration, 3)]
    n_cuts = max(1, len(beats) - 1)

    # Pick chronological shots spread across the full source duration
    usable_span = max(target_duration, src_dur_f - 1.0)
    shots = []
    for i in range(n_cuts):
        seg_dur = max(0.75, beats[i + 1] - beats[i])
        # Spread chronologically from 5% to 92% of the source video
        frac = 0.05 + (0.87 * i / max(1, n_cuts))
        start = min(max(0.0, usable_span * frac), max(0.0, src_dur_f - seg_dur - 0.1))
        shots.append((round(start, 3), round(seg_dur, 3)))

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    cloud = os.name != "nt" and bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))
    threads = "1" if cloud else "4"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        part_files = []
        for idx, (start, dur) in enumerate(shots):
            if cancel_check:
                cancel_check()
            if progress_cb:
                pct = 15 + int(65 * (idx / max(1, len(shots))))
                progress_cb(pct, f"Cutting beat shot {idx + 1}/{len(shots)}")
            part = tmp_dir / f"shot_{idx:03d}.mp4"
            # Subtle alternate zoom punch on odd beats (1.03x) for crisp montage feel
            zoom_expr = "scale=1112:1976:force_original_aspect_ratio=increase,crop=1080:1920" if (idx % 2 == 1) else "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920"
            vf = f"{zoom_expr},fps={fps},setsar=1,format=yuv420p"
            in_threads = ["-threads", "1"] if cloud else []
            enc_args = (
                ["-c:v", "libx264", "-preset", "superfast", "-crf", "22", "-profile:v", "high",
                 "-x264-params", "rc-lookahead=6:sync-lookahead=0:bframes=0:ref=1:threads=1",
                 "-maxrate", "10M", "-bufsize", "14M"]
                if cloud
                else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
            )
            cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads,
                "-ss", f"{start:.3f}", "-i", str(source_video), "-t", f"{dur:.3f}",
                "-vf", vf,
                *enc_args,
                "-threads", threads,
                "-r", str(fps),
            ]
            if keep_source_audio and not music_path:
                cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
            else:
                cmd += ["-an"]
            cmd.append(str(part))
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if proc.returncode != 0 or not part.is_file():
                raise ValueError(f"Beat-Sync cut {idx + 1} failed during FFmpeg render.")
            part_files.append(part)

        if cancel_check:
            cancel_check()
        concat_txt = tmp_dir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{str(p).replace(chr(92), '/')}'" for p in part_files),
            encoding="utf-8",
        )

        if progress_cb:
            progress_cb(85, "Mixing beat-synced master")

        if music_path and Path(music_path).is_file():
            cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-stream_loop", "-1", "-i", str(music_path),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-shortest", "-movflags", "+faststart",
                str(out_file),
            ]
        else:
            cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-c", "copy", "-movflags", "+faststart",
                str(out_file),
            ]

        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if proc.returncode != 0 or not out_file.is_file():
            raise ValueError("Beat-Sync final assembly failed.")

    if progress_cb:
        progress_cb(100, "Done")
    return {
        "beats_count": len(beats),
        "cuts_count": len(shots),
        "duration": round(sum(d for _, d in shots), 2),
        "fps": fps,
        "mode": "edits_only",
    }
