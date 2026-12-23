"""Optional Gemini AI assistant (BYOK). Relay works fully offline without this."""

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
    if not api_key:
        raise ValueError("Save a Gemini API key in Connections & defaults first.")
    if model not in ALLOWED_MODELS:
        model = DEFAULT_MODEL
    parts = [{"text": prompt}]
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
    for idx, cand in enumerate(candidates):
        url = f"{API_BASE}/{cand}:generateContent"
        try:
            # Key goes in a header, never the URL, so it cannot leak through error text or logs.
            resp = requests.post(
                url,
                headers={"x-goog-api-key": api_key},
                json=payload,
                timeout=timeout,
            )
        except requests.RequestException:
            if idx + 1 < len(candidates):
                continue
            raise ValueError("Could not reach the Gemini API. Check your internet connection and try again.") from None
        if resp.status_code in (404, 503, 429) and idx + 1 < len(candidates):
            continue
        break
    if resp.status_code == 400 or resp.status_code == 403:
        raise ValueError("Gemini API rejected the key or request. Check your API key in Connections & defaults.")
    if resp.status_code == 429:
        raise ValueError("Gemini API rate limit or quota reached. Try again later or use Relay's local mode.")
    if not resp.ok:
        raise ValueError(f"Gemini API error ({resp.status_code}).")
    data = resp.json()
    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("Gemini returned an empty response. Try again or use Relay's local mode.") from None
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError("Gemini returned unreadable JSON. Try again or use Relay's local mode.") from None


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


