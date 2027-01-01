"""Optional Gemini AI assistant (BYOK). CutVelo works fully offline without this."""

import json
import os
import re
import uuid
import requests

DEFAULT_MODEL = "gemini-3.8-flash"
ALLOWED_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro")
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def get_config(vault):
    cfg = (vault.get("gemini_config") or {}) if vault else {}
    model = cfg.get("model") or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
    if model not in ALLOWED_MODELS or model in ("gemini-2.5-flash", "gemini-2.5-pro"):
        model = DEFAULT_MODEL
    api_key = (cfg.get("api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()
    return {"api_key": api_key, "model": model}


def bootstrap_gemini_from_env(vault):
    """Auto-seed GEMINI_API_KEY from Render env into the encrypted vault on server boot/wake-up."""
    if vault is None:
        return False
    env_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not env_key:
        return False
    env_model = (os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if env_model not in ALLOWED_MODELS:
        env_model = DEFAULT_MODEL
    cur = vault.get("gemini_config") or {}
    if not (cur.get("api_key") or "").strip():
        vault.set("gemini_config", {"api_key": env_key, "model": cur.get("model") or env_model})
    return True


def public_status(vault):
    cfg = get_config(vault)
    return {
        "gemini_configured": bool(cfg["api_key"]),
        "gemini_model": cfg["model"],
    }


def _call_gemini(api_key, model, prompt, timeout=45):
    return _call_gemini_vision(api_key, model, prompt, image_parts=None, timeout=timeout)


def _call_gemini_vision(api_key, model, prompt, image_parts=None, timeout=60):
    """Call Gemini with text prompt + optional labeled JPEG inline_data images (clip contact sheets & Scout thumbs)."""
    import ai_safety

    keys = ai_safety.candidate_keys(api_key, "GEMINI_API_KEY")
    if not keys:
        raise ValueError("Save a Gemini API key in Connections & defaults first.")
    ai_safety.check_ai_guard("gemini")
    model = ai_safety.select_tiered_model("gemini", model)
    if model not in ALLOWED_MODELS:
        model = DEFAULT_MODEL
    parts = [{"text": prompt}]
    img_count = 0
    for img in (image_parts or [])[:6]:
        if not isinstance(img, dict) or not img.get("b64"):
            continue
        label = str(img.get("label") or "").strip()
        if label:
            parts.append({"text": label})
        parts.append({
            "inline_data": {
                "mime_type": str(img.get("mime_type") or "image/jpeg"),
                "data": str(img["b64"]),
            }
        })
        img_count += 1
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.35,
            "responseMimeType": "application/json",
        },
    }
    candidates = [model]
    for fb in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        if fb not in candidates:
            candidates.append(fb)
    resp = None
    used_model = candidates[0]
    for k_idx, active_key in enumerate(keys):
        for idx, cand in enumerate(candidates):
            used_model = cand
            url = f"{API_BASE}/{cand}:generateContent"
            try:
                # Key goes in a header, never the URL, so it cannot leak through error text or logs.
                resp = requests.post(
                    url,
                    headers={"x-goog-api-key": active_key},
                    json=payload,
                    timeout=timeout,
                )
            except requests.RequestException:
                if idx + 1 < len(candidates):
                    continue
                if k_idx + 1 < len(keys):
                    break
                raise ValueError("Could not reach the Gemini API. Check your internet connection and try again.") from None
            if resp.status_code in (404, 503, 429) and idx + 1 < len(candidates):
                continue
            break
        if resp is not None and resp.ok:
            break
        if resp is not None and resp.status_code not in (429, 503, 400, 403):
            break
    if resp is None:
        raise ValueError("Could not reach the Gemini API. Check your internet connection and try again.")
    if resp.status_code == 400 or resp.status_code == 403:
        raise ValueError("Gemini API rejected the key or request. Check your API key in Connections & defaults.")
    if resp.status_code == 429:
        raise ValueError("Gemini API rate limit or quota reached. Try again later or use CutVelo's local mode.")
    if not resp.ok:
        raise ValueError(f"Gemini API error ({resp.status_code}).")
    data = resp.json()
    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("Gemini returned an empty response. Try again or use CutVelo's local mode.") from None
    ai_safety.record_llm_spend("gemini", used_model, len(str(prompt or "")), len(text), image_count=img_count)
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError("Gemini returned unreadable JSON. Try again or use CutVelo's local mode.") from None


def test_key(vault):
    cfg = get_config(vault)
    result = _call_gemini(
        cfg["api_key"],
        cfg["model"],
        'Return JSON: {"ok": true, "note": "connected"}',
        timeout=20,
    )
    return {"ok": True, "model": cfg["model"], "reply": result.get("note", "connected")}


def _format_transcript(cues, max_chars=24000):
    lines = []
    total = 0
    for c in cues:
        line = f"[{c['start']:.2f}-{c['end']:.2f}] {c['text'].strip()}"
        if total + len(line) + 1 > max_chars:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def suggest_moments_ai(vault, cues, duration, campaign=None, excluded=None, filename="", scout_refs=None, audio_energy=None):
    """Ask Gemini to pick up to 5 high-retention moments grounded in the transcript and live Scout references."""
    if not cues:
        raise ValueError("Transcribe or import an SRT first before using Gemini AI suggestions.")
    if scout_refs is None:
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=campaign, filename=filename)
        except Exception:
            scout_refs = {"query": "", "items": [], "prompt_block": ""}
    cfg = get_config(vault)
    from story_moments import run_chunked_meaning_finder

    chosen = run_chunked_meaning_finder(
        call_llm_fn=lambda prompt: _call_gemini(cfg["api_key"], cfg["model"], prompt, timeout=65),
        cues=cues,
        duration=duration,
        campaign=campaign,
        excluded=excluded,
        filename=filename,
        scout_refs=scout_refs,
        audio_energy=audio_energy,
        provider_label=f"Gemini AI ({cfg['model']})",
        editing_approach="gemini_ai",
        max_chunk_chars=26000,
        max_chunks=4,
        max_results=5,
    )
    if not chosen:
        raise ValueError("No valid non-overlapping moments were returned by Gemini AI.")
    return chosen


