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
    "CUTVELO VIRAL SHORTS STYLE BASELINE:\n"
    "- Cold open in the first 2–4 seconds: start directly on tension, contrast/underdog clash, or a self-contained claim — NEVER open on throat-clearing ('um', 'uh', 'yeah', 'okay', 'well'), meta-transitions ('And so...', 'That story kind of ends...', 'Long story short...', 'In this video...', 'Moving on...'), or mid-sentence lead-ins.\n"
    "- Honor the format duration band (complete 35–62s story arcs for podcasts/interviews; tight 15–32s beats for high-action shorts) and NEVER cut off a clip before the conclusion, reaction, or payoff lands.\n"
    "- Keep the speaker's ORIGINAL VOICE and natural cadence intact. Spoken hooks must be conversational and under 12 words; on-screen text hooks must be max 6 words, pure ASCII, zero emojis, zero colons.\n"
    "- STRICTLY BAN generic AI filler openers ('WAIT FOR IT', 'YOU WON'T BELIEVE', 'INSANE MOMENT', 'CRAZY CLIP', 'STOP SCROLLING', 'WATCH THIS', 'THIS CHANGED EVERYTHING', 'HEAR ME OUT', 'IN THIS VIDEO').\n"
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
    import ai_safety

    keys = ai_safety.candidate_keys(api_key, "GROQ_API_KEY")
    if not keys:
        raise ValueError("Save a Groq API key in AI Settings first.")
    ai_safety.check_ai_guard("groq")
    model = ai_safety.select_tiered_model("groq", model)
    if model not in ALLOWED_GROQ_MODELS:
        model = DEFAULT_GROQ_MODEL

    candidates = [model]
    if allow_fallback:
        for fallback in ("llama-3.1-8b-instant", DEFAULT_GROQ_MODEL):
            if fallback not in candidates:
                candidates.append(fallback)

    last_resp = None
    used_model = candidates[0]
    for k_idx, active_key in enumerate(keys):
        for idx, candidate in enumerate(candidates):
            used_model = candidate
            try:
                resp = requests.post(
                    f"{GROQ_API_BASE}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {active_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": candidate,
                        "temperature": 0.35,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {
                                "role": "system",
                                "content": "You are CutVelo's Viral Shorts Editor AI. Always return valid JSON only.",
                            },
                            {"role": "user", "content": prompt},
                        ],
                    },
                    timeout=timeout,
                )
            except requests.RequestException:
                if k_idx + 1 < len(keys):
                    break
                raise ValueError("Could not reach Groq API. Check your internet connection.") from None

            last_resp = resp
            if resp.status_code in (401, 403):
                if k_idx + 1 < len(keys):
                    break
                raise ValueError("Groq rejected this API key. Check your key at console.groq.com.")
            if resp.status_code in (429, 404, 503) and idx + 1 < len(candidates):
                continue
            break
        if last_resp is not None and last_resp.ok:
            break
        if last_resp is not None and last_resp.status_code not in (429, 503, 401, 403):
            break

    resp = last_resp
    if resp is None or resp.status_code == 429:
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

    ai_safety.record_llm_spend("groq", used_model, len(str(prompt or "")), len(text))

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