def suggest_moments_ai(vault, cues, duration, campaign=None, excluded=None, filename="", scout_refs=None):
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
    minimum = max(min(15, duration), (campaign or {}).get("min_seconds", 12))
    maximum = min(duration, (campaign or {}).get("max_seconds", 60))
    transcript = _format_transcript(cues)
    campaign_text = ""
    if campaign:
        campaign_text = (
            f"\nCampaign brief: {campaign.get('title', '')}\n"
            f"Topics: {', '.join(campaign.get('topics', []))}\n"
            f"Rules: {'; '.join(campaign.get('rules', [])[:10])}\n"
        )
    scout_block = (scout_refs or {}).get("prompt_block", "")
    excluded_text = ""
    if excluded:
        ranges = ", ".join(f"{r['start']:.1f}s-{r['end']:.1f}s" for r in excluded[:20])
        excluded_text = f"\nAvoid overlapping these already-reviewed ranges: {ranges}\n"

    prompt = (
        "You are an expert viral short-form editor (YouTube Shorts, Instagram Reels, TikTok) optimizing for 0-2s dopamine scroll-stop and >75% completion.\n"
        f"Analyze the timestamped transcript below (total duration {duration:.1f}s) and pick up to 5 distinct, "
        f"self-contained moments between {minimum:.0f}s and {maximum:.0f}s long (strongly prefer the punchy 12–24s sweet spot).\n"
        "Prioritize: instant opening hook in the first 1.0 second (cut out slow narrator lead-ins like 'now that we...', 'first we need to...'), high-dopamine spectacle/comedy/reaction escalation, clean sentence boundaries.\n"
        "CLIMAX COLD-OPEN PICK (REQUIRED): Inside each chosen clip [start, end], also pick the single wildest, funniest, or highest-spectacle 1.2s–1.5s window (cold_open_start to cold_open_end, at least 3.0s AFTER start) to flash right at 0.0s with a whoosh/boom before snapping back to the setup! Write a cheeky 3-6 word ALL CAPS ASCII teaser for it (cold_open_text, e.g. 'WAIT UNTIL HE TURNS IT ON', 'BRO REALLY ASKED THAT', 'WATCH WHAT HAPPENS NEXT') and pick cold_open_sfx ('whoosh_snap', 'sub_boom', or 'record_scratch').\n"
        "ENDING RULE (STRICT): NEVER cut a clip on an unfinished cliffhanger or right before a reaction/taste-test/rating/verdict (e.g. never stop on 'Now onto the next dish' or 'Thumbs up or thumbs down?'). Always land on a real reaction, verdict, or punchline — or cut cleanly BEFORE the next setup begins.\n"
        "HOOK REQUIREMENT: Each hook flashes once at the start on the top banner (3-7 words, ALL CAPS, pure ASCII text, zero emojis). Write it like a top viral Shorts/TikTok clipper talking naturally in 3rd-person (HE / BRO / creator name — NEVER 'WE' / 'OUR' / 'I') "
        "(e.g. 'BRO CAUGHT A GTA 6 COP SLIPPING', 'HE TOLD THE COP HE WORKS THERE', 'MRBEAST CUTS SALMON WITH A KATANA', 'MRBEAST RATES THE GIANT COOKIE', 'IS THIS ACTUALLY A SUPERCAR?!'). "
        "NEVER write 1st-person ('WE SPOTTED...'), dry nouns ('MISHAP', 'MIXUP', 'INCIDENT'), stiff comma headlines ('SPOTTED SUPERCAR, INSTANT THEFT'), colons, emojis, broken grammar, or generic filler ('INSANE MOMENT').\n"
        "Never invent timestamps outside the transcript. Do not overlap chosen moments.\n"
        f"{campaign_text}{scout_block}{excluded_text}\n"
        "Return strict JSON matching:\n"
        '{"moments": [{"start": 12.4, "end": 28.8, "hook": "HE TOLD THE COP HE WORKS THERE", "cold_open_start": 23.1, "cold_open_end": 24.4, "cold_open_text": "WAIT UNTIL HE SAYS THIS", "cold_open_sfx": "record_scratch", "retention_hook_type": "climax_cold_open", "dopamine_score": 93, "reason": "Why this cold-open + complete payoff hooks viewers (max 200 chars)"}]}\n\n'
        f"TRANSCRIPT:\n{transcript}"
    )
    data = _call_gemini(cfg["api_key"], cfg["model"], prompt, timeout=60)
    raw_moments = data.get("moments") if isinstance(data, dict) else None
    if not isinstance(raw_moments, list) or not raw_moments:
        raise ValueError("Gemini did not return any moments. Try Relay's local suggestions.")

    from studio import trim_cliffhanger_tail
    scout_count = len((scout_refs or {}).get("items") or [])
    chosen = []
    for item in raw_moments:
        if not isinstance(item, dict):
            continue
        try:
            start = max(0.0, min(float(duration), float(item["start"])))
            end = max(0.0, min(float(duration), float(item["end"])))
        except (KeyError, TypeError, ValueError):
            continue
        start, end = trim_cliffhanger_tail(cues, start, end, duration, minimum=minimum, maximum=min(maximum + 2.0, 180.0))
        if end - start < max(3.0, minimum - 2.0) or end - start > min(maximum + 2.0, 180.0):
            continue
        # Avoid overlapping already-excluded or already-picked moments
        if any(
            max(0, min(end, r["end"]) - max(start, r["start"])) / max(1e-6, min(end - start, r["end"] - r["start"])) >= 0.25
            for r in (excluded or []) + chosen
        ):
            continue
        hook = str(item.get("hook", "")).strip()[:150] or "AI suggested moment"
        reason = str(item.get("reason", "")).strip()[:400] or "Selected by Gemini AI"
        dopamine_score = min(100, max(1, int(float(item.get("dopamine_score") or 86))))
        retention_type = str(item.get("retention_hook_type") or "climax_cold_open").strip()[:40]
        cold_open_cfg = None
        try:
            co_s_abs = float(item.get("cold_open_start"))
            co_e_abs = float(item.get("cold_open_end"))
            co_s_rel = co_s_abs - start
            co_e_rel = co_e_abs - start
            clip_len = end - start
            if co_s_rel >= 2.2 and co_e_rel <= clip_len - 0.15 and 0.9 <= (co_e_rel - co_s_rel) <= 2.0:
                co_sfx = str(item.get("cold_open_sfx") or "whoosh_snap").strip().lower()
                if co_sfx not in ("whoosh_snap", "sub_boom", "record_scratch"):
                    co_sfx = "whoosh_snap"
                cold_open_cfg = {
                    "enabled": True,
                    "cold_open_start": round(co_s_rel, 2),
                    "cold_open_end": round(co_e_rel, 2),
                    "teaser_text": str(item.get("cold_open_text") or "").strip()[:44],
                    "sfx_style": co_sfx,
                }
        except (TypeError, ValueError):
            cold_open_cfg = None
        chosen.append({
            "id": uuid.uuid4().hex,
            "start": round(start, 3),
            "end": round(end, 3),
            "hook": hook,
            "reason": f"Gemini AI ({cfg['model']}): {reason}",
            "rank": 100 - len(chosen) * 5,
            "hook_score": max(1, min(10, round(dopamine_score / 10))),
            "dopamine_score": dopamine_score,
            "retention_hook_type": retention_type,
            "cold_open": cold_open_cfg,
            "ending_review_required": True,
            "campaign_matches": [],
            "feedback": "unreviewed",
            "crop_x": 50,
            "editing_approach": "gemini_ai",
            "ai_generated_suggestion": True,
            "scout_referenced": scout_count,
            "scout_version": int((scout_refs or {}).get("version") or 2),
        })
        if len(chosen) == 5:
            break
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
