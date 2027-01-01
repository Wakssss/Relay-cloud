"""Built-in copyright-free background music library + reversible clip audio mixing (100% clip / 20% music)."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import uuid
import wave

import numpy as np

from content import probe

ALLOWED_AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")
MAX_TRACK_BYTES = 50 * 1024 * 1024
SR = 44100


def _midi_hz(midi):
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _lowpass_1pole(sig, cutoff_hz, sr=SR):
    """Smooth vectorized-friendly single-pole lowpass via FFT for warm, non-harsh synths."""
    n = len(sig)
    if n < 8:
        return sig
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    spec = np.fft.rfft(sig)
    resp = 1.0 / np.sqrt(1.0 + (freqs / max(40.0, float(cutoff_hz))) ** 4)
    return np.fft.irfft(spec * resp, n=n)


def _soft_pad(length_samples, midi_notes, sr=SR, cutoff=1200.0, amp=0.22):
    t = np.arange(length_samples, dtype=np.float64) / sr
    out = np.zeros(length_samples, dtype=np.float64)
    for idx, m in enumerate(midi_notes):
        f = _midi_hz(m)
        detune = 1.0 + (0.0025 if idx % 2 == 0 else -0.0025)
        w = (
            np.sin(2.0 * np.pi * f * t) * 0.65
            + np.sin(2.0 * np.pi * f * detune * t + 0.4) * 0.25
            + np.sin(2.0 * np.pi * f * 2.0 * t) * 0.10
        )
        out += w
    out /= max(1, len(midi_notes))
    # Smooth chord attack/release to prevent clicks
    fade = min(int(sr * 0.08), length_samples // 4)
    if fade > 1:
        env = np.ones(length_samples, dtype=np.float64)
        env[:fade] = np.linspace(0.0, 1.0, fade)
        env[-fade:] = np.linspace(1.0, 0.0, fade)
        out *= env
    return _lowpass_1pole(out, cutoff, sr) * amp


def _pluck(length_samples, midi, sr=SR, decay=0.28, amp=0.26, cutoff=2200.0):
    t = np.arange(length_samples, dtype=np.float64) / sr
    f = _midi_hz(midi)
    env = np.exp(-t / max(0.04, decay))
    atk = min(int(sr * 0.006), length_samples)
    if atk > 1:
        env[:atk] *= np.linspace(0.0, 1.0, atk)
    sig = (np.sin(2 * np.pi * f * t) + 0.45 * np.sin(4 * np.pi * f * t) + 0.15 * np.sin(6 * np.pi * f * t)) * env
    return _lowpass_1pole(sig, cutoff, sr) * amp


def _kick(sr=SR, f_start=125.0, f_end=44.0, dur=0.24, amp=0.42):
    n = int(sr * dur)
    t = np.arange(n, dtype=np.float64) / sr
    freq = f_end + (f_start - f_end) * np.exp(-t / 0.032)
    phase = 2.0 * np.pi * np.cumsum(freq) / sr
    env = np.exp(-t / 0.085)
    return np.sin(phase) * env * amp


def _snare(rng, sr=SR, dur=0.16, amp=0.20, cutoff=3200.0):
    n = int(sr * dur)
    t = np.arange(n, dtype=np.float64) / sr
    noise = _lowpass_1pole(rng.standard_normal(n), cutoff, sr)
    body = np.sin(2.0 * np.pi * 190.0 * t) * np.exp(-t / 0.035)
    env = np.exp(-t / 0.055)
    return (noise * 0.72 + body * 0.28) * env * amp


def _hat(rng, sr=SR, dur=0.055, amp=0.08):
    n = int(sr * dur)
    t = np.arange(n, dtype=np.float64) / sr
    raw = rng.standard_normal(n)
    # Simple high-pass via diff then smooth
    hp = np.diff(raw, prepend=raw[0])
    return hp * np.exp(-t / 0.018) * amp


def _add_at(buf, sample, pos):
    if pos >= len(buf) or pos < 0:
        return
    end = min(len(buf), pos + len(sample))
    buf[pos:end] += sample[: end - pos]


def _write_stereo_wav(path, left, right, sr=SR):
    peak = max(float(np.max(np.abs(left))), float(np.max(np.abs(right))), 1e-6)
    scale = 0.86 / peak
    l16 = np.clip(left * scale * 32767.0, -32767, 32767).astype("<i2")
    r16 = np.clip(right * scale * 32767.0, -32767, 32767).astype("<i2")
    interleaved = np.empty(len(l16) * 2, dtype="<i2")
    interleaved[0::2] = l16
    interleaved[1::2] = r16
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(interleaved.tobytes())


def _synth_track(track_id, out_path):
    """Synthesize a clean, warm, copyright-free instrumental loop tailored for background Short audio."""
    rng = np.random.default_rng(abs(hash(track_id)) % (2**32))

    if track_id == "builtin-chill-lofi":
        bpm, bars = 82, 8
        beat_s = 60.0 / bpm
        bar_n = int(round(beat_s * 4 * SR))
        total_n = bar_n * bars
        L = np.zeros(total_n, dtype=np.float64)
        R = np.zeros(total_n, dtype=np.float64)
        chords = [
            [53, 56, 60, 63, 67],  # Fm9
            [49, 53, 56, 60, 63],  # DbMaj9
            [46, 53, 56, 60, 65],  # Bbm9
            [48, 52, 55, 58, 62],  # C9
        ]
        k_snd = _kick(f_start=110, f_end=46, dur=0.22, amp=0.38)
        s_snd = _snare(rng, dur=0.14, amp=0.15, cutoff=2400.0)
        h_snd = _hat(rng, dur=0.045, amp=0.055)
        for b in range(bars):
            start = b * bar_n
            ch = chords[b % len(chords)]
            pad = _soft_pad(bar_n, ch, cutoff=1050.0, amp=0.28)
            _add_at(L, pad, start)
            _add_at(R, pad * 0.96, start)
            # Subtle bass root
            bass = _soft_pad(bar_n, [ch[0] - 12], cutoff=260.0, amp=0.24)
            _add_at(L, bass, start)
            _add_at(R, bass, start)
            # Laid-back boom-bap pattern
            for step in (0.0, 2.5):
                p = start + int(step * beat_s * SR)
                _add_at(L, k_snd, p); _add_at(R, k_snd, p)
            for step in (1.0, 3.0):
                p = start + int(step * beat_s * SR)
                _add_at(L, s_snd, p); _add_at(R, s_snd, p)
            for step in range(8):
                swing = 0.04 if step % 2 == 1 else 0.0
                p = start + int((step * 0.5 + swing) * beat_s * SR)
                _add_at(L, h_snd * 0.9, p); _add_at(R, h_snd * 1.1, p)

    elif track_id == "builtin-gaming-trap":
        bpm, bars = 132, 12
        beat_s = 60.0 / bpm
        bar_n = int(round(beat_s * 4 * SR))
        total_n = bar_n * bars
        L = np.zeros(total_n, dtype=np.float64)
        R = np.zeros(total_n, dtype=np.float64)
        chords = [
            [57, 60, 64, 67],  # Am7
            [53, 57, 60, 64],  # Fmaj7
            [50, 53, 57, 60],  # Dm7
            [52, 56, 59, 64],  # E7
        ]
        k_snd = _kick(f_start=135, f_end=40, dur=0.28, amp=0.46)
        s_snd = _snare(rng, dur=0.14, amp=0.19, cutoff=3600.0)
        h_snd = _hat(rng, dur=0.04, amp=0.065)
        for b in range(bars):
            start = b * bar_n
            ch = chords[b % len(chords)]
            pad = _soft_pad(bar_n, ch, cutoff=1150.0, amp=0.22)
            _add_at(L, pad, start); _add_at(R, pad, start)
            sub = _soft_pad(int(beat_s * 1.8 * SR), [ch[0] - 24], cutoff=180.0, amp=0.34)
            _add_at(L, sub, start); _add_at(R, sub, start)
            for step in (0.0, 1.5, 2.75):
                p = start + int(step * beat_s * SR)
                _add_at(L, k_snd, p); _add_at(R, k_snd, p)
            p_sn = start + int(2.0 * beat_s * SR)
            _add_at(L, s_snd, p_sn); _add_at(R, s_snd, p_sn)
            for step in range(8):
                p = start + int(step * 0.5 * beat_s * SR)
                _add_at(L, h_snd, p); _add_at(R, h_snd * 0.9, p)
            # Subtle dark arpeggio plucks
            for idx, step in enumerate((0.0, 0.75, 1.5, 2.5, 3.25)):
                pl = _pluck(int(beat_s * 0.65 * SR), ch[idx % len(ch)] + 12, decay=0.18, amp=0.16, cutoff=1900.0)
                p = start + int(step * beat_s * SR)
                _add_at(L, pl * (0.85 if idx % 2 == 0 else 1.0), p)
                _add_at(R, pl * (1.0 if idx % 2 == 0 else 0.85), p)

    elif track_id == "builtin-drift-phonk":
        bpm, bars = 124, 12
        beat_s = 60.0 / bpm
        bar_n = int(round(beat_s * 4 * SR))
        total_n = bar_n * bars
        L = np.zeros(total_n, dtype=np.float64)
        R = np.zeros(total_n, dtype=np.float64)
        riff = [52, 55, 57, 59, 57, 55, 52, 50]  # E minor dark pulse
        k_snd = _kick(f_start=145, f_end=42, dur=0.25, amp=0.48)
        s_snd = _snare(rng, dur=0.12, amp=0.20, cutoff=3200.0)
        h_snd = _hat(rng, dur=0.038, amp=0.07)
        for b in range(bars):
            start = b * bar_n
            root = 40 if b % 4 < 2 else (36 if b % 4 == 2 else 38)
            sub = _soft_pad(bar_n, [root], cutoff=190.0, amp=0.36)
            _add_at(L, sub, start); _add_at(R, sub, start)
            pad = _soft_pad(bar_n, [root + 12, root + 15, root + 19], cutoff=950.0, amp=0.17)
            _add_at(L, pad, start); _add_at(R, pad, start)
            for step in (0.0, 1.0, 2.0, 3.0):
                p = start + int(step * beat_s * SR)
                _add_at(L, k_snd, p); _add_at(R, k_snd, p)
            for step in (1.0, 3.0):
                p = start + int(step * beat_s * SR)
                _add_at(L, s_snd, p); _add_at(R, s_snd, p)
            for step in range(8):
                p = start + int(step * 0.5 * beat_s * SR)
                _add_at(L, h_snd, p); _add_at(R, h_snd, p)
                note = riff[step] + (12 if b % 2 == 1 and step in (2, 6) else 0)
                pl = _pluck(int(beat_s * 0.45 * SR), note, decay=0.14, amp=0.18, cutoff=1750.0)
                _add_at(L, pl, p); _add_at(R, pl * 0.92, p)

    elif track_id == "builtin-suspense-tension":
        bpm, bars = 96, 8
        beat_s = 60.0 / bpm
        bar_n = int(round(beat_s * 4 * SR))
        total_n = bar_n * bars
        L = np.zeros(total_n, dtype=np.float64)
        R = np.zeros(total_n, dtype=np.float64)
        chords = [
            [45, 52, 57, 60],  # Am
            [45, 51, 57, 60],  # Adim tension
            [41, 48, 53, 57],  # F
            [40, 47, 52, 56],  # E
        ]
        pulse_k = _kick(f_start=85, f_end=36, dur=0.30, amp=0.40)
        for b in range(bars):
            start = b * bar_n
            ch = chords[b % len(chords)]
            drone = _soft_pad(bar_n, ch, cutoff=780.0, amp=0.32)
            _add_at(L, drone, start); _add_at(R, drone * 0.97, start)
            for step in (0.0, 0.5, 2.0, 2.5):
                p = start + int(step * beat_s * SR)
                _add_at(L, pulse_k * (1.0 if step in (0.0, 2.0) else 0.65), p)
                _add_at(R, pulse_k * (1.0 if step in (0.0, 2.0) else 0.65), p)
            pl = _pluck(int(beat_s * 1.6 * SR), ch[-1] + 12, decay=0.55, amp=0.16, cutoff=1500.0)
            p_m = start + int(1.5 * beat_s * SR)
            _add_at(L, pl, p_m); _add_at(R, pl * 0.9, p_m)

    else:  # builtin-upbeat-bounce
        bpm, bars = 112, 8
        beat_s = 60.0 / bpm
        bar_n = int(round(beat_s * 4 * SR))
        total_n = bar_n * bars
        L = np.zeros(total_n, dtype=np.float64)
        R = np.zeros(total_n, dtype=np.float64)
        chords = [
            [48, 55, 60, 64, 67],  # Cmaj
            [45, 52, 57, 60, 64],  # Am7
            [41, 48, 53, 57, 60],  # Fmaj
            [43, 50, 55, 59, 62],  # G6
        ]
        k_snd = _kick(f_start=120, f_end=48, dur=0.20, amp=0.36)
        s_snd = _snare(rng, dur=0.12, amp=0.14, cutoff=2800.0)
        h_snd = _hat(rng, dur=0.04, amp=0.055)
        for b in range(bars):
            start = b * bar_n
            ch = chords[b % len(chords)]
            pad = _soft_pad(bar_n, ch[:4], cutoff=1300.0, amp=0.22)
            _add_at(L, pad, start); _add_at(R, pad, start)
            for step in (0.0, 2.0):
                p = start + int(step * beat_s * SR)
                _add_at(L, k_snd, p); _add_at(R, k_snd, p)
            for step in (1.0, 3.0):
                p = start + int(step * beat_s * SR)
                _add_at(L, s_snd, p); _add_at(R, s_snd, p)
            for step in range(8):
                p = start + int(step * 0.5 * beat_s * SR)
                _add_at(L, h_snd, p); _add_at(R, h_snd, p)
            for idx, step in enumerate((0.0, 0.75, 1.5, 2.5, 3.0)):
                pl = _pluck(int(beat_s * 0.55 * SR), ch[1 + (idx % (len(ch) - 1))], decay=0.20, amp=0.22, cutoff=2300.0)
                p = start + int(step * beat_s * SR)
                _add_at(L, pl, p); _add_at(R, pl * 0.95, p)

    _write_stereo_wav(out_path, L, R, sr=SR)
    return round(total_n / SR, 2)


BUILTIN_TRACKS = [
    {"id": "builtin-chill-lofi", "title": "Chill Lo-Fi Beat", "category": "Chill / Commentary", "bpm": 82},
    {"id": "builtin-gaming-trap", "title": "Midnight Trap", "category": "Gaming / GTA / Hype", "bpm": 132},
    {"id": "builtin-drift-phonk", "title": "Drift Phonk Pulse", "category": "Action / Gaming", "bpm": 124},
    {"id": "builtin-suspense-tension", "title": "Plot Twist Tension", "category": "Suspense / Reactions", "bpm": 96},
    {"id": "builtin-upbeat-bounce", "title": "Stream Bounce", "category": "Upbeat / IRL / Funny", "bpm": 112},
]


def _library_dir(data_dir):
    folder = Path(data_dir) / "music-library"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _manifest_path(data_dir):
    return _library_dir(data_dir) / "manifest.json"


def _load_manifest(data_dir):
    p = _manifest_path(data_dir)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def _save_manifest(data_dir, items):
    _manifest_path(data_dir).write_text(json.dumps(items, indent=2), encoding="utf-8")


def ensure_builtin_tracks(data_dir):
    """Ensure all copyright-free built-in background music tracks exist in CutVelo's local library."""
    folder = _library_dir(data_dir)
    manifest = _load_manifest(data_dir)
    by_id = {item["id"]: item for item in manifest if isinstance(item, dict) and item.get("id")}
    changed = False
    for spec in BUILTIN_TRACKS:
        tid = spec["id"]
        wav_path = folder / f"{tid}.wav"
        existing = by_id.get(tid)
        if not wav_path.is_file() or not existing or not Path(existing.get("path", "")).is_file():
            dur = _synth_track(tid, wav_path)
            by_id[tid] = {
                "id": tid,
                "title": spec["title"],
                "category": spec["category"],
                "bpm": spec["bpm"],
                "duration": dur,
                "builtin": True,
                "filename": wav_path.name,
                "path": str(wav_path),
            }
            changed = True
    # Preserve order: built-ins first, then user uploads newest first
    ordered = [by_id[s["id"]] for s in BUILTIN_TRACKS if s["id"] in by_id]
    for item in manifest:
        tid = item.get("id")
        if tid and not item.get("builtin") and Path(item.get("path", "")).is_file():
            ordered.append(item)
    if changed or len(ordered) != len(manifest):
        _save_manifest(data_dir, ordered)
    return ordered


