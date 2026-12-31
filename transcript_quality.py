"""Transcript hygiene, Whisper hallucination filtering, word-timestamp repair, and SRT word-sync preservation."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any


# Stock phrases Whisper models commonly hallucinate over silence, music intros, or outros.
_HALLUCINATION_EXACT_RE = re.compile(
    r"^(?:"
    r"thank(?:s|\s+you)(?:\s+so\s+much|\s+very\s+much)?\s+for\s+(?:watching|listening)(?:\s+this\s+video)?"
    r"|please\s+(?:like\s+and\s+)?subscribe(?:\s+to\s+(?:my|our|the)\s+channel)?"
    r"|don'?t\s+forget\s+to\s+(?:like\s+and\s+)?subscribe"
    r"|subtitles?\s+(?:by|provided\s+by|created\s+by|made\s+by)\b.*"
    r"|captions?\s+(?:by|provided\s+by)\b.*"
    r"|transcribed\s+by\b.*"
    r"|amara\.org.*"
    r"|www\.[a-z0-9.-]+\.[a-z]{2,}"
    r"|copyright\s+\d{4}.*"
    r"|mbc\s+news.*"
    r"|sbs\s+news.*"
    r"|\[?\s*(?:music|applause|laughter|silence|blank_audio|inaudible|foreign|cheering|sighs?)\s*\]?"
    r"|\(?\s*(?:music|applause|laughter|silence|upbeat\s+music|dramatic\s+music|sad\s+music)\s*\)?"
    r")$",
    re.I,
)

# Tokens that are detached punctuation or English clitics emitted separately by some tokenizers.
_DETACHED_SUFFIX_RE = re.compile(
    r"^(?:[.,!?;:%)\]\u201d\u2019]+|'(?:s|t|re|ve|ll|m|d)|n't)$",
    re.I,
)

_MUSIC_ONLY_RE = re.compile(r"^[\s♪♫♬♩♭♮#*~_\-.,!?()\[\]]+$")

_JUNK_FILENAME_TOKENS = {
    "mp4", "mov", "mkv", "webm", "m4v", "avi", "clip", "video", "source", "studio",
    "export", "output", "final", "render", "rendered", "copy", "trim", "trimmed",
    "youtube", "tiktok", "instagram", "reel", "shorts", "short", "twitch", "kick",
    "download", "upload", "imported", "local", "campaign", "master", "hd", "4k",
    "1080p", "720p", "60fps", "30fps", "h264", "hevc", "img", "vid", "dsc", "pxl",
}


def low_ram_environment() -> bool:
    """Detect constrained cloud containers (e.g. Render 512MB-2GB instances)."""
    if os.name == "nt" or str(os.environ.get("RELAY_HIGH_RAM") or "").strip().lower() in ("1", "true", "yes"):
        return False
    if os.environ.get("RENDER"):
        return True
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return kb <= 2_600_000  # <= ~2.5 GB RAM
    except Exception:
        pass
    return False


def build_whisper_prompt(filename: str = "", campaign: dict | None = None, extra_terms: list[str] | None = None) -> str:
    """Build a compact vocabulary-only prompt for Whisper proper-noun spelling (never instructions)."""
    terms: list[str] = ["CutVelo"]
    seen = {"cutvelo"}

    def _add(raw: str):
        clean = re.sub(r"[^\w\s'&.\-+]", " ", str(raw or "")).strip()
        clean = " ".join(clean.split())
        if not clean or len(clean) < 2 or len(clean) > 42:
            return
        low = clean.casefold()
        if low in seen or low in _JUNK_FILENAME_TOKENS:
            return
        if re.fullmatch(r"[0-9a-f]{10,}|\d+", low):
            return
        seen.add(low)
        terms.append(clean)

    if isinstance(campaign, dict):
        for key in ("brand", "creator", "title", "game", "show"):
            if campaign.get(key):
                _add(str(campaign[key]))
        for list_key in ("keywords", "required_terms", "hashtags", "handles"):
            for item in (campaign.get(list_key) or [])[:8]:
                _add(str(item).lstrip("#@"))

    if filename:
        stem = Path(str(filename)).stem
        parts = [p for p in re.split(r"[\s_\-.]+", stem) if p]
        meaningful = [
            p for p in parts
            if p.casefold() not in _JUNK_FILENAME_TOKENS
            and not re.fullmatch(r"[0-9a-f]{8,}|\d+", p.casefold())
            and len(p) >= 2
        ]
        if meaningful:
            _add(" ".join(meaningful[:6]))

    for item in extra_terms or []:
        _add(item)

    if len(terms) <= 1:
        return ""
    prompt = ", ".join(terms[:14])
    return prompt[:220]


def _normalize_alpha(text: str) -> str:
    cleaned = re.sub(r"[♪♫♬♩]+", " ", str(text or ""))
    cleaned = re.sub(r"^[\s.,!?;:\-–—\"'\u201c\u201d\u2018\u2019]+|[\s.,!?;:\-–—\"'\u201c\u201d\u2018\u2019]+$", "", cleaned)
    return " ".join(cleaned.split())


def is_hallucinated_segment(
    text: str,
    no_speech_prob: float | None = None,
    avg_logprob: float | None = None,
    compression_ratio: float | None = None,
) -> bool:
    """Return True when a Whisper segment exhibits silence-hallucination or runaway-loop signatures."""
    raw = str(text or "").strip()
    if not raw or _MUSIC_ONLY_RE.match(raw):
        return True
    norm = _normalize_alpha(raw)
    if not norm:
        return True
    if _HALLUCINATION_EXACT_RE.match(norm):
        return True

    if compression_ratio is not None and float(compression_ratio) > 2.65:
        return True
    if (
        no_speech_prob is not None
        and float(no_speech_prob) > 0.86
        and (avg_logprob is None or float(avg_logprob) < -0.95)
    ):
        return True

    # Detect single-word or 2-word runaway repetition loops (e.g. "you you you you you")
    tokens = [re.sub(r"\W+", "", t).casefold() for t in norm.split()]
    tokens = [t for t in tokens if t]
    if len(tokens) >= 6 and len(set(tokens)) == 1:
        return True
    if len(tokens) >= 10 and len(set(tokens)) <= 2:
        return True
    return False


def _restore_punctuation_from_segments(words: list[dict], segments: list[dict]) -> None:
    """Transfer trailing punctuation (.,?!) from Whisper segment text onto bare word tokens when missing."""
    if not words or not segments:
        return
    seg_tokens: list[tuple[float, float, str, str]] = []
    for seg in segments:
        s_start = float(seg.get("start") or 0.0)
        s_end = float(seg.get("end") or s_start)
        for tok in str(seg.get("text") or "").split():
            core = re.sub(r"^[^\w']+|[^\w']+$", "", tok).casefold()
            if core:
                seg_tokens.append((s_start - 0.35, s_end + 0.35, core, tok))
    if not seg_tokens:
        return

    cursor = 0
    n_seg = len(seg_tokens)
    for w in words:
        w_txt = str(w.get("text") or "").strip()
        if not w_txt or re.search(r"[.,!?;:][\"'\u201d\u2019)]*$", w_txt):
            continue
        w_core = re.sub(r"^[^\w']+|[^\w']+$", "", w_txt).casefold()
        if not w_core:
            continue
        w_mid = 0.5 * (float(w["start"]) + float(w["end"]))
        # Search small window near cursor for matching token within the segment time window
        for j in range(max(0, cursor - 2), min(n_seg, cursor + 8)):
            st0, st1, s_core, full_tok = seg_tokens[j]
            if st0 <= w_mid <= st1 and s_core == w_core:
                m_tail = re.search(r"([.,!?][\"'\u201d\u2019)]*)$", full_tok)
                if m_tail:
                    w["text"] = w_txt + m_tail.group(1)
                cursor = j + 1
                break


def clean_and_repair_words(
    raw_words: list[dict] | None,
    raw_segments: list[dict] | None = None,
    duration: float | None = None,
    time_offset: float = 0.0,
) -> list[dict]:
    """Repair zero-duration Whisper words, drop hallucinations/stutters, merge clitics, and enforce monotonic bounds."""
    max_dur = float(duration) if (duration is not None and float(duration) > 0) else None
    offset = float(time_offset or 0.0)

    bad_spans: list[tuple[float, float]] = []
    kept_segments: list[dict] = []
    for seg in raw_segments or []:
        if not isinstance(seg, dict):
            continue
        s_txt = str(seg.get("text") or "").strip()
        try:
            s0 = float(seg.get("start") or 0.0) + offset
            e0 = float(seg.get("end") or s0) + offset
        except (TypeError, ValueError):
            continue
        if is_hallucinated_segment(
            s_txt,
            no_speech_prob=seg.get("no_speech_prob"),
            avg_logprob=seg.get("avg_logprob"),
            compression_ratio=seg.get("compression_ratio"),
        ):
            bad_spans.append((s0 + 0.02, e0 - 0.02))
        else:
            kept_segments.append({"start": s0, "end": e0, "text": s_txt})

    def _in_bad_span(t_mid: float) -> bool:
        return any(bs <= t_mid <= be for bs, be in bad_spans if be > bs)

    staged: list[dict] = []
    source_items = list(raw_words or [])
    from_segments_fallback = False
    if not source_items and kept_segments:
        source_items = kept_segments
        from_segments_fallback = True

    for item in source_items:
        if not isinstance(item, dict):
            continue
        txt = str(item.get("text") if "text" in item else item.get("word", "")).strip()
        txt = re.sub(r"[♪♫♬♩]+", "", txt).strip()
        if not txt or _MUSIC_ONLY_RE.match(txt):
            continue
        if _HALLUCINATION_EXACT_RE.match(_normalize_alpha(txt)):
            continue
        try:
            if "start" in item:
                s = float(item.get("start") or 0.0) + offset
            else:
                s = float(item.get("startUs") or 0.0) / 1_000_000.0 + offset
            if "end" in item:
                e = float(item.get("end") if item.get("end") is not None else s) + offset
            else:
                e = float(item.get("endUs") or 0.0) / 1_000_000.0 + offset
        except (TypeError, ValueError):
            continue

        if max_dur is not None:
            if s >= max_dur - 0.01:
                continue
            s = max(0.0, s)
            e = min(max_dur, max(0.0, e))
        else:
            s = max(0.0, s)
            e = max(0.0, e)

        mid = 0.5 * (s + max(s, e))
        if not from_segments_fallback and bad_spans and _in_bad_span(mid):
            continue

        # Split multi-word segment fallback tokens proportionally so word-level pipeline stays uniform
        parts = txt.split() if from_segments_fallback else [txt]
        span = max(0.06, e - s)
        total_chars = max(1, sum(len(p) for p in parts))
        acc_chars = 0
        for part in parts:
            ps = s + span * (acc_chars / total_chars)
            acc_chars += len(part)
            pe = s + span * (acc_chars / total_chars) if len(parts) > 1 else e
            staged.append({"text": part, "start": ps, "end": pe})

    if not staged:
        return []

    staged.sort(key=lambda w: (w["start"], w["end"]))

    # 1. Merge detached punctuation or contraction suffixes onto the preceding word
    merged: list[dict] = []
    for w in staged:
        tok = w["text"]
        if merged and _DETACHED_SUFFIX_RE.match(tok) and (w["start"] - merged[-1]["end"]) <= 0.6:
            merged[-1]["text"] = merged[-1]["text"] + tok
            merged[-1]["end"] = max(merged[-1]["end"], w["end"])
        else:
            merged.append(dict(w))

    # 2. Repair zero-duration or inverted timestamps (Whisper DTW often sets start == end on fast words like "I", "a", "to")
    n = len(merged)
    for i, w in enumerate(merged):
        s = w["start"]
        e = w["end"]
        if e <= s + 0.015:
            next_s = merged[i + 1]["start"] if i + 1 < n else (max_dur if max_dur is not None else s + 0.16)
            if next_s > s + 0.02:
                e = min(next_s, s + 0.12)
            elif i > 0 and s - merged[i - 1]["start"] > 0.06:
                # Borrow a tiny slice from the previous word so this word isn't lost
                borrow = min(0.04, 0.4 * (s - merged[i - 1]["start"]))
                merged[i - 1]["end"] = max(merged[i - 1]["start"] + 0.02, s - borrow)
                s = merged[i - 1]["end"]
                e = s + max(0.03, borrow)
            else:
                e = s + 0.05
            if max_dur is not None:
                e = min(max_dur, e)
                if e <= s:
                    s = max(0.0, max_dur - 0.04)
                    e = max_dur
            w["start"] = s
            w["end"] = e

    # 3. Enforce monotonic non-overlapping boundaries so two caption overlays never double-draw
    for i in range(1, len(merged)):
        prev = merged[i - 1]
        cur = merged[i]
        if cur["start"] < prev["end"]:
            mid = 0.5 * (prev["end"] + cur["start"])
            if mid > prev["start"] + 0.02 and cur["end"] > mid + 0.02:
                prev["end"] = mid
                cur["start"] = mid
            elif cur["end"] > prev["end"] + 0.02:
                cur["start"] = prev["end"]
            else:
                cur["start"] = min(prev["end"], cur["end"] - 0.02)
                prev["end"] = max(prev["start"] + 0.02, cur["start"])

    # 4. Collapse runaway Whisper single-word stutter loops (5+ identical words in a tight burst)
    deduped: list[dict] = []
    idx = 0
    while idx < len(merged):
        norm_i = re.sub(r"\W+", "", merged[idx]["text"]).casefold()
        run_end = idx + 1
        if norm_i:
            while (
                run_end < len(merged)
                and re.sub(r"\W+", "", merged[run_end]["text"]).casefold() == norm_i
                and (merged[run_end]["start"] - merged[run_end - 1]["end"]) < 0.45
            ):
                run_end += 1
        if run_end - idx >= 5:
            # Keep single word at the start of the hallucinated stutter burst
            deduped.append(merged[idx])
            idx = run_end
        else:
            deduped.append(merged[idx])
            idx += 1

    # 5. Restore trailing punctuation from segment text if words came back unpunctuated
    if not from_segments_fallback and kept_segments:
        _restore_punctuation_from_segments(deduped, kept_segments)

    out: list[dict] = []
    for w in deduped:
        s_r = round(float(w["start"]), 3)
        e_r = round(float(w["end"]), 3)
        if e_r <= s_r:
            e_r = round(s_r + 0.04, 3)
            if max_dur is not None and e_r > max_dur:
                s_r = round(max(0.0, max_dur - 0.04), 3)
                e_r = round(max_dur, 3)
        if e_r > s_r and str(w["text"]).strip():
            out.append({"text": str(w["text"]).strip(), "start": s_r, "end": e_r})
    return out


def dedupe_chunk_boundary_words(
    accumulated: list[dict],
    chunk_words: list[dict],
    chunk_start_sec: float,
    overlap_sec: float = 1.6,
) -> list[dict]:
    """Stitch overlapping long-VOD Whisper chunks without duplicating or cutting boundary words."""
    if not accumulated:
        return list(chunk_words)
    if not chunk_words:
        return accumulated

    seam_mid = float(chunk_start_sec) + 0.5 * float(overlap_sec)
    # Keep words from previous chunk whose midpoint is before seam_mid, and new chunk words from seam_mid onward
    kept_prev = [w for w in accumulated if 0.5 * (w["start"] + w["end"]) < seam_mid]
    kept_next = [w for w in chunk_words if 0.5 * (w["start"] + w["end"]) >= seam_mid]

    if kept_prev and kept_next:
        last_prev = kept_prev[-1]
        first_next = kept_next[0]
        p_norm = re.sub(r"\W+", "", last_prev["text"]).casefold()
        n_norm = re.sub(r"\W+", "", first_next["text"]).casefold()
        if p_norm and p_norm == n_norm and abs(first_next["start"] - last_prev["start"]) < 0.65:
            kept_next = kept_next[1:]
        elif kept_next and kept_next[0]["start"] < last_prev["end"]:
            kept_next[0] = dict(kept_next[0], start=round(last_prev["end"], 3))
            if kept_next[0]["end"] <= kept_next[0]["start"]:
                kept_next[0]["end"] = round(kept_next[0]["start"] + 0.05, 3)

    return kept_prev + kept_next


def merge_srt_preserving_words(new_cues: list[dict], old_cues: list[dict] | None) -> list[dict]:
    """Preserve word-level timings when a creator edits typo(s) via SRT import."""
    if not old_cues:
        return new_cues
    old_with_words = [c for c in old_cues if isinstance(c, dict) and c.get("words")]
    if not old_with_words:
        return new_cues

    merged: list[dict] = []
    for nc in new_cues:
        ns = float(nc["start"])
        ne = float(nc["end"])
        ntext = str(nc["text"]).strip()
        ntokens = ntext.split()
        best = None
        best_dist = 999.0
        for oc in old_with_words:
            dist = abs(float(oc["start"]) - ns) + abs(float(oc["end"]) - ne)
            if dist < 0.35 and dist < best_dist:
                best = oc
                best_dist = dist
        item = dict(nc)
        if best is not None:
            owords = list(best.get("words") or [])
            if len(owords) == len(ntokens) and owords:
                realigned = []
                for ow, tok in zip(owords, ntokens):
                    ws = max(ns, min(ne - 0.02, float(ow["start"])))
                    we = max(ws + 0.02, min(ne, float(ow["end"])))
                    realigned.append({"start": round(ws, 3), "end": round(we, 3), "text": tok})
                item["words"] = realigned
        merged.append(item)
    return merged
