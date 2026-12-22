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
    "- Hook in the first 1.0 second: cut straight into action, tension, surprise, or a bold claim — NEVER start on slow narrator setup ('now that we...', 'first we need to...', 'hey guys', 'so basically', 'welcome back').\n"
    "- Sweet spot length: 12–24 seconds for maximum full-watch completion rate (only go longer if the payoff genuinely requires it).\n"
    "- PROPER COMPLETE ENDINGS (MANDATORY): NEVER cut off a clip on an unfinished cliffhanger, tease, or right before a reaction/taste-test/rating/verdict (e.g. NEVER end on 'Now onto the next dish', 'Thumbs up or thumbs down?', 'Let's try it', or a hanging question whose answer comes seconds later). Always either include the actual reaction/verdict/punchline OR end cleanly right BEFORE the next setup starts.\n"
    "- On-video opening hook banners (3-7 words, ALL CAPS, pure ASCII text, zero emojis) flash once at the start and MUST read naturally in 3rd-person (HE / BRO / creator name — NEVER 1st-person 'WE' / 'OUR' / 'I').\n"
    "  GOOD hooks: 'BRO CAUGHT A GTA 6 COP SLIPPING', 'HE TOLD THE COP HE WORKS THERE', 'MRBEAST CUTS SALMON WITH A KATANA', 'MRBEAST RATES THE GIANT COOKIE', 'IS THIS ACTUALLY A SUPERCAR?!'.\n"
    "  BAD hooks (FORBIDDEN): 1st-person ('WE SPOTTED...', 'ON OUR TAIL'), dry nouns ('MISHAP', 'MIXUP', 'INCIDENT'), stiff comma headlines ('SPOTTED SUPERCAR, INSTANT THEFT'), broken grammar, colons, emojis, or generic filler ('INSANE MOMENT').\n"
    "- Titles under 58 chars, punchy curiosity gap, natural conversational sentence case, zero cringe clickbait or all-caps spam.\n"
)


def get_groq_config(vault):
    cfg = (vault.get("groq_config") or {}) if vault else {}
    model = cfg.get("model") or os.environ.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL
    if model not in ALLOWED_GROQ_MODELS:
        model = DEFAULT_GROQ_MODEL
    api_key = (cfg.get("api_key") or os.environ.get("GROQ_API_KEY") or "").strip()
    return {
        "api_key": api_key,
        "model": model,
    }


def bootstrap_ai_from_env(vault):
    """Auto-seed Groq API config & AI prefs into the encrypted vault on server boot/wake-up."""
    if vault is None:
        return False
    env_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not env_key:
        return False
    env_model = (os.environ.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL).strip()
    if env_model not in ALLOWED_GROQ_MODELS:
        env_model = DEFAULT_GROQ_MODEL
    cur = vault.get("groq_config") or {}
    if not (cur.get("api_key") or "").strip():
        vault.set("groq_config", {"api_key": env_key, "model": cur.get("model") or env_model})
    prefs = dict(vault.get("ai_prefs") or {})
    changed = False
    if "provider" not in prefs:
        prefs["provider"] = "groq"
        changed = True
    if "groq_whisper_enabled" not in prefs:
        prefs["groq_whisper_enabled"] = True
        changed = True
    if "viral_baseline" not in prefs:
        prefs["viral_baseline"] = True
        changed = True
    if changed:
        vault.set("ai_prefs", prefs)
    return True


def get_ai_settings(vault):
    prefs = (vault.get("ai_prefs") or {}) if vault else {}
    g_cfg = get_groq_config(vault)
    gem_cfg = gemini_ai.get_config(vault)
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


