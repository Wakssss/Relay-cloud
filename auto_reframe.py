"""Active-Speaker & Hybrid Blended-BG Reframing for CutVelo (FFmpeg + NumPy, Render 512MB RAM-safe).

Designed specifically for podcasts, interviews, and multi-subject landscape videos:
1. Detects distinct speaker head/face regions (left / center / right) without being fooled by
   larger skin/clothing areas or silent listeners nodding.
2. Tracks lower-face lip/jaw micro-motion (subtracting global head-nod motion) correlated with
   real speech-band audio energy (280–3400 Hz RMS) so the 9:16 crop locks onto the person
   ACTUALLY TALKING.
3. Automatically intertwines tight 9:16 Active-Speaker shots with Full-Frame + Blended Ambient BG
   shots during 2-person banter, reactions, crosstalk, or wide establishing beats.
4. Detects pre-existing burned-in side text/graphics near 9:16 crop seams.
"""

from __future__ import annotations

import os
import subprocess
import numpy as np


def _color_hist(rgb: np.ndarray) -> np.ndarray:
    """Lightweight 4x4x4 RGB histogram normalized to unit length for fast camera-cut detection."""
    q = (rgb >> 6).astype(np.int32)
    bins = q[:, :, 0] * 16 + q[:, :, 1] * 4 + q[:, :, 2]
    h = np.bincount(bins.ravel(), minlength=64).astype(np.float32)
    norm = float(np.linalg.norm(h))
    return h / norm if norm > 1e-6 else h


def _skin_mask(rgb: np.ndarray) -> np.ndarray:
    """YCbCr skin-tone probability mask (float32 0/1)."""
    r = rgb[:, :, 0].astype(np.float32)
    g = rgb[:, :, 1].astype(np.float32)
    b = rgb[:, :, 2].astype(np.float32)
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    # Reject clipped pure white/black highlights so lamps/walls don't trigger skin
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    return (
        (cb >= 77.0) & (cb <= 127.0)
        & (cr >= 133.0) & (cr <= 173.0)
        & (luma >= 35.0) & (luma <= 242.0)
    ).astype(np.float32)


def _frame_profile(rgb: np.ndarray, prev_gray: np.ndarray | None = None):
    """Fallback single-frame horizontal salience profile (used for single-subject/action shots)."""
    h, w, _ = rgb.shape
    r = rgb[:, :, 0].astype(np.float32)
    g = rgb[:, :, 1].astype(np.float32)
    b = rgb[:, :, 2].astype(np.float32)
    gray = 0.299 * r + 0.587 * g + 0.114 * b

    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edges = gx + gy

    skin = _skin_mask(rgb)
    # Weight upper 68% where faces live, de-emphasizing torso/table/arms
    y_weight = np.linspace(1.40, 0.25, h, dtype=np.float32)[:, None]
    skin_score = (skin * y_weight).mean(axis=0)

    if prev_gray is not None:
        motion_score = np.abs(gray - prev_gray).mean(axis=0) / 255.0
    else:
        motion_score = np.zeros(w, dtype=np.float32)

    edge_score = edges.mean(axis=0) / 255.0
    xs = np.linspace(0.0, 100.0, w, dtype=np.float32)
    center_bias = 0.04 * np.exp(-0.5 * ((xs - 50.0) / 28.0) ** 2)

    profile = skin_score * 2.2 + motion_score * 2.1 + edge_score * 0.85 + center_bias
    active = skin_score * 2.2 + motion_score * 2.1

    act_peak = float(active.max()) if active.size else 0.0
    if act_peak > 0.04:
        strong = np.where(active >= act_peak * 0.42)[0]
        spread = float((strong[-1] - strong[0]) / max(1, w - 1)) if strong.size >= 2 else 0.0
    else:
        spread = 0.0

    total = float(profile.sum())
    if total <= 1e-6:
        return 50.0, spread, gray, profile, skin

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
    return max(8.0, min(92.0, cx)), spread, gray, profile, skin


def _frame_subject_x(rgb: np.ndarray, prev_gray: np.ndarray | None = None):
    """Backwards-compatible helper returning (cx_percent, gray)."""
    cx, _, gray, _, _ = _frame_profile(rgb, prev_gray)
    return cx, gray


