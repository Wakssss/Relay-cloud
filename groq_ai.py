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
    cfg = get_groq_config(vault)
    prefs = get_ai_settings(vault)
    if not cfg["api_key"] or not prefs["groq_whisper_enabled"]:
        return False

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

    out = Path(output_folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "transcript.json").write_text(
        json.dumps({"words": words, "language": detected_lang, "engine": "groq_whisper"}),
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