def _call_groq_json(api_key, model, prompt, timeout=45, allow_fallback=True):
    if not api_key:
        raise ValueError("Save a Groq API key in AI Settings first.")
    if model not in ALLOWED_GROQ_MODELS:
        model = DEFAULT_GROQ_MODEL

    candidates = [model]
    if allow_fallback:
        for fallback in ("llama-3.1-8b-instant", DEFAULT_GROQ_MODEL):
            if fallback not in candidates:
                candidates.append(fallback)

    last_resp = None
    for idx, candidate in enumerate(candidates):
        try:
            resp = requests.post(
                f"{GROQ_API_BASE}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": candidate,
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

        last_resp = resp
        if resp.status_code in (401, 403):
            raise ValueError("Groq rejected this API key. Check your key at console.groq.com.")
        if resp.status_code in (429, 404) and idx + 1 < len(candidates):
            continue
        break

    resp = last_resp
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
        audio_path = Path(tmp) / "audio.m4a"
        proc = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-i", str(video_path),
                "-vn", "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "32k",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if proc.returncode != 0 or not audio_path.is_file() or audio_path.stat().st_size < 512:
            err_tail = (proc.stderr or "").strip()[-200:]
            raise ValueError(f"Could not extract audio for Groq Whisper ({err_tail or 'no audio track'}).")
        # Groq audio endpoint supports up to 25 MB per file (~100 min at 32kbps mono)
        if audio_path.stat().st_size > 24 * 1024 * 1024:
            raise ValueError("Audio exceeds Groq Whisper's 24 MB (~100 min) single-file limit. Trim the VOD or import an SRT.")

        with audio_path.open("rb") as fp:
            resp = requests.post(
                f"{GROQ_API_BASE}/audio/transcriptions",
                headers={"Authorization": f"Bearer {cfg['api_key']}"},
                files={"file": ("audio.m4a", fp, "audio/mp4")},
                data={
                    "model": GROQ_WHISPER_MODEL,
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "word",
                },
                timeout=120,
            )
        if not resp.ok:
            if resp.status_code == 401:
                raise ValueError("Groq API key was rejected (401). Update your Groq key in Settings.")
            if resp.status_code == 429:
                raise ValueError("Groq Whisper rate limit reached (429). Wait a moment and retry.")
            raise ValueError(f"Groq Whisper transcription failed (HTTP {resp.status_code}).")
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


def suggest_moments_unified(vault, cues, duration, campaign=None, excluded=None, filename="", scout_refs=None):
    """Pick viral moments using active BYOK provider (Groq GPT-OSS 120B or Gemini) backed by live Scout references."""
    if scout_refs is None:
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=campaign, filename=filename)
        except Exception:
            scout_refs = {"query": "", "items": [], "prompt_block": ""}

    st = get_ai_settings(vault)
    if st["provider"] == "gemini" and st["gemini_configured"]:
        return gemini_ai.suggest_moments_ai(vault, cues, duration, campaign=campaign, excluded=excluded, filename=filename, scout_refs=scout_refs)
    if not st["groq_configured"]:
        if st["gemini_configured"]:
            return gemini_ai.suggest_moments_ai(vault, cues, duration, campaign=campaign, excluded=excluded, filename=filename, scout_refs=scout_refs)
        raise ValueError("Configure a Groq or Gemini API key in Settings first.")

    if not cues:
        raise ValueError("Transcribe the video first before running AI moment detection.")

    minimum = max(min(15, duration), (campaign or {}).get("min_seconds", 12))
    maximum = min(duration, (campaign or {}).get("max_seconds", 58))
    transcript = gemini_ai._format_transcript(cues, max_chars=200000)
    if len(transcript) > 13500:
        lines = transcript.splitlines()
        step = max(1, (len(lines) * 13500 // max(1, len(transcript))))
        stride = max(1, len(lines) // max(1, step))
        transcript = "\n".join(lines[::stride])[:13500]
    baseline = VIRAL_BASELINE_PROMPT if st["viral_baseline"] else ""
    camp = ""
    if campaign:
        rules_lines = "; ".join(str(r) for r in (campaign.get("rules") or [])[:12])
        camp = f"\nCampaign: {campaign.get('title', '')}\n"
        if rules_lines:
            camp += f"Campaign rules to obey strictly: {rules_lines[:900]}\n"
    scout_block = (scout_refs or {}).get("prompt_block", "")

    excluded_text = ""
    if excluded:
        ranges = ", ".join(f"{float(m['start']):.0f}s-{float(m['end']):.0f}s" for m in excluded[:15] if "start" in m and "end" in m)
        if ranges:
            excluded_text = f"\nAvoid overlapping these already-reviewed ranges: {ranges}\n"

    prompt = (
        f"{baseline}"
        f"Analyze this timestamped transcript (total {duration:.1f}s) and choose up to 5 distinct high-dopamine Shorts moments "
        f"({minimum:.0f}s to {maximum:.0f}s each, strongly preferring the punchy 12–24s sweet spot).{camp}{scout_block}{excluded_text}\n"
        "HOOK REQUIREMENT: Write each hook as a single natural conversational 3-7 word ALL CAPS reaction/curiosity line (no commas, no colons, no emojis, clean English grammar, no generic words like 'INSANE CLIP').\n"
        "CLIMAX COLD-OPEN PICK (REQUIRED): Inside each chosen clip [start, end], also pick the single wildest, funniest, or highest-spectacle 1.2s–1.5s window (cold_open_start to cold_open_end, at least 3.0s AFTER start) to flash right at 0.0s with a whoosh/boom before snapping back to the setup! Provide cold_open_text (3-6 word ALL CAPS ASCII teaser, e.g. 'WAIT UNTIL HE TURNS IT ON') and cold_open_sfx ('whoosh_snap', 'sub_boom', or 'record_scratch').\n"
        "ENDING REQUIREMENT: NEVER stop a clip right before a reaction, taste-test, rating, or verdict (no cliffhanger cut-offs like 'Now onto...' or 'Thumbs up or thumbs down?'). Always land on a real reaction/punchline or cut right before the next setup begins.\n"
        'Return JSON: {"moments": [{"start": 12.0, "end": 28.5, "hook": "HE TOLD THE COP HE WORKS THERE", "cold_open_start": 23.0, "cold_open_end": 24.3, "cold_open_text": "WAIT UNTIL HE SAYS THIS", "cold_open_sfx": "record_scratch", "retention_hook_type": "climax_cold_open", "reason": "Why this cold-open + complete payoff hooks viewers in 1 sentence", "score": 92}]}\n\n'
        f"TRANSCRIPT:\n{transcript}"
    )
    cfg = get_groq_config(vault)
    result = _call_groq_json(cfg["api_key"], cfg["model"], prompt, timeout=50)
    raw = result.get("moments") or []
    from studio import trim_cliffhanger_tail
    scout_count = len((scout_refs or {}).get("items") or [])
    cleaned = []
    for m in raw:
        if not isinstance(m, dict):
            continue
        try:
            s = max(0.0, min(float(duration), float(m["start"])))
            e = max(0.0, min(float(duration), float(m["end"])))
            s, e = trim_cliffhanger_tail(cues, s, e, duration, minimum=minimum, maximum=min(maximum + 2.0, 180.0))
            if e - s < max(3.0, minimum - 2.0) or e - s > min(maximum + 2.0, 180.0):
                continue
            if any(
                max(0, min(e, float(r["end"])) - max(s, float(r["start"])))
                / max(1e-6, min(e - s, float(r["end"]) - float(r["start"]))) >= 0.25
                for r in (excluded or []) + cleaned
                if "start" in r and "end" in r
            ):
                continue
            hook = str(m.get("hook") or m.get("title") or "Viral moment").strip()[:150] or "Viral moment"
            reason = str(m.get("reason") or f"Groq ({cfg['model']}) pick").strip()[:400]
            score = min(100, max(1, int(float(m.get("score") or m.get("dopamine_score") or 85))))
            retention_type = str(m.get("retention_hook_type") or "climax_cold_open").strip()[:40]
            cold_open_cfg = None
            try:
                co_s_rel = float(m.get("cold_open_start")) - s
                co_e_rel = float(m.get("cold_open_end")) - s
                clip_len = e - s
                if co_s_rel >= 2.2 and co_e_rel <= clip_len - 0.15 and 0.9 <= (co_e_rel - co_s_rel) <= 2.0:
                    co_sfx = str(m.get("cold_open_sfx") or "whoosh_snap").strip().lower()
                    if co_sfx not in ("whoosh_snap", "sub_boom", "record_scratch"):
                        co_sfx = "whoosh_snap"
                    cold_open_cfg = {
                        "enabled": True,
                        "cold_open_start": round(co_s_rel, 2),
                        "cold_open_end": round(co_e_rel, 2),
                        "teaser_text": str(m.get("cold_open_text") or "").strip()[:44],
                        "sfx_style": co_sfx,
                    }
            except (TypeError, ValueError):
                cold_open_cfg = None
            cleaned.append({
                "id": uuid.uuid4().hex,
                "start": round(s, 3),
                "end": round(e, 3),
                "hook": hook,
                "title": hook[:90],
                "reason": f"Groq ({cfg['model']}): {reason}",
                "score": score,
                "dopamine_score": score,
                "retention_hook_type": retention_type,
                "cold_open": cold_open_cfg,
                "rank": 100 - len(cleaned) * 5,
                "hook_score": max(1, min(10, round(score / 10))),
                "ending_review_required": True,
                "campaign_matches": [],
                "feedback": "unreviewed",
                "crop_x": 50,
                "editing_approach": "groq_ai",
                "ai_generated_suggestion": True,
                "scout_referenced": scout_count,
                "scout_version": int((scout_refs or {}).get("version") or 2),
            })
            if len(cleaned) == 5:
                break
        except Exception:
            continue
    if not cleaned:
        raise ValueError("AI could not find valid moments in this transcript.")
    return cleaned


def suggest_titles_unified(vault, clip, cues, scout_refs=None):
    """Generate 5 sharp titles + platform captions using active BYOK provider (Groq or Gemini) backed by live Scout references."""
    campaign = (clip.get("studio_provenance") or {}).get("campaign") or {}
    if scout_refs is None:
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=campaign, filename=clip.get("filename", ""))
        except Exception:
            scout_refs = {"query": "", "items": [], "prompt_block": ""}

    st = get_ai_settings(vault)
    if st["provider"] == "gemini" and st["gemini_configured"]:
        return gemini_ai.suggest_titles_ai(vault, clip, cues, scout_refs=scout_refs)
    if not st["groq_configured"]:
        if st["gemini_configured"]:
            return gemini_ai.suggest_titles_ai(vault, clip, cues, scout_refs=scout_refs)
        raise ValueError("Configure a Groq or Gemini API key in AI Settings first.")

    cfg = get_groq_config(vault)
    transcript = gemini_ai._format_transcript(cues or [], max_chars=7000)
    meta = clip.get("metadata") or {}
    campaign_note = f"Campaign: {campaign.get('title', '')}. Rules: {'; '.join(campaign.get('rules', [])[:10])[:800]}" if campaign else ""
    scout_block = (scout_refs or {}).get("prompt_block", "")
    baseline = VIRAL_BASELINE_PROMPT if st["viral_baseline"] else ""

    prompt = (
        f"{baseline}"
        "You are an elite viral clipper strategist for YouTube Shorts, Instagram Reels, and TikTok.\n"
        "Based ONLY on the clip transcript, description, and live Inspiration Scout winners below (never invent events that didn't happen), generate:\n"
        "1. Five DISTINCT viral YouTube Shorts title options (26-64 chars each, NO hashtags inside titles, NO raw profanity, NO stiff corporate ad copy or parentheses/colons).\n"
        "   Model the phrasing, energy, and curiosity gap of top-performing Scout clips (24K-116K+ views) WITHOUT copying any Scout title verbatim:\n"
        "   - Option 1 (Meme / Main-Character Reaction): conversational viral clipper phrasing (e.g. 'Grandma unlocked a new side quest with XSHOT', 'Bro thought he had Grandma beat until...')\n"
        "   - Option 2 (Curiosity Gap / Open Loop): builds tension and withholds the punchline so viewers watch to the end\n"
        "   - Option 3 (POV / Relatable Contrast): e.g. 'POV: ...' or 'Only in NYC can...'\n"
        "   - Option 4 (Concrete Stat / Stakes): highlights an insane number, distance, timer, or challenge stakes\n"
        "   - Option 5 (Short Punchy Power Hook): ultra-scannable 4-7 words\n"
        "   Use natural sentence case (preserve ALL-CAPS brand names like XSHOT or acronyms like GTA 6 / NYC / RV).\n"
        "2. A clean YouTube description (1-2 punchy lines + comment-driving question + campaign CTA/tags if required + lowercase hashtags).\n"
        "3. A native Instagram Reels caption (conversational POV/story hook + short engagement question + campaign @handle/CTA + hashtags).\n"
        "4. A punchy TikTok caption (short scroll-stopping hook + engagement question + campaign @handle/CTA + hashtags).\n"
        "STRICTLY obey every campaign rule (forbidden words, exact brand spelling, mandatory handles/CTAs/hashtags, no earnings claims).\n"
        f"{campaign_note}\n"
        f"{scout_block}\n"
        f"Current title: {meta.get('youtube_title', '')}\n"
        f"Description: {meta.get('description', '')}\n"
        f"Transcript:\n{transcript or '(No transcript — rely on description only)'}\n\n"
        "Return strict JSON:\n"
        '{"titles": ["title 1", "title 2", "title 3", "title 4", "title 5"], '
        '"youtube_description": "...", "instagram_title": "...", "tiktok_title": "..."}'
    )
    data = _call_groq_json(cfg["api_key"], cfg["model"], prompt, timeout=45)
    raw_titles = data.get("titles") if isinstance(data, dict) else None
    if not isinstance(raw_titles, list) or not raw_titles:
        raise ValueError("Groq did not return title ideas.")
    options = []
    seen = set()
    for t in raw_titles:
        text = " ".join(str(t).split()).strip()[:95]
        key = re.sub(r"\W+", "", text.casefold())
        if len(text) >= 6 and key and key not in seen:
            seen.add(key)
            options.append({
                "id": uuid.uuid4().hex,
                "title": text,
                "basis": f"Groq ({cfg['model']})",
                "source_time": None,
            })
    if not options:
        raise ValueError("Groq returned empty titles.")
    from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
    return {
        "options": options[:5],
        "youtube_description": str(data.get("youtube_description", "")).strip()[:5000],
        "instagram_title": sanitize_instagram_caption(str(data.get("instagram_title", "")).strip()[:2200], INSTAGRAM_MAX_HASHTAGS),
        "tiktok_title": str(data.get("tiktok_title", "")).strip()[:2200],
        "scout_referenced": len((scout_refs or {}).get("items") or []),
    }