def list_tracks(data_dir, include_builtin=True):
    if include_builtin:
        tracks = ensure_builtin_tracks(data_dir)
    else:
        manifest = _load_manifest(data_dir)
        tracks = [
            t for t in manifest
            if isinstance(t, dict) and not t.get("builtin") and t.get("id") and Path(t.get("path", "")).is_file()
        ]
        tracks.sort(key=lambda t: str(t.get("added_at", "")), reverse=True)
    return [{k: t[k] for k in ("id", "title", "category", "bpm", "duration", "builtin", "filename", "added_at") if k in t} for t in tracks]


def get_track(data_dir, track_id):
    for t in _load_manifest(data_dir):
        if isinstance(t, dict) and t.get("id") == track_id and Path(t.get("path", "")).is_file():
            return t
    if str(track_id or "").startswith("builtin-"):
        for t in ensure_builtin_tracks(data_dir):
            if t["id"] == track_id and Path(t["path"]).is_file():
                return t
    return None


def save_uploaded_track(data_dir, filename, file_storage):
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTS:
        raise ValueError("Choose an MP3, WAV, M4A, AAC, OGG, or FLAC audio file (up to 50 MB).")
    file_storage.stream.seek(0, 2)
    size = file_storage.stream.tell()
    file_storage.stream.seek(0)
    if not (0 < size <= MAX_TRACK_BYTES):
        raise ValueError("Music file must be between 1 byte and 50 MB.")
    folder = _library_dir(data_dir)
    tid = "user-" + uuid.uuid4().hex[:16]
    dest = folder / f"{tid}{ext}"
    file_storage.save(dest)
    try:
        raw = json.loads(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(dest)],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        )
        duration = float(raw.get("format", {}).get("duration", 0))
        has_audio = any(s.get("codec_type") == "audio" for s in raw.get("streams", []))
        if not has_audio or not math.isfinite(duration) or duration < 2.0:
            raise ValueError("Audio file must contain at least 2 seconds of playable audio.")
    except Exception as exc:
        dest.unlink(missing_ok=True)
        if isinstance(exc, ValueError):
            raise
        raise ValueError("Could not read this audio file. Try an MP3 or WAV file.") from None

    clean_title = re.sub(r"[_\-]+", " ", Path(filename).stem).strip()[:64] or "Custom Track"
    tracks = ensure_builtin_tracks(data_dir)
    entry = {
        "id": tid,
        "title": clean_title,
        "category": "My Uploads",
        "bpm": None,
        "duration": round(duration, 2),
        "builtin": False,
        "filename": Path(filename).name,
        "path": str(dest),
        "added_at": datetime.now(timezone.utc).isoformat(),
    }
    tracks.append(entry)
    _save_manifest(data_dir, tracks)
    return {k: entry[k] for k in ("id", "title", "category", "bpm", "duration", "builtin", "filename") if k in entry}