def _extract_speech_envelope(video_path, start: float, duration: float, n_frames: int) -> np.ndarray:
    """Extract speech-band (280–3400 Hz) RMS energy aligned to the sampled video frames."""
    if n_frames <= 0:
        return np.zeros(0, dtype=np.float32)
    sr = 4000
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "1",
        "-ss", f"{float(start):.3f}", "-t", f"{float(duration):.3f}", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", str(sr),
        "-af", "highpass=f=280,lowpass=f=3400",
        "-f", "f32le", "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=25,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if proc.returncode != 0 or len(proc.stdout) < 400:
            return np.ones(n_frames, dtype=np.float32)
        audio = np.frombuffer(proc.stdout, dtype=np.float32)
        if audio.size < n_frames:
            return np.ones(n_frames, dtype=np.float32)
        # Split into n_frames equal bins and compute RMS per frame
        usable = (audio.size // n_frames) * n_frames
        rms = np.sqrt(np.mean(audio[:usable].reshape((n_frames, -1)) ** 2, axis=1) + 1e-10).astype(np.float32)
        p95 = float(np.percentile(rms, 95))
        if p95 <= 1e-5:
            return np.zeros(n_frames, dtype=np.float32)
        return np.clip(rms / p95, 0.0, 1.5).astype(np.float32)
    except Exception:
        return np.ones(n_frames, dtype=np.float32)


def _detect_speaker_faces(avg_skin: np.ndarray, avg_gray: np.ndarray) -> list[dict]:
    """Locate 1..3 distinct speaker face bounding boxes in the upper 72% of a continuous shot.

    Uses head-height skin clustering (capping vertical extent so bare arms/shoulders/chest never
    inflate a listener's score) and enforces horizontal separation (>= 20% frame width).
    """
    h, w = avg_skin.shape
    # Faces sit in y=[0.04h .. 0.72h]; upper rows carry heads, lower rows carry hands/tables
    y_top = max(1, int(h * 0.04))
    y_bot = min(h, int(h * 0.72))
    upper_skin = avg_skin[y_top:y_bot, :]

    # Smooth vertically & horizontally to find compact head blobs
    col_profile = upper_skin.mean(axis=0)
    win = max(5, int(w * 0.07))
    smooth_x = np.convolve(col_profile, np.ones(win, dtype=np.float32) / win, mode="same")

    peak_global = float(smooth_x.max()) if smooth_x.size else 0.0
    if peak_global < 0.025:
        return []

    # Greedy non-maximum suppression to find up to 3 distinct horizontal speaker centers
    min_sep = max(12, int(w * 0.20))
    margin_x = max(4, int(w * 0.05))
    work = smooth_x.copy()
    work[:margin_x] = 0.0
    work[w - margin_x :] = 0.0

    peaks: list[int] = []
    for _ in range(3):
        idx = int(np.argmax(work))
        val = float(work[idx])
        if val < max(0.022, peak_global * 0.24):
            break
        peaks.append(idx)
        lo = max(0, idx - min_sep)
        hi = min(w, idx + min_sep + 1)
        work[lo:hi] = 0.0

    peaks.sort()
    faces: list[dict] = []
    half_search = max(8, int(w * 0.11))
    for px in peaks:
        sx0 = max(0, px - half_search)
        sx1 = min(w, px + half_search + 1)
        band = upper_skin[:, sx0:sx1]
        row_energy = band.mean(axis=1)
        r_peak = float(row_energy.max()) if row_energy.size else 0.0
        if r_peak < 0.04:
            continue
        # Find the UPPER-MOST continuous vertical skin cluster (= head, not chest/hands below!)
        active_rows = np.where(row_energy >= r_peak * 0.32)[0]
        if active_rows.size < 3:
            continue
        r0 = int(active_rows[0])
        # Walk downward from r0 while skin stays present, capping head height to <= 38% of frame height
        max_head_h = max(14, int(h * 0.36))
        r1 = r0
        gap = 0
        for rr in range(r0, min(band.shape[0], r0 + max_head_h)):
            if row_energy[rr] >= r_peak * 0.22:
                r1 = rr
                gap = 0
            else:
                gap += 1
                if gap >= 3 and (r1 - r0) >= max(8, int(h * 0.10)):
                    break
        face_h = max(10, r1 - r0 + 1)
        # Re-center horizontally strictly inside the detected head box
        head_patch = upper_skin[r0 : r0 + face_h, sx0:sx1]
        col_w = head_patch.mean(axis=0)
        c_sum = float(col_w.sum())
        if c_sum > 1e-6:
            local_cx = float((np.arange(sx0, sx1, dtype=np.float32) * col_w).sum() / c_sum)
        else:
            local_cx = float(px)

        # Typical head width ≈ 0.72 * face_h * (w/h aspect adjusted = pixel-square ratio)
        face_w = max(10, min(int(w * 0.22), int(round(face_h * 0.78))))
        fx0 = max(0, int(round(local_cx - face_w * 0.5)))
        fx1 = min(w, fx0 + face_w)
        fy0 = y_top + r0
        fy1 = min(h, fy0 + face_h)
        cx_pct = round(max(12.0, min(88.0, (0.5 * (fx0 + fx1) / max(1, w)) * 100.0)), 1)

        # Define Mouth/Jaw ROI (lower 42% of head, inner 62% width) vs Upper-Head ROI (top 40% of head)
        m_y0 = min(fy1 - 2, fy0 + int(round((fy1 - fy0) * 0.54)))
        m_y1 = min(h, fy0 + int(round((fy1 - fy0) * 0.98)))
        m_pad = max(1, int(round((fx1 - fx0) * 0.19)))
        m_x0 = min(fx1 - 2, fx0 + m_pad)
        m_x1 = max(m_x0 + 2, fx1 - m_pad)

        u_y0 = fy0
        u_y1 = max(fy0 + 2, fy0 + int(round((fy1 - fy0) * 0.44)))

        faces.append({
            "cx": cx_pct,
            "box": (fx0, fy0, fx1, fy1),
            "mouth": (m_x0, m_y0, m_x1, m_y1),
            "upper": (fx0, u_y0, fx1, u_y1),
            "skin_mass": round(float(head_patch.mean()), 4),
        })

    return faces


def _score_multi_speaker_shot(
    grp: list[dict],
    faces: list[dict],
    speech_env: np.ndarray,
    fps: float,
    t0: float,
    t1: float,
    allow_hybrid_wide: bool = True,
) -> list[dict]:
    """Track which speaker is ACTUALLY TALKING across a multi-speaker shot and emit clean cuts
    intertwining active-speaker 9:16 crops with Full-Frame + Blended BG on crosstalk/reactions."""
    n = len(grp)
    k = len(faces)
    if n < 3 or k < 2:
        cx = faces[0]["cx"] if faces else 50.0
        return [{"t0": t0, "t1": t1, "x": cx, "mode": "tight", "speaker": 0}]

    # Compute per-frame net mouth/jaw speech activity for each speaker:
    # mouth_delta - 0.80 * upper_head_delta strips out silent nods, leans & camera shake!
    mouth_act = np.zeros((k, n), dtype=np.float32)
    upper_act = np.zeros((k, n), dtype=np.float32)
    mouth_var = np.zeros((k, n), dtype=np.float32)

    for i in range(1, n):
        g_cur = grp[i]["gray"]
        g_prev = grp[i - 1]["gray"]
        diff = np.abs(g_cur - g_prev) / 255.0
        for s_idx, f in enumerate(faces):
            mx0, my0, mx1, my1 = f["mouth"]
            ux0, uy0, ux1, uy1 = f["upper"]
            m_patch_diff = diff[my0:my1, mx0:mx1]
            u_patch_diff = diff[uy0:uy1, ux0:ux1]
            m_energy = float(m_patch_diff.mean()) if m_patch_diff.size else 0.0
            # Also track top-30% peak pixel change inside mouth (lips are a small part of mouth ROI!)
            m_peak = float(np.percentile(m_patch_diff, 80)) if m_patch_diff.size else 0.0
            u_energy = float(u_patch_diff.mean()) if u_patch_diff.size else 0.0
            u_peak = float(np.percentile(u_patch_diff, 80)) if u_patch_diff.size else 0.0

            # Net lip activity: rewards crisp localized mouth change while penalizing whole-head nodding
            raw_lip = (0.55 * m_energy + 0.45 * m_peak)
            raw_nod = (0.55 * u_energy + 0.45 * u_peak)
            net_lip = max(0.0, raw_lip - 0.78 * raw_nod)

            # Frame-to-frame mouth contrast change (open mouth dark cavity vs closed lips)
            m_cur_std = float(g_cur[my0:my1, mx0:mx1].std()) / 255.0 if m_patch_diff.size else 0.0
            m_prev_std = float(g_prev[my0:my1, mx0:mx1].std()) / 255.0 if m_patch_diff.size else 0.0

            mouth_act[s_idx, i] = net_lip + 0.65 * abs(m_cur_std - m_prev_std)
            upper_act[s_idx, i] = raw_nod
            mouth_var[s_idx, i] = m_cur_std

    # Slice speech envelope aligned to this shot
    shot_audio = np.array(
        [float(speech_env[s["idx"]]) if s["idx"] < speech_env.size else 1.0 for s in grp],
        dtype=np.float32,
    )
    speech_floor = max(0.10, float(np.percentile(shot_audio, 22)) * 0.7)
    voice_gate = np.where(shot_audio >= speech_floor, np.clip(shot_audio, 0.25, 1.3), 0.08).astype(np.float32)

    # Gate mouth activity by real voice energy so silent lip-licking/sipping never wins
    gated_act = mouth_act * voice_gate[None, :]

    # Evaluate sliding windows (~1.1s window, step ~0.45s) to decide active speaker vs blended 2-shot
    win_f = max(4, int(round(1.1 * fps)))
    step_f = max(2, int(round(0.45 * fps)))
    min_hold = 1.65  # Rock-steady hold so camera never jitters or ping-pongs

    segments: list[dict] = []
    cur_mode = None
    cur_speaker = -1
    cur_start = t0
    last_switch_t = t0

    for i0 in range(0, n, step_f):
        i1 = min(n, i0 + win_f)
        if i1 - i0 < 2:
            break
        seg_t = float(grp[i0]["t"])
        scores = np.zeros(k, dtype=np.float32)
        a_win = shot_audio[i0:i1]
        a_std = float(a_win.std())
        for s_idx in range(k):
            v_win = gated_act[s_idx, i0:i1]
            base = float(v_win.mean())
            # Boost when mouth movement rhythm correlates positively with speech envelope modulation
            corr_bonus = 1.0
            if a_std > 0.05 and float(v_win.std()) > 1e-4 and v_win.size >= 4:
                c = float(np.corrcoef(v_win, a_win)[0, 1])
                if np.isfinite(c) and c > 0.15:
                    corr_bonus = 1.0 + min(0.55, c * 0.65)
            scores[s_idx] = base * corr_bonus

        order = np.argsort(scores)[::-1]
        best_i = int(order[0])
        second_i = int(order[1])
        best_sc = float(scores[best_i])
        second_sc = float(scores[second_i])
        mean_voice = float(a_win.mean())

        # Decide target state:
        # - Clear solo active speaker -> tight 9:16 crop locked on best_i
        # - Simultaneous crosstalk / mutual laughter / low-clarity wide reaction -> Full-Frame Blended BG!
        if best_sc < 0.0022:
            # Neither face shows clear speech lip-motion right now (silence/pause/reaction)
            if cur_speaker >= 0 and mean_voice >= speech_floor:
                target_mode, target_sp = "tight", cur_speaker
            else:
                target_mode = "wide" if allow_hybrid_wide else "tight"
                target_sp = -1 if target_mode == "wide" else (cur_speaker if cur_speaker >= 0 else best_i)
        elif allow_hybrid_wide and second_sc >= best_sc * 0.74 and second_sc >= 0.0045:
            # Both speakers actively moving lips / laughing / talking over each other -> Blended Full-Frame!
            target_mode, target_sp = "wide", -1
        elif best_sc >= max(0.0025, second_sc * 1.28):
            target_mode, target_sp = "tight", best_i
        else:
            # Borderline — keep current speaker if we already have one locked, else blended full-frame
            if cur_mode is not None:
                target_mode, target_sp = cur_mode, cur_speaker
            else:
                target_mode = "wide" if allow_hybrid_wide else "tight"
                target_sp = -1 if target_mode == "wide" else best_i

        if cur_mode is None:
            cur_mode, cur_speaker = target_mode, target_sp
            cur_start = t0
            last_switch_t = t0
            continue

        changed = (target_mode != cur_mode) or (target_mode == "tight" and target_sp != cur_speaker)
        if changed and (seg_t - last_switch_t) >= min_hold:
            # Require stronger dominance to steal the camera away from an already-locked active speaker
            allow_switch = True
            if cur_mode == "tight" and target_mode == "tight" and cur_speaker >= 0:
                cur_sc = float(scores[cur_speaker])
                if best_sc < cur_sc * 1.42:
                    allow_switch = False
            if allow_switch:
                seg_x = 50.0 if cur_mode == "wide" else faces[max(0, cur_speaker)]["cx"]
                segments.append({
                    "t0": round(cur_start, 3),
                    "t1": round(seg_t, 3),
                    "x": round(seg_x, 1),
                    "mode": cur_mode,
                    "speaker": cur_speaker,
                })
                cur_mode, cur_speaker = target_mode, target_sp
                cur_start = seg_t
                last_switch_t = seg_t

    if cur_mode is None:
        cur_mode = "wide" if allow_hybrid_wide else "tight"
        cur_speaker = -1 if cur_mode == "wide" else 0
    end_x = 50.0 if cur_mode == "wide" else faces[max(0, cur_speaker)]["cx"]
    segments.append({
        "t0": round(cur_start, 3),
        "t1": round(t1, 3),
        "x": round(end_x, 1),
        "mode": cur_mode,
        "speaker": cur_speaker,
    })

    # Clean tiny trailing tail (< 0.8s) by merging into previous segment
    if len(segments) >= 2 and (segments[-1]["t1"] - segments[-1]["t0"]) < 0.80:
        segments[-2]["t1"] = segments[-1]["t1"]
        segments.pop()

    return segments


def _body_action_metrics(sample_rgb_skin: np.ndarray, gray: np.ndarray, prev_gray: np.ndarray | None) -> tuple[float, float, float]:
    """Compute (motion_energy, body_spread, body_cx) across the FULL vertical frame (heads + torsos + arms + action).

    Unlike face-only detection, this catches when a person's body, hands, or physical action spans
    wider than a 9:16 vertical crop (~31.6% of 16:9 width) so we can pull out to Full-Frame + Blended BG
    instead of cutting half their body or face off.
    """
    h, w = sample_rgb_skin.shape
    y0 = max(0, int(h * 0.04))
    y1 = min(h, int(h * 0.94))
    skin_col = sample_rgb_skin[y0:y1, :].mean(axis=0)
    if prev_gray is not None:
        diff_map = np.abs(gray[y0:y1, :] - prev_gray[y0:y1, :]) / 255.0
        mot_col = diff_map.mean(axis=0)
        motion_energy = float(diff_map.mean())
    else:
        mot_col = np.zeros(w, dtype=np.float32)
        motion_energy = 0.0

    # Combined person + physical-action horizontal profile
    combined = skin_col * 2.0 + mot_col * 2.8
    peak = float(combined.max()) if combined.size else 0.0
    xs = np.linspace(0.0, 100.0, w, dtype=np.float32)
    if peak > 0.032:
        strong = np.where(combined >= peak * 0.36)[0]
        body_spread = float((strong[-1] - strong[0]) / max(1, w - 1)) if strong.size >= 2 else 0.0
        c_sum = float(combined[strong].sum())
        body_cx = float((xs[strong] * combined[strong]).sum() / c_sum) if c_sum > 1e-6 else 50.0
    else:
        body_spread = 0.0
        body_cx = 50.0
    return motion_energy, body_spread, max(16.0, min(84.0, body_cx))


def _score_vlog_action_shot(
    grp: list[dict],
    speech_env: np.ndarray,
    fps: float,
    t0: float,
    t1: float,
    allow_hybrid_wide: bool = True,
    vlog_mode: bool = True,
) -> list[dict]:
    """Master Vlog & Action reframer:
    - Splits continuous handheld/vlog shots into rolling ~1.1s beats so moving people & camera pans
      never get frozen at one stale X coordinate.
    - Prioritizes FULL bodies, faces, and on-screen action: pulls out to Full-Frame + Blended Ambient BG
      (`mode='wide'`) whenever action/bodies/groups span wider than a 9:16 slice or when active physical
      movement is happening.
    - Locks cleanly onto face + upper-body (`mode='tight'`) with generous edge safety margin whenever
      one person is talking clearly and fits comfortably inside 9:16 without slicing their face/body.
    """
    dur = max(0.2, float(t1) - float(t0))
    n = len(grp)
    if n == 0:
        return [{"t0": t0, "t1": t1, "x": 50.0, "mode": "wide" if (allow_hybrid_wide and vlog_mode) else "tight"}]

    # Sub-window size (~1.15s per beat) so moving vloggers stay tracked smoothly without micro-jitter
    win_frames = max(2, int(round(max(1.0, fps) * 1.15)))
    raw_beats: list[dict] = []

    # Thresholds tuned slightly more protective of full bodies/action in explicit Vlog & Action mode
    wide_spread_thr = 0.40 if vlog_mode else 0.49
    action_mot_thr = 0.052 if vlog_mode else 0.082
    action_spread_thr = 0.31 if vlog_mode else 0.38
    multi_span_thr = 25.0 if vlog_mode else 30.0

    for start_i in range(0, n, win_frames):
        chunk = grp[start_i : min(n, start_i + win_frames)]
        if not chunk:
            continue
        bt0 = t0 if start_i == 0 else round(float(chunk[0]["t"]), 3)
        bt1 = round(float(grp[min(n - 1, start_i + win_frames)]["t"]), 3) if (start_i + win_frames) < n else t1
        if bt1 <= bt0:
            bt1 = t1

        avg_skin = np.mean([s["skin"] for s in chunk], axis=0)
        avg_gray = np.mean([s["gray"] for s in chunk], axis=0)
        win_faces = _detect_speaker_faces(avg_skin, avg_gray)

        med_body_spread = float(np.median([s.get("body_spread", s["spread"]) for s in chunk]))
        p75_body_spread = float(np.percentile([s.get("body_spread", s["spread"]) for s in chunk], 75))
        med_spread = float(np.median([s["spread"] for s in chunk]))
        eff_spread = max(med_body_spread, med_spread * 0.95)
        med_motion = float(np.median([s.get("motion", 0.0) for s in chunk]))
        p75_motion = float(np.percentile([s.get("motion", 0.0) for s in chunk], 75))

        # Check whether speech is active during this beat
        env_vals = [float(speech_env[s["idx"]]) for s in chunk if s["idx"] < len(speech_env)]
        speech_active = (float(np.mean(env_vals)) >= 0.24) if env_vals else False

        # Compute body + action center X for this beat
        body_cx = float(np.median([s.get("body_cx", s["x"]) for s in chunk]))

        # Decide: Wide (Full-Frame + Blended BG) vs Tracked Tight 9:16
        use_wide = False
        target_x = body_cx

        if len(win_faces) >= 2:
            face_span = max(f["cx"] for f in win_faces) - min(f["cx"] for f in win_faces)
            # Multiple people on screen: show everyone cleanly unless one person is clearly solo-talking
            if allow_hybrid_wide and (face_span >= multi_span_thr or eff_spread >= wide_spread_thr or p75_motion >= action_mot_thr):
                use_wide = True
                target_x = round(max(25.0, min(75.0, 0.5 * (min(f["cx"] for f in win_faces) + max(f["cx"] for f in win_faces)))), 1)
            else:
                # Pick the face closest to the active body/motion center
                best_f = min(win_faces, key=lambda f: abs(f["cx"] - body_cx))
                target_x = round(max(18.0, min(82.0, best_f["cx"] * 0.72 + body_cx * 0.28)), 1)
        elif len(win_faces) == 1:
            fc = win_faces[0]["cx"]
            fbox = win_faces[0]["box"]
            face_w_ratio = (fbox[2] - fbox[0]) / max(1.0, float(avg_skin.shape[1]))
            # Blend face center + body/action center so hands/props/gestures stay inside the frame
            target_x = round(max(18.0, min(82.0, fc * 0.68 + body_cx * 0.32)), 1)
            # Pull out to Full-Frame when the person's body/action is wide or moving fast (don't chop body/arms!)
            # Note: if they're clearly talking with low body spread, stay tight on their face+torso!
            wide_action = (p75_motion >= action_mot_thr and eff_spread >= action_spread_thr)
            wide_body = (p75_body_spread >= wide_spread_thr + (0.05 if speech_active else 0.0))
            edge_risk = (fc < 19.0 or fc > 81.0) and eff_spread >= 0.34
            close_wide_person = (vlog_mode and face_w_ratio >= 0.16 and eff_spread >= 0.36)
            if allow_hybrid_wide and (wide_action or wide_body or edge_risk or close_wide_person):
                use_wide = True
                target_x = round(max(25.0, min(75.0, body_cx)), 1)
        else:
            # Pure action / b-roll / people facing away or moving fast: prioritize full action frame
            target_x = round(max(18.0, min(82.0, body_cx)), 1)
            if allow_hybrid_wide and (
                eff_spread >= (0.34 if vlog_mode else 0.46)
                or p75_motion >= (0.045 if vlog_mode else 0.075)
                or (vlog_mode and med_motion >= 0.032)
            ):
                use_wide = True
                target_x = round(max(25.0, min(75.0, body_cx)), 1)

        raw_beats.append({
            "t0": bt0,
            "t1": bt1,
            "x": round(target_x, 1),
            "mode": "wide" if use_wide else "tight",
        })

    if not raw_beats:
        return [{"t0": t0, "t1": t1, "x": 50.0, "mode": "tight"}]

    # Merge adjacent beats with same mode & close X (< 5.5%)
    merged = [raw_beats[0]]
    for b in raw_beats[1:]:
        if b["mode"] == merged[-1]["mode"] and (b["mode"] == "wide" or abs(b["x"] - merged[-1]["x"]) < 5.5):
            merged[-1]["t1"] = b["t1"]
            if b["mode"] == "tight":
                merged[-1]["x"] = round(0.5 * (merged[-1]["x"] + b["x"]), 1)
        else:
            merged.append(b)

    # Anti-flicker: absorb micro-beats shorter than 1.05s into their neighbor
    min_hold = 1.05
    changed = True
    while changed and len(merged) > 1:
        changed = False
        for i, b in enumerate(merged):
            if (b["t1"] - b["t0"]) < min_hold:
                if i > 0:
                    merged[i - 1]["t1"] = b["t1"]
                else:
                    merged[1]["t0"] = b["t0"]
                merged.pop(i)
                changed = True
                break

    merged[0]["t0"] = t0
    merged[-1]["t1"] = t1
    return merged


def analyze_crop(video_path, start, end, sample_interval=0.17, allow_hybrid_wide=True, framing_mode="auto"):
    """Sample frames + speech-band audio in [start, end], detect camera cuts, active speakers,
    and body/action motion, returning clean 9:16 crops intertwined with Blended Full-Frame beats."""
    duration = max(0.5, float(end) - float(start))
    f_mode = str(framing_mode or "auto").strip().lower()
    w, h = 224, 126
    high_ram = str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes")
    cloud = os.name != "nt" and not high_ram and bool(os.environ.get("RENDER") or os.environ.get("RELAY_CLOUD_TOKEN"))
    # ~6 fps locally captures lip/jaw syllable movement cleanly; on 0.1-vCPU cloud cap at 2.5 fps & <=90 frames
    # so ffmpeg decode never times out while still catching camera cuts & active speakers cleanly.
    if cloud:
        fps = max(1.0, min(2.5, 1.0 / max(0.4, float(sample_interval))))
        if duration * fps > 90:
            fps = max(1.0, 90.0 / duration)
        decode_timeout = 120
    else:
        fps = max(2.0, min(6.0, 1.0 / max(0.16, float(sample_interval))))
        if duration * fps > 300:
            fps = max(2.0, 300.0 / duration)
        decode_timeout = 60

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "1",
        "-ss", f"{float(start):.3f}", "-i", str(video_path),
        "-t", f"{duration:.3f}",
        "-vf", f"fps={fps:.3f},scale={w}:{h}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    raw = b""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=decode_timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if proc.returncode == 0:
            raw = proc.stdout
    except Exception:
        raw = b""
    frame_bytes = w * h * 3
    count = len(raw) // frame_bytes if raw else 0
    if count == 0:
        default_mode = "wide" if (allow_hybrid_wide and f_mode == "vlog_action") else "tight"
        default_shot = {"t0": 0.0, "t1": round(duration, 3), "x": 50.0, "mode": default_mode}
        return {
            "crop_x": 50.0,
            "keyframes": [{"t": 0.0, "x": 50.0}],
            "shots": [default_shot],
            "active_speaker_used": False,
            "vlog_action_used": f_mode == "vlog_action",
            "speakers_detected": 0,
        }

    speech_env = _extract_speech_envelope(video_path, float(start), duration, count)

    samples = []
    prev_gray = None
    prev_hist = None
    for i in range(count):
        buf = raw[i * frame_bytes : (i + 1) * frame_bytes]
        rgb = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3))
        hist = _color_hist(rgb)
        cx, spread, gray, profile, skin = _frame_profile(rgb, prev_gray)
        mot_e, body_spread, body_cx = _body_action_metrics(skin, gray, prev_gray)

        is_cut = False
        if prev_gray is not None and prev_hist is not None:
            mad = float(np.abs(gray - prev_gray).mean())
            sim = float(np.dot(hist, prev_hist))
            if sim < 0.80 or (sim < 0.90 and mad > 26.0) or mad > 42.0:
                is_cut = True

        t = min(duration, i / fps)
        samples.append({
            "idx": i,
            "t": t,
            "x": cx,
            "spread": spread,
            "body_spread": body_spread,
            "body_cx": body_cx,
            "motion": mot_e,
            "gray": gray,
            "skin": skin,
            "profile": profile,
            "is_cut": is_cut,
        })
        prev_gray = gray
        prev_hist = hist

    # Group samples into discrete continuous camera shots (avoid splitting micro-flashes < 0.45s)
    groups = []
    cur = [samples[0]]
    for s in samples[1:]:
        if s["is_cut"] and (s["t"] - cur[0]["t"]) >= 0.45:
            groups.append(cur)
            cur = [s]
        else:
            cur.append(s)
    if cur:
        groups.append(cur)

    xs_grid = np.linspace(0.0, 100.0, w, dtype=np.float32)
    shots: list[dict] = []
    active_speaker_used = False
    vlog_action_used = (f_mode == "vlog_action")
    max_speakers = 0

    for idx, grp in enumerate(groups):
        t0 = 0.0 if idx == 0 else round(grp[0]["t"], 3)
        t1 = round(groups[idx + 1][0]["t"], 3) if idx + 1 < len(groups) else round(duration, 3)

        avg_skin = np.mean([s["skin"] for s in grp], axis=0)
        avg_gray = np.mean([s["gray"] for s in grp], axis=0)
        faces = _detect_speaker_faces(avg_skin, avg_gray)
        max_speakers = max(max_speakers, len(faces))

        # 1. Explicit Vlog & Action preset: prioritize full bodies, faces & on-screen action across rolling beats
        if f_mode == "vlog_action":
            sub_segs = _score_vlog_action_shot(
                grp, speech_env, fps, t0, t1, allow_hybrid_wide=allow_hybrid_wide, vlog_mode=True
            )
            shots.extend(sub_segs)
            continue

        grp_body_spreads = [s.get("body_spread", s["spread"]) for s in grp]
        grp_motions = [s.get("motion", 0.0) for s in grp]
        grp_xs = [s.get("body_cx", s["x"]) for s in grp]
        p75_body_spread = float(np.percentile(grp_body_spreads, 75)) if grp_body_spreads else 0.0
        p75_motion = float(np.percentile(grp_motions, 75)) if grp_motions else 0.0
        x_drift = (float(np.percentile(grp_xs, 90)) - float(np.percentile(grp_xs, 10))) if len(grp_xs) >= 3 else 0.0

        # 2. Multi-speaker shots: use Podcast active-speaker when seated/stable, or Vlog/Action when moving/wide
        if len(faces) >= 2 and (t1 - t0) >= 0.9:
            if f_mode == "auto" and allow_hybrid_wide and (p75_motion >= 0.068 or p75_body_spread >= 0.56):
                vlog_action_used = True
                sub_segs = _score_vlog_action_shot(
                    grp, speech_env, fps, t0, t1, allow_hybrid_wide=allow_hybrid_wide, vlog_mode=False
                )
                shots.extend(sub_segs)
                continue
            active_speaker_used = True
            sub_segs = _score_multi_speaker_shot(
                grp, faces, speech_env, fps, t0, t1, allow_hybrid_wide=allow_hybrid_wide
            )
            shots.extend(sub_segs)
            continue

        # 3. Single-speaker shots: in Auto mode, if the person is moving/doing wide body action,
        #    track dynamically & pull out to Full-Frame on wide action so half their body/face isn't cut off!
        if len(faces) == 1:
            if f_mode == "auto" and (t1 - t0) >= 1.1 and (x_drift >= 7.5 or p75_body_spread >= 0.46 or p75_motion >= 0.075):
                vlog_action_used = True
                sub_segs = _score_vlog_action_shot(
                    grp, speech_env, fps, t0, t1, allow_hybrid_wide=allow_hybrid_wide, vlog_mode=False
                )
                shots.extend(sub_segs)
                continue
            # Seated/still single-speaker close-up angle: lock cleanly onto their face center with safe margin
            shots.append({
                "t0": t0,
                "t1": t1,
                "x": round(max(18.0, min(82.0, faces[0]["cx"])), 1),
                "mode": "tight",
                "speaker": 0,
            })
            continue

        # 4. General non-face / action shot: use dynamic body/action beat tracking in Auto mode
        if f_mode == "auto" and (t1 - t0) >= 1.1:
            vlog_action_used = True
            sub_segs = _score_vlog_action_shot(
                grp, speech_env, fps, t0, t1, allow_hybrid_wide=allow_hybrid_wide, vlog_mode=False
            )
            shots.extend(sub_segs)
            continue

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
        shot_x = round(max(16.0, min(84.0, shot_x)), 1)

        med_spread = float(np.median([s["spread"] for s in grp]))
        p75_spread = float(np.percentile([s["spread"] for s in grp], 75))
        is_wide = allow_hybrid_wide and (t1 - t0) >= 0.85 and (med_spread >= 0.48 or p75_spread >= 0.56 or p75_body_spread >= 0.48)
        if is_wide:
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

    # Merge adjacent shots with the same mode and nearly identical X (< 4.5%)
    merged = [shots[0]]
    for sh in shots[1:]:
        if sh["mode"] == merged[-1]["mode"] and (sh["mode"] == "wide" or abs(sh["x"] - merged[-1]["x"]) < 4.5):
            merged[-1]["t1"] = sh["t1"]
        else:
            merged.append(sh)

    # Cap total shot expressions cleanly (<= 24) to keep FFmpeg filtergraph compact
    while len(merged) > 24:
        best_i = min(
            range(len(merged) - 1),
            key=lambda k: (merged[k]["t1"] - merged[k]["t0"]) + (merged[k + 1]["t1"] - merged[k + 1]["t0"]),
        )
        merged[best_i]["t1"] = merged[best_i + 1]["t1"]
        merged.pop(best_i + 1)

    keyframes = [{"t": sh["t0"], "x": sh["x"]} for sh in merged]
    tight_xs = [sh["x"] for sh in merged if sh.get("mode") == "tight"]
    median_x = round(float(np.median(tight_xs or [sh["x"] for sh in merged])), 1)
    return {
        "crop_x": median_x,
        "keyframes": keyframes,
        "shots": merged,
        "active_speaker_used": active_speaker_used,
        "vlog_action_used": vlog_action_used,
        "speakers_detected": max_speakers,
    }