def _probe_audio_duration(video_path: str | Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        proc = subprocess.run(
            [
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=25,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return max(0.0, float((proc.stdout or "").strip() or 0.0))
    except Exception:
        return 0.0


def _extract_speech_m4a(
    ffmpeg: str,
    video_path: str | Path,
    audio_path: Path,
    start_sec: float | None = None,
    dur_sec: float | None = None,
) -> None:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    seek_args: list[str] = []
    if start_sec is not None and start_sec > 0:
        seek_args += ["-ss", f"{start_sec:.3f}"]
    dur_args: list[str] = []
    if dur_sec is not None and dur_sec > 0:
        dur_args += ["-t", f"{dur_sec:.3f}"]

    # Speech-band conditioning lifts quiet anime/mic voices above sub-bass music & rumble
    low_ram = os.name != "nt" and bool(os.environ.get("RENDER")) and str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() not in ("1", "true", "yes")
    thr = ["-threads", "1"] if low_ram else []
    for af in ("highpass=f=75,lowpass=f=7800,dynaudnorm=f=200:g=11:p=0.92", None):
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            *thr, *seek_args, "-i", str(video_path), *dur_args,
            "-vn", "-ac", "1", "-ar", "16000",
        ]
        if af:
            cmd += ["-af", af]
        cmd += [*thr, "-c:a", "aac", "-b:a", "40k", str(audio_path)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, creationflags=flags)
        if proc.returncode == 0 and audio_path.is_file() and audio_path.stat().st_size >= 512:
            return
        if af is None:
            err_tail = (proc.stderr or "").strip()[-200:]
            raise ValueError(f"Could not extract audio for Groq Whisper ({err_tail or 'no audio track'}).")


def _post_groq_whisper_chunk(api_key: str, audio_path: Path, prompt_hint: str = "") -> dict:
    import time as _time

    form_fields: list[tuple[str, str]] = [
        ("model", GROQ_WHISPER_MODEL),
        ("response_format", "verbose_json"),
        ("temperature", "0"),
        ("timestamp_granularities[]", "word"),
        ("timestamp_granularities[]", "segment"),
    ]
    if prompt_hint:
        form_fields.append(("prompt", str(prompt_hint)[:220]))

    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with audio_path.open("rb") as fp:
                resp = requests.post(
                    f"{GROQ_API_BASE}/audio/transcriptions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    files={"file": ("audio.m4a", fp, "audio/mp4")},
                    data=form_fields,
                    timeout=150,
                )
        except requests.RequestException as exc:
            last_err = exc
            if attempt < 2:
                _time.sleep(1.2 * (attempt + 1))
                continue
            raise ValueError("Could not reach Groq Whisper API. Check your internet connection.") from None

        if resp.ok:
            return resp.json()
        if resp.status_code in (401, 403):
            raise ValueError("Groq API key was rejected (401). Update your Groq key in Settings.")
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
            retry_after = 1.8 * (attempt + 1)
            try:
                retry_after = min(8.0, max(retry_after, float(resp.headers.get("Retry-After") or 0)))
            except (TypeError, ValueError):
                pass
            _time.sleep(retry_after)
            continue
        if resp.status_code == 429:
            raise ValueError("Groq Whisper rate limit reached (429). Wait a moment and retry.")
        raise ValueError(f"Groq Whisper transcription failed (HTTP {resp.status_code}).")

    if last_err:
        raise ValueError(f"Groq Whisper network error: {last_err}")
    raise ValueError("Groq Whisper transcription failed.")


def transcribe_via_groq(vault, video_path, output_folder, prompt_hint: str = ""):
    """Fast cloud speech-to-text via Groq whisper-large-v3-turbo (~5s/hr, ~0 RAM, auto-chunked for multi-hour VODs)."""
    import ai_safety

    cfg = get_groq_config(vault)
    prefs = get_ai_settings(vault)
    if not cfg["api_key"] or not prefs["groq_whisper_enabled"]:
        return False
    ai_safety.check_ai_guard("whisper")

    from media_tools import ensure_media_tools
    from transcript_quality import build_whisper_prompt, clean_and_repair_words, dedupe_chunk_boundary_words
    ensure_media_tools()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False

    effective_prompt = str(prompt_hint or "").strip() or build_whisper_prompt(filename=Path(str(video_path)).name)
    total_dur = _probe_audio_duration(video_path)
    max_single_bytes = 23 * 1024 * 1024
    chunk_step_sec = 2100.0  # 35-min chunks stay ~10.5 MB at 40kbps mono AAC
    overlap_sec = 1.6

    words: list[dict] = []
    detected_lang = "en"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        need_chunks = total_dur > 3300.0
        single_audio = tmp_dir / "audio_full.m4a"
        if not need_chunks:
            _extract_speech_m4a(ffmpeg, video_path, single_audio)
            if single_audio.stat().st_size > max_single_bytes:
                need_chunks = True
                if total_dur <= 0:
                    # Estimate conservative upper bound if ffprobe didn't return format duration
                    total_dur = max(3600.0, (single_audio.stat().st_size / 5000.0) * 1.15)
                single_audio.unlink(missing_ok=True)

        if not need_chunks:
            payload = _post_groq_whisper_chunk(cfg["api_key"], single_audio, prompt_hint=effective_prompt)
            detected_lang = payload.get("language", "en")
            words = clean_and_repair_words(
                payload.get("words") or [],
                raw_segments=payload.get("segments") or [],
                duration=total_dur if total_dur > 0 else None,
            )
        else:
            cursor = 0.0
            chunk_idx = 0
            carry_prompt = effective_prompt
            while cursor < total_dur - 0.25 and chunk_idx < 24:
                win_dur = min(chunk_step_sec + overlap_sec, total_dur - cursor + 0.5)
                if win_dur < 0.4:
                    break
                c_path = tmp_dir / f"chunk_{chunk_idx:02d}.m4a"
                _extract_speech_m4a(ffmpeg, video_path, c_path, start_sec=cursor, dur_sec=win_dur)
                payload = _post_groq_whisper_chunk(cfg["api_key"], c_path, prompt_hint=carry_prompt)
                c_path.unlink(missing_ok=True)
                if chunk_idx == 0 and payload.get("language"):
                    detected_lang = payload["language"]
                chunk_words = clean_and_repair_words(
                    payload.get("words") or [],
                    raw_segments=payload.get("segments") or [],
                    duration=total_dur,
                    time_offset=cursor,
                )
                words = dedupe_chunk_boundary_words(words, chunk_words, chunk_start_sec=cursor, overlap_sec=overlap_sec)
                if words:
                    tail_context = " ".join(w["text"] for w in words[-18:])
                    carry_prompt = (f"{effective_prompt}. {tail_context}" if effective_prompt else tail_context)[-220:]
                cursor += chunk_step_sec
                chunk_idx += 1

    if not words:
        return False

    try:
        ai_safety.record_whisper_spend(total_dur if total_dur > 0 else 60.0)
    except Exception:
        pass

    out = Path(output_folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "transcript.json").write_text(
        json.dumps({"words": words, "language": detected_lang, "engine": "groq_whisper"}),
        encoding="utf-8",
    )
    return True


def suggest_moments_unified(vault, cues, duration, campaign=None, excluded=None, filename="", scout_refs=None, audio_energy=None):
    """Pick viral moments using active BYOK provider (Groq GPT-OSS 120B or Gemini) backed by live Scout references."""
    if scout_refs is None:
        try:
            from campaign_scout import scout_viral_references
            scout_refs = scout_viral_references(campaign=campaign, filename=filename)
        except Exception:
            scout_refs = {"query": "", "items": [], "prompt_block": ""}

    st = get_ai_settings(vault)
    if st["provider"] == "gemini" and st["gemini_configured"]:
        return gemini_ai.suggest_moments_ai(vault, cues, duration, campaign=campaign, excluded=excluded, filename=filename, scout_refs=scout_refs, audio_energy=audio_energy)
    if not st["groq_configured"]:
        if st["gemini_configured"]:
            return gemini_ai.suggest_moments_ai(vault, cues, duration, campaign=campaign, excluded=excluded, filename=filename, scout_refs=scout_refs, audio_energy=audio_energy)
        raise ValueError("Configure a Groq or Gemini API key in Settings first.")

    if not cues:
        raise ValueError("Transcribe the video first before running AI moment detection.")

    from story_moments import run_chunked_meaning_finder

    cfg = get_groq_config(vault)
    baseline = VIRAL_BASELINE_PROMPT if st["viral_baseline"] else ""
    cleaned = run_chunked_meaning_finder(
        call_llm_fn=lambda prompt: _call_groq_json(cfg["api_key"], cfg["model"], prompt, timeout=55),
        cues=cues,
        duration=duration,
        campaign=campaign,
        excluded=excluded,
        filename=filename,
        scout_refs=scout_refs,
        audio_energy=audio_energy,
        baseline_prompt=baseline,
        provider_label=f"Groq ({cfg['model']})",
        editing_approach="groq_ai",
        max_chunk_chars=12500,
        max_chunks=5,
        max_results=5,
    )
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


def plan_edit_from_prompt(vault, user_prompt, inputs, tracks, styles, transcript_snippets=None, influences=None, visual_parts=None):
    """AI Director: turn a plain-English edit description (+ optional clip frames & Scout influences) into a validated Montage plan."""
    prompt_text = " ".join(str(user_prompt or "").split()).strip()
    if len(prompt_text) < 4:
        raise ValueError("Describe the edit you want (e.g. 'Gojo & Geto dialogue with italic captions then drop into the beat').")
    if not inputs:
        raise ValueError("Upload at least one video to Studio or Library first so AI Director has footage to work with.")

    st = get_ai_settings(vault)
    cfg = get_groq_config(vault)
    gem_cfg = gemini_ai.get_config(vault)
    if not cfg.get("api_key") and not gem_cfg.get("api_key"):
        raise ValueError("Save a Groq or Gemini API key in AI Settings first to use AI Director.")

    valid_styles = {str(s["id"]): s for s in (styles or []) if isinstance(s, dict) and s.get("id")}
    if not valid_styles:
        valid_styles = {"hopecore_cinema": {"id": "hopecore_cinema", "default_hook_music_vol": 14, "default_music_vol": 112, "default_shots": 16}}
    valid_caption_styles = (
        "doom_editorial", "cinema_serif", "editorial_italic", "gothic_aura",
        "highlight_reveal", "clean_reveal", "bold_pop", "mint_focus",
        "comic_punch", "cinema", "standard",
    )

    snippets = transcript_snippets or {}
    source_lines = []
    source_by_key = {}
    for idx, item in enumerate(inputs[:14]):
        key = f"{item['source_type']}:{item['source_id']}"
        source_by_key[key] = item
        sp_info = ""
        if item.get("has_transcript"):
            sp_info = f" | transcript={item.get('cue_count', 0)} cues (speech {item.get('speech_start')}s..{item.get('speech_end')}s)"
        snip = snippets.get(key) or ""
        snip_str = f"\n    excerpt: {snip[:380]}" if snip else ""
        source_lines.append(
            f"  [{idx}] key={key} | name={item.get('name', 'video')} | dur={item.get('duration', 0)}s | "
            f"{item.get('width', 0)}x{item.get('height', 0)}{sp_info}{snip_str}"
        )

    track_lines = []
    track_by_id = {}
    for tr in (tracks or [])[:20]:
        tid = str(tr.get("id") or "")
        if not tid:
            continue
        track_by_id[tid] = tr
        track_lines.append(
            f"  - id={tid} | name={tr.get('name', tid)} | dur={tr.get('duration', 0)}s | cat={tr.get('category', 'Music')}"
        )

    style_lines = [
        f"  - id={sid} | {s.get('name', sid)}: {s.get('summary', '')}"
        for sid, s in valid_styles.items()
    ]

    clean_influences = []
    for inf in (influences or [])[:4]:
        if not isinstance(inf, dict):
            continue
        t = " ".join(str(inf.get("title") or "").split()).strip()[:120]
        if not t:
            continue
        plat = str(inf.get("platform") or inf.get("source") or "").strip()[:24]
        author = str(inf.get("author") or inf.get("channel") or "").strip()[:50]
        views = str(inf.get("views") or "").strip()[:24]
        clean_influences.append(
            f"  - [{plat or 'ref'}] \"{t}\""
            + (f" by {author}" if author else "")
            + (f" ({views})" if views else "")
        )
    influence_block = (
        "SCOUT STYLE & SOURCE INFLUENCES SELECTED BY USER (model their hook energy, pacing, aesthetic, caption vibe & title style; mention in 'summary' how you used them):\n"
        + "\n".join(clean_influences)
        + "\n\n"
        if clean_influences
        else ""
    )

    director_prompt = (
        "You are CutVelo's AI Director. A creator described an edit they want in plain English.\n"
        "Translate their request into a strict CutVelo Montage Builder JSON plan using ONLY the available sources, tracks, and styles below.\n\n"
        "CUTVELO DIRECTOR RULES:\n"
        "- Choose the best matching preset style:\n"
        "  * 'adaptive_dynamic' (RECOMMENDED DEFAULT for clean high-contrast dynamic edits): template-minimal adaptive engine that analyzes the music's real bass/beat hits and each clip's brightness/contrast, then randomly places audio-synced transitions, recorded camera shifts, and downloaded VFX overlays with sparse punchy keyword captions\n"
        "  * 'viral_glow_loop': high-contrast luminous light-bloom edits (Gojo / JJK / anime / hype edits with chromatic & manga impact hits, randomized swipe-up/down, box-expand & split-slice transitions & true seamless end-to-start infinite loop)\n"
        "  * 'electric_flash_amv': Kashimo / JJK / hard AE anime edits (raw intro -> electric silver/cyan-violet grade whiplash, typewriter pill caption + giant center impact word, milky white exposure flash decays, box-expand insets, manga ink hits, randomized swipes & hard blackout reverb outro)\n"
        "  * 'hopecore_cinema': emotional/nostalgic anime edits (Gojo & Geto, Naruto, sunlit golden-hour bloom, dialogue → beat drop)\n"
        "  * 'noisy_cinema': Noisy campaign / movie / villain / dread / aura edits (punch-in zooms, impact flashes, natural 1.0x flow, exact 1.0x song speed, seamless loop)\n"
        "  * 'aura_blackout': fast hype action / blackout flash cuts\n"
        "  * 'beauty_reflection': 'Beauty of...' glossy reflection intro + slow painterly HDR shots\n"
        "  * 'square_cinema': 1:1 square cold silver-cyan anime aesthetic\n"
        "  * 'dark_aura': dark phonk / moody high-contrast\n"
        "  * 'velocity_drop': TikTok velocity ramp beat cuts\n"
        "- If the user asks for dialogue/talking at the start with captions and the edit playing AFTER they finish talking:\n"
        "  set keep_hook_speech=true, burn_hook_transcript=true, snap_hook_to_dialogue=true, isolate_vocals=true, hook_music_volume=14..38, hook_caption='' (empty so spoken captions show cleanly).\n"
        "- If the user mentions a specific opening banner title, set hook_caption to a short punchy 2-6 word ASCII line; otherwise leave hook_caption empty.\n"
        "- Default aspect_mode='full_916' unless user specifically asks for 4:3 / cinema bars ('cinema_43').\n"
        "- Default pacing_mode='major_drops' for natural 16-24s flow (or 'rapid_beats' if they ask for super fast rapid cuts).\n"
        "- Pick caption style matching the vibe: 'editorial_italic' or 'cinema_serif' for anime/nostalgia, 'doom_editorial' or 'gothic_aura' for dark/villain/Noisy, 'bold_pop' or 'mint_focus' for hype/creator clips.\n"
        "- Default channel_tag='CUTVELO' and channel_tag_mode='both' unless user specifies a different tag or asks for no tag ('off').\n"
        "- Keep hook_start & hook_duration within the chosen hook_source's duration (hook_duration between 3.0 and 22.0).\n\n"
        f"{influence_block}"
        f"USER REQUEST:\n{prompt_text}\n\n"
        f"AVAILABLE VIDEO SOURCES:\n{chr(10).join(source_lines)}\n\n"
        f"AVAILABLE MUSIC TRACKS:\n{chr(10).join(track_lines) if track_lines else '  (none — set track_id to null)'}\n\n"
        f"AVAILABLE PRESET STYLES:\n{chr(10).join(style_lines)}\n\n"
        f"AVAILABLE CAPTION STYLES: {', '.join(valid_caption_styles)}\n\n"
        "Return STRICT JSON only:\n"
        "{\n"
        '  "summary": "1-sentence summary of the edit plan you built",\n'
        '  "title": "punchy title <= 65 chars",\n'
        '  "style": "one valid style id",\n'
        '  "aspect_mode": "full_916 or cinema_43",\n'
        '  "pacing_mode": "major_drops or rapid_beats",\n'
        '  "hook_source_key": "exact key from AVAILABLE VIDEO SOURCES",\n'
        '  "montage_source_keys": ["1 to 6 exact keys from AVAILABLE VIDEO SOURCES"],\n'
        '  "hook_start": 0.0,\n'
        '  "hook_duration": 8.0,\n'
        '  "snap_hook_to_dialogue": true,\n'
        '  "keep_hook_speech": true,\n'
        '  "burn_hook_transcript": true,\n'
        '  "isolate_vocals": true,\n'
        '  "hook_caption": "",\n'
        '  "hook_caption_style": "editorial_italic",\n'
        '  "track_id": "exact track id or null",\n'
        '  "hook_music_volume": 14,\n'
        '  "edit_music_volume": 112,\n'
        '  "target_shots": 16,\n'
        '  "channel_tag": "CUTVELO",\n'
        '  "channel_tag_mode": "both"\n'
        "}"
    )

    v_parts = [p for p in (visual_parts or []) if isinstance(p, dict) and p.get("b64")]
    if v_parts:
        director_prompt += (
            "\n\nVISUAL INSPECTION INSTRUCTIONS (IMAGES ATTACHED):\n"
            "- You are seeing actual timestamped contact-sheet frames from the user's uploaded video(s) and/or Scout influence thumbnails.\n"
            "- Visually avoid starting hook_start on dark screens, studio logos, or green MPA rating cards — pick the exact timestamp where the main character's face/dialogue or key visual clearly appears.\n"
            "- Match the lighting, color grade, and framing vibe of any attached Scout reference thumbnails.\n"
        )

    raw = None
    vision_used = False
    used_model = cfg["model"]
    if gem_cfg.get("api_key") and (v_parts or st.get("provider") == "gemini" or not cfg.get("api_key")):
        try:
            raw = gemini_ai._call_gemini_vision(
                gem_cfg["api_key"],
                gem_cfg["model"],
                director_prompt,
                image_parts=v_parts,
                timeout=60,
            )
            vision_used = bool(v_parts)
            used_model = f"Gemini Vision · {gem_cfg['model']}" if vision_used else f"Gemini · {gem_cfg['model']}"
        except Exception:
            if not cfg.get("api_key"):
                raise
            raw = None
    if raw is None:
        raw = _call_groq_json(cfg["api_key"], cfg["model"], director_prompt, timeout=45)
        vision_used = False
        used_model = cfg["model"]
    if not isinstance(raw, dict):
        raise ValueError("AI Director did not return a valid edit plan.")

    style_id = str(raw.get("style") or "adaptive_dynamic").strip().lower()
    if style_id not in valid_styles:
        style_id = "adaptive_dynamic" if "adaptive_dynamic" in valid_styles else next(iter(valid_styles))
    style_def = valid_styles[style_id]

    default_key = f"{inputs[0]['source_type']}:{inputs[0]['source_id']}"
    hook_key = str(raw.get("hook_source_key") or default_key).strip()
    if hook_key not in source_by_key:
        hook_key = default_key
    hook_item = source_by_key[hook_key]

    m_keys = []
    for k in (raw.get("montage_source_keys") or []):
        ks = str(k or "").strip()
        if ks in source_by_key and ks not in m_keys:
            m_keys.append(ks)
    if not m_keys:
        m_keys = [f"{it['source_type']}:{it['source_id']}" for it in inputs[:3]]

    dur = float(hook_item.get("duration") or 12.0)
    try:
        h_start = max(0.0, float(raw.get("hook_start") or 0.0))
    except (TypeError, ValueError):
        h_start = 0.0
    if h_start >= max(0.0, dur - 2.5):
        h_start = 0.0
    try:
        h_dur = float(raw.get("hook_duration") or 8.0)
    except (TypeError, ValueError):
        h_dur = 8.0
    h_dur = round(max(2.5, min(26.0, min(h_dur, max(2.5, dur - h_start)))), 2)

    snap_dialogue = bool(raw.get("snap_hook_to_dialogue", False))
    if snap_dialogue and isinstance(hook_item.get("speech_end"), (int, float)) and hook_item["speech_end"] > 0:
        sp_end = float(hook_item["speech_end"])
        sp_start = float(hook_item.get("speech_start") or 0.0)
        if h_start >= sp_end - 0.5:
            h_start = round(max(0.0, sp_start), 2)
        if (sp_end - h_start) <= 22.0:
            h_dur = round(max(2.5, min(22.0, sp_end - h_start + 0.18)), 2)

    aspect_mode = str(raw.get("aspect_mode") or "full_916").strip().lower()
    if aspect_mode not in ("full_916", "cinema_43"):
        aspect_mode = "full_916"
    pacing_mode = str(raw.get("pacing_mode") or ("major_drops" if style_id == "noisy_cinema" else "major_drops")).strip().lower()
    if pacing_mode not in ("major_drops", "rapid_beats"):
        pacing_mode = "major_drops"

    cap_style = str(raw.get("hook_caption_style") or ("doom_editorial" if style_id == "noisy_cinema" else "editorial_italic")).strip().lower()
    if cap_style not in valid_caption_styles:
        cap_style = "editorial_italic"

    track_id = str(raw.get("track_id") or "").strip() or None
    if track_id and track_id not in track_by_id:
        track_id = next(iter(track_by_id), None)
    elif track_id is None and track_by_id:
        track_id = next(iter(track_by_id), None)

    try:
        hook_mvol = int(round(max(0, min(60, float(raw.get("hook_music_volume") if raw.get("hook_music_volume") is not None else style_def.get("default_hook_music_vol", 14))))))
    except (TypeError, ValueError):
        hook_mvol = int(style_def.get("default_hook_music_vol", 14))
    try:
        edit_mvol = int(round(max(40, min(130, float(raw.get("edit_music_volume") if raw.get("edit_music_volume") is not None else style_def.get("default_music_vol", 112))))))
    except (TypeError, ValueError):
        edit_mvol = int(style_def.get("default_music_vol", 112))
    try:
        target_shots = int(max(6, min(28, int(raw.get("target_shots") or style_def.get("default_shots", 16)))))
    except (TypeError, ValueError):
        target_shots = int(style_def.get("default_shots", 16))

    tag_mode = str(raw.get("channel_tag_mode") or "both").strip().lower()
    if tag_mode not in ("both", "in_video", "end_card", "off"):
        tag_mode = "both"
    channel_tag = re.sub(r"[^\x20-\x7E]", "", str(raw.get("channel_tag") if raw.get("channel_tag") is not None else "CUTVELO")).strip()[:28]

    hook_caption = " ".join(str(raw.get("hook_caption") or "").split()).strip()[:80]
    title = " ".join(str(raw.get("title") or "").split()).strip()[:80] or f"CutVelo {style_def.get('name', 'Edit')}"
    summary = " ".join(str(raw.get("summary") or "").split()).strip()[:240] or f"Built a {style_def.get('name', style_id)} plan from your prompt."

    return {
        "summary": summary,
        "title": title,
        "style": style_id,
        "aspect_mode": aspect_mode,
        "pacing_mode": pacing_mode,
        "hook_source": {"source_type": hook_item["source_type"], "source_id": hook_item["source_id"]},
        "montage_sources": [
            {"source_type": source_by_key[k]["source_type"], "source_id": source_by_key[k]["source_id"]}
            for k in m_keys
        ],
        "hook_start": round(h_start, 2),
        "hook_duration": h_dur,
        "snap_hook_to_dialogue": snap_dialogue,
        "keep_hook_speech": bool(raw.get("keep_hook_speech", True)),
        "burn_hook_transcript": bool(raw.get("burn_hook_transcript", True)),
        "isolate_vocals": bool(raw.get("isolate_vocals", True)),
        "hook_caption": hook_caption,
        "hook_caption_style": cap_style,
        "track_id": track_id,
        "hook_music_volume": hook_mvol,
        "edit_music_volume": edit_mvol,
        "target_shots": target_shots,
        "channel_tag": channel_tag,
        "channel_tag_mode": tag_mode,
        "model": used_model,
        "vision_used": vision_used,
        "vision_frames": len(v_parts) if vision_used else 0,
        "prompt": prompt_text,
    }