def save_track_bytes(data_dir, filename, raw_bytes, title=None, category="Noisy Songs", source_key=None):
    """Save raw verified audio bytes into CutVelo's Music Library, deduplicating by source_key."""
    ext = Path(filename or "track.mp3").suffix.lower() or ".mp3"
    if ext not in ALLOWED_AUDIO_EXTS:
        ext = ".mp3"
    if not raw_bytes or len(raw_bytes) > MAX_TRACK_BYTES:
        raise ValueError("Audio file must be between 1 byte and 50 MB.")
    tracks = ensure_builtin_tracks(data_dir)
    if source_key:
        for existing in tracks:
            if existing.get("source_key") == source_key and existing.get("path") and Path(existing["path"]).is_file():
                return (
                    {k: existing[k] for k in ("id", "title", "category", "bpm", "duration", "builtin", "filename") if k in existing},
                    True,
                )
    folder = _library_dir(data_dir)
    tid = "user-" + uuid.uuid4().hex[:16]
    dest = folder / f"{tid}{ext}"
    dest.write_bytes(raw_bytes)
    try:
        raw = json.loads(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(dest)],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        )
        duration = float(raw.get("format", {}).get("duration", 0))
        has_audio = any(s.get("codec_type") == "audio" for s in raw.get("streams", []))
        if not has_audio or not math.isfinite(duration) or duration < 2.0:
            raise ValueError("Audio file must contain at least 2 seconds of playable audio.")
    except Exception as exc:
        dest.unlink(missing_ok=True)
        if isinstance(exc, ValueError):
            raise
        raise ValueError("Could not read this audio file.") from None

    clean_title = (str(title or "").strip() or re.sub(r"[_\-]+", " ", Path(filename or "track").stem).strip())[:72] or "Noisy Track"
    entry = {
        "id": tid,
        "title": clean_title,
        "category": str(category or "Noisy Songs")[:40],
        "bpm": None,
        "duration": round(duration, 2),
        "builtin": False,
        "filename": Path(filename or f"{tid}{ext}").name,
        "path": str(dest),
        "source_key": source_key,
        "added_at": datetime.now(timezone.utc).isoformat(),
    }
    tracks.append(entry)
    _save_manifest(data_dir, tracks)
    return (
        {k: entry[k] for k in ("id", "title", "category", "bpm", "duration", "builtin", "filename") if k in entry},
        False,
    )