def _x_pct_to_frac(x_pct, window_ratio):
    """Map desired frame center X (0..100%) into FFmpeg (iw-ow)*frac in [0, 1]."""
    half = window_ratio * 50.0
    clamped = max(half, min(100.0 - half, float(x_pct)))
    denom = max(1e-6, 100.0 - 2.0 * half)
    return max(0.0, min(1.0, (clamped - half) / denom))


def _shot_step_expr(shots, window_ratio):
    """Frame-accurate cut-snapping piecewise step expression (zero slow pan lag across speaker turns)."""
    if len(shots) <= 1:
        x_val = shots[0]["x"] if shots else 50.0
        return f"{_x_pct_to_frac(x_val, window_ratio):.4f}"
    expr = f"{_x_pct_to_frac(shots[-1]['x'], window_ratio):.4f}"
    for sh in reversed(shots[:-1]):
        frac = _x_pct_to_frac(sh["x"], window_ratio)
        expr = f"if(lt(t,{float(sh['t1']):.3f}),{frac:.4f},{expr})"
    return expr


def dynamic_crop_filter(width, height, keyframes, default_crop_x=50, shots=None, allow_wide_overlay=True, full_frame_wide=True):
    """Build an FFmpeg scale+crop filtergraph combining:
    - Tight 9:16 Active-Speaker reframing snapped cleanly to speaker turns & camera cuts.
    - Intertwined Full-Frame + Blended Ambient BG (`mode='wide'`) during 2-person banter/reactions,
      using a low-RAM 1/5-res blurred ambient canvas so it runs reliably even on Render's 512MB tier.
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

        # RAM-safe 1/5-res blurred ambient background + full 16:9 foreground centered cleanly
        blur_w = max(90, (width // 5) // 2 * 2)
        blur_h = max(160, (height // 5) // 2 * 2)
        wide_enable = "+".join(f"between(t,{float(sh['t0']):.3f},{float(sh['t1']):.3f})" for sh in wide_shots)

        if full_frame_wide:
            # Show the ENTIRE 16:9 podcast frame cleanly over a rich blurred matching ambient backdrop
            return (
                f"[0:v]split=3[ar_t][ar_wb][ar_wf];"
                f"[ar_t]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={width}:{height}:'(iw-ow)*({tight_expr})':(ih-oh)/2,setsar=1[ar_tight];"
                f"[ar_wb]scale={blur_w}:{blur_h}:force_original_aspect_ratio=increase:flags=bilinear,"
                f"crop={blur_w}:{blur_h}:(iw-ow)/2:(ih-oh)/2,gblur=sigma=12,"
                f"eq=brightness=-0.16:saturation=1.10,scale={width}:{height}:flags=bilinear,setsar=1[ar_bg];"
                f"[ar_wf]scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                f"vignette=PI/6:eval=init,setsar=1[ar_fg];"
                f"[ar_bg][ar_fg]overlay=(W-w)/2:(H-h)/2[ar_wide];"
                f"[ar_tight][ar_wide]overlay=0:0:enable='{wide_enable}',setsar=1"
            )

        # Legacy 74% punch-out wide window
        wide_ratio = 0.74
        wide_expr = _shot_step_expr(shot_list, wide_ratio)
        wide_h = max(2, int(round((width * (9.0 / 16.0) / wide_ratio) / 2.0)) * 2)
        wide_y = round(height * 0.229)
        return (
            f"[0:v]split=3[ar_t][ar_wb][ar_wf];"
            f"[ar_t]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height}:'(iw-ow)*({tight_expr})':(ih-oh)/2,setsar=1[ar_tight];"
            f"[ar_wb]scale={blur_w}:{blur_h}:force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={blur_w}:{blur_h}:(iw-ow)/2:(ih-oh)/2,gblur=sigma=10,"
            f"eq=brightness=-0.15:saturation=1.05,scale={width}:{height}:flags=bilinear,setsar=1[ar_bg];"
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

        bright_white = (rr > 215) & (gg > 215) & (bb > 200)
        bright_yellow = (rr > 210) & (gg > 185) & (bb < 115)
        vivid_accent = ((np.maximum(np.maximum(rr, gg), bb) - np.minimum(np.minimum(rr, gg), bb)) > 110) & (gray > 145)
        glyph_px = sharp & (bright_white | bright_yellow | vivid_accent)

        band_scores = []
        for x0, x1 in ((l0, l1), (r0, r1)):
            sub = glyph_px[y0:y1, x0:x1]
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