def suggest_titles_ai(vault, clip, cues, scout_refs=None):
    """Ask Gemini for 5 sharp titles + platform-ready captions grounded in the clip and live Scout references."""
    cfg = get_config(vault)
    transcript = _format_transcript(cues or [], max_chars=7500)
    meta = clip.get("metadata") or {}
    campaign = (clip.get("studio_provenance") or {}).get("campaign") or {}
    if scout_refs is None:
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=campaign, filename=clip.get("filename", ""))
        except Exception:
            scout_refs = {"query": "", "items": [], "prompt_block": ""}
    campaign_note = f"Campaign: {campaign.get('title', '')}. Rules: {'; '.join(campaign.get('rules', [])[:10])[:800]}" if campaign else ""
    scout_block = (scout_refs or {}).get("prompt_block", "")

    prompt = (
        "You are an elite viral clipper strategist for YouTube Shorts, Instagram Reels, and TikTok.\n"
        "Based ONLY on the clip transcript, description, and live Inspiration Scout winners below (never invent events that didn't happen), generate:\n"
        "1. Five DISTINCT viral YouTube Shorts title options (26-64 chars each, NO hashtags inside titles, NO raw profanity, NO stiff corporate ad copy or parentheses/colons).\n"
        "   Model the phrasing, energy, and curiosity gap of top-performing Scout clips WITHOUT copying any Scout title verbatim:\n"
        "   - Option 1 (Meme / Main-Character Reaction): conversational viral clipper phrasing (e.g. 'Grandma unlocked a new side quest with XSHOT', 'Chat really told him to...')\n"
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
    data = _call_gemini(cfg["api_key"], cfg["model"], prompt, timeout=45)
    raw_titles = data.get("titles") if isinstance(data, dict) else None
    if not isinstance(raw_titles, list) or not raw_titles:
        raise ValueError("Gemini did not return title ideas.")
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
                "basis": f"Gemini AI ({cfg['model']})",
                "source_time": None,
            })
    if not options:
        raise ValueError("Gemini returned empty titles.")
    from content import sanitize_instagram_caption, INSTAGRAM_MAX_HASHTAGS
    return {
        "options": options[:5],
        "youtube_description": str(data.get("youtube_description", "")).strip()[:5000],
        "instagram_title": sanitize_instagram_caption(str(data.get("instagram_title", "")).strip()[:2200], INSTAGRAM_MAX_HASHTAGS),
        "tiktok_title": str(data.get("tiktok_title", "")).strip()[:2200],
        "scout_referenced": len((scout_refs or {}).get("items") or []),
    }