def delete_uploaded_track(data_dir, track_id):
    tracks = ensure_builtin_tracks(data_dir)
    target = next((t for t in tracks if t["id"] == track_id), None)
    if not target:
        raise ValueError("Track not found.")
    if target.get("builtin"):
        raise ValueError("Built-in CutVelo tracks cannot be deleted.")
    Path(target["path"]).unlink(missing_ok=True)
    remaining = [t for t in tracks if t["id"] != track_id]
    _save_manifest(data_dir, remaining)
    return True


def _has_audio_stream(video_path):
    try:
        raw = json.loads(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "json", str(video_path)],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
        )
        return bool(raw.get("streams"))
    except Exception:
        return True


def apply_music_to_clip(clip, data_dir, track_id, clip_volume=100, music_volume=20, music_offset=0.0, duck_under_speech=True):
    """Mix background music into a prepared clip at exact Clip% / Music% loudness without re-encoding video."""
    if not shutil.which("ffmpeg"):
        raise ValueError("FFmpeg is required to mix background music.")
    track = get_track(data_dir, track_id)
    if not track:
        raise ValueError("Selected music track was not found.")
    try:
        clip_vol = float(clip_volume)
        music_vol = float(music_volume)
        offset = float(music_offset or 0.0)
    except (TypeError, ValueError):
        raise ValueError("Enter valid numbers for clip volume, music volume, and start offset.") from None
    if not (0 <= clip_vol <= 150) or not (0 <= music_vol <= 100):
        raise ValueError("Clip volume must be 0–150% and music volume must be 0–100%.")
    if not math.isfinite(offset) or offset < 0:
        raise ValueError("Start offset must be 0 or greater.")
    if track.get("duration") and offset >= track["duration"]:
        offset = offset % max(1.0, float(track["duration"]))

    video_path = Path(clip["video"])
    if not video_path.is_file():
        raise ValueError("Clip video file is missing.")
    backup_path = video_path.parent / "video-no-music.mp4"
    if not backup_path.is_file():
        shutil.copy2(video_path, backup_path)

    info = probe(backup_path)
    duration = float(info["duration"])
    has_audio = _has_audio_stream(backup_path)

    # 100% clip = 1.0 linear; when ducking under speech scale music by 0.85, otherwise true 100% (1.0) loudness.
    clip_gain = round(clip_vol / 100.0, 4)
    music_gain = round((music_vol / 100.0) * (0.85 if duck_under_speech else 1.0), 4)
    fade_out_start = max(0.0, round(duration - 0.45, 3))

    filters = []
    if has_audio:
        filters.append(f"[0:a]aresample=48000,asetpts=PTS-STARTPTS,volume={clip_gain}[voice]")
    else:
        filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={duration:.3f}[voice]")

    filters.append(
        f"[1:a]atrim=duration={duration:.3f},asetpts=PTS-STARTPTS,aresample=48000,"
        f"loudnorm=I=-16:TP=-2:LRA=9,volume={music_gain},"
        f"afade=t=in:st=0:d=0.25,afade=t=out:st={fade_out_start:.3f}:d=0.45[bg]"
    )
    if duck_under_speech and has_audio and clip_vol > 0 and music_vol > 0:
        filters.append("[voice]asplit=2[v_main][v_sc]")
        filters.append("[bg][v_sc]sidechaincompress=threshold=0.04:ratio=3:attack=15:release=220[bg_duck]")
        filters.append(f"[v_main][bg_duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.92:level=false,atrim=duration={duration:.3f}[aout]")
    else:
        filters.append(f"[voice][bg]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.92:level=false,atrim=duration={duration:.3f}[aout]")

    out_tmp = video_path.parent / ("music-mix-" + uuid.uuid4().hex[:8] + ".mp4")
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(backup_path),
        "-stream_loop", "-1", "-ss", f"{offset:.3f}", "-i", str(track["path"]),
        "-filter_complex", ";".join(filters),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
        "-movflags", "+faststart",
        "-shortest",
        str(out_tmp),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0 or not out_tmp.is_file() or out_tmp.stat().st_size == 0:
        out_tmp.unlink(missing_ok=True)
        raise ValueError("Could not mix background music into this clip: " + (res.stderr or "")[-400:])

    # Verify mixed clip passes CutVelo's video/audio probe before swapping in.
    new_info = probe(out_tmp)
    shutil.move(str(out_tmp), str(video_path))
    return {
        "track_id": track["id"],
        "title": track["title"],
        "category": track.get("category", ""),
        "clip_volume": int(round(clip_vol)),
        "music_volume": int(round(music_vol)),
        "music_offset": round(offset, 2),
        "duck_under_speech": bool(duck_under_speech),
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "has_original_backup": True,
    }, new_info


def remove_music_from_clip(clip):
    """Restore the untouched pre-music clip video/audio."""
    video_path = Path(clip["video"])
    backup_path = video_path.parent / "video-no-music.mp4"
    if not backup_path.is_file():
        raise ValueError("No original pre-music backup exists for this clip.")
    info = probe(backup_path)
    shutil.copy2(backup_path, video_path)
    return info
