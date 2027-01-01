"""Climax Cold-Open Flash engine + synthesized copyright-free transition SFX.

Prepends a razor-sharp 1.1s-1.6s peak climax flash right at 0.0s (with subtle punch-zoom,
contrasty pop, clean centered ASCII teaser pill, 3-frame white snap flash, and a procedural
whoosh-snap / sub-boom / record-scratch SFX) before snapping straight into 0.0s of the setup.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import wave

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from content import probe
from media_tools import ensure_media_tools

SR = 48000

SFX_STYLES = (
    {"id": "whoosh_snap", "name": "Whoosh Snap", "summary": "Rising air whoosh + tight percussive snap right on the cut."},
    {"id": "sub_boom", "name": "Sub Boom Impact", "summary": "Deep cinematic bass hit + riser for high-stakes spectacle moments."},
    {"id": "record_scratch", "name": "Record Scratch", "summary": "Cheeky vinyl chirp + pop for funny / WTF reaction moments."},
)
VALID_SFX_IDS = frozenset(s["id"] for s in SFX_STYLES)


def _ffmpeg():
    ensure_media_tools()
    path = shutil.which("ffmpeg")
    if not path:
        raise ValueError("FFmpeg is required for Climax Cold-Open Flash.")
    return path


def _is_cloud():
    if os.name == "nt":
        return False
    if str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes"):
        return False
    return bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))


def _write_stereo_wav(path: Path, mono_or_lr, sr: int = SR):
    if isinstance(mono_or_lr, tuple):
        left, right = mono_or_lr
    else:
        left = right = mono_or_lr
    peak = max(float(np.max(np.abs(left))), float(np.max(np.abs(right))), 1e-6)
    scale = 0.88 / peak
    l16 = np.clip(left * scale * 32767.0, -32767, 32767).astype("<i2")
    r16 = np.clip(right * scale * 32767.0, -32767, 32767).astype("<i2")
    interleaved = np.empty(len(l16) * 2, dtype="<i2")
    interleaved[0::2] = l16
    interleaved[1::2] = r16
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(interleaved.tobytes())


def _bandpass_fft(sig: np.ndarray, lo_hz: float, hi_hz: float, sr: int = SR) -> np.ndarray:
    freqs = np.fft.rfftfreq(len(sig), d=1.0 / sr)
    spec = np.fft.rfft(sig)
    hp = 1.0 / np.sqrt(1.0 + (max(20.0, lo_hz) / np.maximum(freqs, 1.0)) ** 4)
    lp = 1.0 / np.sqrt(1.0 + (freqs / max(lo_hz + 50.0, hi_hz)) ** 4)
    return np.fft.irfft(spec * hp * lp, n=len(sig))


def ensure_cold_open_sfx(data_dir, style_id: str = "whoosh_snap") -> tuple[Path, float]:
    """Synthesize (if missing) a crisp copyright-free transition SFX WAV.

    Returns (wav_path, impact_offset_sec) where impact_offset_sec is the exact peak hit
    timestamp inside the WAV so the caller can align it directly to the cold-open cut boundary.
    """
    sid = str(style_id or "whoosh_snap").strip().lower()
    if sid not in VALID_SFX_IDS:
        sid = "whoosh_snap"
    folder = Path(data_dir) / "cold-open-sfx"
    folder.mkdir(parents=True, exist_ok=True)
    wav_path = folder / f"{sid}_v1.wav"
    impact_offset = 0.42 if sid != "record_scratch" else 0.30
    if wav_path.is_file() and wav_path.stat().st_size > 8000:
        return wav_path, impact_offset

    rng = np.random.default_rng(20261214 + sum(ord(c) for c in sid))

    if sid == "sub_boom":
        total_dur = 1.15
        n = int(SR * total_dur)
        t = np.arange(n, dtype=np.float64) / SR
        hit = impact_offset
        out = np.zeros(n, dtype=np.float64)
        # Rising air sweep before hit
        pre = t < hit
        pre_u = np.clip(t[pre] / hit, 0.0, 1.0)
        noise = _bandpass_fft(rng.standard_normal(int(np.sum(pre))), 320.0, 2600.0)
        out[pre] += noise * (pre_u ** 2.4) * 0.48
        # Rising tonal tension
        f_rise = 110.0 + 340.0 * (pre_u ** 2.0)
        out[pre] += np.sin(2.0 * np.pi * np.cumsum(f_rise) / SR) * (pre_u ** 1.8) * 0.22
        # Deep sub-bass boom right at hit
        post = t >= hit
        dt = t[post] - hit
        f_sub = 44.0 + 95.0 * np.exp(-dt / 0.045)
        sub = np.sin(2.0 * np.pi * np.cumsum(f_sub) / SR) * np.exp(-dt / 0.24)
        # Crisp transient click/punch at impact
        punch_noise = _bandpass_fft(rng.standard_normal(int(np.sum(post))), 600.0, 5200.0)
        punch = punch_noise * np.exp(-dt / 0.025) * 0.55
        out[post] += sub * 0.92 + punch
        _write_stereo_wav(wav_path, (out, out * 0.98))

    elif sid == "record_scratch":
        total_dur = 0.72
        n = int(SR * total_dur)
        t = np.arange(n, dtype=np.float64) / SR
        hit = impact_offset
        out = np.zeros(n, dtype=np.float64)
        # Fast upward-then-downward vinyl chirp ending right at hit
        pre = t < hit
        u = np.clip(t[pre] / hit, 0.0, 1.0)
        freq = 420.0 + 1450.0 * np.sin(np.pi * (u ** 0.85))
        phase = 2.0 * np.pi * np.cumsum(freq) / SR
        chirp = (np.sin(phase) * 0.55 + np.sin(2.0 * phase) * 0.30 + np.sin(3.0 * phase) * 0.15)
        grit = _bandpass_fft(rng.standard_normal(int(np.sum(pre))), 1100.0, 4800.0) * 0.28
        env = np.sin(np.pi * u) ** 0.65
        out[pre] = (chirp + grit) * env * 0.78
        # Tight pop-snap right on the cut
        post = t >= hit
        dt = t[post] - hit
        pop_f = 95.0 + 240.0 * np.exp(-dt / 0.014)
        pop = np.sin(2.0 * np.pi * np.cumsum(pop_f) / SR) * np.exp(-dt / 0.055)
        snap = _bandpass_fft(rng.standard_normal(int(np.sum(post))), 900.0, 6000.0) * np.exp(-dt / 0.018) * 0.42
        out[post] = pop * 0.75 + snap
        _write_stereo_wav(wav_path, (out, out * 0.96))

    else:  # whoosh_snap
        total_dur = 0.95
        n = int(SR * total_dur)
        t = np.arange(n, dtype=np.float64) / SR
        hit = impact_offset
        out = np.zeros(n, dtype=np.float64)
        # Airy whoosh sweep peaking at hit
        pre = t < hit
        u = np.clip(t[pre] / hit, 0.0, 1.0)
        low_whoosh = _bandpass_fft(rng.standard_normal(int(np.sum(pre))), 180.0, 1600.0)
        high_whoosh = _bandpass_fft(rng.standard_normal(int(np.sum(pre))), 1400.0, 6200.0)
        out[pre] = low_whoosh * (u ** 1.5) * 0.45 + high_whoosh * (u ** 3.0) * 0.62
        # Tight percussive snap + short sub thump on transition
        post = t >= hit
        dt = t[post] - hit
        thump_f = 55.0 + 135.0 * np.exp(-dt / 0.025)
        thump = np.sin(2.0 * np.pi * np.cumsum(thump_f) / SR) * np.exp(-dt / 0.11)
        tail = _bandpass_fft(rng.standard_normal(int(np.sum(post))), 700.0, 5400.0) * np.exp(-dt / 0.045) * 0.55
        out[post] = thump * 0.85 + tail
        _write_stereo_wav(wav_path, (out, out * 0.97))

    return wav_path, impact_offset


def _load_bold_font(size: int):
    for cand in (
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/seguibl.ttf",
    ):
        if Path(cand).is_file():
            return ImageFont.truetype(cand, size)
    return ImageFont.load_default()


def render_cold_open_badge_png(text: str, out_path: Path, width: int = 1080) -> dict | None:
    """Render a crisp, scroll-stopping centered dopamine teaser pill (pure ASCII, zero emoji tofu)."""
    clean = re.sub(r"[^\x20-\x7E]", "", str(text or "")).strip().upper()
    clean = re.sub(r"\s+", " ", clean)[:44]
    if not clean:
        return None

    # Wrap cleanly into at most 2 tight lines
    words = clean.split()
    lines = []
    cur = ""
    max_chars = 22
    for w in words:
        cand = f"{cur} {w}".strip()
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    lines = lines[:2]

    scale = width / 1080.0
    font_size = max(28, int(round(58 * scale)))
    font = _load_bold_font(font_size)
    max_text_w = int(round(width * 0.82))
    dummy = ImageDraw.Draw(Image.new("RGBA", (16, 16)))

    while font_size > 26:
        widths = [dummy.textbbox((0, 0), ln, font=font)[2] for ln in lines]
        if max(widths) <= max_text_w:
            break
        font_size -= 3
        font = _load_bold_font(font_size)

    pad_x = int(round(36 * scale))
    pad_y = int(round(22 * scale))
    line_gap = int(round(12 * scale))
    bboxes = [dummy.textbbox((0, 0), ln, font=font) for ln in lines]
    line_ws = [b[2] - b[0] for b in bboxes]
    line_hs = [b[3] - b[1] for b in bboxes]
    box_w = min(int(width * 0.90), max(line_ws) + pad_x * 2)
    box_h = sum(line_hs) + line_gap * (len(lines) - 1) + pad_y * 2
    border = max(3, int(round(5 * scale)))
    shadow_pad = int(round(14 * scale))

    img_w = box_w + shadow_pad * 2
    img_h = box_h + shadow_pad * 2
    img = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    radius = int(round(22 * scale))

    # Subtle drop shadow
    draw.rounded_rectangle(
        [shadow_pad, shadow_pad + int(6 * scale), shadow_pad + box_w, shadow_pad + box_h + int(6 * scale)],
        radius=radius,
        fill=(0, 0, 0, 155),
    )
    # High-contrast dark slate pill with electric yellow border (#FFE600)
    draw.rounded_rectangle(
        [shadow_pad, shadow_pad, shadow_pad + box_w, shadow_pad + box_h],
        radius=radius,
        fill=(14, 16, 22, 232),
        outline=(255, 230, 0, 255),
        width=border,
    )

    y_cur = shadow_pad + pad_y
    for idx, (ln, lw, lh, bb) in enumerate(zip(lines, line_ws, line_hs, bboxes)):
        x_txt = shadow_pad + (box_w - lw) // 2 - bb[0]
        y_txt = y_cur - bb[1]
        # Accent line 2 in electric yellow when 2 lines, else bright white
        color = (255, 230, 0, 255) if (len(lines) > 1 and idx == 1) else (255, 255, 255, 255)
        draw.text((x_txt, y_txt), ln, font=font, fill=color, stroke_width=max(2, int(round(3 * scale))), stroke_fill=(0, 0, 0, 255))
        y_cur += lh + line_gap

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return {"path": str(out_path), "width": img_w, "height": img_h}


def auto_detect_climax_window(video_path: Path, clip_duration: float | None = None, teaser_dur: float = 1.35) -> tuple[float, float]:
    """Find the highest-energy 1.35s audio/action climax in the back two-thirds of a clip."""
    info = probe(video_path)
    dur = float(clip_duration or info.get("duration") or 15.0)
    win = max(1.0, min(1.6, float(teaser_dur)))
    if dur < 5.5:
        st = max(1.5, dur - win - 0.3)
        return round(st, 3), round(min(dur - 0.1, st + win), 3)

    ffmpeg = _ffmpeg()
    raw = subprocess.check_output(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
        timeout=30,
    )
    samples = np.frombuffer(raw, dtype=np.float32)
    hop = 800  # 0.1s frames
    if len(samples) < hop * 20:
        st = round(dur * 0.58, 3)
        return st, round(min(dur - 0.2, st + win), 3)

    n_frames = len(samples) // hop
    rms = np.sqrt(np.mean(samples[: n_frames * hop].reshape(n_frames, hop) ** 2, axis=1) + 1e-9)
    # Search between 38% and 88% of clip so we flash a real later climax, never the opening
    lo_i = max(int(3.2 * 10), int(n_frames * 0.38))
    hi_i = max(lo_i + 1, min(n_frames - int(win * 10) - 2, int(n_frames * 0.88)))
    w_frames = max(10, int(round(win * 10)))
    best_i = lo_i
    best_score = -1.0
    for i in range(lo_i, hi_i):
        seg = rms[i : i + w_frames]
        # Favor both loud energy AND dynamic spikes (explosions, yelling, laughs, action hits)
        score = float(np.mean(seg) * 0.65 + np.max(seg) * 0.35)
        if score > best_score:
            best_score = score
            best_i = i
    st = round(best_i / 10.0, 3)
    return st, round(min(dur - 0.15, st + win), 3)


def apply_cold_open_to_file(
    src_video,
    out_video,
    cold_open_start: float | None = None,
    cold_open_end: float | None = None,
    teaser_text: str = "",
    sfx_style: str = "whoosh_snap",
    data_dir=None,
    zoom: float = 1.07,
    flash_dur: float = 0.11,
):
    """Prepend a 1.1s-1.6s Climax Cold-Open Flash + synthesized transition SFX to a vertical MP4."""
    ffmpeg = _ffmpeg()
    src_path = Path(src_video)
    out_path = Path(out_video)
    if not src_path.is_file():
        raise ValueError("Source video file is missing.")

    info = probe(src_path)
    dur = float(info.get("duration") or 0.0)
    if dur < 4.0:
        raise ValueError("Clip must be at least 4 seconds long for a Climax Cold-Open Flash.")

    width = max(360, (int(info.get("width") or 1080) // 2) * 2)
    height = max(640, (int(info.get("height") or 1920) // 2) * 2)
    cloud = _is_cloud()
    fps = 30
    if not cloud:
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

    if cold_open_start is None or cold_open_end is None:
        co_start, co_end = auto_detect_climax_window(src_path, clip_duration=dur)
    else:
        co_start = max(1.5, min(dur - 1.2, float(cold_open_start)))
        co_end = max(co_start + 1.0, min(dur - 0.08, float(cold_open_end)))
        if co_end - co_start > 2.65:
            co_end = co_start + 2.4
    co_dur = round(co_end - co_start, 3)

    use_sfx = str(sfx_style or "whoosh_snap").strip().lower() != "none"

    with tempfile.TemporaryDirectory(prefix="cutvelo_coldopen_") as tmp_s:
        tmp = Path(tmp_s)
        sfx_wav = None
        impact_offset = 0.0
        if use_sfx:
            sfx_root = Path(data_dir) if data_dir else tmp
            sfx_wav, impact_offset = ensure_cold_open_sfx(sfx_root, style_id=sfx_style)

        badge_png = tmp / "cold-open-badge.png"
        badge_info = render_cold_open_badge_png(teaser_text, badge_png, width=width) if str(teaser_text or "").strip() else None

        # Video filter:
        # Use TWO separate inputs: input 0 = seeked cold-open slice (-ss co_start -t co_dur),
        # input 1 = full main clip. This prevents FFmpeg concat from buffering 300-600 MB of
        # decoded main-clip frames in RAM while waiting for a single input to seek to co_start!
        z_amt = max(1.02, min(1.16, float(zoom)))
        up_w = int(round(width * z_amt / 2.0)) * 2
        up_h = int(round(height * z_amt / 2.0)) * 2
        flash_st = max(0.2, co_dur - max(0.06, float(flash_dur)))
        flash_span = max(0.05, co_dur - flash_st)

        sfx_in_idx = 2 if use_sfx else None
        badge_in_idx = (3 if use_sfx else 2) if badge_info else None
        fc = [
            f"[0:v]setpts=PTS-STARTPTS,"
            f"fps={fps},scale={up_w}:{up_h}:flags=lanczos,crop={width}:{height}:(iw-ow)/2:(ih-oh)/2,setsar=1,"
            f"eq=contrast=1.08:saturation=1.12:brightness='if(gte(t,{flash_st:.3f}),0.65*(t-{flash_st:.3f})/{flash_span:.3f},0.02)':eval=frame[co_base]",
        ]
        co_label = "[co_base]"
        if badge_info:
            # Clean TikTok-safe top zone (16% = ~307px on 1920h) — never blocks subjects' faces
            badge_y = int(round(height * 0.16))
            fc.append(f"[{badge_in_idx}:v]format=rgba[bdg]")
            fc.append(f"{co_label}[bdg]overlay=(W-w)/2:{badge_y}:shortest=1[co_v]")
            co_label = "[co_v]"

        fc.append(
            f"[1:v]setpts=PTS-STARTPTS,fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
            f"eq=brightness='if(lt(t,0.08),0.55*(1-t/0.08),0)':eval=frame[main_v]"
        )
        fc.append(f"{co_label}[main_v]concat=n=2:v=1:a=0[vout]")

        # Audio filter:
        # Concat [co_a] (input 0) + [main_a] (input 1), then optionally mix synthesized transition SFX.
        total_dur = round(co_dur + dur, 3)

        fc.append(
            f"[0:a]asetpts=PTS-STARTPTS,"
            f"aresample={SR},aformat=channel_layouts=stereo,volume=0.88,"
            f"afade=t=in:st=0:d=0.02,afade=t=out:st={max(0.05, co_dur - 0.04):.3f}:d=0.04[co_a]"
        )
        fc.append(
            f"[1:a]asetpts=PTS-STARTPTS,aresample={SR},aformat=channel_layouts=stereo,"
            f"afade=t=in:st=0:d=0.025[main_a]"
        )
        if use_sfx:
            sfx_delay_ms = max(0, int(round((co_dur - impact_offset) * 1000)))
            sfx_trim_start = max(0.0, round(impact_offset - co_dur, 3))
            fc.append("[co_a][main_a]concat=n=2:v=0:a=1[base_a]")
            sfx_delay_flt = f"adelay={sfx_delay_ms}|{sfx_delay_ms}," if sfx_delay_ms > 0 else ""
            fc.append(
                f"[{sfx_in_idx}:a]atrim=start={sfx_trim_start:.3f},asetpts=PTS-STARTPTS,"
                f"aresample={SR},aformat=channel_layouts=stereo,volume=0.72,{sfx_delay_flt}"
                f"apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f}[sfx_a]"
            )
            fc.append(
                "[base_a][sfx_a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                "alimiter=limit=0.92:level=false[aout]"
            )
        else:
            fc.append("[co_a][main_a]concat=n=2:v=0:a=1,alimiter=limit=0.92:level=false[aout]")

        fc_file = tmp / "coldopen_fc.txt"
        fc_file.write_text(";\n".join(fc), encoding="utf-8")

        temp_out = out_path.parent / f"{out_path.stem}.coldopen.tmp.mp4"
        preset = "ultrafast" if cloud else "fast"
        crf = "22" if cloud else "17"
        cloud_in = ["-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1"] if cloud else []
        cloud_enc = ["-x264-params", "rc-lookahead=0:sync-lookahead=0:bframes=0:ref=1:threads=1:me=dia:subme=1", "-max_muxing_queue_size", "128", "-threads", "1"] if cloud else []

        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            *cloud_in,
            "-ss", f"{co_start:.3f}", "-t", f"{co_dur:.3f}", "-i", str(src_path),
            "-i", str(src_path),
        ]
        if use_sfx:
            cmd += ["-i", str(sfx_wav)]
        if badge_info:
            cmd += ["-loop", "1", "-t", f"{co_dur:.3f}", "-i", str(badge_png)]
        from media_tools import filter_complex_script_flag
        cmd += [
            filter_complex_script_flag(ffmpeg), str(fc_file),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", preset, "-crf", crf,
            "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            *cloud_enc,
            "-c:a", "aac", "-b:a", "256k" if not cloud else "192k", "-ar", str(SR), "-ac", "2",
            "-movflags", "+faststart",
            str(temp_out),
        ]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        co_timeout = 600 if width >= 2160 else 240
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=co_timeout, creationflags=flags)
        if proc.returncode != 0 or not temp_out.is_file():
            temp_out.unlink(missing_ok=True)
            raise ValueError(f"Cold-Open Flash render failed: {(proc.stderr or '')[:260]}")
        os.replace(temp_out, out_path)

    new_info = probe(out_path)
    meta = {
        "enabled": True,
        "cold_open_start": round(co_start, 2),
        "cold_open_end": round(co_end, 2),
        "cold_open_duration": round(co_dur, 2),
        "teaser_text": re.sub(r"[^\x20-\x7E]", "", str(teaser_text or "")).strip().upper()[:44],
        "sfx_style": "none" if not use_sfx else (sfx_style if sfx_style in VALID_SFX_IDS else "whoosh_snap"),
        "applied_at": datetime.now(timezone.utc).isoformat(),
    }
    return meta, new_info
