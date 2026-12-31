"""Transcript-guided jump-cut silence trimming for Clip Studio."""

import os
import subprocess


def detect_speech_segments(cues, clip_start, clip_end, min_gap=0.8, pad=0.12):
    """Return list of (rel_start, rel_end) kept speech segments within [clip_start, clip_end]."""
    duration = max(0.0, float(clip_end) - float(clip_start))
    if duration <= 3.0 or not cues:
        return [(0.0, duration)]
    intervals = []
    for c in cues:
        s = max(float(clip_start), float(c["start"])) - float(clip_start)
        e = min(float(clip_end), float(c["end"])) - float(clip_start)
        if e > s:
            intervals.append((max(0.0, s - pad), min(duration, e + pad)))
    if not intervals:
        return [(0.0, duration)]
    intervals.sort()
    merged = [intervals[0]]
    for s, e in intervals[1:]:
        prev_s, prev_e = merged[-1]
        if s - prev_e < min_gap:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    # Never produce a clip shorter than 3s
    kept_len = sum(e - s for s, e in merged)
    if kept_len < 3.0 or (duration - kept_len) < min_gap:
        return [(0.0, duration)]
    return [(round(s, 3), round(e, 3)) for s, e in merged]


def _map_time(rel_t, segments):
    """Map a relative timestamp from original cut into trimmed timeline."""
    acc = 0.0
    for s, e in segments:
        if rel_t <= s:
            return acc
        if rel_t <= e:
            return acc + (rel_t - s)
        acc += (e - s)
    return acc


def remap_cues(cues, segments, clip_start):
    """Remap source cues (absolute timestamps) into the trimmed cut's timeline (starting at 0)."""
    out = []
    for c in cues:
        rs = float(c["start"]) - float(clip_start)
        re_ = float(c["end"]) - float(clip_start)
        ns = _map_time(rs, segments)
        ne = _map_time(re_, segments)
        if ne - ns < 0.05:
            continue
        item = {"start": round(ns, 3), "end": round(ne, 3), "text": c["text"]}
        if c.get("words"):
            words = []
            for w in c["words"]:
                ws = _map_time(float(w["start"]) - float(clip_start), segments)
                we = _map_time(float(w["end"]) - float(clip_start), segments)
                if we > ws:
                    words.append({"start": round(ws, 3), "end": round(we, 3), "text": w["text"]})
            if words:
                item["words"] = words
        out.append(item)
    return out


def trim_video_to_segments(source_video, clip_start, segments, output_path, has_audio=True):
    """Render a jump-cut intermediate MP4 containing only *segments* (relative to clip_start)."""
    from pathlib import Path
    import tempfile

    high_ram = str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes")
    cloud = os.name != "nt" and not high_ram and bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        part_files = []
        for i, (s, e) in enumerate(segments):
            abs_s = float(clip_start) + s
            seg_dur = max(0.05, float(e) - float(s))
            part = tmp_dir / f"seg_{i:03d}.mp4"
            in_threads = ["-threads", "1"] if cloud else []
            cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *in_threads,
                "-ss", f"{abs_s:.3f}", "-i", str(source_video), "-t", f"{seg_dur:.3f}",
            ]
            if os.name == "nt":
                cmd += ["-c:v", "h264_mf", "-b:v", "20M"]
            elif cloud:
                cmd += [
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                    "-x264-params", "rc-lookahead=0:sync-lookahead=0:bframes=0:ref=1:threads=1",
                    "-threads", "1",
                ]
            else:
                cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "2"]
            cmd += ["-pix_fmt", "yuv420p"]
            if has_audio:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
            else:
                cmd += ["-an"]
            cmd.append(str(part))
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=420 if cloud else 180, creationflags=flags)
            if proc.returncode != 0 or not part.is_file():
                raise ValueError("Silence trimming failed: " + (proc.stderr.strip()[:200] or "FFmpeg error"))
            part_files.append(part)

        concat_txt = tmp_dir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in part_files) + "\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-c", "copy", "-movflags", "+faststart", str(output_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            creationflags=flags,
        )
        if proc.returncode != 0:
            raise ValueError("Silence trimming concat failed: " + (proc.stderr.strip()[:200] or "FFmpeg error"))
    return sum(e - s for s, e in segments)
