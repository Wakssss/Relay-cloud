"""Meaning-First Story-Arc Moment Finder for CutVelo.

Replaces shallow keyword/12-24s-fragment picking and line-striding truncation with:
1. Content-format profiling (podcast_interview vs story_commentary vs high_action_short)
   so podcasts get real 34-62s complete story arcs instead of chopped 15s soundbites.
2. Zero-striding overlapping contiguous story chunks across full 1-3 hour episodes so
   no conversation is ever sliced in half or ignored past minute 12.
3. Semantic meaning & creativity evaluation (contrarian insights, vulnerable confessions,
   debate tension, vivid analogies, earned payoffs) shared by Groq, Gemini, and local fallback.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import re
import uuid


_PODCAST_HINT_RE = re.compile(
    r"\b(?:podcast|interview|episode|ep\.?\s*\d+|ep\d+|diary\s+of|rogan|huberman|lex\s+fridman|"
    r"chris\s+williamson|modern\s+wisdom|theo\s+von|flagrant|impulsive|talk\s+show|panel|"
    r"fireside|conversation|q&a|q\s*&\s*a|guest|host|founder|ceo)\b",
    re.I,
)
_ACTION_HINT_RE = re.compile(
    r"\b(?:gta|fortnite|valorant|minecraft|cod|warzone|gaming|stream|twitch|kick|mrbeast|"
    r"challenge|prank|stunt|speedrun|fight|boxing|ufc|amv|anime|edit|montage)\b",
    re.I,
)
_DEPTH_MARKERS = (
    r"\b(?:the\s+real\s+reason|the\s+truth\s+is|nobody\s+talks\s+about|people\s+don't\s+realize|"
    r"most\s+people\s+think|everyone\s+thinks|i\s+realized|i\s+learned|the\s+mistake|"
    r"changed\s+my\s+life|broke\s+me|saved\s+me|ironically|paradox|psychology|addicted|"
    r"regret|afraid|honestly|confess|secret|lie|myth|trap|illusion|wrong\s+about)\b",
    r"\b(?:because|however|instead|actually|until|suddenly|turned\s+out|which\s+means|that's\s+why)\b",
    r"\b(?:for\s+example|imagine|picture\s+this|think\s+about\s+it|here's\s+what\s+happened|"
    r"remember\s+when|one\s+day|years\s+ago)\b",
)


def detect_content_profile(
    cues: list[dict],
    duration: float,
    campaign: dict | None = None,
    filename: str = "",
    scout_refs: dict | None = None,
) -> dict:
    """Classify the source into podcast_interview | story_commentary | high_action_short
    and compute appropriate complete-arc clip duration targets."""
    dur = max(1.0, float(duration or 0.0))
    camp_title = str((campaign or {}).get("title") or "")
    camp_rules = " ".join(str(r) for r in ((campaign or {}).get("rules") or [])[:8])
    meta_blob = f"{filename} {camp_title} {camp_rules}"

    total_words = sum(len(str(c.get("text") or "").split()) for c in (cues or []))
    wps = total_words / max(1.0, dur)
    q_count = sum(1 for c in (cues or []) if "?" in str(c.get("text") or ""))
    q_per_min = q_count / max(0.5, dur / 60.0)

    is_podcast_hint = bool(_PODCAST_HINT_RE.search(meta_blob))
    is_action_hint = bool(_ACTION_HINT_RE.search(meta_blob))

    if is_podcast_hint or (dur >= 420.0 and wps >= 1.65 and not is_action_hint) or (dur >= 240.0 and wps >= 1.9 and q_per_min >= 1.2 and not is_action_hint):
        profile_type = "podcast_interview"
        base_min, sweet_lo, sweet_hi, base_max = 26.0, 35.0, 62.0, 75.0
    elif (dur >= 150.0 and wps >= 1.75 and not is_action_hint):
        profile_type = "story_commentary"
        base_min, sweet_lo, sweet_hi, base_max = 20.0, 28.0, 52.0, 65.0
    else:
        profile_type = "high_action_short"
        base_min, sweet_lo, sweet_hi, base_max = 12.0, 15.0, 32.0, 55.0

    # Respect Scout's winning viral duration band if Module 3 playbook provided one
    playbook = (scout_refs or {}).get("playbook") or {}
    scout_dur = playbook.get("duration_band") or {}
    if isinstance(scout_dur, dict) and scout_dur.get("median_sec"):
        s_med = float(scout_dur["median_sec"])
        s_lo = float(scout_dur.get("p25_sec") or max(14.0, s_med * 0.72))
        s_hi = float(scout_dur.get("p75_sec") or min(70.0, s_med * 1.28))
        if profile_type == "podcast_interview":
            # Keep podcasts substantive (never collapse below 28s even if some scouted shorts are quick teasers)
            sweet_lo = round(max(28.0, min(50.0, 0.5 * sweet_lo + 0.5 * s_lo)), 1)
            sweet_hi = round(max(sweet_lo + 14.0, min(68.0, 0.5 * sweet_hi + 0.5 * s_hi)), 1)
        else:
            sweet_lo = round(max(12.0, min(45.0, 0.55 * sweet_lo + 0.45 * s_lo)), 1)
            sweet_hi = round(max(sweet_lo + 10.0, min(65.0, 0.55 * sweet_hi + 0.45 * s_hi)), 1)

    # Strictly honor any explicit campaign min/max rules
    camp_min = (campaign or {}).get("min_seconds")
    camp_max = (campaign or {}).get("max_seconds")
    if isinstance(camp_min, (int, float)) and camp_min > 0:
        min_sec = max(float(camp_min), min(base_min, float(camp_max or 90)))
    else:
        min_sec = min(base_min, max(8.0, dur * 0.45))
    if isinstance(camp_max, (int, float)) and camp_max > 0:
        max_sec = min(dur, float(camp_max))
    else:
        max_sec = min(dur, base_max)
    if max_sec < min_sec + 4.0:
        min_sec = max(4.0, min(min_sec, max_sec - 4.0))

    sweet_lo = max(min_sec, min(sweet_lo, max_sec - 2.0))
    sweet_hi = max(sweet_lo + 4.0, min(sweet_hi, max_sec))

    return {
        "content_type": profile_type,
        "min_sec": round(min_sec, 1),
        "sweet_lo": round(sweet_lo, 1),
        "sweet_hi": round(sweet_hi, 1),
        "max_sec": round(max_sec, 1),
        "wps": round(wps, 2),
        "label": (
            "Podcast / Interview (Complete Story Arc)"
            if profile_type == "podcast_interview"
            else ("Commentary / Storytelling" if profile_type == "story_commentary" else "High-Energy / Action Short")
        ),
    }


def _score_chunk_meaning_density(chunk_cues: list[dict]) -> float:
    """Rank contiguous transcript windows by narrative/insight density (not cheap clickbait)
    so multi-hour episodes inspect the richest sections first without skipping any sentences."""
    if not chunk_cues:
        return 0.0
    text = " ".join(str(c.get("text") or "") for c in chunk_cues)
    words = text.split()
    n_words = len(words)
    if n_words < 40:
        return 0.0
    hits = 0.0
    for idx, pat in enumerate(_DEPTH_MARKERS):
        cnt = len(re.findall(pat, text, re.I))
        weight = 2.6 if idx == 0 else (1.1 if idx == 1 else 1.8)
        hits += min(cnt, 18) * weight
    q_cnt = min(10, text.count("?"))
    # Reward varied vocabulary (real ideas) over repetitive small talk
    uniq = len(set(w.casefold().strip(".,?!\"'") for w in words)) / max(1, n_words)
    # Slight penalty for very start intro/sponsor boilerplate (first 45s of long episodes)
    start_t = float(chunk_cues[0].get("start") or 0.0)
    intro_pen = 0.72 if start_t < 25.0 and len(chunk_cues) > 25 else 1.0
    return ((hits / max(1.0, n_words / 180.0)) + q_cnt * 0.45 + uniq * 14.0) * intro_pen


def build_story_chunks(
    cues: list[dict],
    duration: float,
    max_chunk_chars: int = 11500,
    overlap_sec: float = 40.0,
    max_chunks: int = 5,
) -> list[dict]:
    """Partition the full transcript into contiguous, zero-skipping, overlapping story windows.

    Every chunk preserves 100% of spoken lines intact (never drops sentences with [::stride]).
    If an episode is 1-3 hours long (> max_chunks windows), selects up to max_chunks windows
    covering early / middle / late acts weighted by narrative & insight density.
    """
    if not cues:
        return []
    lines = []
    for c in cues:
        txt = " ".join(str(c.get("text") or "").split()).strip()
        if not txt:
            continue
        lines.append({
            "start": float(c.get("start") or 0.0),
            "end": float(c.get("end") or 0.0),
            "text": txt,
            "line": f"[{float(c.get('start') or 0.0):.2f}-{float(c.get('end') or 0.0):.2f}] {txt}",
        })
    if not lines:
        return []

    full_text = "\n".join(x["line"] for x in lines)
    if len(full_text) <= max_chunk_chars:
        return [{
            "index": 0,
            "start": lines[0]["start"],
            "end": lines[-1]["end"],
            "text": full_text,
            "density": _score_chunk_meaning_density(lines),
        }]

    # Build contiguous overlapping windows so stories spanning a chunk boundary stay intact
    windows: list[dict] = []
    n = len(lines)
    i = 0
    while i < n:
        cur_lines = []
        chars = 0
        j = i
        while j < n:
            ln = lines[j]["line"]
            if cur_lines and chars + len(ln) + 1 > max_chunk_chars:
                break
            cur_lines.append(lines[j])
            chars += len(ln) + 1
            j += 1
        if not cur_lines:
            break
        windows.append({
            "index": len(windows),
            "start": cur_lines[0]["start"],
            "end": cur_lines[-1]["end"],
            "text": "\n".join(x["line"] for x in cur_lines),
            "density": _score_chunk_meaning_density(cur_lines),
        })
        if j >= n:
            break
        # Step back by overlap_sec so any ~40s story near the boundary appears intact in the next window
        target_next_start = max(cur_lines[0]["start"] + 30.0, cur_lines[-1]["end"] - overlap_sec)
        next_i = j
        while next_i > i + 1 and lines[next_i - 1]["start"] >= target_next_start:
            next_i -= 1
        i = next_i if next_i > i else j

    if len(windows) <= max_chunks:
        return windows

    # Spread picks across acts (early, middle, late) by choosing the highest-meaning-density window in each act band
    selected: list[dict] = []
    band_size = len(windows) / float(max_chunks)
    for b in range(max_chunks):
        lo = int(round(b * band_size))
        hi = max(lo + 1, min(len(windows), int(round((b + 1) * band_size))))
        best = max(windows[lo:hi], key=lambda w: w["density"])
        selected.append(best)
    return selected


def build_meaning_moment_prompt(
    *,
    transcript_text: str,
    window_start: float,
    window_end: float,
    total_duration: float,
    profile: dict,
    max_picks: int = 5,
    campaign: dict | None = None,
    scout_refs: dict | None = None,
    excluded: list[dict] | None = None,
    baseline_prompt: str = "",
) -> str:
    """Build a meaning-first, creativity-focused prompt tailored to the detected content format."""
    ctype = profile["content_type"]
    min_s = profile["min_sec"]
    sw_lo = profile["sweet_lo"]
    sw_hi = profile["sweet_hi"]
    max_s = profile["max_sec"]

    camp_block = ""
    if campaign:
        rules_lines = "; ".join(str(r) for r in (campaign.get("rules") or [])[:12])
        topics_str = ", ".join(str(t) for t in (campaign.get("topics") or [])[:10])
        camp_block = f"\nCAMPAIGN BRIEF: {campaign.get('title', '')}\n"
        if topics_str:
            camp_block += f"Campaign topics: {topics_str}\n"
        if rules_lines:
            camp_block += f"Campaign rules (obey strictly): {rules_lines[:900]}\n"

    scout_block = (scout_refs or {}).get("prompt_block", "")
    excluded_block = ""
    if excluded:
        ranges = ", ".join(
            f"{float(m['start']):.0f}s-{float(m['end']):.0f}s"
            for m in excluded[:18]
            if "start" in m and "end" in m
        )
        if ranges:
            excluded_block = f"\nAvoid overlapping these already-reviewed ranges: {ranges}\n"

    if ctype == "podcast_interview":
        role_block = (
            "You are an elite viral podcast & short-form story editor (Diary of a CEO, Modern Wisdom, Joe Rogan, Chris Williamson level).\n"
            "DO NOT judge clips by loud buzzwords or surface keywords — judge them strictly by MEANING, ORIGINALITY, EMOTIONAL WEIGHT, AND CREATIVE STORYTELLING.\n"
            f"Target clip length: {min_s:.0f}s to {max_s:.0f}s, STRONGLY preferring complete {sw_lo:.0f}–{sw_hi:.0f}s story arcs so the viewer gets the FULL idea, context, and payoff (NEVER chop a great point into a weak 15s fragment!).\n\n"
            "WHAT MAKES A 10/10 PODCAST MOMENT (pick moments with at least one of these):\n"
            "1. CONTRARIAN TRUTH / PARADIGM SHIFT — challenges conventional wisdom with a sharp, undeniable explanation.\n"
            "2. VULNERABLE CONFESSION / REAL STORY — a specific turning point, failure, hidden cost, or raw human admission.\n"
            "3. UNFORGETTABLE MENTAL MODEL / ANALOGY — a creative reframe or metaphor people immediately save & share.\n"
            "4. TENSION / PUSHBACK / DEBATE — a host challenge or unexpected reversal that creates genuine dramatic stakes.\n"
            "5. EARNED EMOTIONAL OR COMEDIC PAYOFF — builds naturally and lands on a memorable punchline or mic-drop truth.\n\n"
            "STRICT REJECTION RULES:\n"
            "- NEVER pick shallow small talk, generic platitudes ('work hard', 'stay positive'), sponsor reads, or vague fragments missing their setup or conclusion.\n"
            "- Cut out slow throat-clearing ('um so yeah like basically...') so the clip opens right on the bold claim, intriguing question, or tension.\n"
            "- NEVER cut off mid-thought or right before the guest finishes the punchline/conclusion.\n"
        )
        hook_examples = (
            "HOOK REQUIREMENT: Write a sharp, thoughtful 4-8 word ALL CAPS ASCII hook (zero emojis, zero colons) rooted in the IDEA behind the clip "
            "(e.g. 'WHY HIGH ACHIEVERS FEEL EMPTY AT THE TOP', 'THE REAL REASON HE WALKED AWAY FROM MILLIONS', 'MOST PEOPLE CONFUSE COMFORT WITH HAPPINESS', 'SHE ASKED THE QUESTION HE COULD NOT DODGE'). "
            "NEVER write cheap generic clickbait ('INSANE MOMENT', 'CRAZY CLIP', 'WATCH THIS').\n"
        )
    elif ctype == "story_commentary":
        role_block = (
            "You are an elite short-form story editor finding complete, high-meaning commentary arcs.\n"
            "Judge moments by DEPTH OF IDEA, CREATIVE ANGLE, AND COMPLETE PAYOFF — never by surface buzzwords.\n"
            f"Target clip length: {min_s:.0f}s to {max_s:.0f}s, strongly preferring complete {sw_lo:.0f}–{sw_hi:.0f}s thought arcs (Hook Premise -> Evidence/Story -> Sharp Conclusion).\n"
            "Cut out slow narrator intros ('in this video today we will...') and never end mid-argument.\n"
        )
        hook_examples = (
            "HOOK REQUIREMENT: Write a sharp 4-8 word ALL CAPS ASCII hook rooted in the core insight or tension (zero emojis, zero colons, no generic 'INSANE CLIP').\n"
        )
    else:
        role_block = (
            "You are an elite viral short-form editor optimizing for instant 0-2s intrigue, originality, and complete comedic/action payoff.\n"
            "Prioritize genuinely clever, surprising, or escalating moments with a complete setup + reaction/payoff — not random loud noise.\n"
            f"Target clip length: {min_s:.0f}s to {max_s:.0f}s (preferring punchy {sw_lo:.0f}–{sw_hi:.0f}s complete beats).\n"
            "Cut slow lead-ins and NEVER cut off right before the reaction, rating, or punchline.\n"
        )
        hook_examples = (
            "HOOK REQUIREMENT: Write a natural 3-7 word ALL CAPS ASCII hook in 3rd-person (zero emojis, zero colons, no generic 'INSANE CLIP').\n"
        )

    cold_open_rule = (
        "OPTIONAL CLIMAX COLD-OPEN: Inside each clip [start, end], if there is a standout 1.2s–1.6s mic-drop line or reaction at least 4.0s AFTER start, "
        "return cold_open_start, cold_open_end, cold_open_text (3-6 word ALL CAPS ASCII teaser), and cold_open_sfx ('whoosh_snap', 'sub_boom', or 'record_scratch'). "
        "For thoughtful podcast clips where a flash cut would hurt the calm emotional tone, you may omit cold_open_start.\n"
    )

    return (
        f"{baseline_prompt}"
        f"{role_block}"
        f"{hook_examples}"
        f"{cold_open_rule}"
        f"Transcript window: {window_start:.1f}s to {window_end:.1f}s (full video {total_duration:.1f}s). "
        f"Pick up to {max_picks} distinct, non-overlapping moments strictly inside [{window_start:.1f}, {window_end:.1f}]. "
        "Never invent timestamps outside the transcript.\n"
        f"{camp_block}{scout_block}{excluded_block}\n"
        "Return STRICT JSON only:\n"
        '{"moments": [{"start": 124.5, "end": 172.0, "hook": "THE REAL REASON HE WALKED AWAY", '
        '"idea_type": "contrarian_insight", '
        '"story_arc": "Setup: admits burnout -> Insight: explains why chasing status traps founders -> Payoff: shares the rule that saved him", '
        '"meaning_score": 94, '
        '"reason": "Why this idea is original, emotionally resonant, and complete in 1 sentence", '
        '"cold_open_start": 161.2, "cold_open_end": 162.5, "cold_open_text": "WAIT UNTIL HE EXPLAINS WHY", "cold_open_sfx": "sub_boom"}]}\n\n'
        f"TRANSCRIPT:\n{transcript_text}"
    )


def validate_and_rank_ai_moments(
    raw_moments: list[dict],
    cues: list[dict],
    duration: float,
    profile: dict,
    *,
    provider_label: str,
    editing_approach: str,
    excluded: list[dict] | None = None,
    scout_refs: dict | None = None,
    max_results: int = 5,
) -> list[dict]:
    """Validate timestamps, prevent cliffhanger cut-offs, deduplicate across multi-chunk passes,
    and rank by meaning_score + arc completeness + episode spread."""
    from studio import trim_cliffhanger_tail

    min_s = float(profile["min_sec"])
    max_s = float(profile["max_sec"])
    sw_lo = float(profile["sweet_lo"])
    sw_hi = float(profile["sweet_hi"])
    scout_count = len((scout_refs or {}).get("items") or [])
    scout_version = int((scout_refs or {}).get("version") or 3)

    parsed: list[dict] = []
    for item in raw_moments or []:
        if not isinstance(item, dict):
            continue
        try:
            s = max(0.0, min(float(duration), float(item["start"])))
            e = max(0.0, min(float(duration), float(item["end"])))
        except (KeyError, TypeError, ValueError):
            continue
        if e <= s + 2.0:
            continue
        s, e = trim_cliffhanger_tail(
            cues, s, e, duration,
            minimum=max(4.0, min_s - 3.0),
            maximum=min(max_s + 4.0, 180.0),
        )
        clip_len = e - s
        if clip_len < max(4.0, min_s - 4.0) or clip_len > min(max_s + 5.0, 180.0):
            continue

        # Reject overlap with already-excluded moments
        if any(
            max(0.0, min(e, float(r["end"])) - max(s, float(r["start"])))
            / max(1e-6, min(clip_len, float(r["end"]) - float(r["start"]))) >= 0.25
            for r in (excluded or [])
            if "start" in r and "end" in r
        ):
            continue

        meaning_sc = min(
            100,
            max(
                1,
                int(float(item.get("meaning_score") or item.get("score") or item.get("dopamine_score") or 86)),
            ),
        )
        # Small bonus for landing inside the format's ideal complete-arc length band
        len_bonus = 4.0 if (sw_lo <= clip_len <= sw_hi) else (0.0 if clip_len >= min_s else -6.0)
        idea_type = str(item.get("idea_type") or "story_arc").strip()[:40]
        story_arc = str(item.get("story_arc") or "").strip()[:260]
        hook = re.sub(r"[^\x20-\x7E]", "", str(item.get("hook") or item.get("title") or "Viral moment")).strip()[:150] or "Viral moment"
        raw_reason = str(item.get("reason") or f"{provider_label} pick").strip()[:360]
        full_reason = f"{raw_reason} ({story_arc})" if story_arc and story_arc.lower() not in raw_reason.lower() else raw_reason

        cold_open_cfg = None
        try:
            if item.get("cold_open_start") is not None and item.get("cold_open_end") is not None:
                co_s_rel = float(item["cold_open_start"]) - s
                co_e_rel = float(item["cold_open_end"]) - s
                if co_s_rel >= 2.5 and co_e_rel <= clip_len - 0.15 and 0.9 <= (co_e_rel - co_s_rel) <= 2.2:
                    co_sfx = str(item.get("cold_open_sfx") or "whoosh_snap").strip().lower()
                    if co_sfx not in ("whoosh_snap", "sub_boom", "record_scratch"):
                        co_sfx = "whoosh_snap"
                    cold_open_cfg = {
                        "enabled": True,
                        "cold_open_start": round(co_s_rel, 2),
                        "cold_open_end": round(co_e_rel, 2),
                        "teaser_text": re.sub(r"[^\x20-\x7E]", "", str(item.get("cold_open_text") or "")).strip()[:44],
                        "sfx_style": co_sfx,
                    }
        except (TypeError, ValueError):
            cold_open_cfg = None

        parsed.append({
            "_sort_score": meaning_sc + len_bonus,
            "id": uuid.uuid4().hex,
            "start": round(s, 3),
            "end": round(e, 3),
            "hook": hook,
            "title": hook[:90],
            "reason": f"{provider_label}: {full_reason[:400]}",
            "story_arc": story_arc,
            "idea_type": idea_type,
            "content_type": profile["content_type"],
            "score": meaning_sc,
            "meaning_score": meaning_sc,
            "hook_score": max(1, min(10, round(meaning_sc / 10))),
            "dopamine_score": meaning_sc,
            "retention_hook_type": str(item.get("retention_hook_type") or idea_type)[:40],
            "cold_open": cold_open_cfg,
            "ending_review_required": True,
            "campaign_matches": [],
            "feedback": "unreviewed",
            "crop_x": 50,
            "editing_approach": editing_approach,
            "ai_generated_suggestion": True,
            "scout_referenced": scout_count,
            "scout_version": scout_version,
        })

    # Rank highest meaning_score first, deduplicating overlaps across chunks
    parsed.sort(key=lambda m: (-m["_sort_score"], m["start"]))
    chosen: list[dict] = []
    for cand in parsed:
        c_len = cand["end"] - cand["start"]
        if any(
            max(0.0, min(cand["end"], ex["end"]) - max(cand["start"], ex["start"]))
            / max(1e-6, min(c_len, ex["end"] - ex["start"])) >= 0.25
            for ex in chosen
        ):
            continue
        out = {k: v for k, v in cand.items() if k != "_sort_score"}
        out["rank"] = 100 - len(chosen) * 5
        chosen.append(out)
        if len(chosen) >= max_results:
            break
    return chosen


def run_chunked_meaning_finder(
    *,
    call_llm_fn,
    cues: list[dict],
    duration: float,
    campaign: dict | None = None,
    excluded: list[dict] | None = None,
    filename: str = "",
    scout_refs: dict | None = None,
    baseline_prompt: str = "",
    provider_label: str = "AI",
    editing_approach: str = "groq_ai",
    max_chunk_chars: int = 11500,
    max_chunks: int = 5,
    max_results: int = 5,
) -> list[dict]:
    """Run zero-striding full-story chunked AI moment discovery across the entire episode."""
    profile = detect_content_profile(cues, duration, campaign=campaign, filename=filename, scout_refs=scout_refs)
    chunks = build_story_chunks(cues, duration, max_chunk_chars=max_chunk_chars, overlap_sec=40.0, max_chunks=max_chunks)
    if not chunks:
        return []

    picks_per_chunk = max_results if len(chunks) == 1 else (3 if len(chunks) <= 3 else 2)

    def _eval_chunk(ch: dict) -> list[dict]:
        prompt = build_meaning_moment_prompt(
            transcript_text=ch["text"],
            window_start=ch["start"],
            window_end=ch["end"],
            total_duration=duration,
            profile=profile,
            max_picks=picks_per_chunk,
            campaign=campaign,
            scout_refs=scout_refs,
            excluded=excluded,
            baseline_prompt=baseline_prompt,
        )
        res = call_llm_fn(prompt)
        return (res.get("moments") or []) if isinstance(res, dict) else []

    all_raw: list[dict] = []
    if len(chunks) == 1:
        all_raw.extend(_eval_chunk(chunks[0]))
    else:
        # Run up to 3 chunks concurrently so a 2-hour podcast finishes in ~10-15s instead of 60s!
        with ThreadPoolExecutor(max_workers=min(3, len(chunks))) as pool:
            futs = [pool.submit(_eval_chunk, ch) for ch in chunks]
            for fut in as_completed(futs):
                try:
                    all_raw.extend(fut.result() or [])
                except Exception:
                    continue

    return validate_and_rank_ai_moments(
        all_raw,
        cues,
        duration,
        profile,
        provider_label=provider_label,
        editing_approach=editing_approach,
        excluded=excluded,
        scout_refs=scout_refs,
        max_results=max_results,
    )
