"""Pre-post quality & optional Gemini AI audience reviewer for Video Library clips."""

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import requests

from audio_energy import analyze_audio_energy, window_energy_score
from gemini_ai import API_BASE, ALLOWED_MODELS, DEFAULT_MODEL, get_config


def review_clip_local(clip):
    """Fast, offline quality & campaign-compliance review (no API key required)."""
    video = Path(clip.get("video", ""))
    info = clip.get("info") or {}
    duration = float(info.get("duration") or 0)
    meta = clip.get("metadata") or {}
    title = (meta.get("youtube_title") or "").strip()
    desc = (meta.get("youtube_description") or "").strip()
    campaign = (clip.get("studio_provenance") or {}).get("campaign") or {}

    strengths = []
    issues = []
    tips = []
    score = 7.0

    # 1. Duration & pacing
    if 12 <= duration <= 35:
        strengths.append(f"Punchy viral length ({duration:.1f}s).")
        score += 0.8
    elif 35 < duration <= 60:
        strengths.append(f"Good short-form length ({duration:.1f}s).")
    elif duration > 60:
        issues.append(f"Clip is {duration:.1f}s — longer clips have higher swipe-away risk unless the story builds fast.")
        tips.append("Consider trimming to the strongest 15–35s payoff.")
        score -= 1.0
    elif 0 < duration < 10:
        issues.append(f"Very short ({duration:.1f}s) — make sure the payoff lands cleanly.")
        score -= 0.5

    # 2. Audio energy & opening 2-second hook
    energy_summary = "No audio analysis available."
    if video.is_file():
        prof = analyze_audio_energy(video)
        if prof and prof.get("db_per_sec"):
            arr = prof["db_per_sec"]
            baseline = float(prof.get("baseline_db", -25.0))
            win = window_energy_score(prof, 0, len(arr))
            quiet_pct = round(100 * sum(1 for v in arr if v < baseline - 12.0) / max(1, len(arr)))
            energy_summary = f"Baseline {baseline:.1f} dB · {win['spikes']} reaction spike(s) · +{win['peak_above_db']:.1f} dB peak · {quiet_pct}% quiet"
            if win["opening_hot"]:
                strengths.append("Strong audio energy right in the first 2 seconds.")
                score += 0.8
            elif arr[:2] and max(arr[:2]) < baseline - 10.0:
                issues.append("First 2 seconds are quiet — high scroll-past risk.")
                tips.append("Trim the quiet lead-in so speech or reaction starts immediately.")
                score -= 1.5
            if win["spikes"] >= 2:
                strengths.append(f"{win['spikes']} loud reaction/energy spike(s) detected (+{win['peak_above_db']:.1f} dB).")
                score += 0.7
            if quiet_pct >= 25:
                issues.append(f"{quiet_pct}% of the clip is low-energy/quiet.")
                tips.append("Re-render with 'Trim dead air' enabled in Clip Studio.")
                score -= 1.2
            # Detect trailing dead air at the end of the clip (last 2 seconds)
            if len(arr) >= 6:
                tail = arr[-2:]
                if all(v < baseline - 10.0 for v in tail):
                    issues.append("Trailing dead air at the end — cut tight right after the final punchline.")
                    tips.append("Trim the last 1-2s so the clip ends immediately on the payoff.")
                    score -= 0.9
                elif arr[-1] >= baseline - 5.0:
                    strengths.append("Tight ending with zero trailing dead air.")
                    score += 0.3

    # 2b. Scout v2 Climax Cold-Open & Mini-Edit retention bonus
    prov_mom = ((clip.get("studio_provenance") or {}).get("moment") or {}) if isinstance(clip.get("studio_provenance"), dict) else {}
    has_cold_open = bool(
        (isinstance(clip.get("cold_open"), dict) and clip["cold_open"].get("enabled"))
        or (isinstance(prov_mom.get("cold_open_result"), dict) and prov_mom["cold_open_result"].get("enabled"))
        or "_V5_" in str(clip.get("filename") or "")
        or "_CO0" in str(clip.get("filename") or "")
    )
    if has_cold_open:
        strengths.append("Scout v2 Climax Cold-Open Flash hooks viewers at 0.0s.")
        score += 0.5
    if isinstance(clip.get("mini_edit"), dict) and clip["mini_edit"].get("enabled"):
        strengths.append("Hook -> Beat Drop Mini-Edit boosts post-hook retention.")
        score += 0.3

    # 3. Title & hook quality
    if len(title) >= 12 and ("?" in title or "!" in title or re.search(r"\b(why|what|wait|how|never|crazy|insane|wrong|no way)\b", title, re.I)):
        strengths.append("Title has a curiosity/hook trigger.")
        score += 0.4
    elif len(title) < 10:
        issues.append("Title is very short or generic.")
        tips.append("Use Edit details → Generate title ideas to sharpen the hook.")
        score -= 0.6

    # 4. Campaign compliance checks (CTA + hashtags)
    if campaign:
        rules_text = "\n".join(campaign.get("rules") or [])
        req_phrases = re.findall(r'include\s+"([^"]{4,160})"\s+in\s+(?:the\s+)?caption', rules_text, re.I)
        for phrase in req_phrases:
            if phrase.casefold() in desc.casefold():
                strengths.append(f'Required campaign caption "{phrase}" is included.')
            else:
                issues.append(f'Missing required campaign caption: "{phrase}".')
                tips.append("Add the required campaign line in Edit details before posting.")
                score -= 2.0
        req_tags = campaign.get("mentioned_hashtags") or []
        missing_tags = [t for t in req_tags if t.casefold() not in desc.casefold()]
        if req_tags and not missing_tags:
            strengths.append("All required campaign hashtags are present.")
        elif missing_tags:
            issues.append("Missing campaign hashtag(s): " + " ".join(missing_tags))
            score -= 1.5

    final_score = max(1, min(10, round(score)))
    if final_score >= 8 and not issues:
        verdict = "Ready to post"
    elif final_score >= 6:
        verdict = "Ready to post" if not any("Missing required" in i or "quiet" in i.lower() for i in issues) else "Trim / polish first"
    else:
        verdict = "Skip / rework"

    return {
        "mode": "local",
        "verdict": verdict,
        "score": final_score,
        "hook_verdict": strengths[0] if strengths else "Review the first 2 seconds visually before posting.",
        "overlay_and_captions": "Local check cannot see video pixels — watch the clip to confirm overlay & caption readability.",
        "energy_summary": energy_summary,
        "strengths": strengths[:4],
        "issues": issues[:4],
        "tips": tips[:3],
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def _extract_preview_frames(video_path, duration, count=5):
    """Extract *count* small JPEG frames across the clip for multimodal Gemini review."""
    from media_tools import ensure_media_tools
    ensure_media_tools()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not Path(video_path).is_file():
        return []
    dur = max(2.0, float(duration or 15.0))
    times = [min(dur - 0.2, max(0.2, t)) for t in (1.0, dur * 0.25, dur * 0.5, dur * 0.75, dur * 0.9)]
    frames = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, at in enumerate(times[:count]):
            out = Path(tmp) / f"f{i}.jpg"
            proc = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-ss", f"{at:.2f}", "-i", str(video_path),
                    "-frames:v", "1", "-vf", "scale=360:-1", "-q:v", "5", str(out),
                ],
                capture_output=True,
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                frames.append((round(at, 1), base64.b64encode(out.read_bytes()).decode("ascii")))
    return frames


