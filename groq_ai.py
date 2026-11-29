"""Unified BYOK AI Engine: Groq (GPT-OSS 120B + Whisper Turbo) & Gemini + Viral Shorts Baseline."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import uuid
import requests

import gemini_ai

GROQ_API_BASE = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
ALLOWED_GROQ_MODELS = (
    "openai/gpt-oss-120b",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
)
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"

VIRAL_BASELINE_PROMPT = (
    "VIRAL SHORTS STYLE BASELINE:\n"
    "- Hook in the first 1.5 seconds: immediate tension, surprise, bold claim, or visual action.\n"
    "- Zero filler intros ('hey guys', 'so basically', 'welcome back').\n"
    "- Crisp spoken rhythm, escalating curiosity, clean punchy ending/loop.\n"
    "- Titles under 58 chars, punchy curiosity gap, zero cringe clickbait or all-caps spam.\n"
)


def get_groq_config(vault):
    cfg = (vault.get("groq_config") or {}) if vault else {}
    model = cfg.get("model") or DEFAULT_GROQ_MODEL
    if model not in ALLOWED_GROQ_MODELS:
        model = DEFAULT_GROQ_MODEL
    return {
        "api_key": (cfg.get("api_key") or "").strip(),
        "model": model,
    }


def get_ai_settings(vault):
    prefs = (vault.get("ai_prefs") or {}) if vault else {}
    g_cfg = get_groq_config(vault)
    gem_cfg = gemini_ai.get_config(vault) if vault else {"api_key": "", "model": gemini_ai.DEFAULT_MODEL}
    provider = prefs.get("provider") or ("groq" if g_cfg["api_key"] else ("gemini" if gem_cfg["api_key"] else "groq"))
    if provider not in ("groq", "gemini"):
        provider = "groq"
    return {
        "provider": provider,
        "viral_baseline": prefs.get("viral_baseline", True) is not False,
        "groq_whisper_enabled": prefs.get("groq_whisper_enabled", True) is not False,
        "groq_configured": bool(g_cfg["api_key"]),
        "groq_model": g_cfg["model"],
        "groq_models": list(ALLOWED_GROQ_MODELS),
        "gemini_configured": bool(gem_cfg["api_key"]),
        "gemini_model": gem_cfg["model"],
        "gemini_models": list(gemini_ai.ALLOWED_MODELS),
        "active_label": (
            f"Groq · {g_cfg['model']}"
            if provider == "groq" and g_cfg["api_key"]
            else (
                f"Gemini · {gem_cfg['model']}"
                if provider == "gemini" and gem_cfg["api_key"]
                else "Local Offline Mode"
            )
        ),
    }


def _call_groq_json(api_key, model, prompt, timeout=45):
    if not api_key:
        raise ValueError("Save a Groq API key in AI Settings first.")
    if model not in ALLOWED_GROQ_MODELS:
        model = DEFAULT_GROQ_MODEL
    try:
        resp = requests.post(
            f"{GROQ_API_BASE}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "temperature": 0.35,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": "You are Relay's Viral Shorts Editor AI. Always return valid JSON only.",
                    },
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=timeout,
        )
    except requests.RequestException:
        raise ValueError("Could not reach Groq API. Check your internet connection.") from None

    if resp.status_code in (401, 403):
        raise ValueError("Groq rejected this API key. Check your key at console.groq.com.")
    if resp.status_code == 429:
        raise ValueError("Groq rate limit reached. Wait a moment and retry.")
    if not resp.ok:
        detail = ""
        try:
            detail = (resp.json().get("error") or {}).get("message", "")
        except Exception:
            pass
        raise ValueError(f"Groq API error ({resp.status_code}){': ' + detail if detail else ''}.")

    data = resp.json()
    try:
        text = data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError):
        raise ValueError("Groq returned an empty response.") from None

    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError("Groq returned unreadable JSON.") from None


def verify_and_save_atomic(vault, provider, api_key="", model="", viral_baseline=None, groq_whisper_enabled=None, clear=False):
    """Atomically verify an API key BEFORE persisting it to the encrypted vault."""
    provider = (provider or "groq").strip().lower()
    if provider not in ("groq", "gemini"):
        raise ValueError("Choose provider 'groq' or 'gemini'.")

    prefs = dict(vault.get("ai_prefs") or {})
    if viral_baseline is not None:
        prefs["viral_baseline"] = bool(viral_baseline)
    if groq_whisper_enabled is not None:
        prefs["groq_whisper_enabled"] = bool(groq_whisper_enabled)

    if clear:
        if provider == "groq":
            vault.set("groq_config", None)
        else:
            vault.set("gemini_config", None)
        vault.set("ai_prefs", prefs)
        return {"ok": True, "verified": False, **get_ai_settings(vault)}

    if provider == "groq":
        existing = get_groq_config(vault)
        key = (api_key or "").strip() or existing["api_key"]
        mdl = (model or "").strip() or existing["model"]
        if mdl not in ALLOWED_GROQ_MODELS:
            mdl = DEFAULT_GROQ_MODEL
        if not key:
            # Allow toggling prefs/provider without a key
            prefs["provider"] = provider
            vault.set("ai_prefs", prefs)
            return {"ok": True, "verified": False, **get_ai_settings(vault)}
        # Atomic verification before saving!
        reply = _call_groq_json(key, mdl, 'Return JSON: {"ok": true, "note": "groq_connected"}', timeout=20)
        vault.set("groq_config", {"api_key": key, "model": mdl})
        prefs["provider"] = "groq"
        vault.set("ai_prefs", prefs)
        return {"ok": True, "verified": True, "reply": reply.get("note", "connected"), **get_ai_settings(vault)}

    # Gemini atomic verification
    existing = gemini_ai.get_config(vault)
    key = (api_key or "").strip() or existing["api_key"]
    mdl = (model or "").strip() or existing["model"]
    if mdl not in gemini_ai.ALLOWED_MODELS:
        mdl = gemini_ai.DEFAULT_MODEL
    if not key:
        prefs["provider"] = provider
        vault.set("ai_prefs", prefs)
        return {"ok": True, "verified": False, **get_ai_settings(vault)}
    reply = gemini_ai._call_gemini(key, mdl, 'Return JSON: {"ok": true, "note": "gemini_connected"}', timeout=20)
    vault.set("gemini_config", {"api_key": key, "model": mdl})
    prefs["provider"] = "gemini"
    vault.set("ai_prefs", prefs)
    return {"ok": True, "verified": True, "reply": reply.get("note", "connected"), **get_ai_settings(vault)}


def transcribe_via_groq(vault, video_path, output_folder):
    """Fast cloud speech-to-text via Groq whisper-large-v3-turbo (~5s for 1hr video, ~0 RAM)."""
    cfg = get_groq_config(vault)
    prefs = get_ai_settings(vault)
    if not cfg["api_key"] or not prefs["groq_whisper_enabled"]:
        return False

    from media_tools import ensure_media_tools
    ensure_media_tools()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False

    with tempfile.TemporaryDirectory() as tmp:
        mp3_path = Path(tmp) / "audio.mp3"
        proc = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-i", str(video_path),
                "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k",
                str(mp3_path),
            ],
            capture_output=True,
            timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if proc.returncode != 0 or not mp3_path.is_file():
            return False
        # Groq audio endpoint supports up to 25 MB per file (~100 min at 32kbps mono)
        if mp3_path.stat().st_size > 24 * 1024 * 1024:
            return False

        with mp3_path.open("rb") as fp:
            resp = requests.post(
                f"{GROQ_API_BASE}/audio/transcriptions",
                headers={"Authorization": f"Bearer {cfg['api_key']}"},
                files={"file": ("audio.mp3", fp, "audio/mpeg")},
                data={
                    "model": GROQ_WHISPER_MODEL,
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "word",
                },
                timeout=120,
            )
        if not resp.ok:
            return False
        payload = resp.json()

    words = []
    for w in payload.get("words") or []:
        t = (w.get("word") or "").strip()
        s = float(w.get("start") or 0)
        e = float(w.get("end") or s)
        if t and e > s:
            words.append({"text": t, "start": round(s, 3), "end": round(e, 3)})
    if not words:
        for seg in payload.get("segments") or []:
            t = (seg.get("text") or "").strip()
            s = float(seg.get("start") or 0)
            e = float(seg.get("end") or s)
            if t and e > s:
                words.append({"text": t, "start": round(s, 3), "end": round(e, 3)})
    if not words:
        return False

    out = Path(output_folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "transcript.json").write_text(
        json.dumps({"words": words, "language": payload.get("language", "en"), "engine": "groq_whisper"}),
        encoding="utf-8",
    )
    return True


def suggest_moments_unified(vault, cues, duration, campaign=None, excluded=None):
    """Pick viral moments using active BYOK provider (Groq GPT-OSS 120B or Gemini)."""
    st = get_ai_settings(vault)
    if st["provider"] == "gemini" and st["gemini_configured"]:
        return gemini_ai.suggest_moments_ai(vault, cues, duration, campaign=campaign, excluded=excluded)
    if not st["groq_configured"]:
        if st["gemini_configured"]:
            return gemini_ai.suggest_moments_ai(vault, cues, duration, campaign=campaign, excluded=excluded)
        raise ValueError("Configure a Groq or Gemini API key in Settings first.")

    if not cues:
        raise ValueError("Transcribe the video first before running AI moment detection.")

    minimum = max(min(15, duration), (campaign or {}).get("min_seconds", 12))
    maximum = min(duration, (campaign or {}).get("max_seconds", 58))
    transcript = gemini_ai._format_transcript(cues)
    baseline = VIRAL_BASELINE_PROMPT if st["viral_baseline"] else ""
    camp = f"\nCampaign: {campaign.get('title', '')}\n" if campaign else ""

    prompt = (
        f"{baseline}"
        f"Analyze this timestamped transcript (total {duration:.1f}s) and choose up to 5 distinct high-retention Shorts moments "
        f"({minimum:.0f}s to {maximum:.0f}s each).{camp}\n"
        'Return JSON: {"moments": [{"start": 12.0, "end": 44.5, "title": "Punchy hook title", "reason": "Why it hooks in 1 sentence", "score": 92}]}\n\n'
        f"TRANSCRIPT:\n{transcript}"
    )
    cfg = get_groq_config(vault)
    result = _call_groq_json(cfg["api_key"], cfg["model"], prompt, timeout=50)
    raw = result.get("moments") or []
    cleaned = []
    for m in raw[:5]:
        try:
            s = max(0.0, float(m["start"]))
            e = min(float(duration), float(m["end"]))
            if e - s < 6:
                continue
            cleaned.append({
                "id": uuid.uuid4().hex,
                "start": round(s, 2),
                "end": round(e, 2),
                "title": str(m.get("title") or "Viral moment")[:90],
                "reason": str(m.get("reason") or "Groq GPT-OSS 120B pick")[:180],
                "score": min(100, max(1, int(float(m.get("score") or 85)))),
                "rank": None,
            })
        except Exception:
            continue
    if not cleaned:
        raise ValueError("AI could not find valid moments in this transcript.")
    return cleaned