def _format_ai_review(parsed, mode_label, energy_summary, fallback_overlay=""):
    verdict = parsed.get("verdict", "Trim / polish first")
    if verdict not in ("Ready to post", "Trim / polish first", "Skip / rework"):
        verdict = "Trim / polish first"
    try:
        score = max(1, min(10, int(round(float(parsed.get("score", 6))))))
    except (TypeError, ValueError):
        score = 6
    return {
        "mode": mode_label,
        "verdict": verdict,
        "score": score,
        "hook_verdict": str(parsed.get("hook_verdict", "")).strip()[:280],
        "overlay_and_captions": str(parsed.get("overlay_and_captions") or fallback_overlay).strip()[:280],
        "energy_summary": energy_summary,
        "strengths": [str(x).strip()[:200] for x in (parsed.get("strengths") or [])][:4],
        "issues": [str(x).strip()[:200] for x in (parsed.get("issues") or [])][:4],
        "tips": [str(x).strip()[:200] for x in (parsed.get("tips") or [])][:3],
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def review_clip_ai(vault, clip):
    """AI audience review using Gemini multimodal (with sampled frames) or Groq LLM fallback."""
    from groq_ai import get_ai_settings, get_groq_config, _call_groq_json

    ai_st = get_ai_settings(vault) if vault else {}
    use_gemini = bool(
        ai_st.get("gemini_configured")
        and (ai_st.get("provider") == "gemini" or not ai_st.get("groq_configured"))
    )
    use_groq = bool(ai_st.get("groq_configured") and not use_gemini)
    if not use_gemini and not use_groq:
        raise ValueError("Save a Groq or Gemini API key in AI Settings to use AI Audience Review (or use Local Check).")

    local = review_clip_local(clip)
    info = clip.get("info") or {}
    meta = clip.get("metadata") or {}
    campaign = (clip.get("studio_provenance") or {}).get("campaign") or {}
    cues = clip.get("library_transcript") or []
    transcript = "\n".join(f"[{c['start']:.1f}s] {c['text']}" for c in cues[:80])

    rules_block = ""
    if campaign:
        rules_block = f"\nCampaign: {campaign.get('title', '')}\nRules:\n" + "\n".join(campaign.get("rules", [])[:12])

    if use_groq:
        g_cfg = get_groq_config(vault)
        prompt = (
            "You are a blunt, honest short-form audience reviewer for TikTok, Instagram Reels, and YouTube Shorts.\n"
            "Review this clip based on its duration, title, caption, audio energy stats, local check notes, and transcript.\n"
            "Judge honestly whether a real viewer would keep watching or swipe away. Never flatter or invent events.\n"
            f"Duration: {info.get('duration', 0)}s\n"
            f"Title: {meta.get('youtube_title', '')}\n"
            f"Caption: {meta.get('youtube_description', '')}\n"
            f"Audio energy: {local.get('energy_summary', '')}\n"
            f"Local check issues: {'; '.join(local.get('issues') or ['None'])}\n"
            f"Transcript:\n{transcript or '(No saved transcript — judge from title, caption, duration and audio stats)'}\n"
            f"{rules_block}\n\n"
            "Return strict JSON:\n"
            '{"verdict": "Ready to post" | "Trim / polish first" | "Skip / rework", '
            '"score": 1-10, '
            '"hook_verdict": "Blunt 1-sentence verdict on the first 2 seconds", '
            '"overlay_and_captions": "Text-only review (Groq cannot inspect video pixels); watch visually to confirm overlays and captions.", '
            '"strengths": ["short bullet", ...], '
            '"issues": ["short blunt scroll-past risk or rule issue", ...], '
            '"tips": ["concrete fix if needed", ...]}'
        )
        parsed = _call_groq_json(g_cfg["api_key"], g_cfg["model"], prompt, timeout=45)
        return _format_ai_review(
            parsed,
            f"ai (Groq · {g_cfg['model']})",
            local.get("energy_summary", ""),
            fallback_overlay="Text-only review (Groq cannot inspect video pixels); watch visually to confirm overlays & captions.",
        )

    cfg = get_config(vault)
    api_key = cfg["api_key"]
    model = cfg["model"] if cfg["model"] in ALLOWED_MODELS else DEFAULT_MODEL
    frames = _extract_preview_frames(clip.get("video", ""), info.get("duration", 15))

    prompt = (
        "You are a blunt, honest short-form audience reviewer for TikTok, Instagram Reels, and YouTube Shorts.\n"
        "You are looking at 5 frames sampled from this rendered vertical clip (1s, 25%, 50%, 75%, 90%), plus its title, caption, audio energy stats, and transcript.\n"
        "Judge honestly whether a real viewer would keep watching or swipe away. Never flatter or invent events you don't see.\n"
        f"Duration: {info.get('duration', 0)}s\n"
        f"Title: {meta.get('youtube_title', '')}\n"
        f"Caption: {meta.get('youtube_description', '')}\n"
        f"Audio energy: {local.get('energy_summary', '')}\n"
        f"Transcript:\n{transcript or '(No saved transcript — judge from frames, title and audio stats)'}\n"
        f"{rules_block}\n\n"
        "Return strict JSON:\n"
        '{"verdict": "Ready to post" | "Trim / polish first" | "Skip / rework", '
        '"score": 1-10, '
        '"hook_verdict": "Blunt 1-sentence verdict on the first 2 seconds", '
        '"overlay_and_captions": "What you visually see: is any required logo overlay visible? Are captions readable and well-placed?", '
        '"strengths": ["short bullet", ...], '
        '"issues": ["short blunt scroll-past risk or rule issue", ...], '
        '"tips": ["concrete fix if needed", ...]}'
    )

    parts = [{"text": prompt}]
    for at, b64 in frames:
        parts.append({"text": f"Frame at {at}s:"})
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b64}})

    url = f"{API_BASE}/{model}:generateContent"
    try:
        resp = requests.post(
            url,
            headers={"x-goog-api-key": api_key},
            json={
                "contents": [{"parts": parts}],
                "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
            },
            timeout=60,
        )
    except requests.RequestException:
        raise ValueError("Could not reach the Gemini API. Check your internet connection or use Local Check.") from None
    if resp.status_code in (400, 403):
        raise ValueError("Gemini API rejected the key or request. Check your key in Connections & defaults.")
    if resp.status_code == 429:
        raise ValueError("Gemini API quota/rate limit reached. Try again later or use Local Check.")
    if not resp.ok:
        raise ValueError(f"Gemini API error ({resp.status_code}).")

    data = resp.json()
    try:
        raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (KeyError, IndexError, TypeError):
        raise ValueError("Gemini returned an empty review. Try again or use Local Check.") from None
    if raw_text.startswith("```"):
        raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.S).strip()
    parsed = json.loads(raw_text)
    return _format_ai_review(parsed, f"ai ({model})", local.get("energy_summary", ""))
